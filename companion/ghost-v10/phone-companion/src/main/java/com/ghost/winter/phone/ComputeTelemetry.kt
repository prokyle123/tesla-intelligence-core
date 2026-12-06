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
    ENERGY("Sampled discharge energy", "Wh"), CPU("App CPU · one core = 100%", "%"),
    MEMORY("Available RAM", "MiB"), PSS("App memory PSS", "MiB"), STORAGE("Available storage", "GiB"),
    LATENCY("Core request latency", "ms"), JOBS("Accepted jobs per bucket", "jobs"),
    INFERENCES("Verified inference throughput", "inferences/s"), TRAINING("Verified training throughput", "steps/s"),
    JOB_TIME("Average compute time", "ms"), SUCCESS("Observed submission acceptance", "%"),
    CONTRIBUTIONS("Cumulative accepted jobs", "jobs"), CPU_JOBS("ARM CPU jobs per bucket", "jobs"),
    GPU_JOBS("OpenGL GPU jobs per bucket", "jobs"), SIMULATIONS("Reported simulations per bucket", "simulations"),
    GPU_LATENCY("GPU dispatch and readback time", "ms"), EFFICIENCY("Accepted inferences / sampled battery Wh", "inferences/Wh")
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
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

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
            nextPrune = s.time + 3_600_000
        }
    }

    @Synchronized fun energy(since: Long): Double? = readableDatabase.rawQuery(
        "SELECT sum(wh) FROM samples WHERE t >= ?", arrayOf(since.toString())
    ).use {
        if (!it.moveToFirst() || it.isNull(0)) null else it.getDouble(0)
    }

    fun midnight() = LocalDate.now().atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli()

    fun record(receipt: JSONObject, state: String = "Accepted") {
        val id = receipt.optString("job").takeIf { it.matches(Regex("[a-f0-9]{64}")) } ?: return
        val time = (receipt.optDouble("at", System.currentTimeMillis() / 1000.0) * 1000).toLong()
        val copy = JSONObject()
        for (key in listOf("job", "scope", "horizon", "kind", "model", "dataset", "validation", "decision", "duration_ms",
            "compute_ns", "backend", "steps", "inferences", "simulations", "device_benchmark", "loss")) {
            if (receipt.has(key)) copy.put(key, receipt.get(key))
        }
        val db = writableDatabase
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
        val accepted = if (metric == ComputeMetric.EFFICIENCY) jobs(start).filter { it.state == "Accepted" } else emptyList()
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
        val width = if (end - start <= 86_400_000) 3_600_000L else 86_400_000L
        var cumulative = 0.0
        return jobs(start).filter { it.at <= end }.groupBy { (it.at - start) / width }.toSortedMap().map { (bucket, records) ->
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
                ComputeMetric.CPU_JOBS -> accepted.count { it.optString("backend") == "ARM CPU" }.toDouble()
                ComputeMetric.GPU_JOBS -> accepted.count { it.optString("backend") == "OpenGL ES GPU" }.toDouble()
                ComputeMetric.SIMULATIONS -> accepted.filter { it.has("simulations") }.takeIf { it.isNotEmpty() }?.sumOf { it.optDouble("simulations", 0.0) }
                ComputeMetric.CONTRIBUTIONS -> cumulative
                ComputeMetric.INFERENCES -> rate("inferences", "replay")
                ComputeMetric.TRAINING -> rate("steps", "train")
                ComputeMetric.JOB_TIME -> accepted.map { it.optDouble("duration_ms") }.filter(Double::isFinite).takeIf { it.isNotEmpty() }?.average()
                ComputeMetric.SUCCESS -> records.count { it.state in listOf("Accepted", "Rejected") }
                    .takeIf { it > 0 }?.let { 100.0 * accepted.size / it }
                ComputeMetric.GPU_LATENCY -> accepted.map { (it.optJSONObject("device_benchmark")?.optDouble("gpu_ns")
                    ?: Double.NaN) / 1e6 }.filter(Double::isFinite).takeIf { it.isNotEmpty() }?.average()
                else -> null
            }
            ComputePoint(records.minOf { it.at }.coerceAtLeast(start + bucket * width), value)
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
