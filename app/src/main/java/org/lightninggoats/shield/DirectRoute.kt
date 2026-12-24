package org.lightninggoats.shield

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.VpnService
import com.wireguard.android.backend.GoBackend
import com.wireguard.android.backend.Tunnel
import com.wireguard.config.Config
import com.wireguard.config.Interface
import com.wireguard.config.Peer
import com.wireguard.crypto.Key
import com.wireguard.crypto.KeyPair
import java.net.InetAddress
import java.net.InetSocketAddress
import org.json.JSONObject
import kotlin.concurrent.thread

/** The destination comes only from the pinned relay pairing. No DNS, default
 * route, other apps, arbitrary network prefixes or imported private keys. */
internal class DirectProfile(val data: JSONObject, identity: RelayIdentity) {
    val client = privateIp(data.getString("client"), false)
    val server = identity.server
    private val endpoint = data.getString("endpoint")
    private val port = data.getInt("port")
    private val publicKey = data.getString("publicKey")

    init {
        require(!identity.laboratory && client != server && client != identity.via)
        require(data.keys().asSequence().toSet() == setOf("client", "server", "endpoint", "port", "publicKey"))
        require(data.getString("server") == server.hostAddress)
        require(data.get("port") is Int && port in 1..65535)
        require(endpoint.matches(Regex("""[0-9]{1,3}(\.[0-9]{1,3}){3}""")))
        val address = InetAddress.getByAddress(endpoint.split('.').map { it.toInt().also { n -> require(n <= 255) }.toByte() }.toByteArray())
        require(address.hostAddress == endpoint && !address.isSiteLocalAddress && !address.isLoopbackAddress &&
            !address.isLinkLocalAddress && !address.isMulticastAddress && (address.address[0].toInt() and 255) in 1..223)
        require(Key.fromBase64(publicKey).toBase64() == publicKey && publicKey != Key.fromBytes(ByteArray(32)).toBase64())
    }

    fun config(pair: KeyPair, app: String): Config {
        val local = Interface.Builder().setKeyPair(pair).parseAddresses("${client.hostAddress}/32")
            .includeApplication(app).setMtu(1280).build()
        val remote = Peer.Builder().parsePublicKey(publicKey).parseAllowedIPs("${server.hostAddress}/32")
            .parseEndpoint("$endpoint:$port").setPersistentKeepalive(25).build()
        return Config.Builder().setInterface(local).addPeer(remote).build()
    }
}

internal class DirectRoute(private val context: Context) : Tunnel {
    private val vault = ProfileVault(context.noBackupFilesDir, "wireguard")
    private val backend by lazy { GoBackend(context) }
    private val manager = context.getSystemService(ConnectivityManager::class.java)
    val configured get() = vault.exists
    @Volatile private var up = false
    override fun getName() = "GoatsMedia"
    override fun onStateChange(newState: Tunnel.State) { up = newState == Tunnel.State.UP }

    private fun read(): JSONObject {
        val raw = vault.read()
        return try { JSONObject(raw.toString(Charsets.UTF_8)) } finally { raw.fill(0) }
    }

    @Synchronized fun provision(fields: JSONObject, identity: RelayIdentity): String {
        check(!up)
        val profile = DirectProfile(fields, identity)
        val pair = if (configured) {
            val old = read()
            require(fields.keys().asSequence().all { old.getJSONObject("profile").get(it) == fields.get(it) })
            KeyPair(Key.fromBase64(old.getString("private")))
        } else KeyPair()
        profile.config(pair, context.packageName)
        if (!configured) {
            val raw = JSONObject().put("profile", fields).put("private", pair.privateKey.toBase64()).toString().toByteArray()
            try { vault.write(raw) } finally { raw.fill(0) }
        }
        return pair.publicKey.toBase64()
    }

    @Suppress("DEPRECATION")
    private fun vpn() = manager.allNetworks.filter {
        manager.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
    }

    private fun ready(profile: DirectProfile): Boolean = up && vpn().any { network ->
        val link = manager.getLinkProperties(network) ?: return@any false
        link.linkAddresses.any { it.address == profile.client } &&
            link.routes.any { it.destination.address == profile.server && it.destination.prefixLength == 32 }
    }

    @Synchronized fun connect(identity: RelayIdentity): RelayIdentity {
        val saved = read()
        val profile = DirectProfile(saved.getJSONObject("profile"), identity)
        if (!up) {
            check(vpn().isEmpty() && VpnService.prepare(context) == null)
            val config = profile.config(KeyPair(Key.fromBase64(saved.getString("private"))), context.packageName)
            check(backend.setState(this, Tunnel.State.UP, config) == Tunnel.State.UP)
        }
        for (attempt in 1..40) {
            if (ready(profile)) return identity.direct { socket ->
                check(ready(profile))
                socket.bind(InetSocketAddress(profile.client, 0))
            }
            Thread.sleep(75)
        }
        error("Tunnel unavailable")
    }

    @Synchronized private fun stop() {
        if (up) backend.setState(this, Tunnel.State.DOWN, null)
    }

    fun close() { thread(name = "Studio-TunnelStop") { runCatching { stop() } } }
    @Synchronized fun clear() {
        stop()
        if (configured) vault.clear()
    }
}
