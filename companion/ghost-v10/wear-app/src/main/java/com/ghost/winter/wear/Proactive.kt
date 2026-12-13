package com.ghost.winter.wear

import android.app.*
import android.content.*
import com.ghost.winter.shared.*
import org.json.JSONObject
import org.json.JSONArray
import java.util.Locale
import java.text.SimpleDateFormat
import java.util.Date

internal object Proactive {
    val labels=linkedMapOf("module-spread" to "Module spread", "pack-module-disagreement" to "Sensor disagreement", "extreme-pack" to "Extreme pack reading", "heater-power" to "Heater power", "charging-interruption" to "Charging interruption", "charging-power-drop" to "Charging power deviation", "accelerated-cold-soak" to "Abnormal cooling", "sudden-pack-change" to "Sudden pack change", "forecast-error" to "Forecast deviation", "energy-consumption" to "Energy consumption", "departure-soc-invalid" to "Invalid departure forecast", "readiness-drop" to "Readiness drop", "telemetry-stale" to "Stale telemetry", "calibration" to "Calibration status")
    private fun p(c:Context)=AlertSettings.prefs(c)
    fun packet(d:JSONObject)=d.optJSONObject("proactive")
    fun fresh(d:JSONObject,now:Long)=ProactivePolicy.fresh(packet(d),d.number("observedAt"),now/1000.0) && dataAge(d,now)?.let { it<=5 }==true
    fun active(d:JSONObject)=ProactivePolicy.rows(packet(d)?.optJSONArray("active"))
    fun events(d:JSONObject)=ProactivePolicy.rows(packet(d)?.optJSONArray("events")).sortedByDescending { it.optLong("id") }
    fun label(key:String)=labels[key] ?: key.replace('-',' ').replace(':',' ')
    fun title(e:JSONObject)=label(e.text("key") ?: "unknown")
    fun severity(e:JSONObject)=e.text("severity")?.takeIf { it in ProactivePolicy.levels } ?: "INFO"
    fun controlKey(key:String)=if(key.startsWith("calibration-")) "calibration" else key
    fun enabled(c:Context,key:String)=AlertSettings.flag(c,"piEvent_${controlKey(key)}",true)
    fun mode(c:Context,sev:String)=p(c).getString("piMode_$sev",if(sev in listOf("INFO","ADVISORY")) "Briefing" else "Notify + voice") ?: "Briefing"
    fun vibration(c:Context,sev:String)=AlertSettings.flag(c,"piVibrate_$sev",sev in listOf("WARNING","CRITICAL"))
    fun short(e:JSONObject):String = title(e)+(if(e.optBoolean("resolved")) " resolved." else if(!e.has("id")) " remains active." else " detected.")
    fun speech(c:Context,e:JSONObject):String? {
        val key=e.text("key") ?: return null
        if(!enabled(c,key)) return null
        val level=VoiceControl.event(c,"pi_${controlKey(key)}")
        if(level=="Off") return null
        return when(level) {
            "Low" -> short(e)
            "High" -> short(e)+" "+(e.text("message") ?: "")+" This is a GHOST monitoring observation, not a vehicle fault diagnosis."
            else -> e.text("message") ?: short(e)
        }
    }
    fun summary(c:Context,d:JSONObject,now:Long):String {
        if(!fresh(d,now)) return "Pi anomaly information is unavailable or stale. Local watch alerts remain available."
        val active=active(d).filter { enabled(c,it.text("key") ?: "") && mode(c,severity(it))!="Off" }
        val supported=active.filter { it.optBoolean("supported") }
        val uncertain=active.size-supported.size
        val selected=supported.sortedByDescending { ProactivePolicy.rank(severity(it)) }.take(if(VoiceControl.detail(c)=="High") 3 else 1)
        val info=if(supported.isEmpty()) "No active supported Pi findings to report." else "${supported.size} active Pi findings. "+selected.mapNotNull { speech(c,it) }.joinToString(" ")
        return info+(if(uncertain>0) " $uncertain previous findings lack current comparable evidence." else "")+" This is not a complete vehicle diagnostic."
    }
    // A watermark is scoped to the Pi's vehicle key. First contact imports history silently.
    @Synchronized fun dispatch(c:Context,d:JSONObject,now:Long,local:Set<String>) {
        if(!fresh(d,now)) return
        val packet=packet(d) ?: return; val car=packet.text("vehicleKey") ?: return
        val all=events(d); val latest=all.maxOfOrNull { it.optLong("id") } ?: 0L
        val pref=p(c); val markKey="piWatermark_$car"
        if(!pref.contains(markKey)) { pref.edit().putLong(markKey,latest).apply(); return }
        val last=pref.getLong(markKey,0)
        if(latest>last) pref.edit().putLong(markKey,latest).apply()
        if(!AlertSettings.flag(c,"enabled") || !AlertSettings.flag(c,"piAlerts",true) || VoiceControl.quiet(c,now) || pref.getLong("muteUntil",0)>now) return
        val nm=c.getSystemService(NotificationManager::class.java)
        if(!nm.areNotificationsEnabled()) return
        val support=active(d).mapNotNull { it.text("key") }.toSet()
        val aliases=mapOf("charging-interruption" to "chargeInterrupted","module-spread" to "moduleSpreadAlert","accelerated-cold-soak" to "rapidCooling","telemetry-stale" to "stale")
        val incoming=all.filter { e ->
            val key=e.text("key") ?: ""
            val alias=aliases[key]
            val overlap=alias!=null && (alias in local || now-pref.getLong("last_$alias",0) in 0L..600_000L)
            val latestForKey=all.firstOrNull { it.text("key")==key }?.optLong("id")==e.optLong("id")
            e.optLong("id")>last && latestForKey && ProactivePolicy.eligibleEvent(e,now/1000.0) && enabled(c,key) &&
                (e.optBoolean("resolved") || key in support || key.startsWith("calibration-")) && (!overlap || severity(e)=="CRITICAL")
        }.sortedByDescending { ProactivePolicy.rank(severity(it)) }
        val notify=incoming.filter { mode(c,severity(it)) in listOf("Notify","Notify + voice") }
        if(notify.isEmpty()) return
        val high=severity(notify.first()); val vibrate=notify.any { vibration(c,severity(it)) } && AlertSettings.flag(c,"vibrate",true)
        val channel="ghost_pi_${high.lowercase(Locale.US)}_${if(vibrate) "vibrate" else "silent"}"
        nm.createNotificationChannel(NotificationChannel(channel,"GHOST Pi $high",NotificationManager.IMPORTANCE_DEFAULT).apply { setSound(null,null); enableVibration(vibrate) })
        val text=notify.take(5).joinToString(" ") { it.text("message") ?: short(it) }
        val launch=PendingIntent.getActivity(c,12,Intent(c,MainActivity::class.java),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        runCatching { nm.notify(704,Notification.Builder(c,channel).setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("GHOST Pi $high").setContentText(text).setStyle(Notification.BigTextStyle().bigText(text)).setContentIntent(launch).setLocalOnly(true).setAutoCancel(true).build()) }
        if(AlertSettings.flag(c,"voice") && !VoiceControl.blocked(c,now)) {
            val voiced=notify.filter { mode(c,severity(it))=="Notify + voice" && speech(c,it)!=null }.take(3)
            val spoken=voiced.mapNotNull { speech(c,it) }
            if(spoken.isNotEmpty()) {
                val speechSeverity=severity(voiced.first())
                val interrupt=speechSeverity=="CRITICAL" && AlertSettings.flag(c,"piCriticalInterrupt",true) || speechSeverity=="WARNING" && AlertSettings.flag(c,"piWarningInterrupt",false)
                Voice.say(c,"GHOST $speechSeverity. "+spoken.joinToString(" ").take(1400),skipIfBusy=!interrupt)
            }
        }
    }
    fun date(ts:Double?)=ts?.let { SimpleDateFormat("MMM d h:mm a",Locale.US).format(Date((it*1000).toLong())) } ?: "Unknown time"
}

internal data class BriefingPlan(val text:String,val snapshot:JSONObject?,val at:Long)
internal object BriefingMemory {
    private fun p(c:Context)=AlertSettings.prefs(c)
    private fun history(c:Context)=runCatching { JSONArray(p(c).getString("v4BriefHistory","[]") ?: "[]") }.getOrDefault(JSONArray())
    fun recent(c:Context)=ProactivePolicy.rows(history(c))
    private fun modelPoint(d:JSONObject,h:Int):Pair<String,Double>? {
        val state=d.text("observedThermalState")?.lowercase(Locale.US) ?: return null
        val generated=d.number("generatedAt") ?: return null
        val models=d.optJSONObject("forecastModels")
        val f=d.optJSONArray("forecast")
        val candidate=d.optJSONArray("chargingForecast")
        fun rows(a:JSONArray?)=(0 until (a?.length() ?: 0)).mapNotNull { a?.optJSONArray(it) }.filter { forecastHour(generated,it.optDouble(0),it.optDouble(2).takeIf { n -> n.isFinite() })!=null }
        val dynamic=(1..12).all { n -> val m=models?.optJSONObject(n.toString())?.text("model"); m!=null && m!="persistence" && rows(f).any { forecastHour(generated,it.optDouble(0),it.optDouble(2).takeIf { v -> v.isFinite() })==n && it.optDouble(1).isFinite() } }
        val use=state=="passive_level1" && !dynamic && rows(candidate).any { it.optDouble(1).isFinite() }
        val row=rows(if(use) candidate else f).firstOrNull { forecastHour(generated,it.optDouble(0),it.optDouble(2).takeIf { v -> v.isFinite() })==h && it.optDouble(1).isFinite() } ?: return null
        val generation=if(use) row.optString(4) else (models?.optJSONObject(h.toString())?.text("generation") ?: return null)
        val model=if(use) "candidate" else (models?.optJSONObject(h.toString())?.text("model") ?: return null)
        if(generation.isBlank()) return null
        return "$state|$model|$generation" to row.optDouble(1)
    }
    fun plan(c:Context,d:JSONObject,now:Long,allowChangesOnly:Boolean=true):BriefingPlan {
        val full=VoiceControl.summary(c,d,now)
        if(dataAge(d,now)?.let { it<=5 }!=true) return BriefingPlan(full,null,now)
        val current=JSONObject(); val obs=d.number("observedAt") ?: return BriefingPlan(full,null,now)
        val vehicle=Proactive.packet(d)?.text("vehicleKey")
        current.put("observedAt",obs).put("vehicle",vehicle ?: JSONObject.NULL)
        for(key in listOf("pack","outside","soc","power","now","departure")) current.put(key,d.number(key) ?: JSONObject.NULL)
        current.put("state",VoiceControl.state(d) ?: JSONObject.NULL).put("charging",d.text("charging") ?: JSONObject.NULL)
        val generated=d.number("generatedAt")
        if(generated!=null && now/1000.0-generated in -120.0..300.0) for(h in listOf(3,6,12)) modelPoint(d,h)?.let { (model,value) -> current.put("f$h",value).put("m$h",model) }
        val old=runCatching { JSONObject(p(c).getString("v4BriefBaseline","{}") ?: "{}") }.getOrDefault(JSONObject())
        val previous=old.number("observedAt")
        val compare=vehicle!=null && vehicle==old.text("vehicle") && previous!=null && obs-previous in 1.0..10800.0
        val diff=mutableListOf<String>()
        fun change(key:String,topic:String,name:String,unit:String,threshold:Double) {
            if(!VoiceControl.topic(c,topic)) return
            ProactivePolicy.change(current.number(key),old.number(key),threshold)?.let { delta ->
                diff.add("$name ${if(delta>0) "increased" else "decreased"} by ${String.format(Locale.US,"%.1f",kotlin.math.abs(delta))} $unit.")
            }
        }
        if(compare) {
            change("pack","pack","Battery temperature","degrees Fahrenheit",0.5)
            change("soc","soc","Charge","percentage points",1.0)
            if(VoiceControl.detail(c)!="Low") {
                change("outside","outside","Outside temperature","degrees Fahrenheit",1.0)
                change("power","power","Reported wall power","kilowatts",0.2)
                change("now","now","Current readiness","points",3.0)
                change("departure","departure","Departure readiness","points",3.0)
                for(h in if(VoiceControl.detail(c)=="High") listOf(3,6,12) else listOf(6)) {
                    if(current.text("m$h")!=null && current.text("m$h")==old.text("m$h")) change("f$h","outlook","Rolling $h hour outlook","degrees Fahrenheit",0.5)
                }
            }
            if(VoiceControl.topic(c,"state") && current.text("state")!=null && old.text("state")!=null && current.text("state")!=old.text("state")) diff.add("Operating state changed to ${current.text("state")}.")
        }
        val anomalies=if(VoiceControl.topic(c,"anomalies")) Proactive.summary(c,d,now) else ""
        val lastAt=p(c).getLong("v4BriefAt",0)
        val recent=if(compare && lastAt>0 && Proactive.fresh(d,now) && VoiceControl.topic(c,"anomalies")) Proactive.events(d).filter { (it.number("at") ?: 0.0)>lastAt/1000.0 && Proactive.mode(c,Proactive.severity(it))!="Off" }.take(3).mapNotNull { Proactive.speech(c,it) } else emptyList()
        val delta=if(compare && VoiceControl.topic(c,"changes")) (if(diff.isEmpty()) "No material changes in comparable enabled readings since the last briefing." else "Since the previous briefing. "+diff.joinToString(" ")) else ""
        val only=allowChangesOnly && compare && AlertSettings.flag(c,"briefChangesOnly",false) && VoiceControl.topic(c,"changes")
        val core=if(only) "GHOST hourly briefing. $delta" else full
        // Prioritize enabled anomaly context and changes. Keep existing core readout intact.
        var extras=""
        for(extra in listOf(anomalies)+recent+listOf(if(only) "" else delta)) if(extra.isNotBlank() && extras.length+extra.length<850) extras+=" $extra"
        val text=if(extras.isBlank()) core else "GHOST update."+extras+" "+core
        return BriefingPlan(text,current,now)
    }
    @Synchronized fun completed(c:Context,plan:BriefingPlan) {
        val edit=p(c).edit(); val h=JSONArray()
        h.put(JSONObject().put("at",plan.at/1000.0).put("text",plan.text))
        recent(c).take(23).forEach { h.put(it) }
        edit.putString("v4BriefHistory",h.toString())
        if(plan.snapshot!=null) edit.putString("v4BriefBaseline",plan.snapshot.toString()).putLong("v4BriefAt",plan.at)
        edit.apply()
    }
}
