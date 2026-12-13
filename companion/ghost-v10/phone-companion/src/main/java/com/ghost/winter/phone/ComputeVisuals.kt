package com.ghost.winter.phone

import android.content.Context
import android.graphics.*
import android.view.MotionEvent
import android.view.View
import java.text.DateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.*

internal object ComputeColors {
    val background = Color.rgb(5, 13, 23)
    val panel = Color.rgb(10, 25, 39)
    val secondary = Color.rgb(13, 34, 53)
    val border = Color.rgb(27, 60, 81)
    val accent = Color.rgb(87, 238, 224)
    val blue = Color.rgb(78, 155, 255)
    val ink = Color.rgb(231, 246, 253)
    val muted = Color.rgb(149, 180, 202)
    val quiet = Color.rgb(105, 139, 165)
    val amber = Color.rgb(255, 199, 124)
}

internal fun computeNumber(value: Double?, digits: Int = 1): String =
    value?.takeIf(Double::isFinite)?.let { String.format(Locale.US, "%.${digits}f", it) } ?: "Unavailable"

internal enum class ChartStyle { SIGNAL, BARS, STEP, TREND }

internal fun ComputeMetric.chartStyle(): ChartStyle = when(this) {
    ComputeMetric.CONTRIBUTIONS, ComputeMetric.CUMULATIVE_TIME, ComputeMetric.ENERGY -> ChartStyle.STEP
    ComputeMetric.JOBS, ComputeMetric.INFERENCE_COUNT -> ChartStyle.TREND
    ComputeMetric.CPU_JOBS, ComputeMetric.GPU_JOBS, ComputeMetric.NPU_JOBS,
    ComputeMetric.CPU_TIME, ComputeMetric.GPU_TIME, ComputeMetric.NPU_TIME, ComputeMetric.CHECKPOINT_TIME,
    ComputeMetric.SIMULATIONS, ComputeMetric.INFERENCES, ComputeMetric.TRAINING, ComputeMetric.JOB_TIME,
    ComputeMetric.GPU_LATENCY, ComputeMetric.SUCCESS, ComputeMetric.EFFICIENCY -> ChartStyle.BARS
    else -> ChartStyle.SIGNAL
}

internal fun metricColor(metric: ComputeMetric): Int = when(metric) {
    ComputeMetric.GPU_TIME, ComputeMetric.GPU_JOBS, ComputeMetric.GPU_LATENCY -> ComputeColors.blue
    ComputeMetric.NPU_TIME, ComputeMetric.NPU_JOBS -> 0xffb99bff.toInt()
    ComputeMetric.TEMPERATURE, ComputeMetric.POWER, ComputeMetric.CURRENT -> ComputeColors.amber
    else -> ComputeColors.accent
}

internal fun preciseNumber(v: Double?): String {
    if (v == null || !v.isFinite()) return "Unavailable"
    if (v != 0.0 && abs(v) < .001) return String.format(Locale.US, "%.2e", v)
    return computeNumber(v, if (abs(v) < 1) 4 else if (abs(v) < 10) 2 else 1)
}

internal class ComputeChartFrame(width: Int, height: Int, private val density: Float) {
    val left = 58 * density
    val right = width - 12 * density
    val top = 24 * density
    val bottom = height - 32 * density
    val usable = right > left && bottom > top

    fun x(fraction: Double) = left + fraction.toFloat() * (right - left)
    fun y(fraction: Double) = bottom - fraction.toFloat() * (bottom - top)

    fun draw(
        canvas: Canvas, paint: Paint, unit: String, low: Double, high: Double,
        available: Boolean, ticks: List<Pair<Double, String>>, grid: Int = ComputeColors.border,
        format: (Double) -> String = {
            if (abs(it) >= 1000) "${computeNumber(it / 1000, 1)}k" else preciseNumber(it)
        }
    ) {
        paint.style = Paint.Style.FILL
        paint.typeface = Typeface.MONOSPACE
        paint.textSize = 9 * density
        paint.strokeWidth = .7f * density
        paint.color = ComputeColors.muted
        canvas.drawText(unit, 4 * density, 13 * density, paint)
        for (i in 0..4) {
            val level = i / 4.0
            val yy = y(1 - level)
            paint.color = grid
            canvas.drawLine(left, yy, right, yy, paint)
            if (available) {
                val label = format(high - (high - low) * level)
                paint.color = ComputeColors.muted
                canvas.drawText(label, max(2 * density, left - 6 * density - paint.measureText(label)), yy + 3 * density, paint)
            }
        }
        for ((fraction, label) in ticks) {
            val xx = x(fraction)
            paint.color = grid
            canvas.drawLine(xx, top, xx, bottom, paint)
            if (label.isNotEmpty()) {
                paint.color = ComputeColors.muted
                val textWidth = paint.measureText(label)
                canvas.drawText(label, (xx - textWidth / 2).coerceIn(0f, max(0f, right + 12 * density - textWidth)), bottom + 18 * density, paint)
            }
        }
    }

