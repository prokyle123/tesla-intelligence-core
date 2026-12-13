package com.ghost.winter.shared

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

const val DATA_PATH = "/ghost/winter/snapshot/v1"
const val REFRESH_PATH = "/ghost/winter/refresh/v1"

fun JSONObject.number(key: String): Double? = if (isNull(key)) null else optDouble(key).takeIf { it.isFinite() }
fun JSONObject.text(key: String): String? = if (isNull(key)) null else optString(key).takeIf { it.isNotBlank() }
fun JSONObject.child(key: String): JSONObject = optJSONObject(key) ?: JSONObject()

object Snapshot {
    fun fromWinter(w: JSONObject, worker: JSONObject?, fetchedAt: Long): JSONObject {
        require(w.optJSONObject("current") != null && w.optJSONObject("now_score") != null) { "Unexpected winter API schema" }
        val cur = w.child("current")
        val now = w.child("now_score")
        val dep = w.child("departure")
        val out = JSONObject()
        fun put(k: String, v: Any?) { out.put(k, v ?: JSONObject.NULL) }
        put("fetchedAt", fetchedAt)
        put("observedAt", w.number("source_observed_at"))
        put("generatedAt", w.number("generated_at"))
        put("now", now.number("score").takeIf { now.optBoolean("available", false) })
        put("departure", w.number("score").takeIf { w.optBoolean("score_available", false) })
        put("pack", cur.number("pack_f")); put("outside", cur.number("outside_f")); put("soc", cur.number("soc"))
        put("margin", w.child("thermal").number("current_margin_f"))
        put("rate", w.child("live_warmup").number("heat_rate_f_per_hr"))
        put("chargeLimit", cur.number("charge_limit_soc") ?: w.child("readiness_context").child("charging_path").number("charge_limit_soc"))
        put("power", cur.number("wall_kw")); put("charging", cur.text("charging_state"))
        put("minutesToFull", w.child("readiness_context").child("charging_path").number("minutes_to_full_charge"))
        put("departureAt", dep.number("departure_ts")); put("departurePack", dep.number("departure_pack_f"))
        put("departureSoc", dep.number("departure_soc")); put("arrivalSoc", dep.number("arrival_soc"))
        put("confidence", w.text("confidence_label")); put("thermalStatus", w.child("thermal_learning").text("status"))
        put("sessions", w.child("thermal_learning").number("independent_sessions"))
        put("reason", dep.optJSONArray("reasons")?.optString(0)?.take(200))
        put("worker", worker?.let { if (it.has("worker_available") && !it.isNull("worker_available") && (it.number("valid_until") ?: 0.0) > fetchedAt/1000.0) it.optBoolean("worker_available") else null })
        fun series(input: JSONArray?, timeKey: String, limit: Int): JSONArray {
            val rows = (0 until (input?.length() ?: 0)).mapNotNull { input?.optJSONObject(it) }
                .mapNotNull { row -> row.number(timeKey)?.let { t -> t to row.number("pack_f") } }.sortedBy { it.first }.takeLast(limit)
            return JSONArray().apply { rows.forEach { (t, v) -> put(JSONArray().put(t).put(v ?: JSONObject.NULL)) } }
        }
        put("history", series(w.optJSONArray("history"), "ts", 120))
        put("cabin", cur.number("cabin_f")); put("cabinTarget", cur.number("cabin_target_f"))
        put("moduleMin", cur.number("module_min_f")); put("moduleMax", cur.number("module_max_f")); put("moduleSpread", cur.number("module_spread_f"))
        put("packVoltage", cur.number("pack_voltage_v")); put("packCurrent", cur.number("pack_current_a")); put("packPower", cur.number("pack_kw"))
        put("plugged", if(cur.isNull("plugged_in")) null else cur.optBoolean("plugged_in"))
        put("heater", if(cur.isNull("heater_on")) null else cur.optBoolean("heater_on"))
        put("preconditioning", if(cur.isNull("preconditioning")) null else cur.optBoolean("preconditioning"))
        put("departureOutside", dep.number("departure_outside_f")); put("departureConfidence", dep.number("confidence"))
        put("departureProbability", dep.number("probability")); put("tripMiles", dep.child("routine").number("distance_mi"))
        put("preconditionMinutes", dep.number("precondition_minutes"))
        put("rateWindow", w.child("live_warmup").number("rate_window_min"))
        put("observedThermalState", w.text("observed_thermal_state"))
        put("thermalTarget", w.child("thermal").number("target_pack_f"))
        val rawForecast = w.optJSONArray("hourly_pack_forecast")
        val rows = (0 until (rawForecast?.length() ?: 0)).mapNotNull { rawForecast?.optJSONObject(it) }
        val forecast = JSONArray()
        // GHOST_DUAL_FORECAST_V1: display-only candidate; never overwrite official forecast.
        val chargingForecast = JSONArray()
        // GHOST_STATE_OUTLOOK_V2: display metadata only; official rows remain unchanged.
        val forecastModels = JSONObject()
        rows.sortedBy { it.number("target_ts") ?: Double.MAX_VALUE }.take(24).forEach { row ->
            row.number("target_ts")?.let { ts ->
                forecast.put(JSONArray().put(ts).put(row.number("pack_f") ?: JSONObject.NULL)
                    .put(row.number("hours") ?: JSONObject.NULL).put(row.number("outside_f") ?: JSONObject.NULL))
                row.number("hours")?.takeIf { it in 1.0..12.0 && it == it.toInt().toDouble() }?.let { h ->
                    forecastModels.put(h.toInt().toString(), JSONObject()
                        .put("model", row.text("model") ?: JSONObject.NULL)
                        .put("generation", row.text("generation") ?: JSONObject.NULL)
                        .put("confidence", row.child("range_evidence").text("confidence") ?: JSONObject.NULL))
                }
                val candidate = row.child("charging_model")
                val candidatePack = candidate.number("candidate_pack_f")
                val candidateGeneration = candidate.text("candidate_generation")
                if (candidatePack != null && candidateGeneration != null) {
                    chargingForecast.put(JSONArray().put(ts).put(candidatePack)
                        .put(row.number("hours") ?: JSONObject.NULL).put(row.number("outside_f") ?: JSONObject.NULL)
                        .put(candidateGeneration).put(candidate.child("range_evidence").text("confidence") ?: JSONObject.NULL))
                }
            }
        }
        put("forecast", forecast)
        put("chargingForecast", chargingForecast)
        put("forecastModels", forecastModels)
        return out
    }
    fun load(c: Context): JSONObject = try { JSONObject(c.getSharedPreferences("ghost", 0).getString("snapshot", "{}") ?: "{}") } catch (_: Exception) { JSONObject() }
    @Synchronized fun save(c: Context, data: JSONObject) {
        val old = load(c).number("fetchedAt") ?: 0.0
        if ((data.number("fetchedAt") ?: 0.0) >= old) c.getSharedPreferences("ghost", 0).edit().putString("snapshot", data.toString()).apply()
    }
}
