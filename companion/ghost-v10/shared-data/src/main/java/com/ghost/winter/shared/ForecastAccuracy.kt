package com.ghost.winter.shared

import kotlin.math.abs
import kotlin.math.floor

val accuracyHorizons = listOf(1, 2, 4, 6, 12)
const val ACCURACY_MATCH_SECONDS = 300.0
// Allow delayed delivery of a valid observation near the far end of the matching window.
const val ACCURACY_SETTLE_SECONDS = 900.0
const val ACCURACY_WINDOW_DAYS = 30

data class AccuracyForecast(val hour:Int, val issued:Double, val target:Double, val pack:Double) {
    val bucket:Long get() = floor(issued / 3600.0).toLong()
}
fun validAccuracyObservation(observed:Double?, pack:Double?, now:Double):Boolean =
    now.isFinite() && observed != null && observed.isFinite() && observed > 0 &&
        now-observed in 0.0..300.0 && pack != null && pack.isFinite()

fun accuracyForecast(generated:Double?, observed:Double?, target:Double, declared:Double?, pack:Double?, now:Double):AccuracyForecast? {
    if(generated==null || observed==null || pack==null || !pack.isFinite() || !now.isFinite()) return null
    if(!generated.isFinite() || generated<=0 || !observed.isFinite() || observed<=0 || now-generated !in 0.0..300.0 ||
        now-observed !in 0.0..300.0 || abs(generated-observed)>300.0 || target<=now) return null
    val hour=forecastHour(generated,target,declared) ?: return null
    if(hour !in accuracyHorizons) return null
    return AccuracyForecast(hour,generated,target,pack)
}
fun accuracyDue(target:Double,now:Double):Boolean = target.isFinite() && now.isFinite() && now>=target+ACCURACY_SETTLE_SECONDS
fun accuracyError(predicted:Double, actual:Double):Double = predicted-actual
