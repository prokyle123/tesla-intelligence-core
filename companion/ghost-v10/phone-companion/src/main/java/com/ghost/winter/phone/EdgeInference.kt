package com.ghost.winter.phone

import android.opengl.EGL14 as EGL
import android.opengl.EGLConfig
import android.opengl.GLES31 as GL
import android.os.SystemClock
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs

internal data class EdgeEvaluation(val predictions: DoubleArray, val backend: String, val benchmark: JSONObject?)

internal object EdgeInference {
    @Volatile private var lastEvidence = ""
    @Volatile var gpuDispatching = false
        private set

    fun evidence() = lastEvidence.ifEmpty { "NNAPI: ${EdgeNnapi.devices}; check Lab for device qualification and execution" }
    val graphics: Pair<String, String>? by lazy {
        runCatching { EdgeGpu.withContext { GL.glGetString(GL.GL_RENDERER) to GL.glGetString(GL.GL_VERSION) } }.getOrNull()
    }

    // Below this size, phone measurements showed that context setup and readback
    // outweigh shader execution. Benchmark repeats are confined to the manual probe.
    private const val MEASURED_GPU_BATCH = 8192

    fun evaluateAssignment(rows: Array<DoubleArray>, weights: DoubleArray, accelerated: Boolean,
                           qualification: JSONObject?): EdgeEvaluation {
        fun cpu() = EdgeEvaluation(DoubleArray(rows.size) { EdgeModel.predict(rows[it], weights) }, "ARM CPU", null)
        if (!accelerated || rows.size != MEASURED_GPU_BATCH) return cpu()
        val batches = qualification?.optJSONArray("batches") ?: return cpu()
        val qualified = (0 until batches.length()).mapNotNull { batches.optJSONObject(it) }.firstOrNull {
            val cpuNs = it.optLong("cpu_ns")
            it.optInt("rows") == rows.size && it.optString("gpu") == "full_model" &&
                it.optString("renderer").isNotEmpty() && it.optString("renderer") == graphics?.first &&
                cpuNs > 0 && it.optLong("gpu_total_ns") in 1 until (cpuNs * .9).toLong() &&
                it.optDouble("gpu_gap_f", Double.POSITIVE_INFINITY) <= .0005
        } ?: return cpu()
        val started = SystemClock.elapsedRealtimeNanos()
        val (values, kernelNs) = runCatching {
            EdgeGpu.run(rows, weights) { active -> gpuDispatching = active }
        }.getOrElse { return cpu() }
        // Check an evenly spaced sample of actual rows. The Pi verifies every returned prediction.
        val gap = (0..64).maxOf {
            val i = it * (rows.size - 1) / 64
            abs(values[i] - EdgeModel.predict(rows[i], weights))
        }
        val totalNs = SystemClock.elapsedRealtimeNanos() - started
        val cpuBudget = qualified.getLong("cpu_ns")
        if (!values.all(Double::isFinite) || !gap.isFinite() || gap > .0005 || totalNs >= cpuBudget) return cpu()
        val evidence = JSONObject().put("rows", rows.size).put("mode", "assignment")
            .put("qualification_cpu_ns", cpuBudget).put("gpu_ns", kernelNs)
            .put("gpu", "full_model").put("gpu_total_ns", totalNs).put("gpu_gap_f", gap)
            .put("renderer", qualified.getString("renderer"))
        return EdgeEvaluation(values, "OpenGL ES GPU", evidence)
    }

