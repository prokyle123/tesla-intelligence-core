package com.ghost.winter.phone

import android.content.Context
import androidx.work.*
import com.google.android.gms.tasks.Tasks
import com.google.android.gms.wearable.*
import com.ghost.winter.shared.*
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit

object SyncEngine {
    internal fun get(context: Context, base: String, path: String): JSONObject {
        val url = URL(base + path)
        val conn = (if (url.protocol == "http") {
            val network = edgeNetwork(context,url.host) ?: error("Connect the private Tailnet before using HTTP")
            network.route.openConnection(url, java.net.Proxy.NO_PROXY)
        } else url.openConnection()) as HttpURLConnection
        try {
            conn.connectTimeout = 7000; conn.readTimeout = 12000; conn.instanceFollowRedirects = false
            check(conn.responseCode == 200) { "HTTP ${conn.responseCode}" }
            return JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
        } finally { conn.disconnect() }
    }
    @Synchronized fun sync(applicationContext: Context): Boolean {
        val prefs = applicationContext.getSharedPreferences("ghost", 0)
        return try {
            val base = CoreEndpoint.dashboard(applicationContext) ?: error("Set the Core URL in Connection settings")
            val w = get(applicationContext, base, "/api/v3/winter")
            val worker = runCatching { get(applicationContext, base, "/api/v5/ghost-ai-status") }.getOrNull()
            val data = Snapshot.fromWinter(w, worker, System.currentTimeMillis())
            data.put("proactive", runCatching { ProactiveBridge.packet(applicationContext, base, w) }
                .getOrElse { JSONObject().put("fresh", false) })
            // Recorder failures must never block the live telemetry bridge.
            try {
                val recorder=ForecastRecorder(applicationContext)
                try { data.put("accuracy",recorder.record(data,System.currentTimeMillis()/1000.0)) }
                finally { recorder.close() }
                prefs.edit().remove("accuracyError").apply()
            } catch(e:Exception) {
                prefs.edit().putString("accuracyError",e.message?.take(140) ?: "Recorder unavailable").apply()
                data.put("accuracy",JSONObject().put("error",true))
            }
            Snapshot.save(applicationContext, data)
            val req = PutDataMapRequest.create(DATA_PATH).apply { dataMap.putString("json", data.toString()) }.asPutDataRequest().setUrgent()
            Tasks.await(Wearable.getDataClient(applicationContext).putDataItem(req), 15, TimeUnit.SECONDS)
            prefs.edit().putString("syncStatus", "Snapshot published to Data Layer").apply()
            true
        } catch (e: Exception) {
            prefs.edit().putString("syncStatus", "Sync failed: ${e.message?.take(140)}").apply()
            false
        }
    }
}
class SyncWorker(context: Context, params: WorkerParameters): Worker(context, params) {
    override fun doWork(): Result = if (SyncEngine.sync(applicationContext)) Result.success() else Result.retry()
    companion object {
        private val constraints = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        fun request(c: Context) {
            val work = OneTimeWorkRequestBuilder<SyncWorker>().setConstraints(constraints).build()
            WorkManager.getInstance(c).enqueueUniqueWork("ghost-refresh", ExistingWorkPolicy.KEEP, work)
        }
        fun schedule(c: Context) {
            val work = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES).setConstraints(constraints).build()
            WorkManager.getInstance(c).enqueueUniquePeriodicWork("ghost-periodic", ExistingPeriodicWorkPolicy.KEEP, work)
        }
    }
}
class RefreshListener: WearableListenerService() {
    override fun onMessageReceived(event: MessageEvent) { if (event.path == REFRESH_PATH) SyncWorker.request(applicationContext) }
}