    fun empty(canvas: Canvas, paint: Paint, text: String) {
        paint.color = ComputeColors.muted
        paint.typeface = Typeface.DEFAULT
        paint.textSize = 12 * density
        canvas.drawText(text, (left + right - paint.measureText(text)) / 2, (top + bottom) / 2, paint)
    }
}

internal class ComputeChart(context: Context) : View(context) {
    private val brush = Paint(Paint.ANTI_ALIAS_FLAG)
    private val d = resources.displayMetrics.density
    private var points = emptyList<ComputePoint>()
    private var metric = ComputeMetric.TEMPERATURE
    private var start = 0L
    private var end = 1L
    private var selected: ComputePoint? = null
    var onInspect: (ComputePoint?) -> Unit = {}
    init { isFocusable = true; contentDescription = "Historical chart. Drag to inspect recorded values." }

    fun bind(rows: List<ComputePoint>, metric: ComputeMetric, start: Long, end: Long) {
        if (this.metric != metric || this.end - this.start != end - start) selected = null
        this.metric = metric; this.start = start; this.end = end.coerceAtLeast(start + 1)
        points = rows.filter { it.time in start..end }.sortedBy { it.time }
        selected = selected?.let { old -> points.firstOrNull { it.time == old.time } }
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        val frame = ComputeChartFrame(width, height, d)
        if (!frame.usable) return
        val left = frame.left; val right = frame.right; val top = frame.top; val bottom = frame.bottom
        val style = metric.chartStyle()
        val available = points.filter { it.value?.isFinite() == true }
        val lo = available.minOfOrNull { it.low?.takeIf(Double::isFinite) ?: it.value!! } ?: 0.0
        val hi = available.maxOfOrNull { it.high?.takeIf(Double::isFinite) ?: it.value!! } ?: 1.0
        val spread = (hi-lo).takeIf { it>1e-12 } ?: max(.0001,abs(hi)*.06)
        val zero = style != ChartStyle.SIGNAL || metric in setOf(ComputeMetric.POWER, ComputeMetric.CURRENT, ComputeMetric.CPU)
        val minY = if(zero) min(0.0,lo-spread*.08) else lo-spread*.12
        val maxY = max(minY + 1e-12, if(zero) max(0.0,hi+spread*.10) else hi+spread*.12)
        fun x(t: Long) = left + ((t-start).toDouble()/(end-start)).coerceIn(0.0,1.0).toFloat()*(right-left)
        fun y(v: Double) = bottom-((v-minY)/(maxY-minY)).toFloat()*(bottom-top)
        val color = metricColor(metric)
        val fmt=if(end-start>86_400_000) java.text.SimpleDateFormat("MMM d", Locale.US)
                else if(end-start<=900_000) java.text.SimpleDateFormat("HH:mm:ss", Locale.US)
                else java.text.SimpleDateFormat("HH:mm", Locale.US)
        val ticks = (0..4).map { i ->
            i / 4.0 to if (i % 2 == 0) fmt.format(Date(start + (end - start) * i / 4)) else ""
        }
        frame.draw(canvas, brush, metric.unit, minY, maxY, available.isNotEmpty(), ticks)
        if(available.isEmpty()) {
            frame.empty(canvas, brush, if(style==ChartStyle.BARS) "No recorded values" else "Awaiting observations")
            return
        }
        if(style==ChartStyle.BARS) {
            val bucket=researchBucketWidth(start,end)
            val barWidth=max(2*d,(right-left)*bucket.toFloat()/(end-start)*.72f)
            val base=y(0.0)
            for(point in available) {
                val v=point.value!!; val xx=x(point.time); val yy=y(v)
                brush.color=color
                if(v==0.0) canvas.drawCircle(xx,base,1.6f*d,brush)
                else canvas.drawRoundRect(RectF(xx, min(yy,base), min(right,xx+barWidth), max(yy,base)), 1.5f*d,1.5f*d,brush)
            }
        } else {
            // Null observations break a signal. A long gap never becomes a fake slope.
            val gap=max(125_000L, ((end-start)/110)*3)
            var prev: ComputePoint?=null
            for(point in points) {
                val v=point.value?.takeIf(Double::isFinite)
                if(v==null) { prev=null; continue }
                val xx=x(point.time); val yy=y(v)
                val before=prev
                if(before!=null && (style==ChartStyle.STEP || style==ChartStyle.TREND || point.time-before.time<=gap)) {
                    brush.color=color; brush.strokeWidth=2*d
                    if(style==ChartStyle.STEP) { canvas.drawLine(x(before.time),y(before.value!!),xx,y(before.value!!),brush); canvas.drawLine(xx,y(before.value!!),xx,yy,brush) }
                    else canvas.drawLine(x(before.time),y(before.value!!),xx,yy,brush)
                }
                val low=point.low?.takeIf(Double::isFinite); val high=point.high?.takeIf(Double::isFinite)
                if(low!=null && high!=null && low!=high) { brush.color=ComputeColors.quiet; brush.strokeWidth=d; canvas.drawLine(xx,y(low),xx,y(high),brush) }
                brush.color=color; canvas.drawCircle(xx,yy,2*d,brush)
                prev=point
            }
        }
        selected?.let { point ->
            val xx=x(point.time); brush.color=ComputeColors.ink; brush.strokeWidth=d; canvas.drawLine(xx,top,xx,bottom,brush)
            point.value?.takeIf(Double::isFinite)?.let { canvas.drawCircle(xx,y(it),4*d,brush) }
        }
    }
    override fun performClick(): Boolean { super.performClick(); return true }
    override fun onTouchEvent(event: MotionEvent): Boolean {
        if(event.actionMasked==MotionEvent.ACTION_CANCEL) { parent.requestDisallowInterceptTouchEvent(false); return true }
        if(event.actionMasked !in listOf(MotionEvent.ACTION_DOWN,MotionEvent.ACTION_MOVE,MotionEvent.ACTION_UP)) return super.onTouchEvent(event)
        if(points.isEmpty() || width<=70*d) return false
        parent.requestDisallowInterceptTouchEvent(event.actionMasked!=MotionEvent.ACTION_UP)
        val at=start+(((event.x-58*d)/(width-70*d)).coerceIn(0f,1f).toDouble()*(end-start)).toLong()
        selected=if(metric.chartStyle()==ChartStyle.BARS) points.lastOrNull { it.time<=at && at-it.time<researchBucketWidth(start,end) }
                 else points.minByOrNull { abs(it.time-at) }?.takeIf { metric.chartStyle()==ChartStyle.STEP || metric.chartStyle()==ChartStyle.TREND || abs(it.time-at)<=max(125_000L,(end-start)/110*3) }
        onInspect(selected); selected?.let { contentDescription="${Date(it.time)}: ${preciseNumber(it.value)} ${metric.unit}" }
        if(event.actionMasked==MotionEvent.ACTION_UP) performClick()
        invalidate(); return true
    }
}

