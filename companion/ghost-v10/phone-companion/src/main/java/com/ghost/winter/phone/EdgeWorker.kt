package com.ghost.winter.phone

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.os.BatteryManager
import android.os.Build
import android.os.Debug
import android.os.PowerManager
import android.os.SystemClock
import android.util.AtomicFile
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL
import java.security.MessageDigest
import java.util.concurrent.TimeUnit
import java.util.zip.GZIPInputStream

internal object EdgePreferences {
    fun get(context: Context) = context.getSharedPreferences("ghost_edge", Context.MODE_PRIVATE)
    fun active(context: Context) = get(context).run { getBoolean("enabled", false) && !getBoolean("paused", false) }
}

internal fun edgePower(context: Context): EdgePower {
    val battery = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
    val power = context.getSystemService(PowerManager::class.java)
    val manager = context.getSystemService(BatteryManager::class.java)
    val memory = ActivityManager.MemoryInfo().also { context.getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
    val scale = battery?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
    val level = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
    return EdgePower(if (scale > 0 && level >= 0) 100 * level / scale else -1,
        battery?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)
            ?.takeIf { it in -300..800 }?.let { it * .18 + 32 },
        (battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0,
        battery?.getIntExtra(BatteryManager.EXTRA_HEALTH, 0) == BatteryManager.BATTERY_HEALTH_GOOD,
        if (Build.VERSION.SDK_INT >= 29) runCatching { power.currentThermalStatus }.getOrNull()?.takeIf { it in 0..6 } else null,
        power.isPowerSaveMode, power.isInteractive, memory.lowMemory,
        manager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_NOW).takeUnless { it == Int.MIN_VALUE },
        battery?.getIntExtra(BatteryManager.EXTRA_STATUS, 0) == BatteryManager.BATTERY_STATUS_DISCHARGING,
        manager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_AVERAGE).takeUnless { it == Int.MIN_VALUE })
}

private class EdgeHttpError(val code: Int) : IOException("Pi HTTP $code")

internal class EdgeRunner(private val context: Context) {
    private val prefs = EdgePreferences.get(context)
    private val folder = File(context.noBackupFilesDir, "edge").apply { mkdirs() }
    private val cache = AtomicFile(File(folder, "job.json"))
    private val policy = EdgePolicy(prefs.getBoolean("heatLatched", false))
    private var retry = 0L
    private var heartbeat = 0L
    private val telemetry by lazy { ComputeTelemetry.get(context) }
    private var historyRecovered = false

