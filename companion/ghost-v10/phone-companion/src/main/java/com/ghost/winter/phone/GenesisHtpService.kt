package com.ghost.winter.phone

import android.app.Service
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.os.Message
import android.os.Messenger
import android.os.SystemClock
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/** A private secondary process contains vendor native runtime faults. No credentials or network calls. */
class GenesisHtpService : Service() {
    private lateinit var thread: HandlerThread
    private lateinit var handler: Handler
    private lateinit var messenger: Messenger
    private var session: EdgeHtpSession? = null
    override fun onCreate() {
        super.onCreate()
        thread = HandlerThread("genesis-htp").apply { start() }
        handler = Handler(thread.looper) { msg ->
            if (msg.what == 1) {
                val reply = Message.obtain().apply { what = 2 }
                reply.data = try { execute(msg.data) } catch (e: Exception) {
                    Bundle().apply { putString("error", e.javaClass.simpleName) }
                }
                runCatching { msg.replyTo?.send(reply) }
            }
            true
        }
        messenger = Messenger(handler)
    }
    override fun onBind(intent: Intent?): IBinder = messenger.binder
    private fun execute(input: Bundle): Bundle {
        val started = SystemClock.elapsedRealtimeNanos()
        val flat = requireNotNull(input.getDoubleArray("rows"))
        val weights = requireNotNull(input.getDoubleArray("weights"))
        val deadline = input.getLong("deadline")
        require(flat.size in 1024..32768 && flat.size % 4 == 0 && flat.all(Double::isFinite))
        require(weights.size == 31 && weights.all { it.isFinite() && kotlin.math.abs(it)<=40 })
        fun guard() {
            val power = edgePower(this)
            check(SystemClock.elapsedRealtime() < deadline && !Thread.currentThread().isInterrupted)
            val ac=power.plugged && !power.discharging && (power.averageCurrentUa ?: power.currentUa ?: -999999)>=-150000 &&
                (power.currentUa ?: -999999)>=-450000
            val battery=input.getBoolean("liveBattery",false) && EdgeLiveCompute.batterySafe(power)
            check((ac || battery) && power.healthy && !power.saver && !power.lowMemory &&
                power.systemThermal==0 && (power.fahrenheit ?: 999.0)<100.0)
        }
        guard()
        val rows = Array(flat.size/4) { i -> DoubleArray(4) { j -> flat[i*4+j] } }
        val active = session ?: EdgeHtpSession(this).also { session=it }
        val shape = 1024
        val predictions = DoubleArray(rows.size)
        var invoke=0L; var prepare=0L; var output=0L; var init=0L; var compile=0L; var reused=0
        for (offset in rows.indices step shape) {
            guard()
            val count = minOf(shape,rows.size-offset)
            val result = active.execute(rows.copyOfRange(offset,offset+count),weights,shape,::guard)
            result.batch.predicted.copyInto(predictions,offset)
            invoke+=result.batch.invokeNs; prepare+=result.batch.prepareNs; output+=result.batch.outputNs
            init+=result.initializationNs; compile+=result.compilationNs
            if (result.reused) reused++
        }
        guard()
        return Bundle().apply {
            putDoubleArray("predictions",predictions); putLong("invoke_ns",invoke); putLong("prepare_ns",prepare)
            putLong("output_ns",output); putLong("init_ns",init); putLong("compile_ns",compile)
            putLong("remote_ns",SystemClock.elapsedRealtimeNanos()-started); putInt("reused_batches",reused)
        }
    }
    override fun onDestroy() {
        handler.post { try { session?.close() } finally { session=null; thread.quitSafely() } }
        super.onDestroy()
    }
}

internal object GenesisHtpClient {
    const val POLICY = "genesis-neural-search-v1"
    private const val tolerance = .002
    /** The service remains bound throughout an assignment; fixed-shape chunks reuse the interpreter. */
    fun evaluate(context: Context, rows: Array<DoubleArray>, weights: DoubleArray,
                 guard: () -> Unit, liveBattery: Boolean = false): Triple<EdgeEvaluation,String,Long>? {
        if (rows.size !in 256..8192) return null
        check(Looper.myLooper() != Looper.getMainLooper())
        val start=SystemClock.elapsedRealtimeNanos()
        val app=context.applicationContext
        val connected=CountDownLatch(1); val completed=CountDownLatch(1)
        val remote=AtomicReference<Messenger?>(); val answer=AtomicReference<Bundle?>()
        val replyThread=HandlerThread("genesis-htp-reply").apply { start() }
        val reply=Messenger(Handler(replyThread.looper) { message ->
            if (message.what==2) { answer.set(message.data); completed.countDown() }
            true
        })
        val conn=object: ServiceConnection {
            override fun onServiceConnected(name: ComponentName, binder: IBinder) {
                remote.set(Messenger(binder)); connected.countDown()
            }
            override fun onServiceDisconnected(name: ComponentName) { remote.set(null); connected.countDown(); completed.countDown() }
            override fun onBindingDied(name: ComponentName) = onServiceDisconnected(name)
            override fun onNullBinding(name: ComponentName) = onServiceDisconnected(name)
        }
        var bound=false
        try {
            guard()
            bound=app.bindService(Intent(app,GenesisHtpService::class.java),conn,Context.BIND_AUTO_CREATE)
            if (!bound || !connected.await(3,TimeUnit.SECONDS)) return null
            val service=remote.get() ?: return null
            guard()
            val flat=DoubleArray(rows.size*4) { rows[it/4][it%4] }
            val message=Message.obtain().apply {
                what=1; replyTo=reply
                data=Bundle().apply { putDoubleArray("rows",flat); putDoubleArray("weights",weights)
                    putLong("deadline",SystemClock.elapsedRealtime()+7000); putBoolean("liveBattery",liveBattery) }
            }
            service.send(message)
            if (!completed.await(8,TimeUnit.SECONDS)) return null
            guard()
            val receipt=answer.get() ?: return null
            val values=receipt.getDoubleArray("predictions") ?: return null
            if (values.size!=rows.size || !values.all(Double::isFinite)) return null
            val gap=EdgeAcceleratorBenchmark.gap(EdgeAcceleratorBenchmark.cpu(rows,weights),values)
            if (!gap.isFinite() || gap>tolerance) return null
            val elapsed=SystemClock.elapsedRealtimeNanos()-start
            val timing=JSONObject().put("gap_f",gap).put("precision","FP16").put("hardware_evidence","delegate_requested")
                .put("shape",1024).put("reused_batches",receipt.getInt("reused_batches"))
            for (key in listOf("invoke_ns","prepare_ns","output_ns","init_ns","compile_ns","remote_ns"))
                timing.put(key,receipt.getLong(key))
            return Triple(EdgeEvaluation(values,"Qualcomm HTP",timing),
                "Isolated FP16 delegate; all rows checked locally and pending Pi verification",elapsed)
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt(); return null
        } catch (e: Exception) { return null }
        finally {
            if (bound) runCatching { app.unbindService(conn) }
            replyThread.quitSafely()
        }
    }
}
