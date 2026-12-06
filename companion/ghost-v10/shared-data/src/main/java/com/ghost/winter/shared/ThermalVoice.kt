package com.ghost.winter.shared

import kotlin.math.abs

data class ThermalVoiceConfig(val cooling:Double=5.0,val warming:Double=2.0,val predictedCold:Double=35.0,val forecastHours:Int=2,val spread:Double=5.0,val recoveryCold:Double=40.0,val stableMinutes:Int=10)
data class ThermalForecastPoint(val time:Double,val declaredHour:Double?,val pack:Double?)
data class ThermalVoiceInput(val observed:Double,val now:Double,val pack:Double?,val rate:Double?,val rateWindow:Double?,val spread:Double?,val heater:Boolean?,val generated:Double?,val confidence:String?,val forecast:List<ThermalForecastPoint>)
data class ThermalVoiceState(val observed:Double=0.0,val cooling:Boolean=false,val warming:Boolean=false,val spreadHigh:Boolean=false,val predicted:Boolean=false,val heater:Boolean?=null,val wasCold:Boolean=false,val moving:Boolean=false,val stableSince:Double?=null)
data class ThermalEvent(val id:String,val message:String)
data class ThermalVoiceResult(val state:ThermalVoiceState,val events:List<ThermalEvent>)

/** Consumer-side alert policy; never produces a forecast or fills in a missing observation. */
fun thermalVoiceStep(previous:ThermalVoiceState,input:ThermalVoiceInput,c:ThermalVoiceConfig):ThermalVoiceResult {
    if(!input.observed.isFinite() || !input.now.isFinite() || input.observed<=0 || input.observed<=previous.observed || input.now-input.observed !in -120.0..300.0) return ThermalVoiceResult(previous,emptyList())
    val contiguous=previous.observed>0 && input.observed-previous.observed<=300.0
    val p=if(contiguous) previous else ThermalVoiceState()
    val events=mutableListOf<ThermalEvent>()
    fun say(id:String,message:String) { events.add(ThermalEvent(id,message)) }
    fun f(x:Double)=String.format(java.util.Locale.US,"%.1f",x)
    val rate=input.rate?.takeIf { it.isFinite() && input.rateWindow?.let { w -> w.isFinite() && w>=5 }==true }
    val pack=input.pack?.takeIf { it.isFinite() }
    val spread=input.spread?.takeIf { it.isFinite() && it>=0 }
    val cooling=rate?.let { it<=-c.cooling || (p.cooling && it< -c.cooling+0.5) } ?: p.cooling
    val warming=rate?.let { it>=c.warming || (p.warming && it>c.warming-0.5) } ?: p.warming
    val spreadHigh=spread?.let { it>=c.spread || (p.spreadHigh && it>c.spread-0.5) } ?: p.spreadHigh
    if(rate!=null && cooling && !p.cooling) say("rapidCooling","Battery temperature is dropping at ${f(-rate)} degrees Fahrenheit per hour.")
    if(rate!=null && warming && !p.warming) say("batteryWarming","Battery temperature is rising at ${f(rate)} degrees Fahrenheit per hour.")
    if(spread!=null && spreadHigh && !p.spreadHigh) say("moduleSpreadAlert","Battery module temperature spread is ${f(spread)} degrees Fahrenheit, above your monitoring threshold.")
    if(contiguous && p.heater==false && input.heater==true) say("heaterStarted","The vehicle battery heater has activated.")
    var wasCold=p.wasCold
    if(pack!=null) {
        if(pack<c.recoveryCold) wasCold=true
        else if(wasCold && pack>=c.recoveryCold+2) {
            say("thermalRecovery","Battery temperature has recovered to ${f(pack)} degrees Fahrenheit, above your cold threshold.")
            wasCold=false
        }
    }
    var moving=p.moving
    var stableSince=p.stableSince
    if(rate==null) stableSince=null
    else if(abs(rate)>0.5) { moving=true; stableSince=null }
    else if(moving) {
        stableSince=stableSince ?: input.observed
        if(input.observed-stableSince>=c.stableMinutes*60.0) {
            say("thermalStable","Battery temperature trend has stabilized.")
            moving=false; stableSince=null
        }
    }
    // A prediction is eligible only when its generation and declared hourly slot agree,
    // its target is still in the future, and the Pi provides a finite temperature.
    val gen=input.generated
    val confidence=input.confidence?.trim()?.uppercase(java.util.Locale.US)
    val usable=gen!=null && input.now-gen in -120.0..300.0 && confidence in setOf("MEDIUM","MODERATE","HIGH","VERY HIGH","VERY_HIGH")
    val candidates=if(usable) input.forecast.filter { pt -> forecastHour(gen,pt.time,pt.declaredHour)!=null && pt.time>input.now && pt.time-input.now<=c.forecastHours*3600.0 && pt.pack?.isFinite()==true } else emptyList()
    val crossing=candidates.filter { (it.pack ?: Double.POSITIVE_INFINITY)<c.predictedCold }.minByOrNull { it.time }
    val predicted=if(candidates.isEmpty()) p.predicted else crossing!=null
    if(crossing!=null && !p.predicted && pack!=null && pack>=c.predictedCold) {
        val minutes=kotlin.math.ceil((crossing.time-input.now)/60.0).toInt().coerceAtLeast(1)
        say("predictedCold","GHOST predicts battery temperature below ${f(c.predictedCold)} degrees Fahrenheit within $minutes minutes. Forecast confidence ${confidence?.lowercase(java.util.Locale.US)}.")
    }
    return ThermalVoiceResult(ThermalVoiceState(input.observed,cooling,warming,spreadHigh,predicted,input.heater,wasCold,moving,stableSince),events)
}
