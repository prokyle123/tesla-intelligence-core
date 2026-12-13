package com.ghost.winter.phone

import android.app.Activity
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.View
import android.widget.*
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL
import java.text.DateFormat
import java.util.Date
import java.util.concurrent.Executors

class ComputeActivity : Activity() {
    override fun onPostCreate(savedInstanceState: android.os.Bundle?) {
        super.onPostCreate(savedInstanceState)
        EdgeAdaptivePanel.attach(this)
    }
    private val sampler = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    private val store by lazy { ComputeTelemetry.get(this) }
    private val prefs by lazy { EdgePreferences.get(this) }
    private lateinit var body: LinearLayout
    private lateinit var topState: TextView
    private lateinit var scroller: ScrollView
    private var active = false
    private var scheduled = false
    private var generation = 0
    private var tab = Tab.OVERVIEW
    private var nextCore = 0L
    private var range = 24 * 60 * 60_000L
    private var metric = ComputeMetric.CUMULATIVE_TIME
    private var networkMap: ComputeDiagram? = null
    private var theater: ComputeDiagram? = null
    private var chart: ComputeChart? = null
    private var backendChart: BackendHistoryView? = null
    private var cachedResearch = emptyList<ResearchEvent>()
    private var chartSummary: TextView? = null
    private var chartInspection: TextView? = null
    private var activeMeter: ProgressBar? = null
    private var jobsPanel: LinearLayout? = null
    private var jobsKey = ""
    private var batteryDial: ComputeGauge? = null
    private var cpuDial: ComputeGauge? = null
    private var coreRows: LinearLayout? = null
    private val coreLabels = mutableListOf<TextView>()
    private val coreMeters = mutableListOf<ProgressBar>()
    private val fields = mutableMapOf<String, TextView>()
    private val nav = mutableMapOf<Tab, TextView>()
    private val livePoints = ArrayDeque<ComputeSample>()
    private val sessionAt = System.currentTimeMillis()
    private var cachedSeries = emptyList<ComputePoint>()
    private var seriesKey: Pair<ComputeMetric, Long>? = null
    private var seriesAt = 0L
    private var cachedJobs = emptyList<ComputeJob>()
    private var jobsAt = 0L
    private var cachedDayPower = emptyList<ComputePoint>()
    private var dayPowerAt = 0L

    private enum class Tab(val title: String) {
        OVERVIEW("Overview"), ENERGY("Energy"), HARDWARE("Hardware"), JOBS("Jobs"),
        THEATER("Theater"), LAB("Efficiency"), CONTROLS("Controls")
    }

    private data class Dashboard(
        val sample: ComputeSample, val jobs: List<ComputeJob>, val history: List<ComputePoint>,
        val dayEnergy: Double?, val sessionEnergy: Double?, val dayPower: List<ComputePoint>,
        val manual: JSONObject?, val specReady: Boolean, val chartStart: Long, val chartEnd: Long,
        val research: List<ResearchEvent>
    )

    private val ticker = object : Runnable {
        override fun run() {
            requestSample()
            if (active) handler.postDelayed(this, 2000)
        }
    }

