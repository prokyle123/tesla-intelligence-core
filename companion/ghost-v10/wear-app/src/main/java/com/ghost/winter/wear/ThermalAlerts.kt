package com.ghost.winter.wear

import android.content.Context
import com.ghost.winter.shared.*
import org.json.JSONObject

internal object ThermalAlerts {
    val options=listOf("rapidCooling" to "Rapid cooling","batteryWarming" to "Battery warming","predictedCold" to "Predicted cold pack","thermalStable" to "Thermal stabilization","moduleSpreadAlert" to "Module temperature spread","heaterStarted" to "Heater activation","thermalRecovery" to "Thermal recovery")
    fun evaluate(c:Context,d:JSONObject,now:Long):List<String> {
        if(dataAge(d,now)?.let { it<=5 }!=true) return emptyList()
        val p=AlertSettings.prefs(c)
        val old=runCatching { JSONObject(p.getString("thermalVoiceState","{}") ?: "{}") }.getOrDefault(JSONObject())
        fun bool(o:JSONObject,k:String):Boolean?=o.opt(k) as? Boolean
        val previous=ThermalVoiceState(old.number("observed") ?: 0.0,old.optBoolean("cooling"),old.optBoolean("warming"),old.optBoolean("spread"),old.optBoolean("predicted"),bool(old,"heater"),old.optBoolean("cold"),old.optBoolean("moving"),old.number("stableSince"))
        val a=d.optJSONArray("forecast")
        val forecast=(0 until (a?.length() ?: 0)).mapNotNull { i ->
            val row=a?.optJSONArray(i) ?: return@mapNotNull null
            val t=row.optDouble(0).takeIf { it.isFinite() } ?: return@mapNotNull null
            ThermalForecastPoint(t,row.optDouble(2).takeIf { it.isFinite() },row.optDouble(1).takeIf { it.isFinite() })
        }
        val config=ThermalVoiceConfig(
            cooling=AlertSettings.threshold(c,"rapidCoolingLimit",5).toDouble(),warming=AlertSettings.threshold(c,"warmingLimit",2).toDouble(),
            predictedCold=AlertSettings.threshold(c,"predictedColdLimit",35).toDouble(),forecastHours=AlertSettings.threshold(c,"coldForecastHours",2),
            spread=AlertSettings.threshold(c,"moduleSpreadLimit",5).toDouble(),recoveryCold=AlertSettings.threshold(c,"coldLimit",40).toDouble(),stableMinutes=AlertSettings.threshold(c,"stableMinutes",10))
        val spread=d.number("moduleSpread") ?: d.number("moduleMax")?.let { hi -> d.number("moduleMin")?.let { lo -> (hi-lo).takeIf { it>=0 } } }
        val input=ThermalVoiceInput(d.number("observedAt") ?: return emptyList(),now/1000.0,d.number("pack"),d.number("rate"),d.number("rateWindow"),spread,bool(d,"heater"),d.number("generatedAt"),d.text("confidence"),forecast,d.number("outside"),d.text("observedThermalState"),d.text("charging"),bool(d,"preconditioning"))
        val result=thermalVoiceStep(previous,input,config)
        if(result.state==previous) return emptyList()
        val s=result.state
        val saved=JSONObject().put("observed",s.observed).put("cooling",s.cooling).put("warming",s.warming).put("spread",s.spreadHigh).put("predicted",s.predicted).put("heater",s.heater ?: JSONObject.NULL).put("cold",s.wasCold).put("moving",s.moving).put("stableSince",s.stableSince ?: JSONObject.NULL)
        val edit=p.edit().putString("thermalVoiceState",saved.toString())
        val messages=result.events.filter { event ->
            AlertSettings.flag(c,event.id,false) && now-p.getLong("last_${event.id}",0)>=1800000L
        }.map { event -> edit.putLong("last_${event.id}",now); event.message }
        edit.apply()
        return messages
    }
}
