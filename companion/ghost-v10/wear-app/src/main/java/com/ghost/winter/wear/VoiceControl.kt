package com.ghost.winter.wear

import android.app.NotificationManager
import android.content.Context
import com.ghost.winter.shared.*
import org.json.JSONObject
import java.util.Calendar
import java.util.Locale

/** V3 voice preferences are independent of notification eligibility and research. */
internal object VoiceControl {
    val levels=listOf("Low","Medium","High")
    val eventLevels=listOf("Off","Low","Medium","High")
    val events=listOf("chargeInterrupted" to "Charge interruption","cold" to "Cold pack","lowSoc" to "Low charge","departure" to "Departure readiness","stale" to "Stale telemetry")+ThermalAlerts.options+Proactive.labels.map { (id,label) -> "pi_$id" to "Pi: $label" }
    val topics=listOf("now" to "Current readiness","pack" to "Pack temperature","soc" to "Battery charge","state" to "Operating state","departure" to "Departure readiness","outside" to "Outside temperature","rate" to "Thermal trend","cause" to "Thermal explanation","outlook" to "Forecast outlook","power" to "Charging power / limit","heater" to "Heater / climate","modules" to "Module temperature spread","network" to "Research status","changes" to "Changes since last briefing","anomalies" to "Pi anomaly summary")
    val pages=listOf(0 to "Readiness",1 to "Thermal intelligence",2 to "Charging",3 to "Departure",4 to "Network",6 to "Forecast",7 to "Pack sensors",8 to "Electrical",9 to "Climate",10 to "Departure details",11 to "Forecast accuracy",12 to "Pi anomalies")
    fun page(c:Context,id:Int)=AlertSettings.flag(c,"pageVoice",true) && AlertSettings.flag(c,"pageVoice_$id",true)
    fun detail(c:Context):String=AlertSettings.prefs(c).getString("briefDetail",null)?.takeIf { it in levels } ?: if(AlertSettings.flag(c,"shortBriefing")) "Low" else "Medium"
    fun topic(c:Context,key:String)=AlertSettings.flag(c,"briefTopic_$key",true)
    fun event(c:Context,id:String):String=AlertSettings.prefs(c).getString("voiceEvent_$id","Medium")?.takeIf { it in eventLevels } ?: "Medium"
    fun speed(c:Context):Float=when(AlertSettings.prefs(c).getString("voiceSpeed","Normal")) { "Slow" -> .85f; "Fast" -> 1.15f; else -> 1f }
    fun quiet(c:Context,now:Long):Boolean {
        if(!AlertSettings.flag(c,"quiet")) return false
        val h=Calendar.getInstance().apply { timeInMillis=now }.get(Calendar.HOUR_OF_DAY)
        val start=AlertSettings.threshold(c,"quietStart",22).coerceIn(0,23)
        val end=AlertSettings.threshold(c,"quietEnd",7).coerceIn(0,23)
        return if(start==end) true else if(start<end) h in start until end else h>=start || h<end
    }
    fun blocked(c:Context,now:Long):Boolean=AlertSettings.prefs(c).getLong("muteUntil",0)>now || c.getSystemService(NotificationManager::class.java).currentInterruptionFilter!=NotificationManager.INTERRUPTION_FILTER_ALL
    fun number(d:JSONObject,k:String,unit:String,decimals:Int=1):String?=d.number(k)?.let { String.format(Locale.US,"%.${decimals}f",it).removeSuffix(".0")+" "+unit }
    fun state(d:JSONObject):String?=d.text("observedThermalState")?.takeUnless { it=="unknown" }?.let { if(it=="passive_level1") "passive Level 1 charging" else it.replace('_',' ') }
    fun eventSpeech(c:Context,id:String,message:String,d:JSONObject,now:Long):String? {
        val level=event(c,id)
        if(level=="Off") return null
        if(level=="Low" && id in setOf("rapidCooling","batteryWarming")) return message.substringBefore(" The ")+" The configured monitoring threshold was crossed."
        if(level=="Low") return when(id) {
            "chargeInterrupted" -> "Charging stopped before the charge limit."
            "stale" -> "GHOST telemetry is stale or unavailable."
            "heaterStarted" -> "Battery heater activated."
            "thermalStable" -> "Battery temperature trend has stabilized."
            else -> message
        }
        if(level!="High" || dataAge(d,now)?.let { it<=5 }!=true) return message
        val extra=if(id=="cold" || id=="thermalRecovery") number(d,"outside","degrees Fahrenheit")?.let { "Outside temperature is $it." } else number(d,"pack","degrees Fahrenheit")?.let { "Current battery temperature is $it." }
        return listOfNotNull(message,extra,state(d)?.let { "Observed state: $it." }).joinToString(" ")
    }
    fun summary(c:Context,d:JSONObject,now:Long):String {
        if(dataAge(d,now)?.let { it<=5 }!=true) return "GHOST briefing. Vehicle telemetry is not fresh. Please synchronize with the phone."
        val level=detail(c); val out=mutableListOf<String>()
        fun add(key:String,text:String?) { if(topic(c,key) && !text.isNullOrBlank()) out.add(text) }
        fun metric(key:String,label:String,unit:String,decimals:Int=0) { add(key,number(d,key,unit,decimals)?.let { "$label $it." }) }
        metric("now","Current readiness","out of 100")
        metric("pack","Battery temperature","degrees Fahrenheit",1)
        metric("soc","Charge","percent")
        add("state",state(d)?.let { "Current state: $it." })
        metric("departure","Departure readiness","out of 100")
        if(level!="Low") {
            metric("outside","Outside temperature","degrees Fahrenheit",1)
            val trend=thermalRateSpeech(d.number("rate"),d.number("rateWindow"))
            add("rate",trend)
            add("outlook",forecastVoice(d,now,if(level=="High") listOf(1,6,12) else listOf(6,3,1),level=="High"))
            if(level=="High") {
                if(trend!=null) add("cause",thermalCauseSpeech(d.number("rate"),d.number("pack"),d.number("outside"),d.text("observedThermalState"),d.text("charging"),d.opt("heater") as? Boolean,d.opt("preconditioning") as? Boolean))
                add("power",listOfNotNull(number(d,"power","kilowatts",2)?.let { "Wall power $it." },number(d,"chargeLimit","percent",0)?.let { "Charge limit $it." }).joinToString(" "))
                add("heater",listOfNotNull((d.opt("heater") as? Boolean)?.let { "Battery heater ${if(it) "on" else "off"}." },(d.opt("preconditioning") as? Boolean)?.let { "Preconditioning ${if(it) "active" else "inactive"}." }).joinToString(" "))
                add("modules",number(d,"moduleSpread","degrees Fahrenheit")?.let { "Module temperature spread $it." })
                add("network",number(d,"sessions","verified sessions",0)?.let { "Thermal research has $it." })
            }
        }
        return if(out.isEmpty()) "GHOST briefing. No enabled briefing fields are available." else "GHOST hourly briefing. "+out.joinToString(" ")
    }
}