/** Receipt event lanes: time of acceptance, not hardware busy-percent. */
internal class BackendHistoryView(context: Context) : View(context) {
    private val p=Paint(Paint.ANTI_ALIAS_FLAG)
    private val d=resources.displayMetrics.density
    private var events=emptyList<ResearchEvent>()
    private var start=0L; private var end=1L
    private val backends=ResearchBackend.entries
    private val colors=listOf(ComputeColors.accent,ComputeColors.blue,0xffb99bff.toInt(),ComputeColors.quiet)
    fun bind(rows: List<ResearchEvent>, from: Long, to: Long) {
        events=rows; start=from; end=to.coerceAtLeast(from+1)
        contentDescription=backends.joinToString { b -> "${b.title}: ${rows.count { it.backend==b }} accepted receipts" }
        invalidate()
    }
    override fun onDraw(canvas: Canvas) {
        val left=10*d; val right=width-10*d; val lane=(height-20*d)/backends.size
        if(right<=left || lane<28*d) return
        val buckets=researchBuckets(events,start,end)
        fun x(t: Long)=left+((t-start).toDouble()/(end-start)).coerceIn(0.0,1.0).toFloat()*(right-left)
        val topValue=buckets.flatMap { bucket -> backends.mapNotNull { backend -> researchMillis(bucket.events.filter { it.backend==backend }) } }.maxOrNull()?.coerceAtLeast(.000001) ?: 1.0
        for((i,backend) in backends.withIndex()) {
            val y=i*lane; val rows=events.filter { it.backend==backend }; val total=researchMillis(rows); val c=colors[i]
            p.typeface=Typeface.DEFAULT_BOLD; p.textSize=11*d; p.color=c
            canvas.drawText(backend.title,left,y+13*d,p)
            p.typeface=Typeface.MONOSPACE; p.textSize=10*d; p.color=ComputeColors.ink
            val missing=rows.count { it.millis==null }
            val label=if(rows.isEmpty()) "No recorded jobs" else "${rows.size} jobs · ${total?.let { preciseNumber(it)+" ms" } ?: "time unknown"}${if(missing>0 && total!=null) "*" else ""}"
            canvas.drawText(label,max(left,right-p.measureText(label)),y+13*d,p)
            val floor=y+lane-6*d; val ceiling=y+20*d
            p.color=ComputeColors.border; canvas.drawLine(left,floor,right,floor,p)
            for(bucket in buckets) {
                val jobs=bucket.events.filter { it.backend==backend }; if(jobs.isEmpty()) continue
                val ms=researchMillis(jobs); val xx=x(bucket.start); val bw=max(2*d,(x(bucket.end)-xx)*.8f)
                p.color=c
                if(ms==null) { p.style=Paint.Style.STROKE; canvas.drawCircle(xx+min(bw/2,3*d),floor-3*d,2*d,p); p.style=Paint.Style.FILL }
                else { val h=max(1*d,(ms/topValue).toFloat()*(floor-ceiling)); canvas.drawRoundRect(RectF(xx,floor-h,min(right,xx+bw),floor),1.5f*d,1.5f*d,p) }
            }
        }
        p.color=ComputeColors.muted;p.typeface=Typeface.MONOSPACE;p.textSize=9*d
        val format=java.text.SimpleDateFormat(if(end-start>86_400_000) "MMM d" else "HH:mm",Locale.US)
        canvas.drawText(format.format(Date(start)),left,height-2*d,p)
        val last=format.format(Date(end));canvas.drawText(last,right-p.measureText(last),height-2*d,p)
    }
}

