package com.ghost.winter.shared

/** Presentation only. Never a vehicle safety or prediction model. */
enum class EdgeState { UNKNOWN, STALE, LOW, CAUTION, GOOD, COLD, NEUTRAL, OFF }
data class EdgeReading(val fraction: Float?, val state: EdgeState)
fun edgeScale(value: Double?, min: Double, max: Double, state: EdgeState, stale: Boolean = false): EdgeReading {
    if (stale) return EdgeReading(null, EdgeState.STALE)
    if (value == null || !value.isFinite() || !min.isFinite() || !max.isFinite() || max <= min) return EdgeReading(null, EdgeState.UNKNOWN)
    return EdgeReading(((value-min)/(max-min)).coerceIn(0.0,1.0).toFloat(), state)
}
fun edgePercent(value: Double?, low: Int, high: Int, stale: Boolean = false): EdgeReading {
    val v=value?.takeIf { it.isFinite() && it in 0.0..100.0 }
    return edgeScale(v,0.0,100.0,when { v==null -> EdgeState.UNKNOWN; v<low -> EdgeState.LOW; v<high -> EdgeState.CAUTION; else -> EdgeState.GOOD },stale)
}
fun edgeTemperature(value: Double?, min: Int, max: Int, cold: Int, warm: Int, hot: Int, stale: Boolean = false): EdgeReading =
    edgeScale(value,min.toDouble(),max.toDouble(),when { value==null -> EdgeState.UNKNOWN; value<cold -> EdgeState.COLD; value>=hot -> EdgeState.LOW; value>=warm -> EdgeState.CAUTION; else -> EdgeState.GOOD },stale)
