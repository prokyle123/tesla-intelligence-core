package com.ghost.winter.shared

import kotlin.math.abs
import kotlin.math.roundToInt

// GHOST production contract: hourly slots 1..12 relative to forecast generation.
// A timestamp must agree with its declared horizon (or derive it for old snapshots).
fun forecastHour(generated: Double?, target: Double, declared: Double?): Int? {
    if (generated == null || !generated.isFinite() || !target.isFinite()) return null
    val elapsed = (target - generated) / 3600.0
    if (!elapsed.isFinite() || elapsed !in 0.9..12.1) return null
    val h = elapsed.roundToInt()
    if (h !in 1..12 || abs(elapsed - h) > 0.084) return null
    if (declared != null && (!declared.isFinite() || abs(declared - h) > 0.001)) return null
    return h
}
