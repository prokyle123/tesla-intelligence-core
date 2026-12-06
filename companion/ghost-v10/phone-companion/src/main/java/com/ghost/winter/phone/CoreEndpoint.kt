package com.ghost.winter.phone

import android.content.Context
import java.net.URI

internal object CoreEndpoint {
    private fun settings(context: Context) = context.getSharedPreferences("ghost", Context.MODE_PRIVATE)

    internal fun tailnet(host: String): Boolean {
        val parts = host.split('.')
        val octets = parts.map { it.toIntOrNull() ?: return false }
        return octets.size == 4 && octets.all { it in 0..255 } &&
            parts == octets.map(Int::toString) && octets[0] == 100 && octets[1] in 64..127
    }

    fun validate(value: String): String? {
        val uri = runCatching { URI(value.trim()) }.getOrNull() ?: return null
        val host = uri.host ?: return null
        if (uri.userInfo != null || uri.rawQuery != null || uri.rawFragment != null ||
            uri.rawPath !in listOf("", "/") || uri.port !in -1..65535 || uri.port == 0) return null
        if (uri.scheme != "https" && !(uri.scheme == "http" && tailnet(host))) return null
        return URI(uri.scheme, null, host, uri.port, null, null, null).toASCIIString()
    }

    fun dashboard(context: Context): String? = validate(settings(context).getString("coreUrl", "").orEmpty())
    fun edgeHost(context: Context): String? = settings(context).getString("edgeHost",null)?.takeIf(::tailnet)
        ?: dashboard(context)?.let { URI(it).host.takeIf(::tailnet) }
    fun save(context: Context, url: String, edge: String) =
        settings(context).edit().putString("coreUrl", url).putString("edgeHost",edge).apply()
}
