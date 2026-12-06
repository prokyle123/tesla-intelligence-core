package com.ghost.winter.shared

// Stable panel IDs keep the existing icons, ring metrics and content aligned.
val dashboardPanelOrder = listOf(0, 6, 2, 9, 1, 3, 4, 5, 7, 8, 10, 11)
const val THERMAL_HISTORY_SECONDS = 7200.0

data class ThermalWindow(val start: Double, val end: Double, val rows: List<Pair<Double, Double?>>)

fun recentThermalWindow(rows: List<Pair<Double, Double?>>, observedAt: Double?): ThermalWindow? {
    val sorted = rows.filter { it.first.isFinite() }.sortedBy { it.first }
    val end = observedAt?.takeIf { it.isFinite() && it > 0 } ?: sorted.lastOrNull()?.first ?: return null
    val start = end - THERMAL_HISTORY_SECONDS
    return ThermalWindow(start, end, sorted.filter { it.first in start..end })
}
