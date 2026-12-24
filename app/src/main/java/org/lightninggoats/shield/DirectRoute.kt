package org.lightninggoats.shield

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress

/** Only the paired LG1 host may use the external Android VPN. */
internal fun mediaRoute(server: InetAddress, destination: InetAddress, prefix: Int): Boolean =
    server is Inet4Address && server == destination && prefix == 32

internal class DirectRoute(context: Context) {
    private val manager = context.getSystemService(ConnectivityManager::class.java)

    private fun client(identity: RelayIdentity): InetAddress {
        val network = checkNotNull(manager.activeNetwork)
        check(manager.getNetworkCapabilities(network)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true)
        val link = checkNotNull(manager.getLinkProperties(network))
        check(link.routes.any { mediaRoute(identity.server, it.destination.address, it.destination.prefixLength) })
        return link.linkAddresses.map { it.address }.single {
            it is Inet4Address && it.isSiteLocalAddress && it != identity.server && it != identity.via
        }
    }

    fun connect(identity: RelayIdentity): RelayIdentity {
        val local = client(identity)
        return identity.direct { socket ->
            // Recheck after the TV confirmation and on every reconnect.
            check(client(identity) == local)
            socket.bind(InetSocketAddress(local, 0))
        }
    }
}
