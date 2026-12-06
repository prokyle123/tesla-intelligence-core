package com.ghost.winter.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import java.net.InetAddress

internal enum class ComputeProfile(val title: String) {
    STANDBY("Standby"), ECO("Eco"), BALANCED("Balanced"), PERFORMANCE("Performance"), MAXIMUM("Maximum Compute");

    fun apply(decision: EdgeDecision): EdgeDecision = when {
        decision.tier == 0 -> decision
        this == STANDBY -> EdgeDecision(0, "Standby · new assignments disabled", 30_000)
        this == ECO && decision.tier > 1 -> EdgeDecision(1, "Eco · efficient replay", 20_000)
        this == BALANCED && decision.tier > 3 -> EdgeDecision(3, "Balanced · bounded batches", 0)
        else -> decision
    }

    companion object {
        fun from(context: Context): ComputeProfile? = EdgePreferences.get(context).getString("computeProfile", null)
            ?.let { stored -> entries.firstOrNull { it.name == stored } }
    }
}

internal data class EdgeNetwork(val route: Network, val metered: Boolean, val cellular: Boolean, val base: String)


internal fun edgeNetwork(context: Context, configuredHost: String? = CoreEndpoint.edgeHost(context)): EdgeNetwork? {
    val host = configuredHost?.takeIf(CoreEndpoint::tailnet) ?: return null
    val coreAddress = InetAddress.getByName(host)
    val manager = context.getSystemService(ConnectivityManager::class.java)
    val active = manager.activeNetwork ?: return null
    val caps = manager.getNetworkCapabilities(active) ?: return null
    if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ||
        manager.getLinkProperties(active)?.routes?.any { it.matches(coreAddress) } != true) return null
    val unmetered = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED) &&
        (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))
    return EdgeNetwork(active, !unmetered, !unmetered && caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR), "http://"+host+":8767")
}
