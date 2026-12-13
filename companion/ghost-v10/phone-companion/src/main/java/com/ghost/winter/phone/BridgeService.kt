package com.ghost.winter.phone

import android.app.*
import android.content.*
import android.os.*
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class BridgeService : Service() {
    private val executor = Executors.newSingleThreadScheduledExecutor()
    private var started = false
    private val prefs by lazy { getSharedPreferences("ghost", MODE_PRIVATE) }
    override fun onBind(intent: Intent?): IBinder? = null
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!enabled(this)) { stopSelf(); return START_NOT_STICKY }
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("ghost_bridge", "GHOST background connection", NotificationManager.IMPORTANCE_LOW).apply { setShowBadge(false); setSound(null, null); enableVibration(false) })
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        startForeground(710, Notification.Builder(this, "ghost_bridge").setSmallIcon(android.R.drawable.stat_notify_sync).setContentTitle("GHOST bridge running").setContentText("Watch telemetry • tap for settings").setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true).build())
        if (!started) {
            started = true
            prefs.edit().putBoolean("bridgeRunning", true).apply()
            executor.execute { tick() }
        }
        return START_STICKY
    }
    private fun tick() {
        if (executor.isShutdown) return
        if (!enabled(this)) { stopSelf(); return }
        prefs.edit().putLong("bridgeLastAttempt",System.currentTimeMillis()).apply()
        val ok = SyncEngine.sync(applicationContext)
        runCatching { ResearchAlertWorker.request(applicationContext) }
        val interval = prefs.getInt("bridgeInterval", 120).coerceIn(60,300)
        if (!executor.isShutdown) runCatching { executor.schedule({ tick() }, if(ok) interval.toLong() else maxOf(120, interval).toLong(), TimeUnit.SECONDS) }
    }
    override fun onDestroy() {
        executor.shutdownNow()
        prefs.edit().putBoolean("bridgeRunning", false).apply()
        super.onDestroy()
    }
    companion object {
        fun enabled(c: Context) = c.getSharedPreferences("ghost", 0).getBoolean("bridgeEnabled", true)
        fun start(c: Context) { c.startForegroundService(Intent(c, BridgeService::class.java)) }
        fun stop(c: Context) { c.stopService(Intent(c, BridgeService::class.java)) }
    }
}
class BridgeBootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        SyncWorker.schedule(context)
        runCatching { ResearchAlertWorker.schedule(context) }
        SyncWorker.request(context)
        EdgeService.configure(context)
        if (BridgeService.enabled(context)) runCatching { BridgeService.start(context) }
    }
}