internal class ComputeDiagram(context: Context, private val neural: Boolean) : View(context) {
    private val brush = Paint(Paint.ANTI_ALIAS_FLAG)
    private val density = resources.displayMetrics.density
    private var core = false
    private var desktop = false
    private var mobile = false
    private var computing = false
    private var sending = false
    private var model = ""
    private var visible = false

    fun bind(core: Boolean, desktop: Boolean, mobile: Boolean, computing: Boolean, sending: Boolean, model: String) {
        this.core = core
        this.desktop = desktop
        this.mobile = mobile
        this.computing = computing
        this.sending = sending
        this.model = model
        contentDescription = if (neural) "Thermal residual network, ${if (computing) "computing" else "idle"}"
        else "Pi ${if (core) "reachable" else "unconfirmed"}, TITAN X ${if (desktop) "connected" else "stale"}, $model ${if (mobile) "connected" else "unconfirmed"}"
        invalidate()
    }

    fun running(value: Boolean) { visible = value; invalidate() }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w == 0f || h == 0f) return
        brush.color = 0x203b9db5
        brush.strokeWidth = density * .6f
        var grid = 16 * density
        while (grid < w) { canvas.drawLine(grid, 0f, grid, h, brush); grid += 24 * density }
        grid = 16 * density
        while (grid < h) { canvas.drawLine(0f, grid, w, grid, brush); grid += 24 * density }
        val phase = (android.os.SystemClock.uptimeMillis() % 1300) / 1300f
        fun link(a: PointF, b: PointF, online: Boolean, active: Boolean, offset: Float = 0f) {
            brush.color = if (online) 0x8053aadd.toInt() else ComputeColors.border
            brush.strokeWidth = density
            canvas.drawLine(a.x, a.y, b.x, b.y, brush)
            if (active) {
                val t = (phase + offset) % 1
                brush.color = ComputeColors.accent
                canvas.drawCircle(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, 2.6f * density, brush)
            }
        }
        fun node(p: PointF, online: Boolean, radius: Float) {
            brush.color = if (online) 0x302de7cb else 0x30364c64
            canvas.drawCircle(p.x, p.y, radius * 2, brush)
            brush.color = ComputeColors.panel
            canvas.drawCircle(p.x, p.y, radius + density, brush)
            brush.color = if (online) ComputeColors.accent else ComputeColors.quiet
            brush.style = Paint.Style.STROKE
            brush.strokeWidth = 1.5f * density
            canvas.drawCircle(p.x, p.y, radius, brush)
            brush.style = Paint.Style.FILL
            canvas.drawCircle(p.x, p.y, radius / 3, brush)
        }
        fun label(value: String, x: Float, y: Float, color: Int = ComputeColors.muted) {
            brush.typeface = Typeface.MONOSPACE
            brush.textSize = 10 * density
            brush.color = color
            canvas.drawText(value, x - brush.measureText(value) / 2, y, brush)
        }
        if (neural) {
            val inputs = List(3) { PointF(w * .20f, h * (.23f + it * .24f)) }
            val hidden = List(6) { PointF(w * .50f, h * (.13f + it * .128f)) }
            val output = PointF(w * .82f, h * .45f)
            inputs.forEachIndexed { index, point -> hidden.forEachIndexed { j, mid ->
                link(point, mid, computing, computing && (j + index) % 3 == 0, j / 6f)
            } }
            hidden.forEachIndexed { i, mid -> link(mid, output, computing, computing, i / 6f) }
            (inputs + hidden + output).forEach { node(it, computing, 4.5f * density) }
            label("FEATURES", w * .2f, h * .97f)
            label("6 ReLU UNITS", w * .5f, h * .97f)
            label("RESIDUAL", w * .82f, h * .97f)
        } else {
            val pi = PointF(w * .50f, h * .30f)
            val titan = PointF(w * .24f, h * .67f)
            val phone = PointF(w * .76f, h * .67f)
            link(titan, pi, desktop && core, false)
            link(phone, pi, mobile && core, sending && mobile, .12f)
            node(pi, core, 14 * density)
            node(titan, desktop, 11 * density)
            node(phone, mobile, 11 * density)
            label("RASPBERRY PI 5", pi.x, h * .13f, ComputeColors.ink)
            label("TITAN X", titan.x, h * .90f)
            label(model.take(19), phone.x, h * .90f)
        }
        if (visible && isShown && (neural && computing || !neural && sending)) postInvalidateDelayed(50)
    }
}

