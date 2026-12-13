package com.ghost.winter.phone

import com.ghost.winter.shared.*
import org.json.JSONObject
import org.json.JSONArray
import java.security.MessageDigest

/** Existing private, cached Pi monitor; no new Tesla requests and no write routes. */
internal object ProactiveBridge {
    private var lastAttempt=0L
    private var cache:JSONObject?=null
    private var cacheCar:String?=null
    private fun vehicleKey(car:String):String=MessageDigest.getInstance("SHA-256")
        .digest(JSONObject.quote(car).toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it.toInt() and 255) }
    @Synchronized fun packet(context: android.content.Context, base: String, w: JSONObject):JSONObject {
        val car=w.text("source_car_id") ?: return JSONObject().put("fresh",false)
        val key=vehicleKey(car); val now=System.currentTimeMillis()
        if(cacheCar!=key || now-lastAttempt !in 0L..59_999L) {
            if(cacheCar!=key) cache=null
            lastAttempt=now; cacheCar=key
            val result=runCatching { compact(SyncEngine.get(context, base, "/api/v3/winter-intelligence"), key) }.getOrNull()
            cache=result ?: cache?.let { JSONObject(it.toString()).put("fresh",false) }
        }
        return cache ?: JSONObject().put("fresh",false).put("vehicleKey",key)
    }
    private fun compact(raw:JSONObject,key:String):JSONObject {
        check(raw.text("vehicle_key")==key)
        val q=raw.child("quality")
        val now=System.currentTimeMillis()/1000.0
        val generated=raw.number("generated_at") ?: error("Missing monitor timestamp")
        val observed=q.number("observed_at")
        val events=ProactivePolicy.rows(raw.optJSONArray("events")).filter {
            it.optLong("id",0)>0 && it.text("event_key")!=null && it.text("message")!=null && it.number("observed_at")!=null && it.number("at")!=null
        }.sortedByDescending { it.optLong("id") }.take(60)
        val active=JSONArray()
        ProactivePolicy.rows(raw.optJSONArray("active")).take(40).forEach { row ->
            val id=row.text("key") ?: return@forEach
            val evidence=events.firstOrNull { it.text("event_key")==id }?.takeIf { it.optInt("resolved",0)==0 }
            active.put(JSONObject().put("key",id.take(100)).put("severity",ProactivePolicy.severity(row.text("severity") ?: "WATCH"))
                .put("message",evidence?.text("message")?.take(700) ?: "Previously confirmed condition; explanation unavailable.")
                .put("supported",(0 until (q.optJSONArray("supported")?.length() ?: 0)).any { q.optJSONArray("supported")?.optString(it)==id } || (evidence?.number("observed_at")?.let { now-it in 0.0..180.0 }==true))
                .put("observedAt",evidence?.number("observed_at") ?: JSONObject.NULL))
        }
        val history=JSONArray()
        events.forEach { e -> history.put(JSONObject().put("id",e.optLong("id")).put("key",e.text("event_key")!!.take(100))
            .put("severity",ProactivePolicy.severity(e.text("severity") ?: "INFO")).put("message",e.text("message")!!.take(700))
            .put("at",e.number("at")).put("observedAt",e.number("observed_at")).put("resolved",e.optInt("resolved",0)==1)) }
        return JSONObject().put("vehicleKey",key).put("generatedAt",generated).put("observedAt",observed ?: JSONObject.NULL)
            .put("fresh",q.optBoolean("fresh") && now-generated in -30.0..90.0 && raw.optJSONArray("active")!=null && raw.optJSONArray("events")!=null)
            .put("active",active).put("events",history).put("supportedCount",q.optJSONArray("supported")?.length() ?: 0)
    }
}
