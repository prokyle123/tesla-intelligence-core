package com.ghost.winter.phone

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.work.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL
import java.util.concurrent.TimeUnit

internal object ResearchAlertPreferenceMigration {
    data class Plan(val switches: Map<String, Boolean>, val remove: Set<String>)
    fun key(category: String) = "notify_category_" + category
    fun plan(values: Map<String, *>, defaults: Map<String, Boolean>): Plan {
        val switches = defaults.map { (category, defaultOn) ->
            key(category) to ((values[key(category)] as? Boolean) ?: (values[category] as? Boolean) ?: defaultOn)
        }.toMap()
        // Old versions reused these two keys for both switches and server state.
        // Only remove incorrectly typed Boolean state; keep valid snapshots/counters.
        val remove = setOf("registry", "milestone").filter { values[it] is Boolean }.toSet()
        return Plan(switches, remove)
    }
}

internal object ResearchAlerts {
    data class Category(val key: String, val title: String, val defaultOn: Boolean)
    val categories = listOf(
        Category("promotion", "Production promotion", true),
        Category("rollback", "Model rollback", true),
        Category("registry", "Model registry changes", true),
        Category("discovery", "Promising development result", true),
        Category("recovery", "Workload recovery", true),
        Category("thermal", "Thermal protection", true),
        Category("offline", "Worker disconnected", false),
        Category("milestone", "Research milestones", false),
        Category("daily", "Daily research summary (UTC)", false)
    )
    @Synchronized private fun p(c: Context): android.content.SharedPreferences {
        val prefs = c.getSharedPreferences("ghost_research_alerts_v1", Context.MODE_PRIVATE)
        if (prefs.all["notification_settings_v2"] != true) {
            val plan = ResearchAlertPreferenceMigration.plan(prefs.all, categories.associate { it.key to it.defaultOn })
            val edit = prefs.edit()
            plan.switches.forEach { (key, value) -> edit.putBoolean(key, value) }
            plan.remove.forEach { edit.remove(it) }
            edit.putBoolean("notification_settings_v2", true).apply()
        }
        return prefs
    }
    fun enabled(c: Context) = (p(c).all["enabled"] as? Boolean) ?: true
    fun setEnabled(c: Context, value: Boolean) { p(c).edit().putBoolean("enabled",value).apply() }
    fun enabled(c: Context, category: Category) = (p(c).all[ResearchAlertPreferenceMigration.key(category.key)] as? Boolean) ?: category.defaultOn
    fun setEnabled(c: Context, category: Category, value: Boolean) { p(c).edit().putBoolean(ResearchAlertPreferenceMigration.key(category.key),value).apply() }
    private fun array(raw: String?) = runCatching { JSONArray(raw ?: "[]") }.getOrDefault(JSONArray())
    @Synchronized fun history(c: Context): String {
        val a = array(p(c).getString("history",null))
        return (0 until minOf(a.length(),20)).mapNotNull { a.optJSONObject(it) }.joinToString("\n\n") {
            java.text.DateFormat.getDateTimeInstance().format(java.util.Date(it.optLong("at"))) + "\n" + it.optString("title") + "\n" + it.optString("body")
        }.ifBlank { "No new research alerts recorded yet." }
    }
    @Synchronized fun emit(c: Context, key: String, category: String, title: String, body: String) {
        val cat = categories.firstOrNull { it.key == category } ?: return
        val prefs = p(c)
        val old = array(prefs.getString("seen",null))
        if ((0 until old.length()).any { old.optString(it) == key }) return
        val next = JSONArray().put(key)
        for (i in 0 until minOf(old.length(),511)) next.put(old.optString(i))
        val previous = array(prefs.getString("history",null))
        val log = JSONArray().put(JSONObject().put("at",System.currentTimeMillis()).put("title",title).put("body",body))
        for (i in 0 until minOf(previous.length(),59)) log.put(previous.optJSONObject(i))
        if (!prefs.edit().putString("seen",next.toString()).putString("history",log.toString()).commit()) return
        if (!enabled(c) || !enabled(c,cat)) return
        if (category == "discovery") {
            val now=System.currentTimeMillis()
            if (now-prefs.getLong("lastDiscoveryNotification",0) in 0..21_600_000L) return
            prefs.edit().putLong("lastDiscoveryNotification",now).apply()
        }
        if (Build.VERSION.SDK_INT >= 33 && c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val nm = c.getSystemService(NotificationManager::class.java)
        if (!nm.areNotificationsEnabled()) return
        val channel = "ghost_research_" + category
        nm.createNotificationChannel(NotificationChannel(channel,cat.title,NotificationManager.IMPORTANCE_DEFAULT))
        val open = PendingIntent.getActivity(c,713,Intent(c,ComputeActivity::class.java),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        nm.notify("ghost_research_"+category, 713, Notification.Builder(c,channel)
            .setSmallIcon(android.R.drawable.stat_notify_more).setContentTitle(title).setContentText(body)
            .setStyle(Notification.BigTextStyle().bigText(body)).setContentIntent(open).setAutoCancel(true).build())
    }
    fun recovered(c: Context, id: String, state: String) {
        emit(c,"recovery:$id:$state","recovery","GHOST workload isolated",if(state=="queued") "A failed assignment was returned to the shared research queue. Other eligible workers may claim it." else "A failed assignment reached its retry limit or was already released. The phone can request new work.")
    }
    fun thermal(c: Context) {
        val power = edgePower(c)
        val level = power.systemThermal ?: return
        val hot = level >= 3 || (power.fahrenheit ?: 0.0) >= (if (EdgePreferences.get(c).getBoolean("thermalReserve",false)) 107.0 else 109.0)
        val prefs = p(c)
        val prior = prefs.getBoolean("thermalHot",false)
        if (hot != prior) {
            prefs.edit().putBoolean("thermalHot",hot).apply()
            if (hot) emit(c,"thermal:"+System.currentTimeMillis(),"thermal","GHOST thermal protection","Phone thermal conditions have reached the existing suspension threshold. The compute governor remains in control.")
        }
    }
    fun poll(c: Context): Boolean {
        runCatching { thermal(c) }
        val edge = EdgePreferences.get(c)
        val route = edgeNetwork(c) ?: return false
        if (route.metered && !edge.getBoolean("cellular",false)) return false
        val token = (edge.getString("token",null) ?: File(c.noBackupFilesDir,"edge/enrollment").takeIf { it.isFile }?.readText()?.trim())
            ?.takeIf { it.matches(Regex("[0-9a-f]{64}")) } ?: return false
        val conn = route.route.openConnection(URL("${route.base}/api/edge/v1/research-alerts"),Proxy.NO_PROXY) as HttpURLConnection
        val data = try {
            conn.connectTimeout=3500; conn.readTimeout=5000; conn.instanceFollowRedirects=false
            conn.setRequestProperty("Authorization","Bearer $token")
            if (conn.responseCode != 200) return false
            val bytes=java.io.ByteArrayOutputStream()
            conn.inputStream.use { input ->
                val buf=ByteArray(4096)
                while(true) { val n=input.read(buf); if(n<0) break; if(bytes.size()+n>128*1024) return false; bytes.write(buf,0,n) }
            }
            JSONObject(bytes.toString("UTF-8"))
        } finally { conn.disconnect() }
        consume(c,data)
        return true
    }
    @Synchronized private fun consume(c: Context, data: JSONObject) {
        if (data.optInt("version") != 1) return
        val events=data.getJSONArray("events")
        val registry=data.getJSONObject("registry")
        val prefs=p(c)
        val previousRegistry = prefs.all["registry"] as? String
        val prior=runCatching { JSONObject(previousRegistry ?: "{}") }.getOrNull()
        val workers=data.getJSONObject("workers")
        val priorWorkers=runCatching { JSONObject(prefs.getString("workers","{}") ?: "{}") }.getOrDefault(JSONObject())
        val serverAt=data.getDouble("server_at")
        val count=data.getLong("finished")
        val day=data.getLong("summary_day")
        val dayCount=data.getLong("summary_count")
        val cursors=mutableMapOf("neural" to prefs.getLong("cursor_neural",0), "specialist" to prefs.getLong("cursor_specialist",0))
        val initial=!prefs.getBoolean("initialized",false)
        if (initial) {
            val old=array(prefs.getString("seen",null))
            val baseline=JSONArray()
            for (i in 0 until events.length()) {
                val id=events.getJSONObject(i).getString("id")
                baseline.put(id)
                val prefix=id.substringBefore(':')
                val n=id.substringAfter(':').toLongOrNull()
                if (prefix in cursors && n!=null) cursors[prefix]=maxOf(cursors.getValue(prefix),n)
            }
            for(i in 0 until old.length()) if(baseline.length()<512) baseline.put(old.optString(i))
            prefs.edit().putString("seen",baseline.toString()).putString("registry",registry.toString())
                .putString("workers",workers.toString()).putLong("cursor_neural",cursors.getValue("neural")).putLong("cursor_specialist",cursors.getValue("specialist")).putString("server_at",serverAt.toString()).putLong("milestone",count/1000).putLong("day",day).putBoolean("initialized",true).commit()
            return
        }
        for(i in 0 until events.length()) {
            val e=events.getJSONObject(i)
            val id=e.getString("id")
            val prefix=id.substringBefore(':')
            val n=id.substringAfter(':').toLongOrNull()
            if (prefix in cursors && n!=null) {
                if (n <= prefs.getLong("cursor_$prefix",0)) continue
                cursors[prefix]=maxOf(cursors.getValue(prefix),n)
            } else if (e.optDouble("at",0.0) < (prefs.getString("server_at","0")?.toDoubleOrNull() ?: 0.0)) continue
            emit(c,id,e.getString("category"),e.getString("title"),e.getString("body"))
        }
        for (name in registry.keys()) {
            val v=registry.getString(name)
            if (previousRegistry != null && prior != null && prior.optString(name) != v) emit(c,"registry:$name:$v","registry","GHOST model registry updated","$name: $v. Registry promotion flag changed; live serving is not independently verified by this alert.")
        }
        for (name in workers.keys()) {
            if (workers.optBoolean(name) && priorWorkers.has(name) && !priorWorkers.optBoolean(name))
                emit(c,"offline:$name:"+System.currentTimeMillis(),"offline","GHOST worker disconnected","$name has not reported a heartbeat for more than ten minutes.")
        }
        if (count/1000 > ((prefs.all["milestone"] as? Number)?.toLong() ?: count/1000)) emit(c,"milestone:${count/1000}","milestone","GHOST research milestone","$count finished EDGE assignments recorded by the Pi.")
        if (day>prefs.getLong("day",day)) emit(c,"daily:$day","daily","GHOST daily research summary","$dayCount EDGE assignments finished during the previous UTC day. Completion is not production promotion.")
        prefs.edit().putString("registry",registry.toString()).putString("workers",workers.toString()).putLong("cursor_neural",cursors.getValue("neural")).putLong("cursor_specialist",cursors.getValue("specialist")).putString("server_at",serverAt.toString()).putLong("milestone",count/1000).putLong("day",day).apply()
    }
}

class ResearchAlertWorker(context: Context, params: WorkerParameters): Worker(context,params) {
    override fun doWork(): Result = runCatching { ResearchAlerts.poll(applicationContext) }.fold({Result.success()},{Result.success()})
    companion object {
        private val constraints = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        fun request(c: Context) {
            WorkManager.getInstance(c).enqueueUniqueWork("ghost-research-alert-refresh",ExistingWorkPolicy.KEEP,
                OneTimeWorkRequestBuilder<ResearchAlertWorker>().setConstraints(constraints).build())
        }
        fun schedule(c: Context) {
            WorkManager.getInstance(c).enqueueUniquePeriodicWork("ghost-research-alerts",ExistingPeriodicWorkPolicy.KEEP,
                PeriodicWorkRequestBuilder<ResearchAlertWorker>(15,TimeUnit.MINUTES).setConstraints(constraints).build())
            request(c)
        }
    }
}