internal class ComputeGauge(context: Context) : View(context) {
    private val brush = Paint(Paint.ANTI_ALIAS_FLAG)
    private var value: Float? = null
    private var display = "—"
    var label = ""
    fun bind(fraction: Float?, display: String) {
        value = fraction?.coerceIn(0f, 1f)
        this.display = display
        contentDescription = "$label $display"
        invalidate()
    }
    override fun onDraw(canvas: Canvas) {
        val d = resources.displayMetrics.density
        val x = width / 2f
        val y = height / 2f - 5 * d
        val radius = min(x, y) - 12 * d
        if (radius <= 0) return
        val bounds = RectF(x - radius, y - radius, x + radius, y + radius)
        brush.style = Paint.Style.STROKE
        brush.strokeCap = Paint.Cap.ROUND
        brush.strokeWidth = 4 * d
        brush.color = ComputeColors.border
        canvas.drawArc(bounds, 140f, 260f, false, brush)
        value?.let {
            brush.color = ComputeColors.accent
            canvas.drawArc(bounds, 140f, it * 260f, false, brush)
        }
        brush.style = Paint.Style.FILL
        brush.typeface = Typeface.MONOSPACE
        brush.textAlign = Paint.Align.CENTER
        brush.textSize = 17 * d
        brush.color = ComputeColors.ink
        canvas.drawText(display, x, y + 5 * d, brush)
        brush.textSize = 9 * d
        brush.color = ComputeColors.muted
        canvas.drawText(label, x, min(height - 2 * d, y + radius + 4 * d), brush)
    }
}