    fun evaluate(rows: Array<DoubleArray>, weights: DoubleArray, accelerated: Boolean,
                 benchmarkRows: Int): EdgeEvaluation {
        require(rows.isNotEmpty())
        require(benchmarkRows in 32..MEASURED_GPU_BATCH && benchmarkRows % 32 == 0)
        val reference = DoubleArray(rows.size) { EdgeModel.predict(rows[it], weights) }
        if (!accelerated) return EdgeEvaluation(reference, "ARM CPU", null)
        val batch = Array(benchmarkRows) { rows[it % rows.size] }
        val expected = DoubleArray(batch.size)
        val start = SystemClock.elapsedRealtimeNanos()
        for (i in batch.indices) expected[i] = EdgeModel.predict(batch[i], weights)
        val cpuNs = (SystemClock.elapsedRealtimeNanos() - start).coerceAtLeast(1)
        check(expected.all(Double::isFinite))
        val benchmark = JSONObject().put("rows", batch.size).put("cpu_ns", cpuNs).put("nnapi_devices", EdgeNnapi.devices)
        val gpuBegin = SystemClock.elapsedRealtimeNanos()
        val gpu = runCatching {
            EdgeGpu.run(batch, weights) { active -> gpuDispatching = active }
        }
        val gpuTotalNs = SystemClock.elapsedRealtimeNanos() - gpuBegin
        val execution = gpu.getOrNull()
        if (execution == null) {
            lastEvidence = "NNAPI: ${EdgeNnapi.devices}; GPU unavailable (${gpu.exceptionOrNull()?.message?.take(60) ?: "runtime"})"
            return EdgeEvaluation(reference, "ARM CPU", benchmark.put("gpu", "unavailable"))
        }
        val (values, gpuNs) = execution
        val gap = values.indices.maxOf { abs(values[it] - expected[it]) }
        if (!gap.isFinite() || gap > .0005) {
            lastEvidence = "NNAPI: ${EdgeNnapi.devices}; GPU parity failed"
            return EdgeEvaluation(reference, "ARM CPU", benchmark.put("gpu", "parity_failed"))
        }
        benchmark.put("gpu", "full_model").put("gpu_ns", gpuNs).put("gpu_gap_f", gap).put("gpu_total_ns", gpuTotalNs).put("renderer", graphics?.first).put("mode", "benchmark")
        lastEvidence = "NNAPI: ${EdgeNnapi.devices}; GLES full graph %.0f/s; CPU %.0f/s"
            .format(batch.size * 1e9 / gpuNs, batch.size * 1e9 / cpuNs)
        return EdgeEvaluation(reference, "ARM CPU", benchmark)
    }
}

internal object EdgeNnapi {
    val devices: String by lazy {
        runCatching { System.loadLibrary("ghost_edge_nnapi"); enumerate() }.getOrDefault("runtime probe unavailable")
    }
    private external fun enumerate(): String
}

internal data class GpuBatch(val predictions: DoubleArray, val setupNs: Long, val preparationNs: Long,
                             val uploadNs: Long, val executionReadbackNs: Long, val repeats: Int)

internal object EdgeGpu {
    private val source = """
        #version 310 es
        layout(local_size_x=32) in;
        layout(std430,binding=0) readonly buffer Inputs { highp vec4 rows[]; };
        layout(std430,binding=1) readonly buffer Parameters { highp float weights[]; };
        layout(std430,binding=2) writeonly buffer Outputs { highp float outputs[]; };
        uniform uint rowCount;
        void main() {
            uint index = gl_GlobalInvocationID.x;
            if (index >= rowCount) return;
            highp vec4 x = rows[index];
            highp float correction = weights[30];
            for (int i=0; i<6; i++) {
                int k = 4 * i;
                highp vec3 w = vec3(weights[k], weights[k+1], weights[k+2]);
                correction += weights[24+i] * max(0.0, dot(w,x.xyz) + weights[k+3]);
            }
            outputs[index] = x.w + correction;
        }
    """.trimIndent()

    fun run(rows: Array<DoubleArray>, weights: DoubleArray, activity: (Boolean) -> Unit) = withContext {
        val renderer = GL.glGetString(GL.GL_RENDERER).orEmpty()
        check(listOf("Adreno", "Mali", "Xclipse", "PowerVR").any { renderer.contains(it, true) }) { "hardware renderer unavailable" }
        activity(true)
        try {
            val result=dispatch(rows,weights,1) {}
            result.predictions to (result.uploadNs+result.executionReadbackNs)
        }
        finally { activity(false) }
    }

    fun measure(rows: Array<DoubleArray>, weights: DoubleArray, repeats: Int, guard: () -> Unit): GpuBatch =
        withContext {
            val renderer=GL.glGetString(GL.GL_RENDERER).orEmpty()
            check(renderer.contains("Adreno",true)) { "Adreno renderer not active" }
            dispatch(rows,weights,repeats,guard)
        }

    fun <T> withContext(task: () -> T): T {
        val display = EGL.eglGetDisplay(EGL.EGL_DEFAULT_DISPLAY)
        check(display != EGL.EGL_NO_DISPLAY && EGL.eglInitialize(display, null, 0, null, 0)) { "EGL unavailable" }
        var context = EGL.EGL_NO_CONTEXT
        var surface = EGL.EGL_NO_SURFACE
        try {
            val config = arrayOfNulls<EGLConfig>(1)
            val count = IntArray(1)
            val criteria = intArrayOf(EGL.EGL_RENDERABLE_TYPE, 0x40, EGL.EGL_SURFACE_TYPE, EGL.EGL_PBUFFER_BIT, EGL.EGL_NONE)
            check(EGL.eglChooseConfig(display, criteria, 0, config, 0, 1, count, 0) && count[0] == 1) { "no compute config" }
            context = EGL.eglCreateContext(display, config[0], EGL.EGL_NO_CONTEXT,
                intArrayOf(EGL.EGL_CONTEXT_CLIENT_VERSION, 3, EGL.EGL_NONE), 0)
            surface = EGL.eglCreatePbufferSurface(display, config[0],
                intArrayOf(EGL.EGL_WIDTH, 1, EGL.EGL_HEIGHT, 1, EGL.EGL_NONE), 0)
            check(EGL.eglMakeCurrent(display, surface, surface, context)) { "context activation failed" }
            return task()
        } finally {
            EGL.eglMakeCurrent(display, EGL.EGL_NO_SURFACE, EGL.EGL_NO_SURFACE, EGL.EGL_NO_CONTEXT)
            if (surface != EGL.EGL_NO_SURFACE) EGL.eglDestroySurface(display, surface)
            if (context != EGL.EGL_NO_CONTEXT) EGL.eglDestroyContext(display, context)
            EGL.eglTerminate(display)
            EGL.eglReleaseThread()
        }
    }

