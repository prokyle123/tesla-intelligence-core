package com.ghost.winter.phone

import android.content.Context
import android.os.SystemClock
import org.json.JSONArray
import org.json.JSONObject

/** Dispatch feedback is local evidence; only Pi receipts count as accepted research. */
internal object EdgeAdaptiveCompute {
    private const val KEY = "adaptive-replay-v1"
    const val PROBE_KEY = "adaptive-compare-v1"
    const val REQUEST = "adaptiveCompareRequested"

    fun dispatch(context: Context, telemetry: ComputeTelemetry, rows: Array<DoubleArray>, weights: DoubleArray,
                 allowed: Boolean, measurements: JSONArray?, guard: () -> Unit): Triple<EdgeEvaluation,String,Long> {
        // Require a same-size, qualified, end-to-end comparison, not a warm-kernel estimate
        // for a different batch size. Preserve the original CPU/GPU wire protocol.
        val match = (0 until (measurements?.length() ?: 0)).mapNotNull { measurements?.optJSONObject(it) }
            .firstOrNull { it.optInt("rows") == rows.size }
        val gpu = match?.optJSONObject("gpu")
        val qualified = gpu != null && EdgeAdaptiveMath.acceleratorWorthwhile(match?.optLong("cpu_ns") ?: 0L,
            gpu.optLong("cold_estimate_ns"), gpu.optDouble("max_delta_f", Double.POSITIVE_INFINITY))
        val history = runCatching { telemetry.getRecord(KEY) }.getOrNull() ?: JSONObject()
        val key = rows.size.toString()
        val prior = history.optJSONObject(key)
        val now = System.currentTimeMillis()
        val blockedUntil = prior?.optLong("blocked_until",0L) ?: 0L
        val cooledDown = now >= blockedUntil || blockedUntil - now > 600_000L
        val useGpu = allowed && qualified && cooledDown
        val started = SystemClock.elapsedRealtimeNanos()
        if (useGpu) guard()
        val result = EdgeAcceleratorBenchmark.dispatch(rows, weights, useGpu,
            if (useGpu) JSONArray().put(match) else null, guard)
        val elapsed = (SystemClock.elapsedRealtimeNanos() - started).coerceAtLeast(1L)
        val selectedGpu = result.first.backend == "OpenGL ES GPU"
        val avoid = useGpu && (!selectedGpu || elapsed >= (match?.optLong("cpu_ns") ?: Long.MAX_VALUE))
        val reason = when {
            !allowed -> "Power/thermal tier declined accelerator"
            !qualified -> "No same-size qualified GPU advantage"
            !cooledDown -> "GPU temporarily avoided after slow/failed dispatch"
            else -> result.second
        }
        // Preserve the existing server result timing; separately retain measured local end-to-end feedback.
        runCatching {
            if (history.length() >= 64 && !history.has(key)) history.remove(history.keys().next())
            history.put(key, JSONObject().put("at",now).put("backend",result.first.backend)
                .put("rows",rows.size).put("wall_ns",elapsed).put("blocked_until",if(avoid) now+600_000L else if(!cooledDown) blockedUntil else 0L)
                .put("reason",reason).put("gpu_qualified",qualified))
            telemetry.putRecord(KEY, history)
            telemetry.putRecord("adaptive-last-dispatch-v1", history.getJSONObject(key))
        }
        return Triple(result.first,reason,result.third)
    }

    /** A bounded comparative probe on real cached replay data, never a research receipt. */
    fun compare(context: Context, telemetry: ComputeTelemetry, guard: () -> Unit) {
        val study = telemetry.getRecord("benchmark-spec") ?: error("No completed replay dataset cached yet")
        val model = study.getJSONObject("model")
        require(model.optString("protocol") == EdgeAcceleratorBenchmark.PROTOCOL) { "Cached dataset is not a trajectory replay" }
        val all = EdgeAcceleratorBenchmark.parseRows(study.getJSONArray("rows"))
        val rows = all.copyOfRange(0,minOf(1024,all.size))
        val weights = EdgeAcceleratorBenchmark.parseWeights(model.getJSONArray("weights"))
        val report = JSONObject().put("at",System.currentTimeMillis()).put("rows",rows.size)
            .put("scope",study.optString("scope")).put("status","Local comparison; not a certified assignment")
        val results = JSONObject(); report.put("backends", results)
        fun save() = telemetry.putRecord(PROBE_KEY,report)
        guard()
        val begin = SystemClock.elapsedRealtimeNanos()
        val cpu = EdgeAcceleratorBenchmark.cpu(rows,weights)
        val cpuNs = (SystemClock.elapsedRealtimeNanos()-begin).coerceAtLeast(1L)
        check(cpu.all(Double::isFinite))
        results.put("CPU",JSONObject().put("wall_ns",cpuNs).put("gap_f",0.0).put("status","Reference")); save()
        guard()
        try {
            val started = SystemClock.elapsedRealtimeNanos()
            val gpu = EdgeGpu.measure(rows,weights,1,guard)
            val ns = (SystemClock.elapsedRealtimeNanos()-started).coerceAtLeast(1L)
            guard()
            val gap = EdgeAcceleratorBenchmark.gap(cpu,gpu.predictions)
            results.put("GPU",JSONObject().put("wall_ns",ns).put("gap_f",if(gap.isFinite()) gap else JSONObject.NULL)
                .put("status",if(gap.isFinite() && gap<=.0005) "Numerical parity" else "Parity failed"))
        } catch (e: Exception) { results.put("GPU",JSONObject().put("status",e.javaClass.simpleName)) }
        save(); guard()
        try {
            val shape = EdgeHtp.SHAPES.sorted().first { it>=rows.size }
            val started = SystemClock.elapsedRealtimeNanos()
            android.util.Log.i("GhostAdaptive", "HTP comparison begin rows=${rows.size}")
            val predicted = EdgeHtpSession(context).use { session -> session.execute(rows,weights,shape,guard).batch.predicted }
            val ns = (SystemClock.elapsedRealtimeNanos()-started).coerceAtLeast(1L)
            guard()
            val gap = EdgeAcceleratorBenchmark.gap(cpu,predicted)
            results.put("NPU requested",JSONObject().put("wall_ns",ns).put("gap_f",if(gap.isFinite()) gap else JSONObject.NULL)
                .put("status",if(gap.isFinite() && gap<=.0005) "Parity passed; DSP trace required" else "Parity failed"))
            android.util.Log.i("GhostAdaptive", "HTP comparison end rows=${rows.size} parity=${gap.isFinite() && gap<=.0005}")
        } catch (e: Exception) { results.put("NPU requested",JSONObject().put("status",e.javaClass.simpleName)) }
        save()
    }
}