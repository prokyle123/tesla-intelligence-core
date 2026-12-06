package com.ghost.winter.phone

internal data class EdgePower(
    val percent: Int, val fahrenheit: Double?, val plugged: Boolean, val healthy: Boolean,
    val systemThermal: Int?, val saver: Boolean, val interactive: Boolean,
    val lowMemory: Boolean, val currentUa: Int?, val discharging: Boolean,
    val averageCurrentUa: Int? = null
)

internal data class EdgeDecision(val tier: Int, val reason: String, val delay: Long)

internal class EdgePolicy(var heatLatched: Boolean = false) {
    private var coolSince: Long? = null
    private var heatTier = 4
    private var recoverySince: Long? = null

    fun decide(p: EdgePower, mode: String, minimum: Int, now: Long, conservative: Boolean = false): EdgeDecision {
        fun stop(reason: String) = EdgeDecision(0, reason, 30_000)
        val temp = p.fahrenheit?.plus(if (conservative) 2 else 0)
        val thermal = p.systemThermal
        if (temp == null || thermal == null) {
            coolSince = null
            recoverySince = null
            return stop("Thermal telemetry unavailable")
        }
        if (temp >= 109 || thermal >= 3) {
            heatLatched = true
            coolSince = null
            recoverySince = null
            return stop("Thermal suspension")
        }
        if (heatLatched) {
            if (temp >= 98 || thermal > 0) coolSince = null
            else if (coolSince == null) coolSince = now
            if (coolSince?.let { now - it >= 120_000 } != true) return stop("Waiting for stable cooldown")
            heatLatched = false
            heatTier = 4
            recoverySince = null
        }
        if (!p.healthy || p.percent !in 0..100) return stop("Battery condition unavailable or unhealthy")
        if (p.saver) return stop("Android Battery Saver")
        if (p.lowMemory) return stop("Android memory pressure")
        if (mode == "Charging research" && !p.plugged) return stop("Waiting for external power")
        if (!p.plugged && p.percent < minimum) return stop("Battery below research limit")
        val requestedHeatTier = when {
            temp >= 104 || thermal >= 2 -> 1
            temp >= 100 || thermal == 1 -> 2
            else -> 4
        }
        if (requestedHeatTier < heatTier) {
            heatTier = requestedHeatTier
            recoverySince = null
        } else if (requestedHeatTier > heatTier && temp < (if (heatTier == 1) 102 else 98) && thermal == 0) {
            if (recoverySince == null) recoverySince = now
            if (now - requireNotNull(recoverySince) >= 60_000) heatTier = requestedHeatTier
        } else recoverySince = null
        val drain = p.currentUa ?: 0
        val pluggedDrain = p.plugged && (p.discharging ||
            (p.averageCurrentUa ?: drain) < -150_000 || drain < -450_000)
        val powerTier = when {
            pluggedDrain || !p.plugged && drain < -450_000 -> 1
            p.plugged -> 4
            p.percent > 80 -> 3
            p.percent >= 40 -> 2
            else -> 1
        }
        val tier = minOf(powerTier, heatTier, if (p.interactive) 3 else 4, if (mode == "Battery-saving") 1 else 4)
        val reason = when {
            heatTier == tier && tier < 4 -> "Thermal derating"
            pluggedDrain -> "Battery discharging on external power"
            mode == "Battery-saving" -> mode
            !p.plugged && drain < -450_000 -> "Elevated battery drain"
            p.interactive && tier == 3 && p.plugged -> "Screen active"
            p.plugged -> "External power"
            else -> "Battery operation"
        }
        return EdgeDecision(tier, reason, when (tier) {
            1 -> 20_000
            2 -> if (p.plugged && heatTier == 4) 0 else 4_000
            3 -> if (p.plugged) 0 else 1_000
            else -> 0
        })
    }
}
