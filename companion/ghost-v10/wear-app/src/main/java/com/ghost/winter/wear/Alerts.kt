package com.ghost.winter.wear

import android.app.*
import android.content.*
import android.media.AudioAttributes
import android.os.*
import android.speech.tts.TextToSpeech
import androidx.work.*
import com.ghost.winter.shared.*
import org.json.JSONObject
import java.util.*
import java.util.concurrent.TimeUnit

internal fun dataAge(d: JSONObject, now: Long): Double? {
    val observed = d.number("observedAt") ?: return null
    val fetched = d.number("fetchedAt") ?: return null
    val a = (now/1000.0-observed)/60.0
    val b = (now-fetched)/60000.0
    if (a < -2 || b < -2) return null
    return maxOf(0.0,a,b)
}
internal object AlertSettings {
    fun prefs(c: Context) = c.getSharedPreferences("ghost_alerts",0)
    fun flag(c: Context,k: String,default: Boolean=false)=prefs(c).getBoolean(k,default)
    fun set(c: Context,k: String,v: Boolean) { prefs(c).edit().putBoolean(k,v).apply() }
    fun threshold(c: Context,k: String,default: Int)=prefs(c).getInt(k,default)
    fun setThreshold(c: Context,k: String,v: Int) { prefs(c).edit().putInt(k,v).apply() }
}
internal object Voice {
    private val handler = Handler(Looper.getMainLooper())
    private var engine: TextToSpeech? = null
    private var generation = 0
    private var activeId = ""
    private var timeout: Runnable? = null
    private var completion: ((Boolean)->Unit)? = null
    private fun status(c:Context, message:String) {
        AlertSettings.prefs(c).edit().putString("voiceStatus",message).apply()
        android.util.Log.i("GhostVoice",message)
    }
    private fun release() {
        timeout?.let { handler.removeCallbacks(it) }; timeout=null
        engine?.stop(); engine?.shutdown(); engine=null
        val callback=completion; completion=null; callback?.invoke(false)
    }
    fun say(c: Context, text: String, skipIfBusy:Boolean=false, onFinished:(Boolean)->Unit={}) {
        val app=c.applicationContext
        handler.post {
            if(skipIfBusy && (engine!=null || completion!=null)) { onFinished(false); return@post }
            release(); val current=++generation
            completion=onFinished
            activeId="ghost-$current-${System.currentTimeMillis()}"
            val audio=app.getSystemService(android.media.AudioManager::class.java)
            val volume=audio.getStreamVolume(android.media.AudioManager.STREAM_MUSIC)
            status(app,"Starting voice / media volume $volume/${audio.getStreamMaxVolume(android.media.AudioManager.STREAM_MUSIC)}")
            if(volume==0) { status(app,"Media volume is zero. Raise watch media volume."); release(); return@post }
            fun finish(message:String,success:Boolean=false) { if(current==generation) { status(app,message); generation++; val done=completion; completion=null; release(); done?.invoke(success) } }
            val timer=Runnable { finish("Voice timed out. Check speech engine / language.") }
            timeout=timer; handler.postDelayed(timer,(15000L + text.length*95L).coerceIn(30000L,90000L))
            try {
                engine=TextToSpeech(app) { result -> handler.post init@{
                    if(current!=generation) return@init
                    val t=engine ?: return@init
                    if(result!=TextToSpeech.SUCCESS) { finish("No working TTS engine (init $result)"); return@init }
                    val language=t.setLanguage(Locale.US)
                    if(language<0) {
                        val fallback=t.defaultLanguage
                        if(fallback==null || t.setLanguage(fallback)<0) { finish("Speech language unavailable. Install voice data."); return@init }
                    }
                    runCatching { t.voices?.firstOrNull { !it.isNetworkConnectionRequired && it.locale.language=="en" && !it.features.orEmpty().contains("notInstalled") }?.let { t.voice=it } }
                    t.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    t.setOnUtteranceProgressListener(object:android.speech.tts.UtteranceProgressListener() {
                        override fun onStart(id:String?) { handler.post { if(current==generation) status(app,"Speaking / ${t.defaultEngine}") } }
                        override fun onDone(id:String?) { handler.post { finish("Voice engine completed playback",true) } }
                        override fun onError(id:String?) { handler.post { finish("TTS playback error") } }
                        override fun onError(id:String?,code:Int) { handler.post { finish("TTS playback error $code") } }
                    })
                    val rc=t.speak(text,TextToSpeech.QUEUE_FLUSH,Bundle(),activeId)
                    if(rc!=TextToSpeech.SUCCESS) finish("Speech request rejected ($rc)")
                } }
            } catch(e:Exception) { finish("Voice unavailable: ${e.javaClass.simpleName}") }
        }
    }
}
internal fun briefing(c:Context):String {
    val d=Snapshot.load(c)
    if(dataAge(d,System.currentTimeMillis())?.let { it<=5 }!=true) return "GHOST briefing. Vehicle telemetry is not fresh. Please synchronize with the phone."
    fun n(key:String,unit:String)=d.number(key)?.let { "${it.toInt()} $unit" } ?: "unavailable"
    val base="GHOST winter briefing. Current readiness ${n("now","out of 100")}. Battery temperature ${n("pack","degrees Fahrenheit")}. Charge ${n("soc","percent")}."
    if(AlertSettings.flag(c,"shortBriefing")) return base
    val rate=d.number("rate")
    val window=d.number("rateWindow")
    val observation=thermalRateSpeech(rate,window)
    val cause=if(observation!=null) thermalCauseSpeech(rate,d.number("pack"),d.number("outside"),d.text("observedThermalState"),d.text("charging"),d.opt("heater") as? Boolean,d.opt("preconditioning") as? Boolean) else ""
    val forecast=d.optJSONArray("forecast")
    val points=(0 until (forecast?.length() ?: 0)).mapNotNull { i ->
        val row=forecast?.optJSONArray(i) ?: return@mapNotNull null
        val t=row.optDouble(0).takeIf { it.isFinite() } ?: return@mapNotNull null
        ThermalForecastPoint(t,row.optDouble(2).takeIf { it.isFinite() },row.optDouble(1).takeIf { it.isFinite() })
    }
    val outlook=thermalOutlookSpeech(System.currentTimeMillis()/1000.0,d.number("generatedAt"),d.number("pack"),d.text("confidence"),points)
    return listOfNotNull(base,"Departure readiness ${n("departure","out of 100")}. Outside temperature ${n("outside","degrees Fahrenheit")}.",observation,cause,outlook).filter { it.isNotBlank() }.joinToString(" ")
}
internal object Alerts {
    fun schedule(c: Context) {
        val job=PeriodicWorkRequestBuilder<AlertWorker>(15,TimeUnit.MINUTES).build()
        WorkManager.getInstance(c).enqueueUniquePeriodicWork("ghost-watch-alerts",ExistingPeriodicWorkPolicy.KEEP,job)
    }
    @Synchronized fun evaluate(c: Context, d: JSONObject) {
        if (!AlertSettings.flag(c,"enabled")) return
        val now=System.currentTimeMillis()
        if (AlertSettings.prefs(c).getLong("muteUntil",0L)>now) return
        val hour=Calendar.getInstance().get(Calendar.HOUR_OF_DAY)
        if (AlertSettings.flag(c,"quiet") && (hour>=22 || hour<7)) return
        val nm=c.getSystemService(NotificationManager::class.java)
        if (!nm.areNotificationsEnabled()) return
        val p=AlertSettings.prefs(c)
        val age=dataAge(d,now)
        val fresh=age!=null && age<=5
        val hasData=d.number("fetchedAt")!=null
        val cold=AlertSettings.threshold(c,"coldLimit",40)
        val soc=AlertSettings.threshold(c,"socLimit",20)
        val readiness=AlertSettings.threshold(c,"readyLimit",70)
        val dep=d.number("departure")
        val charge=d.number("soc")
        val pack=d.number("pack")
        val charging=d.text("charging")?.trim()?.lowercase(Locale.US)
        val chargingNow=charging=="charging"
        val knownStopped=charging in setOf("stopped","disconnected","not charging","not_charging","no power","nopower")
        val observed=d.number("observedAt") ?: 0.0
        val previousObserved=p.getString("chargeObserved","0")?.toDoubleOrNull() ?: 0.0
        val chargeLimit=d.number("chargeLimit")
        var interruption=p.getBoolean("interruptionPending",false)
        if(fresh && observed>previousObserved && charging!=null) {
            val wasCharging=p.getBoolean("wasCharging",false)
            val recentlyCharging=observed-previousObserved in 0.0..900.0
            if(chargingNow || charging=="complete" || (charge!=null && chargeLimit!=null && charge>=chargeLimit)) interruption=false
            else if(wasCharging && recentlyCharging && knownStopped && charge!=null && chargeLimit!=null && charge<chargeLimit-1) interruption=true
            p.edit().putBoolean("wasCharging",chargingNow).putString("chargeObserved",observed.toString()).putBoolean("interruptionPending",interruption).apply()
        }
        val conditions=listOf(
            Triple("chargeInterrupted",fresh && interruption && AlertSettings.flag(c,"chargeInterrupted",true),"Charging stopped before the configured charge limit. Check your Tesla."),
            Triple("cold",fresh && pack!=null && pack<cold && AlertSettings.flag(c,"cold",true),"Battery temperature is ${pack?.toInt()} degrees Fahrenheit."),
            Triple("lowSoc",fresh && charge!=null && charge<soc && AlertSettings.flag(c,"lowSoc",true),"Tesla charge is ${charge?.toInt()} percent."),
            Triple("departure",fresh && dep!=null && dep<readiness && AlertSettings.flag(c,"departure",true),"Departure readiness is ${dep?.toInt()} out of 100."),
            Triple("stale",hasData && (age==null || age>15) && AlertSettings.flag(c,"stale",true),"GHOST telemetry is stale or its timestamp is unavailable.")
        )
        val messages=mutableListOf<String>()
        for ((id,active,message) in conditions) {
            val last=p.getLong("last_$id",0)
            if (active && !p.getBoolean("active_$id",false) && now-last>=30*60*1000L) {
                messages.add(message)
                p.edit().putLong("last_$id",now).apply()
                if(id=="chargeInterrupted") p.edit().putBoolean("interruptionPending",false).apply()
            }
            // Don't clear a thermal condition just because the feed is stale.
            if (id=="stale" || fresh) p.edit().putBoolean("active_$id",active).apply()
        }
        messages.addAll(ThermalAlerts.evaluate(c,d,now))
        if (messages.isEmpty()) return
        val vibrate=AlertSettings.flag(c,"vibrate",true)
        val channel=if(vibrate) "ghost_alert_vibrate" else "ghost_alert_silent"
        nm.createNotificationChannel(NotificationChannel(channel,if(vibrate) "GHOST alerts (vibration)" else "GHOST alerts (silent)",NotificationManager.IMPORTANCE_DEFAULT).apply { setSound(null,null); enableVibration(vibrate); if(vibrate) vibrationPattern=longArrayOf(0,180,100,250) })
        val launch=PendingIntent.getActivity(c,0,Intent(c,MainActivity::class.java),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val message=messages.joinToString(" ")
        val notification=Notification.Builder(c,channel).setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("GHOST Winter alert").setContentText(message).setStyle(Notification.BigTextStyle().bigText(message)).setContentIntent(launch).setAutoCancel(true).setLocalOnly(true).build()
        runCatching { nm.notify(701,notification) }
        if (AlertSettings.flag(c,"voice") && nm.currentInterruptionFilter==NotificationManager.INTERRUPTION_FILTER_ALL) Voice.say(c,"GHOST alert. $message")
    }
}
class AlertWorker(c: Context,p: WorkerParameters): Worker(c,p) {
    override fun doWork(): Result { Alerts.evaluate(applicationContext,Snapshot.load(applicationContext)); updateSurfaces(applicationContext); HourlyBriefings.request(applicationContext); return Result.success() }
}
