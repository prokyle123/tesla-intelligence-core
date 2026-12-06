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

internal class ComputeChart(context: Context) : View(context) {
    private val brush = Paint(Paint.ANTI_ALIAS_FLAG)
    private val density = resources.displayMetrics.density
    private var points = emptyList<ComputePoint>()
    private var unit = ""
    private var start = 0L
    private var end = 1L
    private var selected: ComputePoint? = null
    var onInspect: (ComputePoint?) -> Unit = {}

    init {
        isFocusable = true
        contentDescription = "Historical chart. Drag to sample a timestamp."
    }

    fun bind(rows: List<ComputePoint>, unit: String, start: Long, end: Long) {
        points = rows
        this.unit = unit
        this.start = start
        this.end = end.coerceAtLeast(start + 1)
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        val left = 47 * density
        val right = width - 13 * density
        val top = 14 * density
        val bottom = height - 31 * density
        if (right <= left || bottom <= top) return
        val available = points.filter { it.value != null }
        val lo = available.mapNotNull { it.low }.minOrNull() ?: 0.0
        val hi = available.mapNotNull { it.high }.maxOrNull() ?: 1.0
        val spread = (hi - lo).takeIf { it > 1e-9 } ?: max(.1, abs(hi) * .03)
        val min = lo - spread * .13
        val max = hi + spread * .13
        fun x(t: Long) = left + (t - start).toDouble().div(end - start).coerceIn(0.0, 1.0).toFloat() * (right - left)
        fun y(v: Double) = bottom - ((v - min) / (max - min)).toFloat() * (bottom - top)
        brush.strokeWidth = density
        brush.typeface = Typeface.MONOSPACE
        brush.textSize = 9 * density
        for (i in 0..4) {
            val p = i / 4f
            val line = top + (bottom - top) * p
            brush.color = ComputeColors.border
            canvas.drawLine(left, line, right, line, brush)
            if (available.isNotEmpty()) {
                brush.color = ComputeColors.muted
                val value = max - (max - min) * p
                val label = if (abs(value) >= 1000) "${computeNumber(value / 1000)}k" else computeNumber(value)
                canvas.drawText(label, 2 * density, line + 3 * density, brush)
            }
        }
        for (i in 0..4) {
            val at = left + (right - left) * i / 4f
            brush.color = ComputeColors.border
            canvas.drawLine(at, top, at, bottom, brush)
        }
        brush.color = ComputeColors.muted
        val tickFormat = if (end - start > 86_400_000) DateFormat.getDateInstance(DateFormat.SHORT)
            else DateFormat.getTimeInstance(DateFormat.SHORT)
        canvas.drawText(tickFormat.format(Date(start)), left, bottom + 19 * density, brush)
        val endLabel = tickFormat.format(Date(end))
        canvas.drawText(endLabel, right - brush.measureText(endLabel), bottom + 19 * density, brush)
        if (available.isEmpty()) {
            brush.color = ComputeColors.ink
            brush.textSize = 13 * density
            val title = "Awaiting observations"
            canvas.drawText(title, (width - brush.measureText(title)) / 2, (top + bottom) / 2, brush)
            return
        }

        // Draw gaps honestly. A long missing interval is never interpolated.
        val gap = max(125_000L, (end - start) / 45)
        val segments = mutableListOf<MutableList<ComputePoint>>()
        for (point in available) {
            val segment = segments.lastOrNull()
            if (segment == null || point.time - segment.last().time > gap) segments += mutableListOf(point)
            else segment += point
        }
        for (segment in segments) {
            val line = Path()
            for ((index, point) in segment.withIndex()) {
                val px = x(point.time)
                val py = y(requireNotNull(point.value))
                brush.color = ComputeColors.border
                canvas.drawLine(px, y(point.low ?: point.value), px, y(point.high ?: point.value), brush)
                if (index == 0) line.moveTo(px, py) else line.lineTo(px, py)
                if (segment.size == 1) {
                    brush.color = ComputeColors.accent
                    canvas.drawCircle(px, py, 3 * density, brush)
                }
            }
            if (segment.size > 1) {
                val fill = Path(line)
                fill.lineTo(x(segment.last().time), bottom)
                fill.lineTo(x(segment.first().time), bottom)
                fill.close()
                brush.shader = LinearGradient(0f, top, 0f, bottom, 0x444be7dc, 0x004be7dc, Shader.TileMode.CLAMP)
                canvas.drawPath(fill, brush)
                brush.shader = null
                brush.color = ComputeColors.accent
                brush.style = Paint.Style.STROKE
                brush.strokeWidth = 2 * density
                canvas.drawPath(line, brush)
                brush.style = Paint.Style.FILL
            }
        }
        selected?.takeIf { it.time in start..end }?.let { point ->
            brush.color = ComputeColors.blue
            val px = x(point.time)
            canvas.drawLine(px, top, px, bottom, brush)
            point.value?.let { canvas.drawCircle(px, y(it), 4 * density, brush) }
        }
    }

    override fun performClick(): Boolean = super.performClick()

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_CANCEL) {
            parent.requestDisallowInterceptTouchEvent(false)
            return false
        }
        if (event.actionMasked !in listOf(MotionEvent.ACTION_DOWN, MotionEvent.ACTION_MOVE, MotionEvent.ACTION_UP))
            return super.onTouchEvent(event)
        if (points.isEmpty()) return false
        parent.requestDisallowInterceptTouchEvent(event.actionMasked != MotionEvent.ACTION_UP)
        val at = start + ((event.x - 47 * density) / (width - 60 * density)).coerceIn(0f, 1f) * (end - start)
        selected = points.minByOrNull { abs(it.time - at.toDouble()) }
        onInspect(selected)
        selected?.let { contentDescription = "${DateFormat.getDateTimeInstance().format(Date(it.time))}: ${computeNumber(it.value)} $unit" }
        if (event.actionMasked == MotionEvent.ACTION_UP) performClick()
        invalidate()
        return true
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