    private fun dispatch(rows: Array<DoubleArray>, weights: DoubleArray, repeats: Int, guard: () -> Unit): GpuBatch {
        require(rows.size in 1..1_048_576 && repeats in 1..8)
        val compiledStart=SystemClock.elapsedRealtimeNanos()
        val shader = GL.glCreateShader(GL.GL_COMPUTE_SHADER)
        val program = GL.glCreateProgram()
        val buffers = IntArray(3)
        try {
            val status = IntArray(1)
            GL.glShaderSource(shader, source)
            GL.glCompileShader(shader)
            GL.glGetShaderiv(shader, GL.GL_COMPILE_STATUS, status, 0)
            check(status[0] != 0) { "shader compile failed" }
            GL.glAttachShader(program, shader)
            GL.glLinkProgram(program)
            GL.glGetProgramiv(program, GL.GL_LINK_STATUS, status, 0)
            check(status[0] != 0) { "shader link failed" }
            GL.glUseProgram(program)
            GL.glUniform1ui(GL.glGetUniformLocation(program,"rowCount"),rows.size)
            val packedStart=SystemClock.elapsedRealtimeNanos()
            val input = ByteBuffer.allocateDirect(rows.size * 16).order(ByteOrder.nativeOrder()).asFloatBuffer()
            val packed = FloatArray(rows.size * 4)
            for (i in rows.indices) {
                val row = rows[i]
                for (column in 0..3) packed[4*i+column] = row[column].toFloat()
            }
            input.put(packed)
            input.rewind()
            val parameters = ByteBuffer.allocateDirect(weights.size * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
            for (weight in weights) parameters.put(weight.toFloat())
            parameters.rewind()
            GL.glGenBuffers(buffers.size, buffers, 0)
            val start = SystemClock.elapsedRealtimeNanos()
            buffers.forEachIndexed { index, buffer ->
                GL.glBindBuffer(GL.GL_SHADER_STORAGE_BUFFER, buffer)
                when (index) {
                    0 -> GL.glBufferData(GL.GL_SHADER_STORAGE_BUFFER, rows.size * 16, input, GL.GL_STATIC_DRAW)
                    1 -> GL.glBufferData(GL.GL_SHADER_STORAGE_BUFFER, weights.size * 4, parameters, GL.GL_STATIC_DRAW)
                    2 -> GL.glBufferData(GL.GL_SHADER_STORAGE_BUFFER, rows.size * 4, null, GL.GL_DYNAMIC_READ)
                }
                GL.glBindBufferBase(GL.GL_SHADER_STORAGE_BUFFER, index, buffer)
            }
            val executionStart=SystemClock.elapsedRealtimeNanos()
            val values=DoubleArray(rows.size)
            val copied=FloatArray(rows.size)
            repeat(repeats) {
                guard()
                GL.glDispatchCompute((rows.size+31)/32, 1, 1)
                GL.glMemoryBarrier(GL.GL_BUFFER_UPDATE_BARRIER_BIT)
                val output = GL.glMapBufferRange(GL.GL_SHADER_STORAGE_BUFFER, 0, rows.size * 4, GL.GL_MAP_READ_BIT) as? ByteBuffer
                    ?: error("GPU output readback failed")
                val floats = output.order(ByteOrder.nativeOrder()).asFloatBuffer()
                floats.get(copied)
                check(GL.glUnmapBuffer(GL.GL_SHADER_STORAGE_BUFFER) && GL.glGetError() == GL.GL_NO_ERROR) { "GPU dispatch failed" }
            }
            for (i in values.indices) values[i]=copied[i].toDouble()
            return GpuBatch(values,packedStart-compiledStart,start-packedStart,executionStart-start,
                (SystemClock.elapsedRealtimeNanos()-executionStart).coerceAtLeast(1),repeats)
        } finally {
            GL.glDeleteBuffers(buffers.size, buffers, 0)
            GL.glDeleteProgram(program)
            GL.glDeleteShader(shader)
        }
    }
}