    private val coreIo = Executors.newSingleThreadExecutor()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = ComputeColors.background
        window.navigationBarColor = ComputeColors.background
        window.decorView.systemUiVisibility = 0
        val root = column().apply { setBackgroundColor(ComputeColors.background) }
        val heading = row().apply {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(12), dp(9), dp(14), dp(6))
            addView(action("‹") { finish() }.apply { contentDescription = "Back to Companion" },
                LinearLayout.LayoutParams(dp(43), dp(43)))
            val brand = column().apply {
                setPadding(dp(8), 0, 0, 0)
                addView(label("GHOST INTELLIGENCE", 10f, ComputeColors.accent, mono = true))
                addView(label("Compute Intelligence", 23f, ComputeColors.ink, bold = true))
            }
            addView(brand, LinearLayout.LayoutParams(0, -2, 1f))
        }
        root.addView(heading)
        topState = label("Connecting to local telemetry", 11f, ComputeColors.muted, mono = true)
        root.addView(row().apply {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(17), 0, dp(14), dp(8))
            addView(topState, LinearLayout.LayoutParams(0, -2, 1f))
            addView(action("Controls") { open(Tab.CONTROLS) }.apply { textSize = 11f },
                LinearLayout.LayoutParams(-2, dp(32)))
        })
        val tabs = row().apply { setPadding(dp(12), 0, dp(12), dp(8)) }
        for (option in Tab.entries) {
            val item = action(option.title) { open(option) }.apply { textSize = 12f }
            nav[option] = item
            tabs.addView(item, LinearLayout.LayoutParams(-2, dp(39)).apply { marginEnd = dp(5) })
        }
        root.addView(HorizontalScrollView(this).apply { isHorizontalScrollBarEnabled = false; addView(tabs) })
        body = column().apply { setPadding(dp(15), dp(7), dp(15), dp(28)) }
        scroller = ScrollView(this).apply { isFillViewport = true; addView(body) }
        root.addView(scroller, LinearLayout.LayoutParams(-1, 0, 1f))
        setContentView(root)
        open(Tab.entries.getOrElse(savedInstanceState?.getInt("tab") ?: 0) { Tab.OVERVIEW })
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putInt("tab", tab.ordinal)
        super.onSaveInstanceState(outState)
    }

    override fun onStart() {
        super.onStart()
        active = true
        networkMap?.running(true)
        theater?.running(true)
        handler.post(ticker)
    }

    override fun onStop() {
        active = false
        generation++
        handler.removeCallbacks(ticker)
        networkMap?.running(false)
        theater?.running(false)
        if (!sampler.isShutdown) sampler.execute { runCatching { store.flush() } }
        super.onStop()
    }

    override fun onDestroy() {
        sampler.shutdown()
        coreIo.shutdownNow()
        super.onDestroy()
    }

    private fun open(next: Tab) {
        if (next != tab || body.childCount == 0) {
            tab = next
            generation++
        }
        nav.forEach { (option, view) ->
            view.background = surface(if (option == tab) 0xff123f51.toInt() else ComputeColors.panel)
            view.setTextColor(if (option == tab) ComputeColors.accent else ComputeColors.muted)
            view.isSelected = option == tab
        }
        body.removeAllViews()
        fields.clear()
        networkMap = null
        theater = null
        chart = null
        backendChart = null
        chartSummary = null
        chartInspection = null
        activeMeter = null
        jobsPanel = null
        jobsKey = ""
        batteryDial = null
        cpuDial = null
        coreRows = null
        coreLabels.clear()
        coreMeters.clear()
        when (tab) {
            Tab.OVERVIEW -> overview()
            Tab.ENERGY -> energy()
            Tab.HARDWARE -> hardware()
            Tab.JOBS -> jobs()
            Tab.THEATER -> theater()
            Tab.LAB -> lab()
            Tab.CONTROLS -> controls()
        }
        scroller.scrollTo(0, 0)
        if (active) requestSample()
    }

    private fun overview() {
        val network = card("Distributed compute", "Tailnet connectivity and live worker state")
        networkMap = ComputeDiagram(this, false).also { it.running(active); network.addView(it, LinearLayout.LayoutParams(-1, dp(154))) }
        metricPair(network, "CORE", "pi", "MOBILE", "mobile")
        val capacity = card("Research queue")
        metricPair(capacity, "ACTIVE ON PHONE", "active", "PENDING ON PI", "pending")
        metricPair(capacity, "ACCEPTED ON PHONE", "accepted", "VERIFIED INFERENCES", "inferences")
        metricPair(capacity, "RECENT REPORTED SIMULATIONS", "simulations", "PI-SCORED CANDIDATES", "candidates")
        val system = card("Worker status")
        line(system, "Operating profile", "profile")
        line(system, "Current backend", "backend")
        line(system, "Health and policy", "health")
        line(system, "Worker uptime", "uptime")
        line(system, "Last phone communication", "sync")
        line(system, "Latest verified throughput", "recentThroughput")
        val dials = row()
        batteryDial = ComputeGauge(this).apply { label = "BATTERY" }
        cpuDial = ComputeGauge(this).apply { label = "APP CPU CAPACITY" }
        dials.addView(batteryDial, LinearLayout.LayoutParams(0, dp(130), 1f))
        dials.addView(cpuDial, LinearLayout.LayoutParams(0, dp(130), 1f))
        system.addView(dials)
        backendCard()
        chartCard(listOf(ComputeMetric.CUMULATIVE_TIME, ComputeMetric.CHECKPOINT_TIME, ComputeMetric.CPU_TIME, ComputeMetric.GPU_TIME, ComputeMetric.NPU_TIME,
            ComputeMetric.CONTRIBUTIONS, ComputeMetric.JOBS, ComputeMetric.INFERENCE_COUNT, ComputeMetric.TEMPERATURE, ComputeMetric.BATTERY, ComputeMetric.CPU))
    }

    private fun energy() {
        val battery = card("Battery and energy", "Net battery power. Positive values indicate charging.")
        metricPair(battery, "CHARGE", "battery", "TEMPERATURE", "temperature")
        metricPair(battery, "NET BATTERY POWER", "watts", "NET CURRENT", "current")
        line(battery, "Voltage", "voltage")
        line(battery, "Charging state", "charging")
        line(battery, "Android health / cycle count", "batteryHealth")
        line(battery, "Remaining charge counter", "capacity")
        line(battery, "Estimated runtime from fuel gauge", "runtime")
        line(battery, "Today’s sampled average / peak magnitude", "averagePeak")
        val expenditure = card("Energy accounting", "Sampled unplugged discharge. Sampling gaps and plugged-in draw are excluded.")
        metricPair(expenditure, "THIS DASHBOARD SESSION", "session", "TODAY", "day")
        line(expenditure, "Recent inferences / sampled whole-phone Wh", "efficiency")
        line(expenditure, "Simulations per Wh", "simEfficiency")
        line(expenditure, "AI energy per completed job", "workEnergy")
        chartCard(listOf(ComputeMetric.POWER, ComputeMetric.CURRENT, ComputeMetric.BATTERY, ComputeMetric.TEMPERATURE,
            ComputeMetric.ENERGY, ComputeMetric.EFFICIENCY))
    }

    private fun hardware() {
        val cpu = card("CPU and system")
        line(cpu, "Processor / ABI", "processor")
        line(cpu, "Cores / app threads", "cores")
        line(cpu, "Companion CPU", "appCpu")
        line(cpu, "CPU temperatures and system utilization", "cpuLimits")
        line(cpu, "Thermal status / governor", "thermal")
        val detail = column().apply { visibility = View.GONE }
        line(detail, "Core activity and clock rates", "clockSource")
        coreRows = column().also { detail.addView(it) }
        cpu.addView(action("Expand CPU core details") {
            detail.visibility = if (detail.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        })
        cpu.addView(detail)
        val gpu = card("GPU compute")
        line(gpu, "OpenGL renderer", "gpu")
        line(gpu, "Compute API", "gpuApi")
        line(gpu, "GPU clock", "gpuClock")
        line(gpu, "GPU utilization, temperature and memory", "gpuLimits")
        line(gpu, "Selected GPU jobs in local history", "gpuJobs")
        line(gpu, "Most recent qualification", "gpuEvidence")
        line(gpu, "GPU / CPU end-to-end speed ratio", "gpuEffect")
        val ai = card("AI acceleration")
        line(ai, "Detected runtime devices", "nnapi")
        line(ai, "Verified accelerator qualification", "htp")
        line(ai, "Active inference backend", "activeInference")
        line(ai, "Accepted replay jobs / ARM CPU", "replayBackends")
        line(ai, "Latest replay · effective per-row latency", "inferLatency")
        val resources = card("System resources")
        line(resources, "RAM available / total", "ram")
        line(resources, "Companion PSS / memory pressure", "pss")
        line(resources, "Internal storage free / total", "disk")
        line(resources, "Network / latest Core request", "network")
        line(resources, "App UID bytes sent / received", "networkBytes")
        line(resources, "EDGE payload / cellular", "edgeBytes")
        line(resources, "Android / uptime", "android")
        chartCard(listOf(ComputeMetric.CPU, ComputeMetric.MEMORY, ComputeMetric.PSS, ComputeMetric.STORAGE,
            ComputeMetric.LATENCY, ComputeMetric.GPU_LATENCY, ComputeMetric.CPU_TIME, ComputeMetric.GPU_TIME, ComputeMetric.NPU_TIME, ComputeMetric.INFERENCES, ComputeMetric.TRAINING))
    }

    private fun jobs() {
        val current = card("Current assignment")
        line(current, "Research category", "work")
        line(current, "Job ID", "jobId")
        line(current, "Assigned backend / phase", "jobBackend")
        line(current, "Elapsed / compute", "elapsed")
        line(current, "Progress and ETA", "progress")
        activeMeter = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).also {
            it.max = 100; it.progressTintList = ColorStateList.valueOf(ComputeColors.accent)
            current.addView(it, LinearLayout.LayoutParams(-1, dp(8)))
        }
        val counts = card("Job outcomes")
        line(counts, "Pending / accepted", "queue")
        line(counts, "Pi fleet failed / cancelled", "fleetFailures")
        line(counts, "Local rejected / compute errors (recent receipts)", "jobErrors")
        line(counts, "Cumulative research contributions", "contributions")
        backendCard()
        chartCard(listOf(ComputeMetric.JOBS, ComputeMetric.CPU_JOBS, ComputeMetric.GPU_JOBS, ComputeMetric.NPU_JOBS, ComputeMetric.CHECKPOINT_TIME, ComputeMetric.CPU_TIME, ComputeMetric.GPU_TIME, ComputeMetric.NPU_TIME, ComputeMetric.SIMULATIONS,
            ComputeMetric.CUMULATIVE_TIME, ComputeMetric.CONTRIBUTIONS, ComputeMetric.SUCCESS, ComputeMetric.JOB_TIME, ComputeMetric.TRAINING, ComputeMetric.INFERENCE_COUNT, ComputeMetric.INFERENCES))
        jobsPanel = card("Persistent research history", "Tap a receipt for its model, cohort and duration.")
    }

    private fun theater() {
        val panel = card("Live Intelligence Theater", "Illustrative network topology · worker phase, not a processor utilization trace")
        theater = ComputeDiagram(this, true).also { it.running(active); panel.addView(it, LinearLayout.LayoutParams(-1, dp(240))) }
        metricPair(panel, "CPU", "theaterCpu", "GPU", "theaterGpu")
        line(panel, "Dedicated accelerator", "theaterAi")
        line(panel, "Current research activity", "work")
        line(panel, "Connection / latest submission", "sync")
        jobsPanel = card("Research events", "Verified receipts and device-observed outcomes")
    }

    private fun lab() {
        val head = card("Backend efficiency", "Compare the same 1,024-row thermal model batch. A backend result must pass CPU parity.")
        line(head, "Latest observed CPU batch", "benchCpu")
        line(head, "Latest verified GPU batch", "benchGpu")
        line(head, "GPU numerical disagreement", "benchGap")
        line(head, "Dedicated accelerator", "htp")
        line(head, "Workload-specific energy", "workEnergy")
        val manual = card("Controlled benchmark", "Runs three parity-checked batches through the existing worker when idle and safe.")
        line(manual, "Benchmark status", "manual")
        line(manual, "First / last batch and battery temperature", "manualDetails")
        manual.addView(action("Queue controlled benchmark") {
            prefs.edit().putBoolean("benchmarkRequested", true).apply()
            EdgeService.configure(this)
            showMessage(if (EdgePreferences.active(this)) "Benchmark queued for the idle worker" else "Enable and resume mobile research to run it")
            requestSample()
        })
        chartCard(listOf(ComputeMetric.GPU_LATENCY, ComputeMetric.INFERENCES, ComputeMetric.TRAINING, ComputeMetric.EFFICIENCY))
    }

    private fun controls() {
        val settings = card("Operating profile", "Profiles share the existing battery and thermal governor.")
        val current = ComputeProfile.from(this)
        for (profile in ComputeProfile.entries) {
            val detail = when (profile) {
                ComputeProfile.STANDBY -> "Keep status connected and stop new assignments"
                ComputeProfile.ECO -> "Prefer small CPU replays"
                ComputeProfile.BALANCED -> "Limit high-power batches"
                ComputeProfile.PERFORMANCE -> "Use the governor’s available throughput"
                ComputeProfile.MAXIMUM -> "Use larger batches when full-speed policy allows"
            }
            settings.addView(action("${if (profile == current) "✓  " else ""}${profile.title}  ·  $detail") {
                prefs.edit().putString("computeProfile", profile.name).putBoolean("finishThenStandby", false).apply()
                EdgeService.configure(this)
                open(Tab.CONTROLS)
            }.apply { gravity = Gravity.CENTER_VERTICAL; textSize = 13f })
            settings.addView(space(5))
        }
        settings.addView(action("Use existing companion mode") {
            prefs.edit().remove("computeProfile").putBoolean("finishThenStandby", false).apply()
            EdgeService.configure(this)
            open(Tab.CONTROLS)
        }.apply { gravity = Gravity.CENTER_VERTICAL })
        val actions = card("Research controls")
        switch(actions, "Enable mobile research", "enabled", true)
        switch(actions, "Pause computation", "paused", true)
        switch(actions, "Charging-only computation", "computeChargingOnly")
        switch(actions, "Allow cellular research", "cellular")
        switch(actions, "Conservative thermal margin", "thermalReserve")
        actions.addView(action("Finish current job and enter standby") {
            prefs.edit().putBoolean("finishThenStandby", true).apply()
            EdgeService.configure(this)
            showMessage("Standby requested after the current assignment")
        })
        actions.addView(space(7))
        actions.addView(label("Minimum unplugged reserve", 13f, ComputeColors.muted))
        val limits = listOf(25, 30, 35, 40, 50, 60, 70, 80)
        choices(actions, limits.map { "$it%" }, limits.indexOf(prefs.getInt("minimum", 25)).coerceAtLeast(0)) {
            prefs.edit().putInt("minimum", limits[it]).apply()
        }
        actions.addView(label("Concurrency · one checkpointed job per phone", 13f, ComputeColors.muted))
        actions.addView(label("Android thermal protection always applies. Conservative mode derates 2°F earlier.", 12f, ComputeColors.muted))
        line(actions, "Current policy", "health")
        val alerts = card("Research intelligence alerts", "Private Pi governance and research evidence; separate from vehicle alerts.")
        fun alertSwitch(title: String, checked: Boolean, update: (Boolean) -> Unit) {
            alerts.addView(Switch(this).apply {
                text=title; setTextColor(ComputeColors.ink); thumbTintList=ColorStateList.valueOf(ComputeColors.accent)
                isChecked=checked; setOnCheckedChangeListener { _, value -> update(value) }
            }, LinearLayout.LayoutParams(-1,dp(46)))
        }
        alertSwitch("Enable research notifications", ResearchAlerts.enabled(this)) { ResearchAlerts.setEnabled(this,it) }
        for (category in ResearchAlerts.categories) {
            alertSwitch(category.title,ResearchAlerts.enabled(this,category)) { ResearchAlerts.setEnabled(this,category,it) }
        }
        alerts.addView(action("Research alert history") {
            android.app.AlertDialog.Builder(this).setTitle("Research alert history")
                .setMessage(ResearchAlerts.history(this)).setPositiveButton("Close",null).show()
        })
        alerts.addView(action("Android notification settings") {
            startActivity(android.content.Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE,packageName))
        })
        alerts.addView(action("Refresh research alerts") { ResearchAlertWorker.request(this); showMessage("Research alert refresh requested") })
    }

    private fun backendCard() {
        val group=card("Accepted research by processor", "Receipt-time event bars · shared scale · selected backend, not hardware utilization")
        backendChart=BackendHistoryView(this).also { group.addView(it,LinearLayout.LayoutParams(-1,dp(252))) }
        group.addView(label("Time = recorded job compute elapsed, including supporting host work. * Partial timing; hollow markers = missing timing. Benchmarks are not counted as accepted research. Change range below.",11f,ComputeColors.muted))
    }

    private fun chartCard(metrics: List<ComputeMetric>) {
        val group = card("Research & telemetry history", "Measured observations only · select metric and time range")
        if (metric !in metrics) metric = metrics.first()
        choices(group, metrics.map { it.title }, metrics.indexOf(metric)) { option ->
            if (metric != metrics[option]) { metric = metrics[option]; generation++; requestSample() }
        }
        val ranges = listOf("5m", "15m", "1h", "6h", "24h", "7d", "30d")
        val periods = listOf(5L, 15, 60, 360, 1440, 10080, 43200).map { it * 60_000 }
        val strip = row()
        val buttons=mutableListOf<TextView>()
        fun markRange() { buttons.forEachIndexed { index, button ->
            button.setTextColor(if(range==periods[index]) ComputeColors.accent else ComputeColors.muted)
            button.background=surface(if(range==periods[index]) 0xff123f51.toInt() else ComputeColors.secondary)
        } }
        for ((i, name) in ranges.withIndex()) {
            val button=action(name) { range=periods[i]; generation++; markRange(); chartInspection?.text="Drag to inspect a sample"; requestSample() }
                .apply { textSize=11f; setPadding(0,0,0,0) }
            buttons.add(button); strip.addView(button,LinearLayout.LayoutParams(0,dp(35),1f).apply { marginEnd=dp(3) })
        }
        markRange()
        group.addView(strip)
        group.addView(label("Job and inference count trends use accepted receipts. Inference throughput requires measured replay timing; zero recorded is not a hardware utilization reading.",11f,ComputeColors.muted))
        chartSummary = label("Awaiting observations", 11f, ComputeColors.muted, mono = true)
        group.addView(chartSummary)
        chart = ComputeChart(this).apply {
            onInspect = {
                chartInspection?.text = it?.let { point ->
                    "${DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.MEDIUM).format(Date(point.time))} · ${preciseNumber(point.value)} ${metric.unit}"
                } ?: "No observation"
            }
        }
        group.addView(chart, LinearLayout.LayoutParams(-1, dp(230)))
        chartInspection = label("Drag to inspect a sample", 12f, ComputeColors.muted)
        group.addView(chartInspection)
    }

    private fun requestSample() {
        if (!active) return
        if (SystemClock.elapsedRealtime() >= nextCore) {
            nextCore = SystemClock.elapsedRealtime() + 20_000
            coreIo.execute { runCatching { readCore() } }
        }
        if (scheduled) return
        scheduled = true
        val rev = generation
        val selected = metric
        val window = range
        val loadHardware = tab == Tab.HARDWARE
        sampler.execute {
            val data = runCatching {
                if (loadHardware) { EdgeInference.graphics; EdgeNnapi.devices }
                val s = store.sample(loadHardware)
                val start = s.time - window
                if (livePoints.lastOrNull()?.time != s.time) livePoints.addLast(s)
                while (livePoints.size > 150) livePoints.removeFirst()
                importLegacyAndCore()
                if (seriesKey != (selected to window) || s.time - seriesAt >= (if (window > 86_400_000) 30_000 else 10_000)) {
                    cachedSeries = store.points(selected, start, s.time)
                    cachedResearch = store.researchEvents(start, s.time)
                    seriesKey = selected to window
                    seriesAt = s.time
                }
                val eventSeries = selected.chartStyle() != ChartStyle.SIGNAL
                val chartEnd = if (eventSeries) seriesAt else s.time
                val chartStart = chartEnd - window
                var observations = cachedSeries.filter { it.time >= chartStart }
                if (!eventSeries && window <= 900_000) {
                    val tail = livePoints.filter { it.time >= start && it.time > (observations.lastOrNull()?.time ?: 0) }
                    observations = observations + tail.mapNotNull { point ->
                        val number = when (selected) {
                            ComputeMetric.BATTERY -> point.power.percent.takeIf { it >= 0 }?.toDouble()
                            ComputeMetric.TEMPERATURE -> point.power.fahrenheit
                            ComputeMetric.POWER -> point.netWatts
                            ComputeMetric.CURRENT -> point.milliamps
                            ComputeMetric.CPU -> point.cpuPercent
                            ComputeMetric.MEMORY -> point.availableMiB.toDouble()
                            else -> null
                        }
                        number?.let { ComputePoint(point.time, it) }
                    }
                }
                if (s.time - jobsAt >= 10_000) {
                    cachedJobs = store.jobs(s.time - 31L * 86_400_000, 250)
                    jobsAt = s.time
                }
                if (s.time - dayPowerAt >= 30_000) {
                    cachedDayPower = store.points(ComputeMetric.POWER, store.midnight(), s.time)
                    dayPowerAt = s.time
                }
                Dashboard(s, cachedJobs, observations, store.energy(store.midnight()),
                    store.energy(sessionAt), cachedDayPower,
                    store.getRecord("manual-benchmark"), store.getRecord("benchmark-spec") != null, chartStart, chartEnd,
                    cachedResearch.filter { it.at in chartStart..chartEnd })
            }.getOrNull()
            handler.post {
                scheduled = false
                if (active && rev == generation && data != null) render(data)
                else if (active && rev != generation) requestSample()
                else if (active && data == null) topState.text = "Local telemetry temporarily unavailable"
            }
        }
    }

    private var importedLegacy = false
    private var importedCore = 0L

    private fun importLegacyAndCore() {
        val recent = JSONArray(prefs.getString("history", "[]"))
        if (!importedLegacy) {
            for (i in 0 until recent.length()) store.record(recent.getJSONObject(i))
            importedLegacy = true
        }
        val seen = store.labStatusSeen
        if (seen == importedCore) return
        val worker = recent.optJSONObject(0)?.optString("worker").orEmpty()
        val remote = store.labState?.optJSONArray("results")
        if (worker.isNotBlank() && remote != null) for (i in 0 until remote.length()) {
            val entry = remote.optJSONObject(i) ?: continue
            if (entry.optString("worker") == worker) store.record(entry)
        }
        importedCore = seen
    }

    private fun readCore() {
        val route = edgeNetwork(this) ?: return
        if (route.metered && !prefs.getBoolean("cellular", false)) return
        val connection = route.route.openConnection(URL("${route.base}/api/edge/v1/status"), Proxy.NO_PROXY) as HttpURLConnection
        try {
            connection.connectTimeout = 2500
            connection.readTimeout = 3500
            connection.instanceFollowRedirects = false
            val start = SystemClock.elapsedRealtime()
            if (connection.responseCode != 200) return
            val buffer = ByteArray(4096)
            val payload = java.io.ByteArrayOutputStream()
            connection.inputStream.use { input ->
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    if (payload.size() + n > 192 * 1024) return
                    payload.write(buffer, 0, n)
                }
            }
            store.labState = JSONObject(payload.toString(Charsets.UTF_8.name()))
            store.labLatency = (SystemClock.elapsedRealtime() - start).toDouble()
            store.labSeen = System.currentTimeMillis()
            store.labStatusSeen = store.labSeen
        } finally {
            connection.disconnect()
        }
    }

    private fun render(d: Dashboard) {
        val s = d.sample
        val work = store.work
        val idle = work?.phase != "Computing"
        val coreFresh = store.labState != null && s.time - store.labStatusSeen in 0..70_000
        val login = prefs.getLong("lastSync", 0)
        val mobileFresh = login > 0 && s.time - login in 0..120_000 && EdgePreferences.active(this)
        val remote = store.labState
        val counts = remote?.optJSONObject("counts")
        val titan = remote?.optJSONObject("desktop")
        val titanFresh = coreFresh && titan?.optBoolean("stale", true) == false
        val model = Build.MODEL
        val profile = ComputeProfile.from(this)?.title ?: prefs.getString("mode", "Automatic").orEmpty()
        val reason = if (!prefs.getBoolean("enabled", false)) "Disabled" else if (prefs.getBoolean("paused", false)) "Paused"
            else prefs.getString("reason", "Awaiting worker telemetry").orEmpty()
        topState.text = "$model  /  ${if (coreFresh) "CORE ONLINE" else "CORE UNCONFIRMED"}  /  ${if (idle) "IDLE" else "ACTIVE"}"
        val sending = work?.phase == "Submitting"
        networkMap?.bind(coreFresh, titanFresh, mobileFresh, !idle, sending, model)
        theater?.bind(coreFresh, titanFresh, mobileFresh, !idle, sending, model)
        fun number(key: String, value: Double?, unit: String = "", digits: Int = 1) {
            set(key, if (value == null || !value.isFinite()) "Unavailable" else "${computeNumber(value, digits)}$unit")
        }
        val accepted = d.jobs.filter { it.state == "Accepted" }
        val lastReplay = accepted.firstOrNull { it.data.optInt("inferences") > 0 }?.data
        val lastTrain = accepted.firstOrNull { it.data.optString("kind") == "train" && it.data.optInt("steps") > 0 }?.data
        val bench = accepted.firstNotNullOfOrNull { it.data.optJSONObject("device_benchmark") }
        val jobCount = prefs.getInt("jobs", 0)
        val inferenceCount = prefs.getInt("inferences", 0)
        val candidates = prefs.getInt("candidates", 0)
        val historicalSimulations = accepted.filter { it.data.has("simulations") }
        val pending = if (coreFresh && counts != null && counts.has("queued")) counts.optInt("queued").toString() else "Unreported"
        set("pi", if (coreFresh) "Reachable" else "Unconfirmed")
        set("mobile", if (mobileFresh) "Connected" else reason)
        set("profile", profile)
        set("backend", if (idle) "${work?.phase ?: "Idle"} · last ${prefs.getString("backend", "unavailable")}" else work?.backend.orEmpty())
        set("health", "$reason · ${thermal(s.power.systemThermal)}")
        set("uptime", store.workerStarted?.let { duration(SystemClock.elapsedRealtime() - it) } ?: "Worker inactive")
        set("sync", date(login))
        set("active", if (work == null) "0" else "1")
        set("pending", pending)
        set("accepted", "$jobCount")
        set("inferences", "$inferenceCount")
        set("candidates", "$candidates")
        set("simulations", historicalSimulations.takeIf { it.isNotEmpty() }?.sumOf { it.data.optInt("simulations") }?.toString() ?: "Unreported")
        val stepsRate = lastTrain?.takeIf { it.optLong("compute_ns") > 0 }?.let { it.optInt("steps") * 1e9 / it.optLong("compute_ns") }
        val inferRate = lastReplay?.takeIf { it.optLong("compute_ns") > 0 }?.let { it.optInt("inferences") * 1e9 / it.optLong("compute_ns") }
        set("recentThroughput", "${computeNumber(stepsRate, 0)} steps/s · ${computeNumber(inferRate, 0)} inferences/s")
        val battery = s.power.percent.takeIf { it in 0..100 }
        batteryDial?.bind(battery?.div(100f), battery?.let { "$it%" } ?: "—")
        cpuDial?.bind(s.cpuPercent?.div(maxOf(1,s.cpuClocks.size) * 100)?.toFloat(), s.cpuPercent?.div(maxOf(1,s.cpuClocks.size))?.let { "${computeNumber(it, 0)}%" } ?: "—")
        number("battery", battery?.toDouble(), "%", 0)
        number("temperature", s.power.fahrenheit, "°F")
        number("watts", s.netWatts, " W", 2)
        number("current", s.milliamps, " mA", 0)
        number("voltage", s.volts, " V", 3)
        set("charging", s.chargeStatus)
        set("batteryHealth", "${s.health} · ${s.cycleCount?.let { "$it cycles" } ?: "cycles unavailable"}")
        number("capacity", s.remainingMah, " mAh remaining", 0)
        val runtime = if (!s.power.plugged && (s.averageMa ?: 0.0) < -25) s.remainingMah?.div(-(s.averageMa ?: -1.0)) else null
        set("runtime", runtime?.let { "${computeNumber(it)} hours · current discharge trend" } ?: "Awaiting stable discharge")
        val powers = d.dayPower.mapNotNull { it.value }
        set("averagePeak", if (powers.isEmpty()) "Awaiting observations" else "${computeNumber(powers.average(), 2)} W net avg  /  ${computeNumber(d.dayPower.flatMap { listOfNotNull(it.low, it.high) }.maxOf { kotlin.math.abs(it) }, 2)} W peak")
        val dayInferences = accepted.filter { it.at >= store.midnight() }.sumOf { it.data.optInt("inferences") }
        number("session", d.sessionEnergy, " Wh", 4)
        number("day", d.dayEnergy, " Wh", 4)
        set("efficiency", d.dayEnergy?.takeIf { it > 0.0 }?.let { "${computeNumber(dayInferences / it, 0)} inferences/Wh · whole phone, sampled today" } ?: "Awaiting unplugged energy data")
        val daySimulations = historicalSimulations.filter { it.at >= store.midnight() }
        val sampledEnergy = d.dayEnergy
        set("simEfficiency", if (sampledEnergy != null && sampledEnergy > 0 && daySimulations.isNotEmpty())
            "${computeNumber(daySimulations.sumOf { it.data.optInt("simulations") } / sampledEnergy, 0)} simulations/Wh · whole phone, sampled today"
        else "Awaiting simulation and energy observations")
        set("workEnergy", "Unavailable · battery gauge cannot isolate the compute workload")
        if (tab == Tab.HARDWARE) renderHardware(s, profile, accepted, bench, work)
        set("work", work?.category ?: (if (idle) "No active work" else reason))
        set("jobId", work?.id ?: "Waiting for assignment")
        set("jobBackend", work?.let { "${it.backend} · ${it.phase}" } ?: "Idle")
        set("elapsed", work?.let { "${duration(s.time - it.started)} elapsed · ${computeNumber(it.computeNs / 1e6)} ms compute" } ?: "Awaiting assignment")
        val estimate = work?.takeIf { it.steps > 0 && it.total > it.steps && it.computeNs > 0 }
            ?.let { (it.computeNs.toDouble() / it.steps * (it.total - it.steps) / 1e6).toLong() }
        set("progress", work?.let {
            if (it.category.startsWith("study")) "${it.steps}/${it.total} family fits"
            else if (it.total > 0) "${it.steps}/${it.total} steps · ${estimate?.let { ms -> "${ms} ms compute remaining" } ?: "ETA unavailable"}"
            else it.phase
        } ?: "Awaiting work")
        activeMeter?.progress = work?.takeIf { it.total > 0 }?.let { it.steps * 100 / it.total } ?: 0
        set("queue", "$pending pending · $jobCount accepted")
        set("fleetFailures", if (coreFresh && counts != null) "${counts.optInt("failed")} failed · ${counts.optInt("cancelled")} cancelled" else "Awaiting Core status")
        set("jobErrors", "${d.jobs.count { it.state == "Rejected" }} rejected · ${d.jobs.count { it.state == "Local error" }} compute errors in local history")
        set("contributions", "$candidates candidates · $inferenceCount verified inferences")
        set("theaterCpu", if (!idle && work?.backend == "ARM CPU") "Computing" else "Idle")
        set("theaterGpu", if (EdgeInference.gpuDispatching) "Dispatch active" else "No active dispatch")
        set("theaterAi", "HTP qualification is separate from accepted research. Automatic dispatch currently uses CPU/GPU policy.")
        set("htp", htp())
        val batchRows = bench?.optInt("rows") ?: 0
        set("benchCpu", bench?.optLong("cpu_ns")?.takeIf { it > 0 }?.let { "${computeNumber(it / 1e6, 2)} ms · ${computeNumber(batchRows * 1e9 / it, 0)}/s" } ?: "Awaiting benchmark")
        set("benchGpu", bench?.optLong("gpu_ns")?.takeIf { it > 0 }?.let { "${computeNumber(it / 1e6, 2)} ms dispatch/readback · ${computeNumber(batchRows * 1e9 / it, 0)}/s" } ?: "Awaiting verified GPU run")
        number("benchGap", bench?.optDouble("gpu_gap_f"), "°F", 6)
        set("manual", when {
            prefs.getBoolean("benchmarkRequested", false) -> "Queued · waits for idle and eligible policy"
            d.manual != null -> d.manual.optString("message")
            d.specReady -> "Ready with the most recent validated replay"
            else -> "Awaiting a verified replay on this installation"
        })
        val batches = d.manual?.optJSONArray("batches")
        set("manualDetails", if (batches == null || batches.length() == 0) "Awaiting measurements" else {
            val first = batches.getJSONObject(0)
            val last = batches.getJSONObject(batches.length() - 1)
            "CPU ${computeNumber(first.optDouble("cpu_ns") / 1e6, 2)} → ${computeNumber(last.optDouble("cpu_ns") / 1e6, 2)} ms · ${computeNumber(d.manual.optDouble("startF"))} → ${computeNumber(d.manual.optDouble("endF"))}°F"
        })
        backendChart?.bind(d.research,d.chartStart,d.chartEnd)
        chart?.bind(d.history, metric, d.chartStart, d.chartEnd)
        val observations = d.history.mapNotNull { it.value?.takeIf(Double::isFinite) }
        chartSummary?.text = when {
            observations.isEmpty() -> if(metric.chartStyle()==ChartStyle.BARS) "No recorded values in selected interval" else "Awaiting observations"
            metric.chartStyle()==ChartStyle.STEP -> "RECORDED TOTAL ${preciseNumber(observations.last())} ${metric.unit} · selected interval"
            metric in setOf(ComputeMetric.CPU_TIME,ComputeMetric.GPU_TIME,ComputeMetric.NPU_TIME,ComputeMetric.CHECKPOINT_TIME,
                ComputeMetric.JOBS,ComputeMetric.CPU_JOBS,ComputeMetric.GPU_JOBS,ComputeMetric.NPU_JOBS,ComputeMetric.SIMULATIONS,ComputeMetric.INFERENCE_COUNT) ->
                "RECORDED SUM ${preciseNumber(observations.sum())} ${metric.unit} · ${observations.size} populated buckets"
            else -> "MIN ${preciseNumber(d.history.mapNotNull { it.low }.minOrNull())} · MAX ${preciseNumber(d.history.mapNotNull { it.high }.maxOrNull())} ${metric.unit}"
        }
        renderJobs(d.jobs.take(if (tab == Tab.JOBS) 24 else 16))
    }

    private fun renderHardware(s: ComputeSample, profile: String, accepted: List<ComputeJob>, bench: JSONObject?, work: ComputeWork?) {
        val graphics = EdgeInference.graphics
        val soc = if (Build.VERSION.SDK_INT >= 31) "${Build.SOC_MANUFACTURER} ${Build.SOC_MODEL}" else Build.HARDWARE
        set("processor", "$soc · ${Build.SUPPORTED_ABIS.firstOrNull().orEmpty()}")
        set("cores", "${s.cpuClocks.size} cores · ${s.threads ?: "unavailable"} app threads")
        set("appCpu", "${computeNumber(s.cpuPercent)}% of one core")
        set("cpuLimits", listOf(
            s.systemCpu?.let { "${computeNumber(it)}% system CPU" } ?: "System CPU · Android restricted",
            s.cpuF?.let { "${computeNumber(it)}°F CPU" } ?: "CPU temperature · Android restricted"
        ).joinToString(" · "))
        set("thermal", "${thermal(s.power.systemThermal)} · $profile")
        renderCores(s)
        set("gpu", graphics?.first ?: "Unavailable")
        set("gpuApi", graphics?.second ?: "OpenGL context unavailable")
        set("gpuClock", s.gpuClockMhz?.let { "${computeNumber(it, 0)} MHz" } ?: "Android restricted")
        set("gpuLimits", "${s.gpuF?.let { "${computeNumber(it)}°F" } ?: "Temperature restricted"} · utilization and device memory restricted")
        set("gpuJobs", "${accepted.count { ResearchBackend.from(it.data.optString("backend")) == ResearchBackend.GPU }} GPU jobs · recent local receipts")
        set("gpuEvidence", bench?.let { "${it.optString("gpu", "unreported")} · ${computeNumber(it.optDouble("gpu_ns") / 1e6, 2)} ms" } ?: "Awaiting evidence")
        set("gpuEffect", bench?.takeIf { it.optLong("gpu_total_ns") > 0 && it.optLong("cpu_ns") > 0 }?.let {
            "${computeNumber(it.optLong("cpu_ns").toDouble() / it.optLong("gpu_total_ns"), 2)}× · measured batch including setup"
        } ?: "Awaiting paired end-to-end timings")
        set("nnapi", EdgeNnapi.devices)
        set("activeInference", work?.takeIf { it.category.startsWith("replay") }?.backend ?: "Idle")
        val replay = accepted.filter { it.data.optInt("inferences") > 0 }
        set("replayBackends", "${replay.size} replay jobs · ${replay.count { it.data.optString("backend") == "ARM CPU" }} ARM CPU")
        set("inferLatency", replay.firstOrNull()?.data?.takeIf { it.optLong("compute_ns") > 0 }?.let {
            "${computeNumber(it.optLong("compute_ns") / 1e6 / it.optInt("inferences"), 3)} ms/row · whole replay"
        } ?: "Awaiting observed replay")
        set("ram", "${s.availableMiB} / ${s.ramMiB} MiB")
        set("pss", "${s.pssMiB} MiB · ${if (s.power.lowMemory) "Low memory" else "Normal"}")
        set("disk", "${computeNumber(s.availableGiB)} / ${computeNumber(s.storageGiB)} GiB")
        set("network", "${s.network} · ${if (s.time - store.labSeen in 0..70_000) "${computeNumber(store.labLatency, 0)} ms" else "latency unavailable"}")
        set("networkBytes", "${s.tx?.let(::bytes) ?: "Unavailable"} TX / ${s.rx?.let(::bytes) ?: "Unavailable"} RX")
        set("edgeBytes", "${bytes(prefs.getLong("bytes", 0))} total · ${bytes(prefs.getLong("cellularBytes", 0))} cellular")
        set("android", "Android ${Build.VERSION.RELEASE} · API ${Build.VERSION.SDK_INT} · ${duration(s.monotonic)}")
    }

    private fun renderCores(sample: ComputeSample) {
        val host = coreRows ?: return
        val measured = sample.coreActivity.any { it != null }
        val clockAvailable = sample.cpuClocks.any { it != null }
        set("clockSource", when {
            measured -> "Measured per-core busy time"
            clockAvailable -> "Clock frequency relative to each core’s maximum. Utilization is Android restricted."
            else -> "Per-core clocks and utilization are Android restricted"
        })
        host.visibility = if (measured || clockAvailable) View.VISIBLE else View.GONE
        if (!measured && !clockAvailable) return
        if (coreLabels.size != sample.cpuClocks.size) {
            host.removeAllViews()
            coreLabels.clear()
            coreMeters.clear()
            sample.cpuClocks.indices.forEach {
                host.addView(label("", 11f, ComputeColors.muted, mono = true).also(coreLabels::add))
                host.addView(ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
                    max = 1000
                    progressTintList = ColorStateList.valueOf(ComputeColors.blue)
                }.also(coreMeters::add), LinearLayout.LayoutParams(-1, dp(8)).apply { bottomMargin = dp(4) })
            }
        }
        sample.cpuClocks.forEachIndexed { i, clock ->
            val utilization = sample.coreActivity[i]
            val peak = sample.cpuMax[i]
            val fraction = utilization?.div(100) ?: if (clock != null && peak != null && peak > 0) clock / peak else null
            coreLabels[i].text = "CPU $i   ${clock?.let { "${computeNumber(it, 0)} MHz" } ?: "Clock unavailable"}" +
                (utilization?.let { "   ${computeNumber(it, 0)}% busy" }.orEmpty())
            coreMeters[i].visibility = if (fraction == null) View.INVISIBLE else View.VISIBLE
            coreMeters[i].setProgress(((fraction ?: 0.0) * 1000).toInt().coerceIn(0, 1000), true)
        }
    }

    private fun renderJobs(items: List<ComputeJob>) {
        val host = jobsPanel ?: return
        val key = items.joinToString { it.id }
        if (key == jobsKey && host.childCount > 2) return
        jobsKey = key
        while (host.childCount > 2) host.removeViewAt(host.childCount - 1)
        if (items.isEmpty()) {
            host.addView(label("Awaiting recorded worker events", 13f, ComputeColors.muted))
            return
        }
        items.forEach { event ->
            val data = event.data
            val title = "${event.state} · ${data.optString("scope")} ${data.optString("horizon")} ${data.optString("kind")}".trim()
            val detail = label("${date(event.at)}\n${data.optString("backend", "Backend unavailable")} · ${data.optString("validation", event.state)}" +
                "\nModel ${data.optString("model", "Unavailable")}\nDataset ${data.optString("dataset", "Unavailable")}" +
                "\n${data.optInt("steps")} ${if (data.optString("kind") == "study") "family fits" else "gradient steps"} · ${data.optInt("inferences")} inferences" +
                "\n${preciseNumber(data.optLong("compute_ns",-1).takeIf { it>0 }?.div(1e6) ?: data.optDouble("duration_ms").takeIf { it.isFinite() && it>0 })} ms recorded job elapsed · ${data.optString("decision")}" +
                "\nJob ${data.optString("job")}", 12f, ComputeColors.muted, mono = true).apply { visibility = View.GONE }
            host.addView(action(title) {
                detail.visibility = if (detail.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            }.apply { gravity = Gravity.CENTER_VERTICAL })
            host.addView(detail)
            host.addView(space(5))
        }
    }

    private fun card(title: String, subtitle: String? = null): LinearLayout {
        val result = column().apply {
            background = surface(ComputeColors.panel)
            setPadding(dp(14), dp(13), dp(14), dp(13))
            addView(label(title, 16f, ComputeColors.ink, bold = true))
            if (subtitle != null) addView(label(subtitle, 12f, ComputeColors.muted))
        }
        body.addView(result, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(10) })
        return result
    }

    private fun line(container: LinearLayout, key: String, id: String) {
        val segment = column().apply { setPadding(0, dp(5), 0, dp(5)) }
        segment.addView(label(key, 11f, ComputeColors.muted))
        segment.addView(label("Awaiting data", 14f, ComputeColors.ink).also { fields[id] = it })
        container.addView(segment)
    }

    private fun metricPair(container: LinearLayout, one: String, a: String, two: String, b: String) {
        val pair = row()
        for ((name, id) in listOf(one to a, two to b)) {
            val cell = column().apply {
                setPadding(dp(8), dp(7), dp(8), dp(7))
                background = surface(ComputeColors.secondary)
                addView(label(name, 10f, ComputeColors.muted, mono = true))
                addView(label("—", 19f, ComputeColors.accent, bold = true).also { fields[id] = it })
            }
            pair.addView(cell, LinearLayout.LayoutParams(0, -2, 1f).apply { marginEnd = if (id == a) dp(6) else 0 })
        }
        container.addView(pair, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(6) })
    }

    private fun choices(parent: LinearLayout, values: List<String>, initial: Int, set: (Int) -> Unit) {
        parent.addView(Spinner(this).apply {
            adapter = object : ArrayAdapter<String>(this@ComputeActivity, android.R.layout.simple_spinner_dropdown_item, values) {
                override fun getView(position: Int, convertView: View?, parent: android.view.ViewGroup): View =
                    (super.getView(position, convertView, parent) as TextView).apply { setTextColor(ComputeColors.ink); textSize = 13f }
            }
            backgroundTintList = ColorStateList.valueOf(ComputeColors.muted)
            contentDescription = "Select measurement"
            setSelection(initial)
            onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onNothingSelected(parent: AdapterView<*>?) = Unit
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) = set(position)
            }
        }, LinearLayout.LayoutParams(-1, dp(42)))
    }

    private fun switch(parent: LinearLayout, title: String, key: String, service: Boolean = false) {
        parent.addView(Switch(this).apply {
            text = title
            setTextColor(ComputeColors.ink)
            thumbTintList = ColorStateList.valueOf(ComputeColors.accent)
            isChecked = prefs.getBoolean(key, false)
            setOnCheckedChangeListener { _, value ->
                prefs.edit().putBoolean(key, value).apply()
                if (service) EdgeService.configure(this@ComputeActivity)
                requestSample()
            }
        }, LinearLayout.LayoutParams(-1, dp(46)))
    }

    private fun label(value: String, size: Float, color: Int, bold: Boolean = false, mono: Boolean = false) =
        TextView(this).apply {
            text = value; textSize = size; setTextColor(color); includeFontPadding = true
            typeface = if (mono) Typeface.MONOSPACE else Typeface.create("sans-serif", if (bold) Typeface.BOLD else Typeface.NORMAL)
        }
    private fun action(value: String, click: () -> Unit): TextView = label(value, 13f, ComputeColors.ink, bold = true).apply {
        gravity = Gravity.CENTER
        minHeight = dp(40)
        setPadding(dp(10), dp(5), dp(10), dp(5))
        background = surface(ComputeColors.secondary)
        isFocusable = true
        setOnClickListener { click() }
    }
    private fun surface(color: Int) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(11).toFloat(); setStroke(dp(1), ComputeColors.border)
    }
    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
    private fun row() = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
    private fun space(height: Int) = View(this).apply { layoutParams = LinearLayout.LayoutParams(1, dp(height)) }
    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()
    private fun set(id: String, value: String) { fields[id]?.text = value }
    private fun showMessage(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
    private fun date(time: Long) = if (time <= 0) "Awaiting data" else DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(time))
    private fun duration(ms: Long): String {
        val seconds = ms.coerceAtLeast(0) / 1000
        return if (seconds >= 3600) "${seconds / 3600}h ${seconds / 60 % 60}m" else "${seconds / 60}m ${seconds % 60}s"
    }
    private fun bytes(value: Long) = when {
        value >= 1048576 -> "${computeNumber(value / 1048576.0, 2)} MiB"
        value >= 1024 -> "${computeNumber(value / 1024.0, 2)} KiB"
        else -> "$value B"
    }
    private fun thermal(level: Int?): String =
        listOf("Normal", "Light", "Moderate", "Severe", "Critical", "Emergency", "Shutdown").getOrNull(level ?: -1) ?: "Thermal status unavailable"
    private fun htp(): String {
        val batches=ComputeTelemetry.get(this).getRecord("edge-v9-calibration")?.optJSONArray("batches")
            ?: return "Awaiting a current HTP residual qualification"
        val best=(0 until batches.length()).mapNotNull { batches.optJSONObject(it)?.optJSONObject("htp_requested") }
            .filter { it.optBoolean("within_tolerance") }.maxByOrNull { it.optInt("shape") }
            ?: return "No numerically acceptable HTP residual batch in the last probe"
        return "Probe shape ${best.optInt("shape")} · ${computeNumber(best.optDouble("max_delta_f"), 6)}°F disagreement · verify delegation in runtime trace"
    }
}
