package org.lightninggoats.shield

import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.DataInputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.Base64
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManagerFactory

internal const val RELAY_PORT = 31935
private val hexDigits = "0123456789abcdef".toCharArray()
private fun ByteArray.hex() = buildString {
    for (value in this@hex) {
        append(hexDigits[(value.toInt() and 255) ushr 4])
        append(hexDigits[value.toInt() and 15])
    }
}
private fun ByteArray.sha() = MessageDigest.getInstance("SHA-256").digest(this)

/** The Shield opens the LAN hop to HOME, but authenticates the certificate
 * of LG1. Only isolated diagnostics may connect to the ADB loopback. */
internal class RelayIdentity(private val profile: JSONObject, val laboratory: Boolean) {
    val server: InetAddress = privateIp(profile.getString("address"), laboratory)
    val via: InetAddress = privateIp(profile.getString("via"), laboratory)
    private val der = Base64.getDecoder().decode(profile.getString("cert"))
    private val leaf = CertificateFactory.getInstance("X.509")
        .generateCertificate(ByteArrayInputStream(der)) as X509Certificate
    val fingerprint get() = der.sha().hex().take(16).chunked(4).joinToString(" ")
    val application = if (laboratory) "studio-check" else "studio-live"

    init {
        require(profile.keys().asSequence().toSet() == setOf("version", "address", "port", "via", "cert"))
        require(profile.get("version") == 1 && profile.get("port") == RELAY_PORT)
        require(server.isLoopbackAddress == laboratory && via.isLoopbackAddress == laboratory)
        require(laboratory || server != via)
        require(der.size in 200..2048 && der.contentEquals(leaf.encoded))
        require(leaf.basicConstraints < 0 && leaf.subjectAlternativeNames?.any {
            it.first() == 7 && it.getOrNull(1) == server.hostAddress
        } == true)
        leaf.checkValidity()
    }

    private val factory by lazy {
        val trust = KeyStore.getInstance(KeyStore.getDefaultType()).apply {
            load(null, null)
            setCertificateEntry("studio", leaf)
        }
        val managers = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
            .apply { init(trust) }
        SSLContext.getInstance("TLS").apply { init(null, managers.trustManagers, null) }.socketFactory
    }

    fun connect(raw: Socket): SSLSocket {
        leaf.checkValidity()
        raw.soTimeout = 5000
        raw.tcpNoDelay = true
        raw.connect(InetSocketAddress(via, RELAY_PORT), 4000)
        val tls = factory.createSocket(raw, server.hostAddress, RELAY_PORT, true) as SSLSocket
        try {
            tls.enabledProtocols = tls.supportedProtocols.filter { it == "TLSv1.3" || it == "TLSv1.2" }.toTypedArray()
            tls.sslParameters = tls.sslParameters.apply { endpointIdentificationAlgorithm = "HTTPS" }
            tls.startHandshake()
            require(MessageDigest.isEqual(tls.session.peerCertificates.first().encoded, der))
            return tls
        } catch (failure: Exception) {
            runCatching { tls.close() }
            throw failure
        }
    }

    fun enroll(code: String): RelayGrant {
        require(code.matches(Regex("[0-9]{6}")))
        val entropy = ByteArray(32)
        SecureRandom().nextBytes(entropy)
        val token = entropy.hex()
        entropy.fill(0)
        Socket().use { raw ->
            connect(raw).use { tls ->
                val stream = tls.outputStream
                stream.write("STUDIO-ENROLL-1\n".toByteArray())
                stream.write(code.toByteArray())
                stream.write(token.toByteArray().sha().hex().toByteArray())
                stream.flush()
                val expected = "STUDIO-ENROLLED-1\n".toByteArray()
                val result = ByteArray(expected.size)
                DataInputStream(tls.inputStream).readFully(result)
                require(expected.contentEquals(result))
            }
        }
        return RelayGrant(this, token)
    }

    fun json(): JSONObject = JSONObject(profile.toString())
}

/** Distinct from camera credentials. No provider endpoint, stream key, SSH
 * credential or signer material is accepted by this format. */
internal class RelayGrant(val identity: RelayIdentity, val token: String) {
    init {
        require(token.matches(Regex("[a-f0-9]{64}")))
    }

    fun sealedInput(): ByteArray {
        check(!identity.laboratory)
        return JSONObject().put("identity", identity.json()).put("token", token)
            .toString().toByteArray().also { require(it.size in 1..4096) }
    }

    /** Authenticated read-only preflight. No command to start a stream. */
    fun inspect(): RelayPlan {
        Socket().use { raw ->
            identity.connect(raw).use { tls ->
                val stream = tls.outputStream
                stream.write("STUDIO-ROUTES-1\n".toByteArray())
                stream.write(token.toByteArray())
                stream.flush()
                val input = DataInputStream(tls.inputStream)
                val prefix = "STUDIO-READY-1\n".toByteArray()
                val result = ByteArray(prefix.size)
                input.readFully(result)
                require(result.contentEquals(prefix))
                val session = ByteArray(17)
                input.readFully(session)
                return RelayPlan(this, session, input.readInt())
            }
        }
    }

    companion object {
        fun read(value: JSONObject, laboratory: Boolean): RelayGrant {
            require(value.keys().asSequence().toSet() == setOf("identity", "token"))
            return RelayGrant(RelayIdentity(value.getJSONObject("identity"), laboratory), value.getString("token"))
        }

        fun restore(bytes: ByteArray): RelayGrant {
            require(bytes.size in 1..4096)
            return read(JSONObject(bytes.toString(Charsets.UTF_8)), false)
        }
    }
}

/** Bits and a random ID are fixed for one supervised LG1 invocation. A
 * restart or route change invalidates any outstanding confirmation. */
internal class RelayPlan(val grant: RelayGrant, private val session: ByteArray, seconds: Int) {
    private val inspectedNs = System.nanoTime()
    // Only a paired station can issue the open-ended offer. A timed
    // offer reaching zero must never be interpreted as open-ended.
    val openEnded = seconds == -1
    val lab get() = grant.identity.laboratory
    val flags = session.u8(0)
    val destinations = routeDescription(flags)
    val notes = flags and 4 != 0
    val plaintext = flags and 8 != 0
    private val durationNs = TimeUnit.SECONDS.toNanos(seconds.toLong())
    val remaining: Int get() = if (openEnded) -1 else
        TimeUnit.NANOSECONDS.toSeconds(durationNs - (System.nanoTime() - inspectedNs)).toInt()
    val current get() = (openEnded || remaining > 5) && System.nanoTime() - inspectedNs <= 60_000_000_000L
    private var used = false

    @Synchronized fun consume() {
        require(current && !used)
        used = true
    }

    init {
        require(session.size == 17 && (seconds in 6..43200 || openEnded && !lab && flags in setOf(7, 15)))
        require(!lab || (flags == 3 && seconds <= 600))
    }

    fun challenge(): ByteArray = ("STUDIO/1/" + grant.identity.application).toByteArray() + session

    companion object {
        fun routeDescription(flags: Int): String {
            require(flags in 1..15)
            require(flags and 4 == 0 || flags and 3 == 3)
            require(flags and 8 == 0 || flags and 2 != 0)
            return when (flags and 3) {
                1 -> "YouTube"
                2 -> "zap.stream"
                3 -> "YouTube and zap.stream"
                else -> error("No destinations")
            }
        }
    }
}
