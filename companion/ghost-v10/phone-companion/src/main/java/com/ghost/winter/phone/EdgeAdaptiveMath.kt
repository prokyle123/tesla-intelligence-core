package com.ghost.winter.phone

internal object EdgeAdaptiveMath {
    fun acceleratorWorthwhile(cpuNs: Long, acceleratorNs: Long, gapF: Double): Boolean =
        cpuNs > 0 && acceleratorNs > 0 && gapF.isFinite() && gapF in 0.0..0.0005 && acceleratorNs < cpuNs * 0.90

    fun bucket(at: Long, start: Long, end: Long, count: Int): Int? {
        require(end > start && count in 1..120)
        if (at !in start..end) return null
        return ((at - start).toDouble() / (end - start) * count).toInt().coerceIn(0, count - 1)
    }

    fun rate(count: Long, ns: Long): Double? = if (count >= 0 && ns > 0) count * 1e9 / ns else null
}