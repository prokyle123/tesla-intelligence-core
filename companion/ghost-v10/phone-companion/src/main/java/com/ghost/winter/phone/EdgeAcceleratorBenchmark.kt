package com.ghost.winter.phone

import android.content.Context
import android.os.SystemClock
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs

internal object EdgeAcceleratorBenchmark {
    const val PROTOCOL = "edge-trajectory-replay-v1"
    private const val ScopeTolerance = .0005
    private val sizes = listOf(1024,4096,16384,32768,65536,131072,262144,524288,1048576)

    fun cacheProbe(context: Context, rows: Array<DoubleArray>, weights: DoubleArray, guard: () -> Unit): JSONArray {
        val count = minOf(rows.size,4096)
        val reference=cpu(rows.copyOfRange(0,count),weights)
        val report=JSONArray()
        repeat(4) {
            guard()
            val begin=SystemClock.elapsedRealtimeNanos()
            EdgeHtp(context,4096,weights).use { model ->
                val first=model.run(rows,0,count)
                val complete=SystemClock.elapsedRealtimeNanos()-begin
                val gap=gap(reference,first.predicted)
                check(gap.isFinite() && gap<=ScopeTolerance)
                val warm=LongArray(7) {
                    guard()
                    val batch=model.run(rows,0,count)
                    check(gap(reference,batch.predicted)<=ScopeTolerance)
                    // Numerical verification follows, and is excluded from the phase timings.
                    batch.prepareNs+batch.invokeNs+batch.outputNs
                }.sorted()
                report.put(JSONObject().put("rows",count).put("cache_requested",model.serializedCacheRequested)
                    .put("init_ns",model.initializationNs).put("interpreter_ns",model.compilationNs)
                    .put("first_wall_ns",complete).put("warm_median_ns",warm[3]).put("warm_max_ns",warm.last())
                    .put("maximum_gap_f",gap))
            }
        }
        return report
    }

    fun parseRows(data: JSONArray): Array<DoubleArray> {
        require(data.length() in 1..32768)
        return Array(data.length()) { i ->
            val values=data.getJSONArray(i)
            require(values.length()==4)
            DoubleArray(4) { j -> values.getDouble(j).also { require(it.isFinite()) } }
        }
    }

    fun parseWeights(data: JSONArray): DoubleArray {
        require(data.length()==EdgeModel.PARAMETERS)
        return DoubleArray(data.length()) { data.getDouble(it).also { value -> require(value.isFinite()) } }
    }

    fun run(context: Context, seed: Array<DoubleArray>, weights: DoubleArray, guard: () -> Unit): JSONArray {
        val report=JSONArray()
        for (size in sizes) {
            guard()
            val rows=Array(size) { seed[it%seed.size] }
            cpu(rows,weights) // warm the installed ARM solver
            val passes=3
            var total=0L
            var reference=DoubleArray(0)
            repeat(passes) {
                val start=SystemClock.elapsedRealtimeNanos()
                reference=cpu(rows,weights)
                total+=SystemClock.elapsedRealtimeNanos()-start
            }
            val reading=JSONObject().put("rows",size).put("cpu_ns",total/passes)
            runCatching {
                guard()
                val start=SystemClock.elapsedRealtimeNanos()
                val g=EdgeGpu.measure(rows,weights,passes,guard)
                val elapsed=SystemClock.elapsedRealtimeNanos()-start
                reading.put("gpu",JSONObject().put("wall_ns",elapsed).put("compile_setup_ns",g.setupNs)
                    .put("pack_ns",g.preparationNs).put("upload_ns",g.uploadNs)
                    .put("dispatch_readback_ns",g.executionReadbackNs/passes)
                    .put("cold_estimate_ns",elapsed-g.executionReadbackNs+g.executionReadbackNs/passes)
                    .put("max_delta_f",gap(reference,g.predictions)))
            }.onFailure { reading.put("gpu_error",it.javaClass.simpleName) }
            runCatching {
                guard()
                val graph=if (size in EdgeHtp.SHAPES) size else 16384
                EdgeHtp(context,graph,weights).use { model ->
                    model.run(rows,0,minOf(size,graph))
                    var preparing=0L
                    var invoking=0L
                    var output=0L
                    var maximum=0.0
                    repeat(passes) {
                        for (offset in rows.indices step graph) {
                            guard()
                            val batch=model.run(rows,offset,minOf(graph,size-offset))
                            preparing+=batch.prepareNs
                            invoking+=batch.invokeNs
                            output+=batch.outputNs
                            for (i in batch.predicted.indices)
                                maximum=maxOf(maximum,abs(reference[offset+i]-batch.predicted[i]))
                        }
                    }
                    reading.put("htp_requested",JSONObject().put("shape",graph)
                        .put("init_ns",model.initializationNs).put("compile_ns",model.compilationNs)
                        .put("pack_ns",preparing/passes).put("invoke_ns",invoking/passes).put("output_ns",output/passes)
                        .put("warm_ns",(preparing+invoking+output)/passes).put("max_delta_f",maximum)
                        .put("within_tolerance",maximum.isFinite() && maximum<=ScopeTolerance))
                }
            }.onFailure { reading.put("htp_error",it.javaClass.simpleName+":"+it.message?.take(100)) }
            report.put(reading)
            android.util.Log.i("GhostEdgeV9",reading.toString())
        }
        return report
    }

