package com.ghost.winter.phone

import android.app.Activity
import android.os.Bundle
import android.os.Build
import android.Manifest
import android.content.pm.PackageManager
import android.content.Intent
import android.provider.Settings
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.graphics.Color
import android.widget.*
import android.view.Gravity
import com.ghost.winter.shared.*
import java.text.DateFormat
import java.util.Date

class MainActivity: Activity() {
    override fun onPostCreate(savedInstanceState: android.os.Bundle?) {
        super.onPostCreate(savedInstanceState)
        runCatching { EdgeResearchHome.attach(this) }.onFailure {
            android.util.Log.w("GhostResearchHome", "Retaining original companion layout", it)
        }
    }
    private val handler = Handler(Looper.getMainLooper())
    private lateinit var status: TextView
    private lateinit var edgePanel: EdgePanel
    private val ticker = object: Runnable {
        override fun run() {
            val data = Snapshot.load(this@MainActivity)
            val p = getSharedPreferences("ghost", 0)
            val updated = data.number("fetchedAt")?.let { DateFormat.getDateTimeInstance().format(Date(it.toLong())) } ?: "Never"
            val bridge = if (!BridgeService.enabled(this@MainActivity)) "Periodic mode" else if (System.currentTimeMillis()-p.getLong("bridgeLastAttempt",0) < 7*60*1000L) "Continuous mode • recent attempt" else "Continuous mode • waiting for service"
            status.text = "$bridge\n${p.getString("syncStatus", "Waiting for first sync")}\n\nLast fetch: $updated\nPack: ${data.number("pack") ?: "--"} °F\nCharge: ${data.number("soc") ?: "--"}%\n\nKeep Tailscale connected on this phone. Watch delivery is verified separately."
            val a=data.optJSONObject("accuracy")
            val error=p.getString("accuracyError",null)
            status.append("\n\nFORECAST ACCURACY / LAST 30 DAYS\n")
            if(error!=null) status.append("Recorder error: $error")
            else if(a==null) status.append("Waiting for first recorder sync")
            else {
                status.append("Matched ${a.optInt("matched")} | Pending ${a.optInt("pending")} | Missed ${a.optInt("missed")}\n")
                val rows=a.optJSONArray("horizons")
                fun f(n:Double?)=n?.let { String.format(java.util.Locale.US,"%.2f°F",it) } ?: "--"
                for(i in 0 until (rows?.length() ?: 0)) {
                    val r=rows?.optJSONObject(i) ?: continue
                    status.append("${r.optInt("hour")}h: MAE ${f(r.number("mae"))} | Bias ${f(r.number("bias"))} | n=${r.optInt("matched")}\n")
                }
                status.append("Bias = predicted minus observed. Lower MAE is better.")
            }
            edgePanel.refresh()
            handler.postDelayed(this, 2000)
        }
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val page = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(48, 64, 48, 32); setBackgroundColor(Color.rgb(6,18,30)); gravity = Gravity.CENTER_HORIZONTAL }
        fun label(s: String, size: Float, color: Int) = TextView(this).apply { text = s; textSize = size; setTextColor(color); setPadding(0, 12, 0, 12) }
        page.addView(label("GHOST", 32f, Color.rgb(64,220,192)))
        page.addView(label("WINTER INTELLIGENCE • COMPANION", 14f, Color.LTGRAY))
        val address = label(CoreEndpoint.dashboard(this) ?: "Core URL required", 14f, Color.LTGRAY)
        page.addView(address)
        page.addView(Button(this).apply {
            text = "Connection settings"
            setOnClickListener {
                val input = EditText(this@MainActivity).apply {
                    inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
                    hint = "HTTPS URL or private Tailnet IPv4 URL"
                    setText(CoreEndpoint.dashboard(this@MainActivity).orEmpty())
                }
                val edgeHost = EditText(this@MainActivity).apply {
                    inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
                    hint = "Optional EDGE Tailnet IPv4"
                    setText(CoreEndpoint.edgeHost(this@MainActivity).orEmpty())
                }
                val connectionFields = LinearLayout(this@MainActivity).apply {
                    orientation = LinearLayout.VERTICAL
                    addView(input)
                    addView(edgeHost)
                }
                val dialog = android.app.AlertDialog.Builder(this@MainActivity).setTitle("Core connection")
                    .setMessage("Use the dashboard base URL. Optional EDGE research connects directly on port 8767.")
                    .setView(connectionFields).setNegativeButton("Cancel",null).setPositiveButton("Save",null).show()
                dialog.getButton(android.app.AlertDialog.BUTTON_POSITIVE).setOnClickListener save@{
                    val valid = CoreEndpoint.validate(input.text.toString())
                    if (valid == null) { input.error = "Use HTTPS, or HTTP to a numeric Tailnet IPv4 host"; return@save }
                    val explicitEdge = edgeHost.text.toString().trim()
                    if (explicitEdge.isNotEmpty() && !CoreEndpoint.tailnet(explicitEdge)) {
                        edgeHost.error = "Enter a numeric Tailnet IPv4 address"
                        return@save
                    }
                    val effectiveEdge = explicitEdge.ifBlank { java.net.URI(valid).host.takeIf(CoreEndpoint::tailnet).orEmpty() }
                    val previous = CoreEndpoint.edgeHost(this@MainActivity)
                    if (previous != effectiveEdge.ifEmpty { null }) {
                        EdgePreferences.get(this@MainActivity).edit().remove("token").apply()
                        java.io.File(noBackupFilesDir,"edge/enrollment").delete()
                    }
                    CoreEndpoint.save(this@MainActivity, valid, explicitEdge)
                    address.text = valid
                    SyncWorker.request(this@MainActivity)
                    EdgeService.configure(this@MainActivity)
                    dialog.dismiss()
                }
            }
        })
        page.addView(Button(this).apply {
            text = "Compute Intelligence"
            setOnClickListener { startActivity(Intent(this@MainActivity, ComputeActivity::class.java)) }
        })
        status = label("Connecting…", 17f, Color.WHITE); page.addView(status)
        val prefs = getSharedPreferences("ghost", 0)
        page.addView(Switch(this).apply { text = "Continuous background bridge"; setTextColor(Color.WHITE); isChecked = BridgeService.enabled(this@MainActivity); setOnCheckedChangeListener { _, on -> prefs.edit().putBoolean("bridgeEnabled", on).apply(); if (on) BridgeService.start(this@MainActivity) else BridgeService.stop(this@MainActivity) } })
        page.addView(label("Sync interval", 14f, Color.LTGRAY))
        val intervals = listOf(60,120,300)
        page.addView(Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, intervals.map { "$it seconds" })
            setSelection(intervals.indexOf(prefs.getInt("bridgeInterval",120)).coerceAtLeast(0))
            onItemSelectedListener = object: AdapterView.OnItemSelectedListener {
                override fun onNothingSelected(parent: AdapterView<*>?) {}
                override fun onItemSelected(parent: AdapterView<*>?, view: android.view.View?, position: Int, id: Long) { prefs.edit().putInt("bridgeInterval",intervals[position]).apply() }
            }
        })
        page.addView(Button(this).apply { text = "Battery settings"; setOnClickListener { startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))) } })
        page.addView(Button(this).apply { text = "Sync now"; setOnClickListener { SyncWorker.request(this@MainActivity) } })
        edgePanel = EdgePanel(this, page)
        setContentView(ScrollView(this).apply { addView(page); setBackgroundColor(Color.rgb(6,18,30)) })
        SyncWorker.schedule(this)
        runCatching { ResearchAlertWorker.schedule(this) }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED && !prefs.getBoolean("askedNotification",false)) {
            prefs.edit().putBoolean("askedNotification",true).apply()
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 10)
        }
        if (BridgeService.enabled(this)) BridgeService.start(this)
        EdgeService.configure(this)
    }
    override fun onStart() { super.onStart(); SyncWorker.request(this); handler.post(ticker) }
    override fun onStop() { handler.removeCallbacks(ticker); super.onStop() }
}
