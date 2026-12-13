package com.ghost.winter.phone

import android.app.ActivityManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.TrafficStats
import android.os.*
import org.json.JSONObject
import java.io.File
import java.time.LocalDate
import java.time.ZoneId

internal enum class ComputeMetric(val title: String, val unit: String) {
    BATTERY("Battery charge", "%"), TEMPERATURE("Battery temperature", "°F"),
    POWER("Net battery power", "W"), CURRENT("Net battery current", "mA"),
    ENERGY("Sampled discharge energy", "Wh"), CPU("Sampled companion CPU · one core = 100%", "%"),
    MEMORY("Available RAM", "MiB"), PSS("App memory PSS", "MiB"), STORAGE("Available storage", "GiB"),
    LATENCY("Core request latency", "ms"), JOBS("Accepted jobs per bucket", "jobs"),
    INFERENCE_COUNT("Verified inference count", "inferences"), INFERENCES("Verified inference throughput", "inferences/s"), TRAINING("Verified training throughput", "steps/s"),
    JOB_TIME("Average recorded job elapsed time", "ms"), SUCCESS("Observed submission acceptance", "%"),
    CONTRIBUTIONS("Cumulative accepted jobs", "jobs"), CPU_JOBS("ARM CPU jobs per bucket", "jobs"),
    GPU_JOBS("OpenGL GPU jobs per bucket", "jobs"), SIMULATIONS("Reported simulations per bucket", "simulations"),
    GPU_LATENCY("Accepted GPU dispatch / readback", "ms"),
    CPU_TIME("CPU-selected accepted job time", "ms"), GPU_TIME("GPU-selected accepted job time", "ms"),
    NPU_TIME("NPU-selected accepted job time", "ms"), NPU_JOBS("NPU jobs per bucket", "jobs"),
    CHECKPOINT_TIME("Local compute and diagnostic elapsed time", "ms"), CUMULATIVE_TIME("Cumulative accepted job time (known)", "ms"),
    EFFICIENCY("Accepted inferences / sampled battery Wh", "inferences/Wh")
}

internal data class ComputePoint(val time: Long, val value: Double?, val low: Double? = value, val high: Double? = value)
internal data class ComputeJob(val id: String, val at: Long, val state: String, val data: JSONObject)
internal data class ComputeWork(
    val id: String, val category: String, val backend: String, val started: Long,
    val steps: Int, val total: Int, val computeNs: Long, val phase: String
)
internal data class ComputeSample(
    val time: Long, val monotonic: Long, val power: EdgePower, val volts: Double?, val milliamps: Double?,
    val averageMa: Double?, val netWatts: Double?, val remainingMah: Double?, val chargeStatus: String,
    val health: String, val cycleCount: Int?, val ramMiB: Long, val availableMiB: Long,
    val pssMiB: Long, val storageGiB: Double, val availableGiB: Double, val cpuPercent: Double?,
    val threads: Int?, val cpuClocks: List<Double?>, val cpuMax: List<Double?>, val coreActivity: List<Double?>,
    val systemCpu: Double?, val cpuF: Double?, val gpuF: Double?, val gpuClockMhz: Double?,
    val network: String, val tx: Long?, val rx: Long?
)

internal data class CpuTicks(val active: Long, val total: Long) {
    fun deltaSince(before: CpuTicks?): Double? {
        if (before == null || total <= before.total || active < before.active) return null
        return (100.0 * (active - before.active) / (total - before.total)).takeIf { it in 0.0..100.0 }
    }
}

internal fun sampledWh(firstWatts: Double?, nextWatts: Double?, durationMs: Long, uninterruptedUnplugged: Boolean): Double? {
    if (!uninterruptedUnplugged || durationMs !in 1..90_000 || firstWatts == null || nextWatts == null ||
        !firstWatts.isFinite() || !nextWatts.isFinite() || firstWatts > 0 || nextWatts > 0) return null
    return -(firstWatts + nextWatts) * durationMs / 7_200_000.0
}

