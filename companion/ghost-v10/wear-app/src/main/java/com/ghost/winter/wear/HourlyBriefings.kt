package com.ghost.winter.wear

import android.app.NotificationManager
import android.content.Context
import androidx.work.*
import com.ghost.winter.shared.*
import java.time.ZoneId
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Triggered by incoming telemetry and the existing periodic fallback. No exact alarm or extra permanent service. */
internal object HourlyBriefings {
    private const val JOB="ghost-hourly-briefing"
    private fun allowed(c:Context,now:Long):Boolean {
        val p=AlertSettings.prefs(c)
        val nm=c.getSystemService(NotificationManager::class.java)
        val fresh=dataAge(Snapshot.load(c),now)?.let { it<=5 }==true
        return briefingAllowed(now,ZoneId.systemDefault(),p.getLong("briefAttemptHour",Long.MIN_VALUE),
            p.getBoolean("hourlyBriefing",false),p.getBoolean("quiet",false),p.getLong("muteUntil",0),
            nm.currentInterruptionFilter!=NotificationManager.INTERRUPTION_FILTER_ALL,
            fresh,p.getBoolean("briefStale",false))
    }
    fun request(c:Context) {
        if(!allowed(c,System.currentTimeMillis())) return
        WorkManager.getInstance(c).enqueueUniqueWork(JOB,ExistingWorkPolicy.KEEP,OneTimeWorkRequestBuilder<HourlyBriefingWorker>().build())
    }
    @Synchronized fun claim(c:Context):Boolean {
        val now=System.currentTimeMillis()
        if(!allowed(c,now)) return false
        return AlertSettings.prefs(c).edit().putLong("briefAttemptHour",briefingHour(now,ZoneId.systemDefault())).putString("briefResult","Speaking requested").commit()
    }
    fun status(c:Context):String {
        val p=AlertSettings.prefs(c)
        if(!p.getBoolean("hourlyBriefing",false)) return "Hourly voice disabled"
        val last=p.getLong("briefLastSpoken",0)
        val now=System.currentTimeMillis()
        val hour=java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)
        val nm=c.getSystemService(NotificationManager::class.java)
        val fresh=dataAge(Snapshot.load(c),now)?.let { it<=5 }==true
        val result=when {
            p.getLong("muteUntil",0)>now -> "Muted"
            p.getBoolean("quiet",false) && (hour>=22 || hour<7) -> "Quiet hours"
            nm.currentInterruptionFilter!=NotificationManager.INTERRUPTION_FILTER_ALL -> "Do not disturb / interruption filter"
            !fresh && !p.getBoolean("briefStale",false) -> "Waiting for fresh data"
            p.getLong("briefAttemptHour",Long.MIN_VALUE)<briefingHour(now,ZoneId.systemDefault()) -> "Waiting for hourly check"
            else -> p.getString("briefResult","Waiting for next eligible hour") ?: "Waiting"
        }
        return if(last>0) "$result / Last played ${SimpleDateFormat("h:mm a",Locale.US).format(Date(last))}" else result
    }
}
class HourlyBriefingWorker(c:Context,p:WorkerParameters):Worker(c,p) {
    override fun doWork():Result {
        val c=applicationContext
        if(!HourlyBriefings.claim(c)) return Result.success()
        val latch=CountDownLatch(1)
        Voice.say(c,briefing(c),skipIfBusy=true,onFinished={ success ->
            val edit=AlertSettings.prefs(c).edit().putString("briefResult",if(success) "Hourly speech completed" else "Speech skipped or failed; see voice status")
            if(success) edit.putLong("briefLastSpoken",System.currentTimeMillis())
            edit.apply(); latch.countDown()
        })
        // Keep the worker alive until TTS reports completion or its own 30-second timeout fires.
        if(!latch.await(35,TimeUnit.SECONDS)) AlertSettings.prefs(c).edit().putString("briefResult","Speech callback timed out").apply()
        return Result.success()
    }
}
