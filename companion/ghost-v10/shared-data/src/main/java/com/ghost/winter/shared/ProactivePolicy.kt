package com.ghost.winter.shared

import org.json.JSONObject
import org.json.JSONArray
import kotlin.math.abs
import java.util.Locale

/** Pi results are advisory observations, not a diagnostic or vehicle control. */
object ProactivePolicy {
    val levels=listOf("INFO","ADVISORY","WARNING","CRITICAL")
    fun severity(raw:String)=when(raw.uppercase(Locale.US)) {
        "CRITICAL" -> "CRITICAL"
        "ANOMALY", "SUDDEN CHANGE" -> "WARNING"
        "WATCH" -> "ADVISORY"
        else -> "INFO"
    }
    fun rank(raw:String)=levels.indexOf(raw).coerceAtLeast(0)
    fun rows(a:JSONArray?):List<JSONObject> = (0 until (a?.length() ?: 0)).mapNotNull { a?.optJSONObject(it) }
    fun fresh(p:JSONObject?, observed:Double?, now:Double):Boolean {
        if(p==null || observed==null || !now.isFinite() || !observed.isFinite()) return false
        val at=p.number("generatedAt") ?: return false
        val obs=p.number("observedAt") ?: return false
        return p.optBoolean("fresh") && now-at in -30.0..210.0 && now-obs in -30.0..300.0 &&
            now-observed in -30.0..300.0 && abs(obs-observed)<=180 && !p.text("vehicleKey").isNullOrBlank()
    }
    fun eligibleEvent(e:JSONObject,now:Double):Boolean {
        val at=e.number("observedAt") ?: return false
        val created=e.number("at") ?: return false
        return e.optLong("id",0)>0 && now-at in -30.0..900.0 && now-created in -30.0..900.0
    }
    fun change(current:Double?,previous:Double?,minimum:Double):Double? {
        if(current==null || previous==null || !current.isFinite() || !previous.isFinite()) return null
        return (current-previous).takeIf { abs(it)>=minimum }
    }
}