internal class ComputeTelemetry private constructor(private val context: Context) :
    SQLiteOpenHelper(context, "compute-observations.sqlite", null, 1) {
    @Volatile var work: ComputeWork? = null
    @Volatile var labState: JSONObject? = null
    @Volatile var labSeen: Long = 0
    @Volatile var labStatusSeen: Long = 0
    @Volatile var labLatency: Double? = null
    @Volatile var workerStarted: Long? = null
    @Volatile private var last: ComputeSample? = null
    private var lastCpu = 0L
    private var lastPersisted = 0L
    private var energyBuffer = 0.0
    private var energyObserved = false
    private var nextPrune = 0L
    private var lastPss = 0L
    private var pss = 0L
    private var priorTicks = emptyMap<String, CpuTicks>()
    private var procCpuAccessible: Boolean? = null
    private var temperaturesAccessible = true
    private val cores = runCatching {
        File("/sys/devices/system/cpu").listFiles().orEmpty().mapNotNull { it.name.removePrefix("cpu").toIntOrNull() }
            .sorted().take(64)
    }.getOrDefault(emptyList()).ifEmpty { (0 until Runtime.getRuntime().availableProcessors()).toList() }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("""CREATE TABLE samples(t INTEGER PRIMARY KEY, bat REAL, temp REAL, w REAL, ma REAL,
            wh REAL, cpu REAL, ram REAL, pss REAL, disk REAL, latency REAL)""")
        db.execSQL("CREATE TABLE jobs(id TEXT PRIMARY KEY, t INTEGER NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL)")
        db.execSQL("CREATE INDEX job_time ON jobs(t)")
        db.execSQL("CREATE TABLE records(name TEXT PRIMARY KEY, data TEXT NOT NULL)")
        createCheckpoints(db)
    }

    private fun createCheckpoints(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE IF NOT EXISTS checkpoints(id TEXT PRIMARY KEY, t INTEGER NOT NULL, ns INTEGER NOT NULL)")
        db.execSQL("CREATE INDEX IF NOT EXISTS checkpoint_time ON checkpoints(t)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    override fun onOpen(db: SQLiteDatabase) {
        super.onOpen(db)
        if (!db.isReadOnly) createCheckpoints(db)
    }

    fun checkpoint(id: String, at: Long, ns: Long) {
        if (ns <= 0) return
        writableDatabase.insertWithOnConflict("checkpoints", null, ContentValues().apply {
            put("id", id); put("t", at); put("ns", ns)
        }, SQLiteDatabase.CONFLICT_IGNORE)
    }

    private fun acceptedBackend(d: JSONObject) = if (d.optString("backend") == "Qualcomm HTP") ResearchBackend.NPU else ResearchBackend.from(d.optString("backend"))

    fun researchEvents(start: Long, end: Long): List<ResearchEvent> = jobRows(start, end, true).map { job ->
        val d = job.data
        ResearchEvent(job.at, acceptedBackend(d), measuredJobMillis(d),
            d.optLong("inferences", 0).coerceAtLeast(0))
    }

    private fun measuredJobMillis(d: JSONObject): Double? = d.optLong("compute_ns", -1).takeIf { it > 0 }?.div(1e6)
        ?: d.optDouble("duration_ms").takeIf { it.isFinite() && it > 0 }

    private fun checkpointPoints(start: Long, end: Long): List<ComputePoint> {
        if (end<=start) return emptyList()
        val width = maxOf(1L,researchBucketWidth(start, end).toLong(),(end-start+179)/180)
        val measured = readableDatabase.rawQuery("SELECT (min(t,CAST(? AS INTEGER))-?)/? AS bucket, sum(ns) FROM checkpoints WHERE t>=? AND t<=? GROUP BY bucket ORDER BY bucket",
            arrayOf((end-1).toString(),start.toString(),width.toString(),start.toString(),end.toString())).use { c ->
            buildMap<Long,Double> { while(c.moveToNext()) put(c.getLong(0),c.getDouble(1)/1e6) }
        }
        return (0L..((end-start-1)/width)).map { ComputePoint(start+it*width,measured[it] ?: 0.0) }
    }

    @Synchronized fun sample(hardware: Boolean = false): ComputeSample {
        val now = SystemClock.elapsedRealtime()
        val previous = last
        if (previous != null && now - previous.monotonic < 900) return previous
        val time = System.currentTimeMillis()
        val power = edgePower(context)
        val battery = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val manager = context.getSystemService(BatteryManager::class.java)
        val volts = battery?.getIntExtra(BatteryManager.EXTRA_VOLTAGE, -1)?.takeIf { it in 1000..6000 }?.div(1000.0)
        val ma = power.currentUa?.div(1000.0)
        val watts = if (volts != null && ma != null) volts * ma / 1000 else null
        val cpu = android.os.Process.getElapsedCpuTime()
        val cpuPercent = previous?.let { 100.0 * (cpu - lastCpu).coerceAtLeast(0) / (now - it.monotonic) }
        lastCpu = cpu
        if (now - lastPss > 15_000 || lastPss == 0L) {
            pss = Debug.getPss() / 1024
            lastPss = now
        }
        val memory = ActivityManager.MemoryInfo().also { context.getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
        val disk = StatFs(context.filesDir.absolutePath)
        val network = context.getSystemService(ConnectivityManager::class.java).run { getNetworkCapabilities(activeNetwork) }
        val transports = listOf(NetworkCapabilities.TRANSPORT_VPN to "VPN", NetworkCapabilities.TRANSPORT_WIFI to "Wi-Fi",
            NetworkCapabilities.TRANSPORT_CELLULAR to "Cellular", NetworkCapabilities.TRANSPORT_ETHERNET to "Ethernet")
        val connection = transports.filter { network?.hasTransport(it.first) == true }.joinToString(" + ") { it.second }
        val ticks = if (hardware && procCpuAccessible != false) cpuTicks() else emptyMap()
        val perCore = cores.map { ticks["cpu$it"]?.deltaSince(priorTicks["cpu$it"]) }
        val systemCpu = ticks["cpu"]?.deltaSince(priorTicks["cpu"])
        if (hardware && ticks.isNotEmpty()) priorTicks = ticks
        val cpuF = if (hardware) temperature(HardwarePropertiesManager.DEVICE_TEMPERATURE_CPU) else null
        val gpuF = if (hardware) temperature(HardwarePropertiesManager.DEVICE_TEMPERATURE_GPU) else null
        val sampled = ComputeSample(time, now, power, volts, ma,
            manager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_AVERAGE).takeUnless { it == Int.MIN_VALUE }?.div(1000.0),
            watts, manager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CHARGE_COUNTER).takeIf { it >= 0 }?.div(1000.0),
            when (battery?.getIntExtra(BatteryManager.EXTRA_STATUS, 0)) {
                BatteryManager.BATTERY_STATUS_CHARGING -> "Charging"
                BatteryManager.BATTERY_STATUS_FULL -> "Full"
                BatteryManager.BATTERY_STATUS_DISCHARGING -> "Discharging"
                BatteryManager.BATTERY_STATUS_NOT_CHARGING -> "Connected · not charging"
                else -> "Unavailable"
            },
            when (battery?.getIntExtra(BatteryManager.EXTRA_HEALTH, 0)) {
                BatteryManager.BATTERY_HEALTH_GOOD -> "Good · Android status"
                BatteryManager.BATTERY_HEALTH_OVERHEAT -> "Overheat"
                BatteryManager.BATTERY_HEALTH_COLD -> "Cold"
                BatteryManager.BATTERY_HEALTH_DEAD -> "Dead"
                BatteryManager.BATTERY_HEALTH_OVER_VOLTAGE -> "Over voltage"
                BatteryManager.BATTERY_HEALTH_UNSPECIFIED_FAILURE -> "Failure"
                else -> "Unavailable"
            }, battery?.getIntExtra("android.os.extra.CYCLE_COUNT", -1)?.takeIf { it >= 0 },
            memory.totalMem / 1048576, memory.availMem / 1048576, pss, disk.totalBytes / 1073741824.0,
            disk.availableBytes / 1073741824.0, cpuPercent,
            runCatching { File("/proc/self/task").list()?.size }.getOrNull(),
            cores.map { if (hardware) sysfs("/sys/devices/system/cpu/cpu$it/cpufreq/scaling_cur_freq")?.div(1000.0) else null },
            if (hardware) coreMax else cores.map { null }, perCore, systemCpu, cpuF, gpuF,
            if (hardware) sysfs("/sys/class/kgsl/kgsl-3d0/gpuclk")?.div(1_000_000.0) else null,
            connection.ifEmpty { if (network == null) "Offline" else "Other network" },
            TrafficStats.getUidTxBytes(context.applicationInfo.uid).takeIf { it >= 0 },
            TrafficStats.getUidRxBytes(context.applicationInfo.uid).takeIf { it >= 0 })
        if (previous != null && kotlin.math.abs((time - previous.time) - (now - previous.monotonic)) < 5000) {
            sampledWh(previous.netWatts, watts, now - previous.monotonic, !previous.power.plugged && !power.plugged)?.let {
                energyBuffer += it
                energyObserved = true
            }
        }
        last = sampled
        if (now - lastPersisted >= 60_000 || lastPersisted == 0L) persist(sampled)
        return sampled
    }

    private val coreMax by lazy {
        cores.map { sysfs("/sys/devices/system/cpu/cpu$it/cpufreq/cpuinfo_max_freq")?.div(1000.0) }
    }

    private fun cpuTicks(): Map<String, CpuTicks> = runCatching {
        File("/proc/stat").useLines { rows ->
            rows.takeWhile { it.startsWith("cpu") }.mapNotNull { line ->
                val columns = line.trim().split(Regex("\\s+"))
                val values = columns.drop(1).take(8).mapNotNull(String::toLongOrNull)
                if (values.size != 8) null else {
                    val total = values.sum()
                    columns.first() to CpuTicks(total - values[3] - values[4], total)
                }
            }.toMap()
        }.also { procCpuAccessible = it.isNotEmpty() }
    }.getOrElse { procCpuAccessible = false; emptyMap() }

    private fun temperature(type: Int): Double? {
        if (!temperaturesAccessible) return null
        return runCatching {
            context.getSystemService(HardwarePropertiesManager::class.java)
                .getDeviceTemperatures(type, HardwarePropertiesManager.TEMPERATURE_CURRENT)
                .filter { it.isFinite() && it in -30f..150f }.maxOrNull()?.let { it * 1.8 + 32.0 }
        }.getOrElse { temperaturesAccessible = false; null }
    }

    @Synchronized fun flush() {
        last?.takeIf { energyObserved }?.let { persist(it.copy(time = System.currentTimeMillis(), monotonic = SystemClock.elapsedRealtime())) }
        last = null
    }

    private fun persist(s: ComputeSample) {
        val db = writableDatabase
        db.insertWithOnConflict("samples", null, ContentValues().apply {
            put("t", s.time)
            s.power.percent.takeIf { it in 0..100 }?.let { put("bat", it) }
            put("temp", s.power.fahrenheit)
            put("w", s.netWatts)
            put("ma", s.milliamps)
            if (energyObserved) put("wh", energyBuffer)
            put("cpu", s.cpuPercent)
            put("ram", s.availableMiB)
            put("pss", s.pssMiB)
            put("disk", s.availableGiB)
            if (s.time - labSeen in 0..90_000) put("latency", labLatency)
        }, SQLiteDatabase.CONFLICT_IGNORE)
        energyBuffer = 0.0
        energyObserved = false
        lastPersisted = s.monotonic
        if (s.time >= nextPrune) {
            val oldest = s.time - 31L * 86_400_000
            db.delete("samples", "t < ?", arrayOf(oldest.toString()))
            db.delete("jobs", "t < ?", arrayOf(oldest.toString()))
            db.delete("checkpoints", "t < ?", arrayOf(oldest.toString()))
            nextPrune = s.time + 3_600_000
        }
    }

    @Synchronized fun energy(since: Long): Double? = readableDatabase.rawQuery(
        "SELECT sum(wh) FROM samples WHERE t >= ?", arrayOf(since.toString())
    ).use {
        if (!it.moveToFirst() || it.isNull(0)) null else it.getDouble(0)
    }

    fun midnight() = LocalDate.now().atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli()

    @Synchronized fun record(receipt: JSONObject, state: String = "Accepted", localResult: JSONObject? = null) {
        val id = receipt.optString("job").takeIf { it.matches(Regex("[a-f0-9]{64}")) } ?: return
        val time = (receipt.optDouble("at", System.currentTimeMillis() / 1000.0) * 1000).toLong()
        val copy = JSONObject()
        for (key in listOf("job", "scope", "horizon", "kind", "model", "dataset", "validation", "decision", "duration_ms",
            "compute_ns", "backend", "steps", "inferences", "simulations", "device_benchmark", "loss",
            "row_gradient_updates", "candidate_count", "replay_compute_ns", "accelerator_timing", "benchmark", "backend_reason", "execution_timing", "verification_ms", "first_queue_wait_s", "creation_to_submission_s", "campaign", "live_anchor", "live_sensitivity", "lane", "stale_at_submission", "research_only", "post_drive")) {
            if (receipt.has(key)) copy.put(key, receipt.get(key))
        }
        // Enrich only from the matching locally completed job. Never overwrite Pi acceptance fields.
        if (localResult != null && localResult.optString("job") == id) for (key in listOf("compute_ns", "duration_ms", "backend", "replay_compute_ns", "accelerator_timing", "benchmark", "backend_reason", "execution_timing")) {
            if ((!copy.has(key) || copy.isNull(key)) && localResult.has(key)) copy.put(key, localResult.get(key))
        }
        val db = writableDatabase
        if (state == "Accepted") {
            val old = db.rawQuery("SELECT data FROM jobs WHERE id=?", arrayOf(id)).use { c ->
                if (c.moveToFirst()) JSONObject(c.getString(0)) else null
            }
            if (old != null) {
                var changed = false
                for (key in copy.keys()) if ((!old.has(key) || old.isNull(key)) && !copy.isNull(key)) {
                    old.put(key, copy.get(key)); changed = true
                }
                if (changed) db.update("jobs", ContentValues().apply { put("data", old.toString()) }, "id=?", arrayOf(id))
                return
            }
        }
        db.insertWithOnConflict("jobs", null, ContentValues().apply {
            put("id", if (state == "Accepted") id else "$id:$state:$time")
            put("t", time)
            put("state", state)
            put("data", copy.toString())
        }, SQLiteDatabase.CONFLICT_IGNORE)
    }

    fun jobs(since: Long, limit: Int = 10000): List<ComputeJob> = readableDatabase.rawQuery(
        "SELECT id,t,state,data FROM jobs WHERE t>=? ORDER BY t DESC LIMIT ?", arrayOf(since.toString(), limit.toString())
    ).use { cursor ->
        buildList { while (cursor.moveToNext()) add(ComputeJob(cursor.getString(0), cursor.getLong(1),
            cursor.getString(2), JSONObject(cursor.getString(3)))) }
    }

    private fun jobRows(start: Long, end: Long, acceptedOnly: Boolean = false): List<ComputeJob> = readableDatabase.rawQuery(
        "SELECT id,t,state,data FROM jobs WHERE t>=? AND t<=? ${if (acceptedOnly) "AND state='Accepted'" else ""} ORDER BY t",
        arrayOf(start.toString(),end.toString())
    ).use { c -> buildList { while(c.moveToNext()) add(ComputeJob(c.getString(0),c.getLong(1),c.getString(2),JSONObject(c.getString(3)))) } }

    fun putRecord(name: String, data: JSONObject) {
        writableDatabase.insertWithOnConflict("records", null, ContentValues().apply {
            put("name", name)
            put("data", data.toString())
        }, SQLiteDatabase.CONFLICT_REPLACE)
    }

    fun getRecord(name: String): JSONObject? = readableDatabase.rawQuery(
        "SELECT data FROM records WHERE name=?", arrayOf(name)
    ).use { if (it.moveToFirst()) JSONObject(it.getString(0)) else null }

    fun points(metric: ComputeMetric, start: Long, end: Long): List<ComputePoint> {
        if (metric == ComputeMetric.CHECKPOINT_TIME) return checkpointPoints(start,end)
        val width = ((end - start) / 110).coerceAtLeast(60_000)
        val column = when (metric) {
            ComputeMetric.BATTERY -> "bat"
            ComputeMetric.TEMPERATURE -> "temp"
            ComputeMetric.POWER -> "w"
            ComputeMetric.CURRENT -> "ma"
            ComputeMetric.ENERGY, ComputeMetric.EFFICIENCY -> "wh"
            ComputeMetric.CPU -> "cpu"
            ComputeMetric.MEMORY -> "ram"
            ComputeMetric.PSS -> "pss"
            ComputeMetric.STORAGE -> "disk"
            ComputeMetric.LATENCY -> "latency"
            else -> null
        }
        if (column == null) return jobPoints(metric, start, end)
        val sum = metric == ComputeMetric.ENERGY || metric == ComputeMetric.EFFICIENCY
        var total = 0.0
        val accepted = if (metric == ComputeMetric.EFFICIENCY) jobRows(start,end,true) else emptyList()
        return readableDatabase.rawQuery(
            """SELECT (t-?)/? AS bucket,min(t),${if (sum) "sum" else "avg"}($column),min($column),max($column)
                FROM samples WHERE t>=? AND t<=? AND $column IS NOT NULL GROUP BY bucket ORDER BY bucket""",
            arrayOf(start.toString(), width.toString(), start.toString(), end.toString())
        ).use { cursor ->
            buildList {
                while (cursor.moveToNext()) {
                    val time = cursor.getLong(1)
                    val value = cursor.getDouble(2)
                    total += value
                    add(when (metric) {
                        ComputeMetric.ENERGY -> ComputePoint(time, total)
                        ComputeMetric.EFFICIENCY -> {
                            val bucket = cursor.getLong(0)
                            val count = accepted.filter { (it.at - start) / width == bucket }.sumOf { it.data.optInt("inferences") }
                            ComputePoint(time, if (value > 0.0) count / value else null)
                        }
                        else -> ComputePoint(time, value, cursor.getDouble(3), cursor.getDouble(4))
                    })
                }
            }
        }
    }

    private fun jobPoints(metric: ComputeMetric, start: Long, end: Long): List<ComputePoint> {
        if (end<=start) return emptyList()
        val width = maxOf(1L,researchBucketWidth(start, end).toLong(),(end-start+179)/180)
        var cumulative = 0.0
        val rows = jobRows(start, end)
        if (metric == ComputeMetric.CONTRIBUTIONS || metric == ComputeMetric.CUMULATIVE_TIME) {
            val accepted = rows.filter { it.state == "Accepted" && (metric != ComputeMetric.CUMULATIVE_TIME || measuredJobMillis(it.data) != null) }
            if (accepted.isEmpty()) return emptyList()
            return listOf(ComputePoint(start, 0.0)) + accepted.groupBy { it.at }.toSortedMap().map { (at, jobs) ->
                cumulative += if(metric == ComputeMetric.CONTRIBUTIONS) jobs.size.toDouble() else jobs.sumOf { measuredJobMillis(it.data) ?: 0.0 }
                ComputePoint(at, cumulative)
            } + ComputePoint(end, cumulative)
        }
        val grouped = rows.groupBy { (it.at - start).coerceAtMost((end-start-1).coerceAtLeast(0)) / width }
        val counts = metric in setOf(ComputeMetric.JOBS,ComputeMetric.CPU_JOBS,ComputeMetric.GPU_JOBS,ComputeMetric.NPU_JOBS,ComputeMetric.INFERENCE_COUNT)
        val buckets = if (counts) (0L..((end-start-1)/width)).toList() else grouped.keys.sorted()
        return buckets.map { bucket ->
            val records = grouped[bucket].orEmpty()
            val accepted = records.filter { it.state == "Accepted" }.map { it.data }
            cumulative += accepted.size
            fun rate(field: String, kind: String): Double? {
                val measured = accepted.filter { it.optString("kind")==kind && it.optInt(field)>0 && it.optLong("compute_ns")>0 }
                return measured.takeIf { it.isNotEmpty() }?.let { rows ->
                    rows.sumOf { it.optInt(field) } * 1e9 / rows.sumOf { it.optLong("compute_ns") }
                }
            }
            val value = when (metric) {
                ComputeMetric.JOBS -> accepted.size.toDouble()
                ComputeMetric.CPU_JOBS -> accepted.count { acceptedBackend(it) == ResearchBackend.CPU }.toDouble()
                ComputeMetric.GPU_JOBS -> accepted.count { acceptedBackend(it) == ResearchBackend.GPU }.toDouble()
                ComputeMetric.NPU_JOBS -> accepted.count { acceptedBackend(it) == ResearchBackend.NPU }.toDouble()
                ComputeMetric.CPU_TIME, ComputeMetric.GPU_TIME, ComputeMetric.NPU_TIME -> {
                    val backend = when(metric) { ComputeMetric.CPU_TIME -> ResearchBackend.CPU; ComputeMetric.GPU_TIME -> ResearchBackend.GPU; else -> ResearchBackend.NPU }
                    accepted.filter { acceptedBackend(it) == backend }
                        .mapNotNull(::measuredJobMillis).takeIf { it.isNotEmpty() }?.sum()
                }
                ComputeMetric.SIMULATIONS -> accepted.filter { it.has("simulations") }.takeIf { it.isNotEmpty() }?.sumOf { it.optDouble("simulations", 0.0) }
                ComputeMetric.CONTRIBUTIONS -> cumulative
                ComputeMetric.INFERENCE_COUNT -> accepted.filter { it.optString("kind")=="replay" }.sumOf { it.optLong("inferences",0).coerceAtLeast(0) }.toDouble()
                ComputeMetric.INFERENCES -> rate("inferences", "replay")
                ComputeMetric.TRAINING -> rate("steps", "train")
                ComputeMetric.JOB_TIME -> accepted.mapNotNull(::measuredJobMillis).takeIf { it.isNotEmpty() }?.average()
                ComputeMetric.SUCCESS -> records.count { it.state in listOf("Accepted", "Rejected") }
                    .takeIf { it > 0 }?.let { 100.0 * accepted.size / it }
                ComputeMetric.GPU_LATENCY -> accepted.filter { ResearchBackend.from(it.optString("backend")) == ResearchBackend.GPU }.mapNotNull { row ->
                    val explicit = row.optJSONObject("accelerator_timing")?.optLong("dispatch_readback_ns", -1)
                    val legacy = listOfNotNull(row.optJSONObject("benchmark"),row.optJSONObject("device_benchmark"))
                        .firstOrNull { it.optString("mode") == "assignment" }?.optLong("gpu_ns", -1)
                    (explicit?.takeIf { it > 0 } ?: legacy?.takeIf { it > 0 })?.div(1e6)
                }.takeIf { it.isNotEmpty() }?.average()
                else -> null
            }
            ComputePoint(start + bucket * width, value)
        }
    }

    companion object {
        @Volatile private var instance: ComputeTelemetry? = null
        fun get(context: Context): ComputeTelemetry = instance ?: synchronized(this) {
            instance ?: ComputeTelemetry(context.applicationContext).also { instance = it }
        }
        private fun sysfs(path: String) = runCatching { File(path).readText().trim().toLongOrNull()?.takeIf { it >= 0 } }.getOrNull()
    }
}
