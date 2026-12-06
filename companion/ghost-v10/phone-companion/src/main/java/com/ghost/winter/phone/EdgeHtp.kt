package com.ghost.winter.phone

import android.content.Context
import android.os.Build
import android.os.SystemClock
import com.qualcomm.qti.QnnDelegate
import org.json.JSONObject
import org.tensorflow.lite.Interpreter
import java.io.Closeable
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

internal data class HtpBatch(val predicted: DoubleArray, val prepareNs: Long, val invokeNs: Long, val outputNs: Long)

/** Only the normalized residual network is delegated. The absolute baseline stays in CPU Double. */
internal class EdgeHtp(context: Context, private val size: Int, weights: DoubleArray) : Closeable {
    private val graph: ByteBuffer
    private val delegate: QnnDelegate
    private val engine: Interpreter
    private val input = ByteBuffer.allocateDirect(size * 12).order(ByteOrder.nativeOrder())
    private val output = ByteBuffer.allocateDirect(size * 4).order(ByteOrder.nativeOrder())
    private val inputView = input.asFloatBuffer()
    private val outputView = output.asFloatBuffer()
    private val inputValues = FloatArray(size * 3)
    private val residuals = FloatArray(size)
    val initializationNs: Long
    val compilationNs: Long
    val serializedCacheRequested: Boolean

    init {
        require(Build.SUPPORTED_ABIS.firstOrNull() == "arm64-v8a" && size in SHAPES)
        require(weights.size == EdgeModel.PARAMETERS && weights.all { it.isFinite() && kotlin.math.abs(it)<=40 })
        val before = SystemClock.elapsedRealtimeNanos()
        val prefix = "edge-htp/"
        val bytes = context.assets.open("${prefix}residual-$size.tflite").use { it.readBytes() }
        graph = ByteBuffer.allocateDirect(bytes.size).order(ByteOrder.LITTLE_ENDIAN)
        graph.put(bytes).rewind()
        val all = context.assets.open("${prefix}weights.json").bufferedReader().use { JSONObject(it.readText()) }
        val slots = all.getJSONArray(size.toString())
        require(slots.length() == weights.size)
        for (i in 0 until slots.length()) {
            val slot=slots.getJSONArray(i)
            graph.putFloat(slot.getInt(0),weights[slot.getInt(1)].toFloat())
        }
        val identity = MessageDigest.getInstance("SHA-256").apply {
            update("qnn-2.34.0|litert-1.4.1|htp-fp16|${Build.FINGERPRINT}|".toByteArray())
            update(graph.asReadOnlyBuffer())
        }.digest().joinToString("") { "%02x".format(it.toInt() and 255) }
        val cacheDirectory = File(context.codeCacheDir, "edge-htp-v10")
        val cacheAvailable = cacheDirectory.isDirectory || cacheDirectory.mkdirs()
        serializedCacheRequested = cacheAvailable
        val options = QnnDelegate.Options().apply {
            setBackendType(QnnDelegate.Options.BackendType.HTP_BACKEND)
            setHtpPrecision(QnnDelegate.Options.HtpPrecision.HTP_PRECISION_FP16)
            setSkelLibraryDir(context.applicationInfo.nativeLibraryDir)
            setProfiling(QnnDelegate.Options.ProfilingOptions.BASIC_PROFILING)
            setLogLevel(QnnDelegate.Options.LogLevel.LOG_LEVEL_INFO)
            if (cacheAvailable) {
                setCacheDir(cacheDirectory.absolutePath)
                setModelToken(identity)
            }
        }
        delegate = QnnDelegate(options)
        val compiling = SystemClock.elapsedRealtimeNanos()
        initializationNs = compiling - before
        engine = try {
            Interpreter(graph, Interpreter.Options().setUseXNNPACK(false).setNumThreads(1).addDelegate(delegate))
        } catch (failure: Throwable) {
            delegate.close()
            throw failure
        }
        compilationNs = SystemClock.elapsedRealtimeNanos() - compiling
    }

    fun run(rows: Array<DoubleArray>, offset: Int, count: Int): HtpBatch {
        require(count in 1..size && offset >= 0 && offset + count <= rows.size)
        val before = SystemClock.elapsedRealtimeNanos()
        input.clear()
        output.clear()
        for (i in 0 until count) {
            val row = rows[offset+i]
            inputValues[3*i] = row[0].toFloat()
            inputValues[3*i+1] = row[1].toFloat()
            inputValues[3*i+2] = row[2].toFloat()
        }
        inputValues.fill(0f, count*3)
        inputView.clear()
        inputView.put(inputValues)
        val invoking = SystemClock.elapsedRealtimeNanos()
        engine.run(input, output)
        val reading = SystemClock.elapsedRealtimeNanos()
        outputView.clear()
        outputView.get(residuals, 0, count)
        val values=DoubleArray(count) { i -> rows[offset+i][3]+residuals[i].toDouble() }
        return HtpBatch(values, invoking-before, reading-invoking, SystemClock.elapsedRealtimeNanos()-reading)
    }

    override fun close() {
        try { engine.close() } finally { delegate.close() }
    }

    companion object {
        val SHAPES = setOf(256,1024,4096,16384)
    }
}
