package com.ghost.winter.phone

import android.content.Context
import android.os.SystemClock
import org.json.JSONObject
import java.io.File

/** Live sensitivity uses the same verified compact neural model, without training labels. */
internal object EdgeLiveCompute {
    const val POLICY = "ghost-live-mobile-v1"
    // A bounded, explicitly Maximum-mode-only extension. Historical HTP
    // calls still use their original charging-only path.
    fun batterySafe(p: EdgePower): Boolean = !p.plugged && p.healthy && !p.saver && !p.lowMemory &&
        p.percent>=60 && p.systemThermal==0 && (p.fahrenheit ?: 999.0)<95.0 &&
        (p.currentUa ?: -999999)>=-450000 && (p.averageCurrentUa ?: p.currentUa ?: -999999)>=-450000
    fun batteryHtpAllowed(context: Context): Boolean = EdgePreferences.active(context) &&
        ComputeProfile.from(context)==ComputeProfile.MAXIMUM &&
        !EdgePreferences.get(context).getBoolean("computeChargingOnly",false) &&
        File(context.filesDir,"genesis-htp-enabled").isFile && batterySafe(edgePower(context))
    fun execute(context: Context, rows: Array<DoubleArray>, weights: DoubleArray, lane: String, tier: Int,
                acceleratorGuard: () -> Unit, htpGuard: () -> Unit, cpuGuard: () -> Unit, active: (String) -> Unit): Triple<EdgeEvaluation,String,Long> {
        require(lane in setOf("cpu","gpu","htp"))
        cpuGuard()
        val start=SystemClock.elapsedRealtimeNanos()
        var reason="Live central sensitivity on CPU"
        val battery=tier>=2 && batteryHtpAllowed(context)
        if(lane=="htp" && ((tier>=3 && edgePower(context).plugged) || battery) && File(context.filesDir,"genesis-htp-enabled").isFile) {
            active("Qualcomm HTP")
            val result=GenesisHtpClient.evaluate(context,rows,weights,htpGuard,liveBattery=battery)
            cpuGuard()
            if(result!=null) return result
            reason="HTP unavailable or failed numerical check; CPU fallback"
        } else if(lane=="gpu" && tier>=3 && edgePower(context).plugged) {
            active("OpenGL ES GPU")
            val result=runCatching {
                acceleratorGuard()
                val gpu=EdgeGpu.measure(rows,weights,1,acceleratorGuard)
                acceleratorGuard()
                val gap=EdgeAcceleratorBenchmark.gap(EdgeAcceleratorBenchmark.cpu(rows,weights),gpu.predictions)
                check(gap.isFinite() && gap<=.0005)
                Triple(EdgeEvaluation(gpu.predictions,"OpenGL ES GPU",JSONObject().put("setup_ns",gpu.setupNs)
                    .put("upload_ns",gpu.uploadNs).put("dispatch_readback_ns",gpu.executionReadbackNs).put("gap_f",gap)),
                    "Live ambient sensitivity; Adreno renderer and local parity checked",(SystemClock.elapsedRealtimeNanos()-start).coerceAtLeast(1L))
            }.getOrNull()
            cpuGuard()
            if(result!=null) return result
            reason="GPU unavailable or failed numerical check; CPU fallback"
        } else if(lane!="cpu") reason="Power tier or accelerator consent declined; CPU fallback"
        cpuGuard()
        active("ARM CPU")
        val result=EdgeAcceleratorBenchmark.cpu(rows,weights)
        cpuGuard()
        check(result.all(Double::isFinite))
        return Triple(EdgeEvaluation(result,"ARM CPU",null),reason,(SystemClock.elapsedRealtimeNanos()-start).coerceAtLeast(1L))
    }
}
