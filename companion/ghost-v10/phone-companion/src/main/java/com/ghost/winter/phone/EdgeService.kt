package com.ghost.winter.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.IBinder
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class EdgeService : Service() {
    private val queue = Executors.newSingleThreadScheduledExecutor()
    private var started = false
    private var notificationText = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!EdgePreferences.active(this)) {
            stopSelf()
            return START_NOT_STICKY
        }
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "GHOST EDGE research", NotificationManager.IMPORTANCE_LOW))
        startForeground(NOTIFICATION, notification("Preparing thermal research"))
        if (!started) {
            started = true
            running = true
            val runner = EdgeRunner(applicationContext)
            queue.execute { loop(runner) }
        }
        return START_STICKY
    }

    private fun loop(runner: EdgeRunner) {
        if (queue.isShutdown) return
        if (!EdgePreferences.active(this)) {
            stopSelf()
            return
        }
        val delay = try {
            runner.tick()
        } catch (_: Exception) {
            EdgePreferences.get(this).edit().putString("workload", "Waiting after a local worker error").apply()
            30_000L
        }
        val status = EdgePreferences.get(this).getString("workload", "Research") ?: "Research"
        if (status != notificationText && !queue.isShutdown) {
            notificationText = status
            getSystemService(NotificationManager::class.java).notify(NOTIFICATION, notification(status))
        }
        if (!queue.isShutdown) runCatching { queue.schedule({ loop(runner) }, delay, TimeUnit.MILLISECONDS) }
    }

    private fun notification(status: String): Notification {
        val open = PendingIntent.getActivity(this, 712, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return Notification.Builder(this, CHANNEL).setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("GHOST EDGE").setContentText(status).setContentIntent(open)
            .setOngoing(true).setOnlyAlertOnce(true).build()
    }

    override fun onDestroy() {
        queue.shutdownNow()
        running = false
        ComputeTelemetry.get(this).run { workerStarted = null; work = null }
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "ghost_edge_research"
        private const val NOTIFICATION = 712
        @Volatile var running = false
            private set

        fun configure(context: Context) {
            if (EdgePreferences.active(context)) {
                EdgePeriodicWorker.schedule(context)
                runCatching { context.startForegroundService(Intent(context, EdgeService::class.java)) }
            } else context.stopService(Intent(context, EdgeService::class.java))
        }
    }
}