    fun cpu(rows: Array<DoubleArray>, weights: DoubleArray) =
        DoubleArray(rows.size) { EdgeModel.predict(rows[it],weights) }

    fun gap(reference: DoubleArray, result: DoubleArray): Double {
        require(reference.size==result.size)
        return reference.indices.maxOf { abs(reference[it]-result[it]) }
    }

    fun pack(result: DoubleArray): String {
        val bytes=ByteBuffer.allocate(result.size*4).order(ByteOrder.LITTLE_ENDIAN)
        for (value in result) {
            require(value.isFinite())
            bytes.putFloat(value.toFloat())
        }
        return Base64.encodeToString(bytes.array(),Base64.NO_WRAP)
    }

    fun research(context: Context, cases: JSONArray, guard: () -> Unit): JSONArray {
        val receipts=JSONArray()
        for (i in 0 until cases.length()) {
            guard()
            val case=cases.getJSONObject(i)
            val rows=parseRows(case.getJSONArray("rows"))
            val weights=parseWeights(case.getJSONArray("weights"))
            val begin=SystemClock.elapsedRealtimeNanos()
            val baseline=cpu(rows,weights)
            val cpuNs=SystemClock.elapsedRealtimeNanos()-begin
            val receipt=JSONObject().put("source",case.getString("source")).put("rows",rows.size)
                .put("horizon",case.getString("horizon")).put("cpu_ns",cpuNs)
                .put("cpu_f32",pack(baseline))
            runCatching {
                guard()
                val start=SystemClock.elapsedRealtimeNanos()
                val gpu=EdgeGpu.measure(rows,weights,1,guard)
                val elapsed=SystemClock.elapsedRealtimeNanos()-start
                val error=gap(baseline,gpu.predictions)
                check(error.isFinite() && error<=ScopeTolerance)
                receipt.put("gpu",JSONObject().put("gap_f",error).put("wall_ns",elapsed)
                    .put("compile_setup_ns",gpu.setupNs).put("upload_ns",gpu.uploadNs)
                    .put("dispatch_readback_ns",gpu.executionReadbackNs).put("outputs_f32",pack(gpu.predictions)))
            }.onFailure { receipt.put("gpu_error",it.javaClass.simpleName) }
            runCatching {
                guard()
                val shape=EdgeHtp.SHAPES.sorted().first { it>=rows.size }
                android.util.Log.i("GhostEdgeV9","qnn-case-$i begin rows=${rows.size} fixed-shape=$shape")
                EdgeHtp(context,shape,weights).use { htp ->
                    guard()
                    val batch=htp.run(rows,0,rows.size)
                    val error=gap(baseline,batch.predicted)
                    check(error.isFinite() && error<=ScopeTolerance)
                    receipt.put("htp_requested",JSONObject().put("gap_f",error).put("shape",shape)
                        .put("init_ns",htp.initializationNs).put("compile_ns",htp.compilationNs)
                        .put("prepare_ns",batch.prepareNs).put("invoke_ns",batch.invokeNs)
                        .put("output_ns",batch.outputNs).put("outputs_f32",pack(batch.predicted)))
                }
                android.util.Log.i("GhostEdgeV9","qnn-case-$i end")
            }.onFailure { receipt.put("htp_error",it.javaClass.simpleName+":"+it.message?.take(100)) }
            receipts.put(receipt)
        }
        return receipts
    }

    fun dispatch(rows: Array<DoubleArray>, weights: DoubleArray, allowed: Boolean,
                 measurements: JSONArray?, guard: () -> Unit): Triple<EdgeEvaluation,String,Long> {
        val start=SystemClock.elapsedRealtimeNanos()
        var reason=if (allowed) "No faster qualified GPU batch at this size" else "Accelerator power tier unavailable"
        val match=(0 until (measurements?.length() ?: 0))
            .mapNotNull { measurements?.optJSONObject(it) }.filter { it.optInt("rows") <= rows.size }
            .maxByOrNull { it.optInt("rows") }
        val gpu=match?.optJSONObject("gpu")
        val cpuNs=match?.optLong("cpu_ns") ?: 0
        if (allowed && gpu!=null && cpuNs>0 && gpu.optDouble("max_delta_f",Double.POSITIVE_INFINITY)<=ScopeTolerance &&
            gpu.optLong("cold_estimate_ns",Long.MAX_VALUE) < cpuNs*.9) {
            val result=runCatching { EdgeGpu.measure(rows,weights,1,guard) }.getOrNull()
            if (result!=null && result.predictions.all(Double::isFinite)) {
                val candidates=(0..32).map { it*(rows.size-1)/32 }.distinct()
                val maximum=candidates.maxOf { abs(EdgeModel.predict(rows[it],weights)-result.predictions[it]) }
                if (maximum<=ScopeTolerance) {
                    return Triple(EdgeEvaluation(result.predictions,"OpenGL ES GPU",JSONObject()
                        .put("setup_ns",result.setupNs).put("upload_ns",result.uploadNs)
                        .put("dispatch_readback_ns",result.executionReadbackNs).put("gap_f",maximum)),
                        "Measured cold GPU advantage and assignment parity",SystemClock.elapsedRealtimeNanos()-start)
                }
            }
            reason="GPU execution or parity check failed, CPU fallback"
        }
        return Triple(EdgeEvaluation(cpu(rows,weights),"ARM CPU",null),reason,SystemClock.elapsedRealtimeNanos()-start)
    }
}
