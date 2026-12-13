package com.ghost.winter.wear

import android.content.Context
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.RepeatMode
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.dp
import com.ghost.winter.shared.*
import org.json.JSONObject

internal data class EdgeConfig(
    val enabled:Boolean=true, val metric:String="auto", val tile:String="soc", val theme:String="state",
    val thickness:Int=6, val ticks:Boolean=true, val animate:Boolean=true, val low:Int=40, val high:Int=70,
    val tempMin:Int=0, val tempMax:Int=120, val cold:Int=40, val warm:Int=100, val hot:Int=110,
    val spreadMax:Int=10, val voltsMax:Int=450, val cabinMax:Int=120, val ambient:Boolean=false,
    val socLow:Int=20, val socHigh:Int=40, val pulse:Boolean=false
) {
    companion object {
        fun prefs(c:Context)=c.getSharedPreferences("ghost_edge",Context.MODE_PRIVATE)
        fun load(c:Context):EdgeConfig = with(prefs(c)) {
            val low=getInt("low",40).coerceIn(0,90); val high=getInt("high",70).coerceIn(low+1,100)
            val cold=getInt("cold",40).coerceIn(0,60); val warm=getInt("warm",100).coerceIn(cold+5,115)
            val socLow=getInt("socLow",20).coerceIn(0,90)
            EdgeConfig(getBoolean("enabled",true),getString("metric","auto")?:"auto",getString("tile","soc")?:"soc",getString("theme","state")?:"state",
                getInt("thickness",6).coerceIn(2,10),getBoolean("ticks",true),getBoolean("animate",true),low,high,
                getInt("tempMin",0).coerceIn(-40,0),getInt("tempMax",120).coerceIn(100,180),cold,warm,getInt("hot",110).coerceIn(warm+5,180),
                getInt("spreadMax",10).coerceIn(5,30),getInt("voltsMax",450).coerceIn(400,600),getInt("cabinMax",120).coerceIn(90,150),getBoolean("ambient",false),socLow,getInt("socHigh",40).coerceIn(socLow+1,100),getBoolean("pulse",false))
        }
    }
}
internal data class EdgeMetric(val key:String,val label:String,val reading:EdgeReading)
internal fun edgeMetric(d:JSONObject,key:String,c:EdgeConfig,stale:Boolean,forecast:Double?=null,alerts:Boolean=false):EdgeMetric {
    fun percent(k:String)=edgePercent(d.number(k),if(k=="soc"||k=="arrivalSoc") c.socLow else c.low,if(k=="soc"||k=="arrivalSoc") c.socHigh else c.high,stale)
    fun temperature(v:Double?)=edgeTemperature(v,c.tempMin,c.tempMax,c.cold,c.warm,c.hot,stale)
    return when(key) {
        "now" -> EdgeMetric(key,"Readiness · 0–100",percent(key))
        "departure" -> EdgeMetric(key,"Departure · 0–100",percent(key))
        "soc" -> EdgeMetric(key,"Charge · 0–100%",percent(key))
        "arrivalSoc" -> EdgeMetric(key,"Arrival · 0–100%",percent(key))
        "pack" -> EdgeMetric(key,"Pack · ${c.tempMin}–${c.tempMax}°F",temperature(d.number(key)))
        "forecast" -> EdgeMetric(key,"Forecast · ${c.tempMin}–${c.tempMax}°F",temperature(forecast))
        "moduleSpread" -> EdgeMetric(key,"Spread · 0–${c.spreadMax}°F",edgeScale(d.number(key)?.takeIf{it>=0},0.0,c.spreadMax.toDouble(),EdgeState.NEUTRAL,stale))
        "packVoltage" -> EdgeMetric(key,"Voltage · 0–${c.voltsMax}V",edgeScale(d.number(key)?.takeIf{it>=0},0.0,c.voltsMax.toDouble(),EdgeState.NEUTRAL,stale))
        "cabin" -> EdgeMetric(key,"Cabin · 0–${c.cabinMax}°F",edgeScale(d.number(key),0.0,c.cabinMax.toDouble(),EdgeState.NEUTRAL,stale))
        "accuracy" -> EdgeMetric(key,"Match coverage · 0–100%",edgeScale(d.optJSONObject("accuracy")?.number("coverage"),0.0,100.0,EdgeState.NEUTRAL,stale))
        "network" -> EdgeMetric(key,"Telemetry freshness",if(stale) EdgeReading(null,EdgeState.STALE) else EdgeReading(1f,EdgeState.GOOD))
        "alerts" -> EdgeMetric(key,"Alerts ${if(alerts) "enabled" else "off"}",EdgeReading(if(alerts) 1f else null,if(alerts) EdgeState.GOOD else EdgeState.OFF))
        else -> EdgeMetric(key,"Unavailable",EdgeReading(null,EdgeState.UNKNOWN))
    }
}
internal fun edgeColor(r:EdgeReading,c:EdgeConfig):Int {
    val state=r.state
    if(state==EdgeState.UNKNOWN||state==EdgeState.OFF) return 0xff65717b.toInt()
    if(state==EdgeState.STALE) return 0xffe4b55c.toInt()
    if(c.theme=="cyan") return 0xff50d5ea.toInt()
    if(c.theme=="green") return 0xff38d982.toInt()
    return when(state) {
        EdgeState.LOW -> 0xffef6262.toInt()
        EdgeState.CAUTION -> 0xfff1bf4d.toInt()
        EdgeState.GOOD -> 0xff38d982.toInt()
        EdgeState.COLD -> 0xff5baeff.toInt()
        else -> 0xff50d5ea.toInt()
    }
}
@Composable internal fun EdgeRing(metric:EdgeMetric,c:EdgeConfig,modifier:Modifier=Modifier,ambient:Boolean=false,motion:Boolean=true,charging:Boolean=false) {
    val r=metric.reading
    val animate=c.enabled && c.animate && !ambient && motion
    val fraction by animateFloatAsState(r.fraction?:0f,animationSpec=tween(if(animate) 700 else 0),label="edge progress")
    val pulsing=animate && c.pulse && r.state in setOf(EdgeState.LOW,EdgeState.CAUTION) && (r.fraction ?: 0f)>0f
    val alpha=if(pulsing) {
        val transition=rememberInfiniteTransition(label="warning pulse")
        val animatedAlpha by transition.animateFloat(initialValue=0.55f,targetValue=1f,animationSpec=infiniteRepeatable(tween(1000),RepeatMode.Reverse),label="warning alpha")
        animatedAlpha
    } else 1f
    val live=animate && (r.fraction ?: 0f)>0f && r.state !in setOf(EdgeState.STALE,EdgeState.UNKNOWN,EdgeState.OFF)
    val phase=if(live && charging) {
        val transition=rememberInfiniteTransition(label="charge flow")
        val p by transition.animateFloat(0f,1f,infiniteRepeatable(tween(2400,easing=androidx.compose.animation.core.LinearEasing),RepeatMode.Restart),label="energy sweep")
        p
    } else 0f
    val glow=if(live && !charging) {
        val transition=rememberInfiniteTransition(label="quiet glow")
        val g by transition.animateFloat(.08f,.20f,infiniteRepeatable(tween(2400),RepeatMode.Reverse),label="glow")
        g
    } else .12f
    val color=Color(edgeColor(r,c)).copy(alpha=if(ambient) 0.20f else alpha)
    Canvas(modifier) {
        val stroke=(if(ambient) 2 else c.thickness).dp.toPx()
        val radius=(size.minDimension/2-stroke/2-2.dp.toPx()).coerceAtLeast(1f)
        val pos=Offset(center.x-radius,center.y-radius); val bounds=Size(radius*2,radius*2)
        if(c.enabled) {
            drawCircle(when {
                r.state==EdgeState.STALE -> color.copy(alpha=if(ambient) 0.12f else 0.55f)
                r.state==EdgeState.UNKNOWN -> Color(0xff65717b).copy(alpha=if(ambient) 0.12f else 0.65f)
                else -> Color(0xff253641).copy(alpha=if(ambient) 0.25f else 1f)
            },radius,style=Stroke(stroke))
            if(r.fraction!=null && fraction>0f) {
                val sweep=360f*fraction.coerceIn(0f,1f)
                if(live) drawArc(color.copy(alpha=glow),-90f,sweep,false,topLeft=pos,size=bounds,style=Stroke(stroke+5.dp.toPx(),cap=StrokeCap.Round))
                if(fraction>=0.999f) drawCircle(color,radius,style=Stroke(stroke))
                else drawArc(color,-90f,360f*fraction,false,topLeft=pos,size=bounds,style=Stroke(stroke,cap=StrokeCap.Round))
                // Highlight travels inside the measured arc; never adds progress.
                if(live && charging) {
                    val segment=minOf(24f,sweep)
                    val start=(sweep+segment)*phase-segment
                    val lo=start.coerceIn(0f,sweep); val hi=(start+segment).coerceIn(0f,sweep)
                    if(hi>lo) drawArc(Color.White.copy(alpha=.55f),-90f+lo,hi-lo,false,topLeft=pos,size=bounds,style=Stroke(stroke*.55f,cap=StrokeCap.Butt))
                }
            }
        }
        if(c.ticks&&!ambient) {
            val tickRadius=(radius-stroke/2-4.dp.toPx()).coerceAtLeast(1f)
            repeat(60) { i ->
                val a=Math.toRadians(i*6.0-90); val len=(if(i%5==0) 4 else 2).dp.toPx()
                fun point(r:Float)=Offset(center.x+(kotlin.math.cos(a)*r).toFloat(),center.y+(kotlin.math.sin(a)*r).toFloat())
                drawLine(Color(0xff36505e),point(tickRadius),point((tickRadius-len).coerceAtLeast(0f)),if(i%5==0) 1.2.dp.toPx() else 0.7.dp.toPx())
            }
        }
    }
}
