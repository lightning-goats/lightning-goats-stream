package org.lightninggoats.shield

import java.io.Closeable
import java.io.DataInputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Optional Fedora-initiated TCP diagnostic. Only the ADB owner can invite the
 * paired host. The per-trial key never goes over the media connection.
 */
internal class LanInvitation(val local: InetAddress, secret: String) {
    private val key = SecretKeySpec(secret.toByteArray(), "HmacSHA256")

    init {
        require(local.isSiteLocalAddress && secret.matches(Regex("[a-f0-9]{64}")))
    }

    fun proof(port: Int, role: String, challenge: ByteArray): ByteArray {
        require(port == LAB_PORT || port == RECEIVER_PORT)
        require(role == "shield" || role == "fedora")
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(key)
        mac.update("G1/$port/$role/".toByteArray())
        return mac.doFinal(challenge)
    }

    fun authorize(peer: Socket, port: Int) {
        val challenge = ByteArray(16).also { SecureRandom().nextBytes(it) }
        peer.soTimeout = 2000
        peer.getOutputStream().write(challenge + proof(port, "shield", challenge))
        val response = ByteArray(32)
        DataInputStream(peer.getInputStream()).readFully(response)
        require(MessageDigest.isEqual(response, proof(port, "fedora", challenge)))
    }
}

/** The real RTSP camera connection is always an outbound client socket. */
internal class MediaSocket(
    config: LabConfig, private val stats: Stats, private val receiver: Boolean
) : Closeable {
    private val address = if (receiver) config.sink else config.camera
    private val port = if (receiver) config.sinkPort else config.port
    private val invitation = if (receiver || config.fixture) config.invitation else null
    @Volatile private var closed = false
    @Volatile private var socket: Socket? = null
    @Volatile private var pending: ServerSocket? = null

    private fun register(value: Socket) {
        socket = value
        if (closed) {
            value.close()
            throw SocketException()
        }
        value.tcpNoDelay = true
        if (receiver) value.sendBufferSize = 128 * 1024
    }

    fun open(timeout: Int): Socket {
        val result = if (invitation == null) {
            Socket().also {
                register(it)
                it.connect(InetSocketAddress(address, port), timeout)
            }
        } else accept(invitation)
        result.soTimeout = timeout
        return result
    }

    private fun accept(invite: LanInvitation): Socket {
        require(port == if (receiver) RECEIVER_PORT else LAB_PORT)
        require(NetworkInterface.getByInetAddress(invite.local) != null)
        ServerSocket().use { server ->
            pending = server
            if (closed) throw SocketException()
            server.reuseAddress = true
            server.bind(InetSocketAddress(invite.local, port), 1)
            server.soTimeout = 250
            val kind = if (receiver) "rtmp" else "rtsp"
            // The host waits for this generation on the local ADB control
            // channel before connecting. It never probes for listening ports.
            stats.increment(kind + "Listening")
            val deadline = System.nanoTime() + 8_000_000_000L
            while (!closed && System.nanoTime() < deadline) {
                val peer = try { server.accept() } catch (_: SocketTimeoutException) { continue }
                if (peer.inetAddress != address) {
                    peer.close()
                    continue
                }
                register(peer)
                try {
                    invite.authorize(peer, port)
                    stats.increment(kind + "Paired")
                    return peer
                } catch (e: Exception) {
                    peer.close()
                    throw e
                }
            }
            throw SocketTimeoutException()
        }
    }

    override fun close() {
        closed = true
        runCatching { pending?.close() }
        runCatching { socket?.close() }
    }
}
