package com.ghost.winter.phone

import android.app.Activity
import android.graphics.Color
import android.text.InputType
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import org.json.JSONArray
import java.text.DateFormat
import java.util.Date

internal class EdgePanel(private val activity: Activity, page: LinearLayout) {
    private val prefs = EdgePreferences.get(activity)
    private val status = TextView(activity).apply { textSize = 14f; setTextColor(Color.LTGRAY); setPadding(0, 8, 0, 8) }

    init {
        page.addView(TextView(activity).apply {
            text = "GHOST EDGE"; textSize = 22f; setTextColor(Color.rgb(64, 220, 192)); setPadding(0, 26, 0, 0)
        })
        page.addView(status)
        page.addView(toggle("Enable mobile research", "enabled") { EdgeService.configure(activity) })
        page.addView(toggle("Pause research", "paused") { EdgeService.configure(activity) })
        page.addView(toggle("Allow cellular and metered research", "cellular"))
        val modes = listOf("Automatic", "Battery-saving", "Charging research")
        page.addView(TextView(activity).apply { text = "Research mode"; setTextColor(Color.LTGRAY) })
        addChoice(page, modes, modes.indexOf(prefs.getString("mode", modes[0]))) {
            prefs.edit().putString("mode", modes[it]).apply()
        }
        val limits = listOf(25, 30, 35, 40, 50, 60, 70, 80)
        page.addView(TextView(activity).apply { text = "Minimum battery while unplugged"; setTextColor(Color.LTGRAY) })
        addChoice(page, limits.map { "$it%" }, limits.indexOf(prefs.getInt("minimum", 25))) {
            prefs.edit().putInt("minimum", limits[it]).apply()
        }
        page.addView(Button(activity).apply {
            text = "Worker enrollment"
            setOnClickListener { enroll() }
        })
        refresh()
    }

    fun refresh() {
        val power = edgePower(activity)
        val history = JSONArray(prefs.getString("history", "[]"))
        val newest = (0 until minOf(4, history.length())).joinToString("\n") {
            val result = history.getJSONObject(it)
            "${result.optString("scope")} ${result.optString("horizon")} · ${result.optString("validation")}"
        }
        status.text = buildString {
            appendLine(when {
                !prefs.getBoolean("enabled", false) -> "Disabled"
                prefs.getBoolean("paused", false) -> "Paused"
                else -> prefs.getString("connection", "Waiting for Pi")
            })
            appendLine("${power.percent.takeIf { it >= 0 } ?: "?"}% · ${power.fahrenheit?.let { "%.1f°F".format(it) } ?: "temperature unavailable"} · ${if (power.plugged) "Plugged in" else "Battery"} · Thermal ${power.systemThermal ?: "unknown"}")
            if (EdgePreferences.active(activity)) {
                appendLine("${prefs.getString("reason", "Waiting")} · ${prefs.getString("workload", "No active workload")}")
                appendLine("${prefs.getString("backend", "CPU standby")} · ${prefs.getString("progress", "No progress yet")}")
                appendLine(EdgeInference.evidence())
            }
            appendLine("${prefs.getInt("jobs", 0)} research jobs · ${prefs.getInt("inferences", 0)} replay inferences · ${prefs.getInt("candidates", 0)} Pi-scored candidates")
            val sync = prefs.getLong("lastSync", 0)
            appendLine("Last sync ${if (sync != 0L) DateFormat.getDateTimeInstance().format(Date(sync)) else "never"}")
            appendLine("Payload bytes ${prefs.getLong("bytes", 0)} · metered/unknown ${prefs.getLong("meteredBytes", 0)} · cellular ${prefs.getLong("cellularBytes", 0)}")
            if (newest.isNotEmpty()) append(newest)
        }.trim()
    }

    private fun addChoice(page: LinearLayout, values: List<String>, initial: Int, change: (Int) -> Unit) {
        page.addView(Spinner(activity).apply {
            adapter = ArrayAdapter(activity, android.R.layout.simple_spinner_dropdown_item, values)
            setSelection(initial.coerceAtLeast(0))
            onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onNothingSelected(parent: AdapterView<*>?) = Unit
                override fun onItemSelected(parent: AdapterView<*>?, view: android.view.View?, position: Int, id: Long) = change(position)
            }
        })
    }

    private fun toggle(title: String, key: String, callback: () -> Unit = {}) = Switch(activity).apply {
        text = title; setTextColor(Color.WHITE); isChecked = prefs.getBoolean(key, false)
        setOnCheckedChangeListener { _, on -> prefs.edit().putBoolean(key, on).apply(); callback(); refresh() }
    }

    private fun enroll() {
        val input = EditText(activity).apply {
            hint = "64-character device key"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            importantForAutofill = android.view.View.IMPORTANT_FOR_AUTOFILL_NO
        }
        android.app.AlertDialog.Builder(activity).setTitle("Private worker enrollment").setView(input)
            .setNegativeButton("Cancel", null).setPositiveButton("Save") { _, _ ->
                val key = input.text.toString().trim()
                if (key.matches(Regex("[0-9a-f]{64}"))) {
                    prefs.edit().putString("token", key).apply()
                    EdgeService.configure(activity)
                } else android.widget.Toast.makeText(activity, "Invalid device key", android.widget.Toast.LENGTH_SHORT).show()
            }.show()
    }
}