    fun tick(): Long = synchronized(lock) {
        if (!EdgePreferences.active(context)) return 30_000
        if (!historyRecovered) {
            historyRecovered = true
            runCatching {
                val recent = JSONArray(prefs.getString("history", "[]"))
                for (i in 0 until recent.length()) telemetry.record(recent.getJSONObject(i))
            }
        }
        if (Build.VERSION.SDK_INT < 29 || "arm64-v8a" !in Build.SUPPORTED_ABIS) {
            return status("Mobile research requires Android 10 or later on ARM64", 30_000)
        }
        val credential = (prefs.getString("token", null) ?: File(folder, "enrollment").takeIf { it.isFile }?.readText()?.trim())
            ?.takeIf { it.matches(Regex("[0-9a-f]{64}")) } ?: return status("Enrollment required", 30_000)
        val now = SystemClock.elapsedRealtime()
        if (telemetry.workerStarted == null) telemetry.workerStarted = now
        val sample = runCatching { telemetry.sample() }.getOrNull()
        val decision = decide(now)
        val hasNetwork = context.getSystemService(ConnectivityManager::class.java).activeNetwork != null
        val tailnet = edgeNetwork(context)
        var job = load()
        if (job != null && !job.has("result") && expired(job)) {
            cache.delete()
            job = null
        }
        if (job == null && prefs.getBoolean("finishThenStandby", false)) enterStandby()
        if (job == null && prefs.getBoolean("benchmarkRequested", false)) runBenchmark(decision)
        // Optional matched hardware comparison runs only without an existing lease.
        // A comparison does not create a job, a certified result, or a fake utilization sample.
        if (job == null && prefs.getBoolean(EdgeAdaptiveCompute.REQUEST, false) && decision.tier >= 3 && edgePower(context).plugged &&
            runCatching { telemetry.getRecord("benchmark-spec") != null }.getOrDefault(false)) {
            prefs.edit().putBoolean(EdgeAdaptiveCompute.REQUEST,false).apply()
            val probeStart = SystemClock.elapsedRealtime()
            val probeLock = context.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "GHOST:AdaptiveCompare")
            probeLock.acquire(30_000L)
            try {
                EdgeAdaptiveCompute.compare(context,telemetry) {
                    check(EdgePreferences.active(context) && edgePower(context).plugged &&
                        decide(SystemClock.elapsedRealtime()).tier >= 3 && SystemClock.elapsedRealtime()-probeStart < 25_000L)
                }
            } catch (error: Exception) {
                android.util.Log.w("GhostAdaptive", "Comparison stopped: ${error.javaClass.simpleName}")
                runCatching { telemetry.putRecord("adaptive-compare-error-v1",JSONObject().put("at",System.currentTimeMillis()).put("status",error.javaClass.simpleName)) }
            } finally { if (probeLock.isHeld) probeLock.release() }
        }
        val rejected = job?.takeIf { it.optBoolean("releasePending", false) }
        if (rejected != null) {
            if (tailnet == null || (tailnet.metered && !prefs.getBoolean("cellular", false)))
                return status("Workload isolated; waiting for private connection", 15_000)
            try {
                val response = call("abandon", JSONObject().put("job",rejected.getString("job"))
                    .put("lease",rejected.getString("lease")), credential, tailnet)
                val state = response.getString("state")
                if (state == "finished") accept(response.getJSONObject("receipt"))
                else {
                    check(state in setOf("queued", "failed"))
                    cache.delete(); telemetry.work = null
                    runCatching { ResearchAlerts.recovered(context,rejected.getString("job"),state) }
                }
                heartbeat = 0L; retry = 0L
                return status("Workload released; requesting new research", 0)
            } catch (error: Exception) {
                if (error is EdgeHttpError && error.code == 409) {
                    cache.delete(); telemetry.work = null; heartbeat = 0L; retry = 0L
                    return status("Previous lease ended; requesting new research", 0)
                }
                return status("Workload isolated; release pending", 15_000)
            }
        }
        if (tailnet != null && (!tailnet.metered || prefs.getBoolean("cellular", false))) {
            if (now >= retry && (job?.has("result") == true || now >= heartbeat)) {
                try {
                    if (job?.has("result") == true) {
                        accept(call("result", job.getJSONObject("result"), credential, tailnet).getJSONObject("receipt"))
                        job = null
                        if (prefs.getBoolean("finishThenStandby", false)) enterStandby()
                    }
                    val request = JSONObject().put("version", EdgeModel.VERSION).put("study_protocol", EdgeStudy.PROTOCOL)
                        .put("feature_schema", EdgeStudy.FEATURE_SCHEMA)
                        .put("replay_protocol", EdgeAcceleratorBenchmark.PROTOCOL)
                        .put("live_mobile_protocol", EdgeLiveCompute.POLICY)
                        .put("live_gpu", true)
                        .put("live_htp", File(context.filesDir,"genesis-htp-enabled").isFile)
                        .put("live_battery_htp", decision.tier>=2 && EdgeLiveCompute.batteryHtpAllowed(context))
                        .put("intelligence_protocol", EdgeStudy.INTELLIGENCE)
                        .put("device", Build.MODEL.replace(Regex("[^a-zA-Z0-9 ._/-]"), "_").take(80))
                        .put("tier", if (job == null && (prefs.getBoolean("finishThenStandby", false) ||
                            ComputeProfile.from(context) == ComputeProfile.STANDBY)) 0 else decision.tier)
                        .put("accelerators", EdgeInference.evidence())
                    sample?.let { request.put("monitoring", dashboardTelemetry(it, decision)) }
                    if (job != null) request.put("job", job.getString("job")).put("lease", job.getString("lease"))
                        .put("checkpoint", job.optInt("steps"))
                    val offer = call("poll", request, credential, tailnet)
                    if (offer.has("receipt")) {
                        accept(offer.getJSONObject("receipt"))
                        job = null
                        if (prefs.getBoolean("finishThenStandby", false)) enterStandby()
                    } else if (!offer.isNull("job")) {
                        job = job?.put("expires", offer.getLong("expires")) ?: fetch(offer, credential, tailnet)
                        save(job)
                    }
                    heartbeat = SystemClock.elapsedRealtime() + 45_000
                } catch (error: Exception) {
                    if (error is EdgeHttpError && error.code in listOf(409, 422)) {
                        job?.let { recordFailure(it, if (error.code == 422) "Rejected" else "Lease ended") }
                        cache.delete()
                        job = null
                        heartbeat = 0
                    }
                    retry = SystemClock.elapsedRealtime() + 15_000
                    prefs.edit().putString("connection", if (error is EdgeHttpError) error.message else "Pi connection interrupted").apply()
                }
            }
        } else prefs.edit().putString("connection", when {
            !hasNetwork -> "Offline"
            tailnet == null -> "Waiting for the Tailscale VPN route"
            else -> "Metered or unknown transport blocked"
        }).apply()
        if (job == null) {
            telemetry.work = null
            return status(if (decision.tier == 0) decision.reason else "Waiting for a lease", 15_000)
        }
        if (expired(job)) return status("Lease expired, waiting for recovery", 15_000)
        val kind = job.getString("kind")
        val live = job.getJSONObject("study").getJSONObject("model").optJSONObject("live_mobile")
        if (live!=null && !job.has("result") && live.optDouble("expires_at",0.0)<=System.currentTimeMillis()/1000.0) {
            job.put("releasePending",true); save(job); heartbeat=0L
            return status("Live observation expired; awaiting newer assignment",1000)
        }
        val title = "${if(live!=null) "Live sensitivity" else kind} · ${job.optString("scope")} · ${job.getJSONObject("study").optString("horizon")}"
        if (!job.has("startedAt")) job.put("startedAt", System.currentTimeMillis())
        publishWork(job, if (job.has("result")) "Submitting" else "Checkpointed")
        if (job.has("result")) return status("$title · awaiting synchronization", 15_000)
        val latest = decide(SystemClock.elapsedRealtime())
        if (latest.tier == 0 || kind == "train" && latest.tier < 2) return status("$title · ${latest.reason}", latest.delay)
        if (!EdgePreferences.active(context)) return 30_000
        val wakeLock = context.getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "GHOST:EdgeBatch")
        wakeLock.acquire(15_000)
        try {
            publishWork(job, "Computing")
            compute(job, latest.tier)
        } catch (error: Exception) {
            android.util.Log.w("GhostEdgeStudy", "Local workload failed: ${error.javaClass.simpleName}", error)
            recordFailure(job, "Local error")
            val failures = job.optInt("localFailures",0) + 1
            job.put("localFailures",failures)
            val permanent = error is IllegalArgumentException
            if (permanent || failures >= 2) job.put("releasePending",true)
            save(job)
            publishWork(job, if (job.optBoolean("releasePending")) "Isolated" else "Checkpointed")
            val detail = (error.message ?: error.javaClass.simpleName).take(100)
            return status(if (job.optBoolean("releasePending")) "Workload isolated: $detail" else "Retrying workload: $detail", 1_000)
        } finally {
            if (wakeLock.isHeld) wakeLock.release()
        }
        publishWork(job, if (job.has("result")) "Submitting" else "Checkpointed")
        status(title, 0)
        return if (job.has("result")) 0 else latest.delay
    }

    private fun dashboardTelemetry(sample: ComputeSample, decision: EdgeDecision): JSONObject {
        val phase = telemetry.work
        val latency = telemetry.labLatency?.takeIf { sample.time - telemetry.labSeen in 0..90_000 }
        return JSONObject()
            .put("battery_pct", sample.power.percent)
            .put("battery_f", sample.power.fahrenheit)
            .put("current_ma", sample.milliamps)
            .put("power_w", sample.netWatts)
            .put("charging", sample.chargeStatus)
            .put("cpu_pct", sample.cpuPercent)
            .put("ram_available_mib", sample.availableMiB)
            .put("pss_mib", sample.pssMiB)
            .put("thermal", sample.power.systemThermal)
            .put("latency_ms", latency)
            .put("profile", ComputeProfile.from(context)?.name ?: prefs.getString("mode", "Automatic"))
            .put("reason", decision.reason)
            .put("soc", if (Build.VERSION.SDK_INT >= 31) Build.SOC_MODEL else null)
            .put("phase", phase?.phase)
            .put("active_backend", phase?.backend)
            .put("gpu_dispatch", EdgeInference.gpuDispatching)
    }

    private fun decide(now: Long): EdgeDecision {
        val mode = if (prefs.getBoolean("computeChargingOnly", false)) "Charging research" else
            prefs.getString("mode", "Automatic") ?: "Automatic"
        val safety = policy.decide(edgePower(context), mode, prefs.getInt("minimum", 25), now,
            prefs.getBoolean("thermalReserve", false))
        val profile = ComputeProfile.from(context)
        val draining = prefs.getBoolean("finishThenStandby", false)
        val decision = if (draining && profile == ComputeProfile.STANDBY) safety else profile?.apply(safety) ?: safety
        prefs.edit().putBoolean("heatLatched", policy.heatLatched).putString("reason", decision.reason).apply()
        return decision
    }

    private fun fetch(offer: JSONObject, token: String, network: EdgeNetwork): JSONObject {
        val started = SystemClock.elapsedRealtimeNanos()
        val bytes = transfer("dataset/${offer.getString("job")}", null, token, network, offer.getString("lease"))
        val payload = GZIPInputStream(bytes.inputStream()).use { it.bounded(768 * 1024) }
        val hash = MessageDigest.getInstance("SHA-256").digest(payload).joinToString("") { "%02x".format(it) }
        check(hash == offer.getString("sha256"))
        val study = JSONObject(payload.toString(Charsets.UTF_8))
        check(study.getString("schema") == EdgeModel.SCHEMA && study.getString("dataset") == offer.getString("dataset") &&
            study.getJSONObject("model").getString("version") == EdgeModel.VERSION && study.getString("kind") == offer.getString("kind"))
        return offer.put("study", study)
            .put("assignmentFetchNs", SystemClock.elapsedRealtimeNanos() - started)
    }

    private fun compute(job: JSONObject, tier: Int) {
        val prepareStart = SystemClock.elapsedRealtimeNanos()
        val study = job.getJSONObject("study")
        val model = study.getJSONObject("model")
        val kind = study.getString("kind")
        val trajectoryReplay=kind=="replay" && model.optString("protocol")==EdgeAcceleratorBenchmark.PROTOCOL
        val expanded = kind == "study" && model.optString("protocol") in setOf(EdgeStudy.EXPANDED, EdgeStudy.INTELLIGENCE)
        val specialistWidth = if (kind == "study") EdgeStudy.specialistWidth(model) else null
        val columns = when (kind) { "study" -> if (specialistWidth != null) specialistWidth + 1 else if (expanded) 17 else 9; "train" -> 5; "replay" -> 4; else -> error("Unknown job type") }
        val rows = study.getJSONArray("rows").let { array ->
            require(array.length() in 5..(if (trajectoryReplay) 8192 else 1024))
            Array(array.length()) {
                val row = array.getJSONArray(it)
                require(row.length() == columns) { "Row width ${row.length()} does not match $columns" }
                if (expanded) DoubleArray(columns) { index ->
                    if (row.isNull(index)) Double.NaN else row.getDouble(index).also { v -> require(v.isFinite()) }
                } else row.doubles(columns)
            }
        }
        val result = JSONObject().put("job", job.getString("job")).put("lease", job.getString("lease"))
            .put("dataset", job.getString("dataset")).put("version", EdgeModel.VERSION).put("sha256", job.getString("sha256"))
        val start = SystemClock.elapsedRealtimeNanos()
        job.put("preparedNs", job.optLong("preparedNs") + start - prepareStart)
        var backend = "ARM CPU"
        val complete: Boolean
        if (kind == "study") {
            val plan = EdgeStudy.plan(model)
            val solutions = job.optJSONObject("solutions") ?: JSONObject()
            val pending = plan.entries.filterNot { solutions.has(it.key) }
            val limit = when (tier) { 1 -> 1; 2 -> 4; else -> plan.size }
            for ((family, fit) in pending.take(limit)) {
                if (Thread.currentThread().isInterrupted || !EdgePreferences.active(context)) break
                solutions.put(family, JSONArray(EdgeStudy.fit(rows, fit.indices, fit.ridge, specialist = specialistWidth != null).toList()))
            }
            val count = solutions.length()
            job.put("steps", count).put("solutions", solutions)
            result.put("steps", count).put("inferences", 0).put("solutions", solutions)
            val campaign = model.optString("campaign", "residual study")
            prefs.edit().putString("progress", "$campaign ? $count/${plan.size} fits").apply()
            complete = count == plan.size
        } else if (kind == "train") {
            val epochs = model.getInt("epochs")
            val weights = job.optJSONArray("weights")?.doubles(EdgeModel.PARAMETERS) ?: EdgeModel.initialize(model.getInt("seed"))
            var steps = job.optInt("steps")
            val budgetNanos = when (tier) {
                2 -> 12_000_000L
                3 -> 35_000_000L
                else -> if (ComputeProfile.from(context) == ComputeProfile.MAXIMUM) 100_000_000L else 65_000_000L
            }
            val optimizeStart = SystemClock.elapsedRealtimeNanos()
            var lastSafetyCheck = optimizeStart
            val rate = model.getDouble("learning_rate")
            val regularization = model.getDouble("regularization")
            var loss = job.optDouble("loss", 0.0)
            while (steps < epochs && !Thread.currentThread().isInterrupted && EdgePreferences.active(context)) {
                loss = EdgeModel.step(rows, weights, rate, regularization)
                steps++
                val now = SystemClock.elapsedRealtimeNanos()
                if (now - optimizeStart >= budgetNanos) break
                if (now - lastSafetyCheck >= 8_000_000L) {
                    if (decide(SystemClock.elapsedRealtime()).tier < tier) break
                    lastSafetyCheck = now
                }
            }
            check(weights.all(Double::isFinite) && loss.isFinite())
            val parameters = JSONArray(weights.toList())
            job.put("steps", steps).put("weights", parameters).put("loss", loss)
            result.put("steps", steps).put("inferences", 0).put("weights", parameters).put("loss", loss)
            prefs.edit().putString("progress", "$steps / $epochs gradient steps · Huber loss ${"%.4f".format(loss)}").apply()
            complete = steps == epochs
        } else if (trajectoryReplay) {
            val weights=EdgeAcceleratorBenchmark.parseWeights(model.getJSONArray("weights"))
            val calibrated=telemetry.getRecord("edge-v9-calibration")
                ?.takeIf { System.currentTimeMillis()-it.optLong("at") in 0..604_800_000L }
            val genesis = model.optJSONObject("genesis")?.optString("policy") == GenesisHtpClient.POLICY
            val guard = {
                check(EdgePreferences.active(context) && !Thread.currentThread().isInterrupted &&
                    decide(SystemClock.elapsedRealtime()).tier>=3 && edgePower(context).plugged)
            }
            val live = model.optJSONObject("live_mobile")
            val npu = if (live==null && genesis && tier>=3 && edgePower(context).plugged &&
                File(context.filesDir,"genesis-htp-enabled").isFile) {
                telemetry.work = telemetry.work?.copy(backend="Qualcomm HTP",phase="Experimental neural replay")
                GenesisHtpClient.evaluate(context,rows,weights,guard)
            } else null
            check(EdgePreferences.active(context) && !Thread.currentThread().isInterrupted && decide(SystemClock.elapsedRealtime()).tier>0)
            val (replay,reason,compute)=if(live!=null) EdgeLiveCompute.execute(context,rows,weights,live.optString("lane"),tier,
                guard, { check(EdgePreferences.active(context) && !Thread.currentThread().isInterrupted && (
                    (decide(SystemClock.elapsedRealtime()).tier>=3 && edgePower(context).plugged) ||
                    (decide(SystemClock.elapsedRealtime()).tier>=2 && EdgeLiveCompute.batteryHtpAllowed(context)))) },
                { check(EdgePreferences.active(context) && !Thread.currentThread().isInterrupted && decide(SystemClock.elapsedRealtime()).tier>0) },
                { selected -> telemetry.work=telemetry.work?.copy(backend=selected,phase="Live sensitivity") })
                else npu ?: EdgeAdaptiveCompute.dispatch(context,telemetry,rows,weights,tier>=3,
                calibrated?.optJSONArray("batches")) {
                check(EdgePreferences.active(context) && decide(SystemClock.elapsedRealtime()).tier>=3)
            }
            backend=replay.backend
            result.put("steps",0).put("inferences",rows.size)
                .put("predictions_f32",EdgeAcceleratorBenchmark.pack(replay.predictions))
                .put("backend_reason",reason).put("replay_compute_ns",compute)
                .put("accelerator_timing",replay.benchmark)
            prefs.edit().putString("progress",if(live!=null) "${rows.size} live sensitivity scenarios evaluated" else "${rows.size} measured charging windows replayed").apply()
            complete=true
        } else {
            val weights = model.getJSONArray("weights").doubles(EdgeModel.PARAMETERS)
            val accelerated = tier >= 3 && decide(SystemClock.elapsedRealtime()).tier >= 3
            val qualification = if (accelerated && rows.size >= 8192) telemetry.getRecord("manual-benchmark") else null
            val evaluation = EdgeInference.evaluateAssignment(rows, weights, accelerated, qualification)
            backend = evaluation.backend
            result.put("steps", 0).put("inferences", rows.size).put("predictions", JSONArray(evaluation.predictions.toList()))
                .put("benchmark", evaluation.benchmark).put("sensitivity", JSONArray(EdgeModel.sensitivity(rows, weights).toList()))
            prefs.edit().putString("progress", "${rows.size} replayed visits").apply()
            complete = true
        }
        val checkpointNs = SystemClock.elapsedRealtimeNanos() - start
        val duration = checkpointNs + job.optLong("nanos")
        job.put("nanos", duration)
        if (complete) {
            result.put("duration_ms", (duration / 1_000_000).coerceAtLeast(1)).put("compute_ns", duration).put("backend", backend)
                .put("execution_timing", JSONObject()
                    .put("prepared_ns", job.optLong("preparedNs"))
                    .put("assignment_fetch_ns", job.optLong("assignmentFetchNs")))
                .put("pss_kib", Debug.getPss()).put("battery_f", edgePower(context).fahrenheit)
            job.put("result", result)
        }
        prefs.edit().putString("backend", backend).apply()
        save(job)
        // Local telemetry only; no changes to results, leases, or the Pi protocol.
        runCatching { telemetry.checkpoint("${job.getString("job")}:$duration", System.currentTimeMillis(), checkpointNs) }
    }

    private fun accept(receipt: JSONObject) {
        runCatching {
            telemetry.record(receipt, localResult = load()?.optJSONObject("result"))
            val study = load()?.optJSONObject("study")
            if (study?.optString("kind") == "replay" && study.optJSONObject("model")?.optJSONObject("live_mobile")==null) telemetry.putRecord("benchmark-spec", study)
        }
        val history = JSONArray(prefs.getString("history", "[]"))
        if ((0 until history.length()).none { history.getJSONObject(it).getString("job") == receipt.getString("job") }) {
            val next = JSONArray().put(receipt)
            for (i in 0 until minOf(11, history.length())) next.put(history.getJSONObject(i))
            check(prefs.edit().putString("history", next.toString()).putInt("jobs", prefs.getInt("jobs", 0) + 1)
                .putInt("inferences", prefs.getInt("inferences", 0) + receipt.getInt("inferences"))
                .putInt("candidates", prefs.getInt("candidates", 0) +
                    receipt.optInt("candidate_count", if (receipt.getString("kind") == "train") 1 else 0)).commit())
        }
        cache.delete()
        telemetry.work = null
        heartbeat = 0L
    }

    private fun publishWork(job: JSONObject, phase: String) {
        val study = job.optJSONObject("study")
        val result = job.optJSONObject("result")
        telemetry.work = ComputeWork(job.getString("job"),
            listOf(if(study?.optJSONObject("model")?.optJSONObject("live_mobile")!=null) "Live sensitivity" else job.optString("kind"), job.optString("scope"), study?.optString("horizon").orEmpty()).joinToString(" · "),
            result?.optString("backend") ?: if (job.optString("kind") != "replay") "ARM CPU" else "Auto · inference",
            job.optLong("startedAt"), job.optInt("steps"), if (job.optString("kind") == "study") study?.optJSONObject("model")?.optJSONObject("families")?.length() ?: 0
            else study?.optJSONObject("model")?.optInt("epochs") ?: 0,
            job.optLong("nanos"), phase)
    }

    private fun recordFailure(job: JSONObject, state: String) {
        runCatching { telemetry.record(JSONObject().put("job", job.getString("job"))
            .put("kind", job.optString("kind")).put("scope", job.optString("scope")), state) }
    }

    private fun enterStandby() {
        prefs.edit().putString("computeProfile", ComputeProfile.STANDBY.name).putBoolean("finishThenStandby", false).apply()
    }

    private fun runBenchmark(decision: EdgeDecision) {
        prefs.edit().putBoolean("benchmarkRequested", false).apply()
        val store = telemetry
        fun finish(message: String, evidence: JSONObject = JSONObject()) {
            evidence.put("message", message).put("at", System.currentTimeMillis())
            runCatching { store.putRecord("manual-benchmark", evidence) }
        }
        if (ComputeProfile.from(context) == ComputeProfile.STANDBY || decision.tier < 3) {
            finish("Benchmark did not run · power, thermal or operating policy")
            return
        }
        val study = store.getRecord("benchmark-spec")
            ?: return finish("Awaiting a verified local replay for benchmark input")
        val evidence = JSONObject().put("dataset", study.optString("dataset")).put("model", EdgeModel.VERSION)
        val batches = JSONArray()
        val startTemp = edgePower(context).fahrenheit
        val benchmarkStart = SystemClock.elapsedRealtimeNanos()
        runCatching {
            val raw = study.getJSONArray("rows")
            val rows = Array(raw.length()) { raw.getJSONArray(it).doubles(4) }
            val weights = study.getJSONObject("model").getJSONArray("weights").doubles(EdgeModel.PARAMETERS)
            for (batchSize in listOf(256, 1024, 8192)) {
                if (!EdgePreferences.active(context) || decide(SystemClock.elapsedRealtime()).tier < 3 ||
                    Thread.currentThread().isInterrupted) break
                EdgeInference.evaluate(rows, weights, true, batchSize).benchmark?.let { batches.put(it) }
            }
        }
        if (batches.length()>0) runCatching { store.checkpoint("benchmark:${System.currentTimeMillis()}",System.currentTimeMillis(),SystemClock.elapsedRealtimeNanos()-benchmarkStart) }
        finish(if (batches.length() == 3) "256, 1024 and 8192 replay rows benchmarked" else "Benchmark stopped or backend unavailable",
            evidence.put("batches", batches).put("startF", startTemp).put("endF", edgePower(context).fahrenheit))
    }

    private fun status(message: String, delay: Long): Long {
        prefs.edit().putString("workload", message).apply()
        return delay
    }

    private fun expired(job: JSONObject) = job.optLong("expires") <= System.currentTimeMillis() / 1000
    private fun load() = runCatching {
        JSONObject(cache.openRead().use { it.bounded(1024 * 1024) }.toString(Charsets.UTF_8))
    }.getOrNull()

    private fun save(job: JSONObject) {
        val file = cache.startWrite()
        try {
            file.write(job.toString().toByteArray())
            cache.finishWrite(file)
        } catch (error: Exception) {
            cache.failWrite(file)
            throw error
        }
    }

    private fun call(route: String, data: JSONObject, token: String, network: EdgeNetwork) =
        JSONObject(transfer(route, data, token, network).toString(Charsets.UTF_8))

    private fun transfer(route: String, data: JSONObject?, token: String, network: EdgeNetwork, lease: String? = null): ByteArray {
        val connection = network.route.openConnection(URL("${network.base}/api/edge/v1/$route"), Proxy.NO_PROXY) as HttpURLConnection
        var transferred = 0L
        val started = SystemClock.elapsedRealtime()
        try {
            connection.connectTimeout = 3500
            connection.readTimeout = 5000
            connection.instanceFollowRedirects = false
            connection.setRequestProperty("Authorization", "Bearer $token")
            if (lease != null) connection.setRequestProperty("X-Edge-Lease", lease)
            if (data != null) {
                val bytes = data.toString().toByteArray()
                connection.requestMethod = "POST"
                connection.setRequestProperty("Content-Type", "application/json")
                connection.setFixedLengthStreamingMode(bytes.size)
                connection.doOutput = true
                connection.outputStream.use { it.write(bytes) }
                transferred += bytes.size
            }
            if (connection.responseCode != 200) throw EdgeHttpError(connection.responseCode)
            val bytes = connection.inputStream.use { it.bounded(if (route.startsWith("dataset/")) 256 * 1024 else 64 * 1024) }
            transferred += bytes.size
            telemetry.labLatency = (SystemClock.elapsedRealtime() - started).toDouble()
            telemetry.labSeen = System.currentTimeMillis()
            prefs.edit().putLong("lastSync", System.currentTimeMillis()).putString("connection", "Connected to Pi").apply()
            return bytes
        } finally {
            val edit = prefs.edit().putLong("bytes", prefs.getLong("bytes", 0) + transferred)
            if (network.metered) edit.putLong("meteredBytes", prefs.getLong("meteredBytes", 0) + transferred)
            if (network.cellular) edit.putLong("cellularBytes", prefs.getLong("cellularBytes", 0) + transferred)
            edit.apply()
            connection.disconnect()
        }
    }

    private fun InputStream.bounded(limit: Int): ByteArray {
        val out = ByteArrayOutputStream()
        val buffer = ByteArray(4096)
        while (true) {
            val count = read(buffer)
            if (count < 0) return out.toByteArray()
            check(out.size() + count <= limit)
            out.write(buffer, 0, count)
        }
    }

    private fun JSONArray.doubles(count: Int): DoubleArray {
        require(length() == count)
        return DoubleArray(count) { getDouble(it).also { number -> require(number.isFinite()) } }
    }

    companion object {
        private val lock = Any()
    }
}

class EdgePeriodicWorker(context: Context, parameters: WorkerParameters) : Worker(context, parameters) {
    override fun doWork(): Result {
        if (EdgeService.running || !EdgePreferences.active(applicationContext)) return Result.success()
        val runner = EdgeRunner(applicationContext)
        val deadline = SystemClock.elapsedRealtime() + 180_000
        do {
            val delay = runner.tick()
            if (isStopped || EdgeService.running || SystemClock.elapsedRealtime() + delay >= deadline) break
            if (delay > 0) Thread.sleep(delay)
        } while (SystemClock.elapsedRealtime() < deadline)
        return Result.success()
    }

    companion object {
        fun schedule(context: Context) {
            val work = PeriodicWorkRequestBuilder<EdgePeriodicWorker>(15, TimeUnit.MINUTES).build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork("ghost-edge", ExistingPeriodicWorkPolicy.KEEP, work)
        }
    }
}
