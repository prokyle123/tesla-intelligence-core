package com.ghost.winter.phone

import android.content.Context
import android.os.SystemClock
import org.json.JSONArray
import org.json.JSONObject
import java.io.Closeable

internal data class HtpSessionResult(
    val batch: HtpBatch,
    val reused: Boolean,
    val wallNs: Long,
    val initializationNs: Long,
    val compilationNs: Long
)

internal class EdgeHtpSession(
    context: Context
) : Closeable {

    private val app = context.applicationContext
    private val owner = Thread.currentThread()
    private var interpreter: EdgeHtp? = null
    private var retainedWeights: DoubleArray? = null
    private var retainedShape = 0
    private var lastUsed = 0L
    private var closed = false

    private fun checkOwner() {
        check(Thread.currentThread() === owner) {
            "HTP session must remain on its owning thread"
        }
    }

    private fun release() {
        val old = interpreter

        interpreter = null
        retainedWeights = null
        retainedShape = 0
        lastUsed = 0L

        old?.close()
    }

    fun execute(
        rows: Array<DoubleArray>,
        weights: DoubleArray,
        shape: Int,
        guard: () -> Unit
    ): HtpSessionResult {

        checkOwner()
        check(!closed)

        require(shape in EdgeHtp.SHAPES)
        require(rows.size in 1..shape)
        require(weights.size == EdgeModel.PARAMETERS)

        val started = SystemClock.elapsedRealtimeNanos()

        try {
            guard()

            val reused =
                interpreter != null &&
                retainedShape == shape &&
                retainedWeights?.contentEquals(weights) == true &&
                SystemClock.elapsedRealtime() - lastUsed <= 30000L

            if (!reused) {
                release()
                guard()

                interpreter = EdgeHtp(app, shape, weights)
                retainedWeights = weights.copyOf()
                retainedShape = shape
            }

            val active = checkNotNull(interpreter)

            guard()

            val batch = active.run(rows, 0, rows.size)

            guard()

            check(batch.predicted.all(Double::isFinite))

            lastUsed = SystemClock.elapsedRealtime()

            return HtpSessionResult(
                batch,
                reused,
                SystemClock.elapsedRealtimeNanos() - started,
                if (reused) 0L else active.initializationNs,
                if (reused) 0L else active.compilationNs
            )

        } catch (failure: Throwable) {

            try {
                release()
            } catch (cleanup: Throwable) {
                failure.addSuppressed(cleanup)
            }

            throw failure
        }
    }

    override fun close() {
        checkOwner()
        if (closed) return
        closed = true
        release()
    }
}

internal object EdgeHtpSessionProbe {

    fun run(
        context: Context,
        rows: Array<DoubleArray>,
        weights: DoubleArray,
        guard: () -> Unit
    ): JSONArray {

        val input = rows.copyOfRange(
            0, minOf(1024, rows.size)
        )

        guard()

        val reference =
            EdgeAcceleratorBenchmark.cpu(input, weights)

        val results = JSONArray()

        EdgeHtpSession(context).use { session ->

            for (iteration in 0 until 8) {

                guard()

                // Changing graph shape must invalidate
                // the retained interpreter.
                val shape =
                    if (iteration < 6) 1024 else 4096

                val expectedReuse =
                    iteration in 1..5 || iteration == 7

                val started =
                    SystemClock.elapsedRealtimeNanos()

                val result = session.execute(
                    input, weights, shape, guard
                )

                val error =
                    EdgeAcceleratorBenchmark.gap(
                        reference,
                        result.batch.predicted
                    )

                check(error.isFinite() && error <= .0005)
                check(result.reused == expectedReuse)

                val verifiedWall =
                    SystemClock.elapsedRealtimeNanos() - started

                val receipt = JSONObject()
                    .put("iteration", iteration)
                    .put("rows", input.size)
                    .put("shape", shape)
                    .put("interpreter_reused", result.reused)
                    .put("wall_ns", result.wallNs)
                    .put("verified_wall_ns", verifiedWall)
                    .put("init_ns", result.initializationNs)
                    .put("compile_ns", result.compilationNs)
                    .put("prepare_ns", result.batch.prepareNs)
                    .put("invoke_ns", result.batch.invokeNs)
                    .put("output_ns", result.batch.outputNs)
                    .put("maximum_disagreement", error)
                    .put("numerical_pass", true)

                results.put(receipt)

                android.util.Log.i(
                    "GhostGenesisHTP",
                    receipt.toString()
                )
            }
        }

        return results
    }
}