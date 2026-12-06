package com.ghost.winter.wear

import android.os.Bundle
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.wear.ambient.AmbientLifecycleObserver
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.pointer.pointerInput
import android.os.Build
import android.Manifest
import android.content.pm.PackageManager
import android.content.Context
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.foundation.focusable
import androidx.compose.ui.input.rotary.onRotaryScrollEvent
import android.content.Intent
import android.provider.Settings
import android.net.Uri
import androidx.compose.ui.graphics.StrokeCap
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.MaterialTheme
import androidx.wear.compose.material.Text
import com.google.android.gms.tasks.Tasks
import com.google.android.gms.wearable.*
import com.ghost.winter.shared.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import java.util.Locale
import java.text.SimpleDateFormat
import java.util.Date
import kotlin.math.max

class SnapshotListener: WearableListenerService() {
    override fun onDataChanged(events: DataEventBuffer) {
        events.forEach { e -> if (e.type == DataEvent.TYPE_CHANGED && e.dataItem.uri.path == DATA_PATH) runCatching { Snapshot.save(this, JSONObject(DataMapItem.fromDataItem(e.dataItem).dataMap.getString("json") ?: "{}")) } }
        Alerts.evaluate(applicationContext, Snapshot.load(this))
        updateSurfaces(applicationContext)
        HourlyBriefings.request(applicationContext)
    }
}
class MainActivity: ComponentActivity() {
    private var ambient by mutableStateOf(false)
    private var ambientClock by mutableLongStateOf(System.currentTimeMillis())

    private suspend fun request(): String = withContext(Dispatchers.IO) {
        try {
            val nodes = Tasks.await(Wearable.getNodeClient(this@MainActivity).connectedNodes, 8, TimeUnit.SECONDS)
            if (nodes.isEmpty()) "Phone not connected" else {
                nodes.forEach { Tasks.await(Wearable.getMessageClient(this@MainActivity).sendMessage(it.id, REFRESH_PATH, byteArrayOf()), 8, TimeUnit.SECONDS) }
                "Sync requested"
            }
        } catch (_: Exception) { "Sync request failed" }
    }
    private suspend fun loadDataLayer() = withContext(Dispatchers.IO) {
        runCatching {
            val items = Tasks.await(Wearable.getDataClient(this@MainActivity).dataItems, 8, TimeUnit.SECONDS)
            try { items.forEach { if (it.uri.path == DATA_PATH) Snapshot.save(this@MainActivity, JSONObject(DataMapItem.fromDataItem(it).dataMap.getString("json") ?: "{}")) } } finally { items.release() }
        }
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Alerts.schedule(this)
        HourlyBriefings.request(this)
        lifecycle.addObserver(AmbientLifecycleObserver(this,object:AmbientLifecycleObserver.AmbientLifecycleCallback {
            override fun onEnterAmbient(ambientDetails:AmbientLifecycleObserver.AmbientDetails) { ambientClock=System.currentTimeMillis(); ambient=true }
            override fun onUpdateAmbient() { ambientClock=System.currentTimeMillis() }
            override fun onExitAmbient() { ambient=false }
        }))
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED && !AlertSettings.flag(this,"asked")) {
            AlertSettings.set(this,"asked",true)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 22)
        }
        setContent {
            var snapshot by remember { mutableStateOf(Snapshot.load(this)) }
            var clock by remember { mutableLongStateOf(System.currentTimeMillis()) }
            var message by remember { mutableStateOf("") }
            val scope = rememberCoroutineScope()
            LaunchedEffect(Unit) { loadDataLayer(); message = request() }
            LaunchedEffect(ambient) { while (!ambient) { snapshot = Snapshot.load(this@MainActivity); clock = System.currentTimeMillis(); delay(2000) } }
            MaterialTheme { if(ambient) AmbientPanel(this@MainActivity,Snapshot.load(this@MainActivity),ambientClock) else Dashboard(this@MainActivity, snapshot, clock, message) { scope.launch { message = "Requesting…"; message = request() } } }
        }
    }
}
private val bg = Color(0xFF06121E)
private val teal = Color(0xFF42DDB8)
private val cyan = Color(0xFF50D5EA)
private val muted = Color(0xFF98B8CA)
private val white = Color(0xFFEAF6FF)
private val amber = Color(0xFFEBC478)
private fun fmt(n: Double?, suffix: String = "", decimals: Int = 0) = n?.let { String.format(Locale.US, "%.${decimals}f", it) + suffix } ?: "—"
private fun date(n: Double?): String = n?.let { SimpleDateFormat("EEE h:mm a", Locale.US).format(Date((it*1000).toLong())) } ?: "—"
@Composable private fun Line(s: String, color: Color = muted, size: Int = 11, bold: Boolean = false) {
    Text(s, color=color, fontSize=size.sp, lineHeight=(size+2).sp, fontWeight=if(bold) FontWeight.Bold else FontWeight.Normal, textAlign=TextAlign.Center, maxLines=2)
}
@Composable private fun Big(s: String, color: Color = white, size: Int = 32) = Line(s,color,size,true)
@Composable private fun MetricCell(label:String,value:String,m:Modifier) {
    Column(m.clip(RoundedCornerShape(10.dp)).background(Brush.verticalGradient(listOf(Color(0xFF173644),Color(0xFF102532)))).padding(horizontal=3.dp,vertical=3.dp),horizontalAlignment=Alignment.CenterHorizontally) {
        Text(label,color=muted,fontSize=8.sp,maxLines=1,textAlign=TextAlign.Center)
        Text(value,color=white,fontSize=14.sp,fontWeight=FontWeight.Bold,maxLines=1,textAlign=TextAlign.Center)
    }
}
@Composable private fun MetricPair(a: String, av: String, b: String, bv: String) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement=Arrangement.spacedBy(5.dp)) {
        MetricCell(a,av,Modifier.weight(1f)); MetricCell(b,bv,Modifier.weight(1f))
    }
}
@Composable private fun StatusTag(label:String,color:Color) {
    Box(Modifier.clip(RoundedCornerShape(9.dp)).background(color.copy(alpha=.13f)).padding(horizontal=7.dp,vertical=1.dp)) { Line(label,color,9,true) }
}
@Composable private fun ChargeTarget(soc:Double?,limit:Double?,color:Color,stale:Boolean) {
    Canvas(Modifier.fillMaxWidth().height(6.dp).padding(horizontal=5.dp)) {
        val h=size.height; val w=size.width; val y=h/2
        drawLine(Color(0xFF304553),Offset(h/2,y),Offset(w-h/2,y),3.dp.toPx(),StrokeCap.Round)
        if(!stale) {
            soc?.takeIf { it in 0.0..100.0 }?.let { val x=h/2+(w-h)*(it/100).toFloat(); if(x>h/2) drawLine(color,Offset(h/2,y),Offset(x,y),3.dp.toPx(),StrokeCap.Round) }
            limit?.takeIf { it in 0.0..100.0 }?.let { val x=h/2+(w-h)*(it/100).toFloat(); drawLine(white,Offset(x,0f),Offset(x,h),1.dp.toPx(),StrokeCap.Round) }
        }
    }
}
@Composable private fun PanelIcon(page:Int,color:Color) {
    Canvas(Modifier.size(14.dp)) {
        val w=size.width; val h=size.height; val stroke=1.4.dp.toPx()
        fun line(x1:Float,y1:Float,x2:Float,y2:Float)=drawLine(color,Offset(w*x1,h*y1),Offset(w*x2,h*y2),stroke,StrokeCap.Round)
        fun outline(l:Float,t:Float,r:Float,b:Float)=drawRoundRect(color,Offset(w*l,h*t),Size(w*(r-l),h*(b-t)),CornerRadius(w*.12f),style=Stroke(stroke))
        when(page) {
            0 -> { drawCircle(color,w*.42f,style=Stroke(stroke)); line(.27f,.51f,.44f,.69f); line(.44f,.69f,.75f,.33f) }
            1,6 -> { line(.12f,.75f,.36f,.43f); line(.36f,.43f,.57f,.57f); line(.57f,.57f,.88f,.18f) }
            2 -> { outline(.08f,.26f,.85f,.76f); line(.94f,.42f,.94f,.6f); line(.31f,.5f,.62f,.5f) }
            3,10 -> { drawCircle(color,w*.42f,style=Stroke(stroke)); line(.5f,.5f,.5f,.22f); line(.5f,.5f,.72f,.59f) }
            11 -> { outline(.08f,.1f,.92f,.9f); line(.18f,.72f,.4f,.48f); line(.4f,.48f,.6f,.62f); line(.6f,.62f,.82f,.25f) }
            4 -> { repeat(3) { i -> val x=.15f+i*.3f; line(x,.85f,x,.66f-i*.24f) } }
            7 -> { outline(.1f,.1f,.9f,.9f); line(.5f,.16f,.5f,.84f); line(.16f,.5f,.84f,.5f) }
            8 -> { line(.58f,.08f,.25f,.54f); line(.25f,.54f,.65f,.54f); line(.65f,.54f,.4f,.92f) }
            9 -> { drawCircle(color,w*.23f,style=Stroke(stroke)); repeat(8) { i -> val a=i*Math.PI/4; val x=kotlin.math.cos(a).toFloat(); val y=kotlin.math.sin(a).toFloat(); line(.5f+x*.32f,.5f+y*.32f,.5f+x*.46f,.5f+y*.46f) } }
            else -> { drawCircle(color,w*.36f,style=Stroke(stroke)); drawCircle(color,w*.12f) }
        }
    }
}
@Composable private fun PageTrack(page:Int,total:Int,color:Color) {
    Canvas(Modifier.width(98.dp).height(7.dp)) {
        val step=size.width/total; val y=size.height/2
        repeat(total) { i ->
            val x=step*(i+.5f)
            if(i==page) drawLine(color,Offset(x-step*.29f,y),Offset(x+step*.29f,y),3.dp.toPx(),StrokeCap.Round)
            else drawCircle(Color(0xFF39505C),1.45.dp.toPx(),Offset(x,y))
        }
    }
}
@Composable private fun Freshness(age:Double?,hasData:Boolean,stale:Boolean) {
    val color=if(stale) amber else teal
    Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(4.dp)) {
        Canvas(Modifier.size(5.dp)) { drawCircle(color) }
        Line(if(age==null) if(hasData) "TIME UNKNOWN" else "WAITING FOR PHONE" else if(stale) "STALE ${fmt(age,"m")}" else "DATA ${fmt(age,"m")} OLD",color,9,true)
    }
}
@Composable private fun Dashboard(context: Context, d: JSONObject, clock: Long, message: String, refresh: () -> Unit) {
    val titles = listOf("WINTER READINESS", "THERMAL INTEL", "CHARGING", "DEPARTURE", "GHOST NETWORK", "ALERT SETTINGS", "FORECAST TIMELINE", "PACK SENSORS", "ELECTRICAL", "CLIMATE", "DEPARTURE DETAILS", "FORECAST ACCURACY")
    val order = dashboardPanelOrder
    val pager = rememberPagerState(pageCount = { order.size })
    val haptic=LocalHapticFeedback.current
    val doRefresh: () -> Unit = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); refresh() }
    val age = dataAge(d,clock)
    val stale = age == null || age > 5
    var edgeRevision by remember { mutableIntStateOf(0) }
    var forecastSelection by rememberSaveable { mutableIntStateOf(0) }
    DisposableEffect(context) {
        val listener=android.content.SharedPreferences.OnSharedPreferenceChangeListener { _,_ -> edgeRevision++ }
        EdgeConfig.prefs(context).registerOnSharedPreferenceChangeListener(listener)
        AlertSettings.prefs(context).registerOnSharedPreferenceChangeListener(listener)
        onDispose { EdgeConfig.prefs(context).unregisterOnSharedPreferenceChangeListener(listener); AlertSettings.prefs(context).unregisterOnSharedPreferenceChangeListener(listener) }
    }
    val config=remember(edgeRevision) { EdgeConfig.load(context) }
    val keys=listOf("now","pack","soc","departure","network","alerts","forecast","moduleSpread","packVoltage","cabin","arrivalSoc","accuracy")
    val key=when(config.metric) { "ready" -> "now"; "soc" -> "soc"; "temp" -> "pack"; else -> keys[order[pager.currentPage]] }
    val selectedForecast=if(forecastSelection==0 || slots(d).none { it.hour==forecastSelection }) d.number("pack") else slots(d).firstOrNull { it.hour==forecastSelection }?.pack
    val edge=edgeMetric(d,key,config,stale && age!=null,selectedForecast,AlertSettings.flag(context,"enabled"))
    // No observation timestamp means no valid ring, even if an old number is cached.
    val displayEdge=if(age==null && key!="alerts") edge.copy(reading=EdgeReading(null,EdgeState.UNKNOWN)) else edge
    val accent=Color(edgeColor(displayEdge.reading,config))
    val showScale=remember(edgeRevision) { EdgeConfig.prefs(context).getBoolean("showScale",false) }
    val ringLabel=when {
        displayEdge.reading.state==EdgeState.STALE -> "Ring stale"
        displayEdge.reading.state==EdgeState.UNKNOWN -> "Ring unavailable"
        config.metric!="auto" -> displayEdge.label.replace(" · "," / ").replace("–","-")
        else -> displayEdge.label.replace(" · "," / ").replace("–","-")
    }
    BoxWithConstraints(Modifier.fillMaxSize().background(Brush.radialGradient(listOf(Color(0xFF142E40),bg,Color(0xFF02080E)))), contentAlignment=Alignment.Center) {
        val size = minOf(maxWidth, maxHeight)
        Box(Modifier.size(size).background(Brush.radialGradient(listOf(accent.copy(alpha=0.09f),Color.Transparent))))
        EdgeRing(displayEdge,config,Modifier.size(size))
        HorizontalPager(state=pager, modifier=Modifier.fillMaxSize()) { position ->
            val page=order[position]
            if(page==5) { SettingsPage(context,pager.currentPage==position); return@HorizontalPager }
            if(page==6) { ForecastPage(d,stale,forecastSelection,{ forecastSelection=it },if(config.enabled) accent else cyan,if(config.enabled && showScale) ringLabel else "",position,order.size); return@HorizontalPager }
            Column(Modifier.fillMaxSize().padding(horizontal=if(size < 200.dp) 22.dp else 28.dp,vertical=10.dp), horizontalAlignment=Alignment.CenterHorizontally, verticalArrangement=Arrangement.Center) {
                Line("G H O S T", cyan, 10, true)
                Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(4.dp)) { PanelIcon(page,accent); Line(titles[page], if(config.enabled) accent else muted, 10,true) }
                Spacer(Modifier.height(4.dp))
                when(page) {
                    11 -> AccuracyPanel(d,clock,accent)
                    0 -> { Big(fmt(d.number("now")), if(stale) amber else if(config.enabled && key=="now") accent else white, 39); StatusTag(if(d.number("now")==null) "SCORE UNAVAILABLE" else "CURRENT READINESS", if(stale) amber else if(config.enabled && key=="now") accent else teal); MetricPair("PACK",fmt(d.number("pack"),"°F",1),"CHARGE",fmt(d.number("soc"),"%")); Line("Departure  ${fmt(d.number("departure"))}", if(d.number("departure")==null) amber else white, 11); Text("REFRESH",modifier=Modifier.clickable(onClick=doRefresh).padding(horizontal=8.dp,vertical=2.dp),color=cyan,fontSize=10.sp,fontWeight=FontWeight.Bold) }
                    1 -> { Big(fmt(d.number("pack"),"°F",1),if(config.enabled && key=="pack") accent else white,30); Line("${fmt(d.number("rate"),"°F/hr",1)}  /  Outside ${fmt(d.number("outside"),"°F",1)}",cyan,10); val window=recentThermalWindow(points(d,"history"),d.number("observedAt")); Graph(window?.rows.orEmpty(),emptyList(),null,49,window?.let { it.start to it.end }); Row(Modifier.fillMaxWidth().padding(start=22.dp,end=4.dp),horizontalArrangement=Arrangement.SpaceBetween) { Line("-2 hr",muted,9); Line(if(stale) "Latest" else "Now",muted,9) }; Line("Margin ${fmt(d.number("margin"),"°F",1)}",muted,10) }
                    2 -> { Big(fmt(d.number("soc"),"%"),if(config.enabled && key=="soc") accent else white,38); StatusTag(chargingLabel(d).take(26),if(stale) amber else teal); ChargeTarget(d.number("soc"),d.number("chargeLimit"),if(config.enabled && key=="soc") accent else teal,stale); MetricPair("WALL",fmt(d.number("power")," kW",2),"LIMIT",fmt(d.number("chargeLimit"),"%")); Line("Pack trend ${fmt(d.number("rate"),"°F/h",1)}",muted,10); Line("To full: ${fmt(d.number("minutesToFull")?.takeIf { it > 0 }," min")}",muted,10) }
                    3 -> { Big(fmt(d.number("departure")),if(config.enabled && key=="departure") accent else if(d.number("departure")==null) amber else white,36); StatusTag(if(d.number("departure")==null) "Score unavailable" else "Departure readiness",if(stale || d.number("departure")==null) amber else if(config.enabled && key=="departure") accent else teal); Line(date(d.number("departureAt")),white,12); MetricPair("PACK",fmt(d.number("departurePack"),"°F",1),"SOC",fmt(d.number("departureSoc"),"%",1)); Line("Arrival ${fmt(d.number("arrivalSoc"),"%",1)}",muted,10) }
                    4 -> { Big(if(d.number("fetchedAt")==null) "WAITING" else if(stale) "STALE" else "FRESH",if(stale) amber else teal,24); StatusTag("PI DATA LINK",if(stale) amber else teal); Line("AI worker: ${if(d.isNull("worker")) "Unknown" else if(d.optBoolean("worker")) "Available" else "Unavailable"}",white,11); Line("Verified sessions: ${fmt(d.number("sessions"))}",muted,11); Line(d.text("confidence")?.let { "Forecast: $it" } ?: "Forecast: unknown",muted,10); Line(message.take(40), muted,10); Text("SYNC NOW", modifier=Modifier.clickable(onClick=doRefresh).padding(5.dp),color=cyan,fontSize=12.sp,fontWeight=FontWeight.Bold) }
                    7 -> { Big(fmt(d.number("moduleSpread"),"°F",1),cyan,30); Line("MODULE TEMP SPREAD",muted,10); MetricPair("MODULE MIN",fmt(d.number("moduleMin"),"°F",1),"MODULE MAX",fmt(d.number("moduleMax"),"°F",1)); Line("Pack ${fmt(d.number("pack"),"°F",1)}",white,12); Line("Target ${fmt(d.number("thermalTarget"),"°F",1)}",muted,10) }
                    8 -> { Big(fmt(d.number("packVoltage")," V",1),cyan,30); Line("PACK VOLTAGE",muted,10); MetricPair("CURRENT",fmt(d.number("packCurrent")," A",1),"POWER",fmt(d.number("packPower")," kW",2)); Line("Signed pack readings",muted,10); Line("Wall ${fmt(d.number("power")," kW",2)}",white,12) }
                    9 -> { Big(fmt(d.number("cabin"),"°F",1),cyan,30); Line("CABIN TEMPERATURE",muted,10); MetricPair("TARGET",fmt(d.number("cabinTarget"),"°F",1),"OUTSIDE",fmt(d.number("outside"),"°F",1)); Line("Pack heater: ${flagLabel(d,"heater")}",white,11); Line("Preconditioning: ${flagLabel(d,"preconditioning")}",white,11) }
                    10 -> { Big(fmt(d.number("arrivalSoc"),"%",1),white,30); Line("PREDICTED ARRIVAL SOC",muted,10); MetricPair("TRIP",fmt(d.number("tripMiles")," mi",1),"OUTSIDE",fmt(d.number("departureOutside"),"°F",1)); Line("Precondition ${fmt(d.number("preconditionMinutes")," min")}",white,10); Line("Probability ${fmt(d.number("departureProbability")?.takeIf { it in 0.0..1.0 }?.times(100),"%")}",muted,10) }
                }
                Spacer(Modifier.height(2.dp))
                if(config.enabled && showScale) Line(ringLabel,accent,8)
                Freshness(age,d.number("fetchedAt")!=null,stale)
                PageTrack(position,order.size,if(config.enabled) accent else cyan)
            }
        }
    }
}
@Composable private fun AccuracyPanel(d:JSONObject,clock:Long,accent:Color) {
    val a=d.optJSONObject("accuracy")
    val rows=a?.optJSONArray("horizons")
    val updated=a?.number("updatedAt")
    if(a==null || a.optBoolean("error") || rows==null) {
        Big("--",muted,28)
        Line(if(a?.optBoolean("error")==true) "Recorder unavailable" else "Update phone companion",amber,11)
        return
    }
    val old=updated==null || clock/1000.0-updated>600
    Line("30 DAYS / MEAN ABS. ERROR",muted,9,true)
    Row(Modifier.fillMaxWidth().padding(horizontal=5.dp),horizontalArrangement=Arrangement.SpaceBetween) {
        Line("HORIZON",muted,8,true); Line("ERROR",muted,8,true); Line("N",muted,8,true)
    }
    for(i in 0 until rows.length()) {
        val r=rows.optJSONObject(i) ?: continue
        Row(Modifier.fillMaxWidth().padding(horizontal=5.dp,vertical=1.dp),verticalAlignment=Alignment.CenterVertically) {
            Box(Modifier.weight(1f),contentAlignment=Alignment.CenterStart) { Line("${r.optInt("hour")}h",white,11,true) }
            Box(Modifier.weight(1.4f),contentAlignment=Alignment.Center) { Line(fmt(r.number("mae"),"°F",1),if(r.optInt("matched")>0) cyan else muted,11,true) }
            Box(Modifier.weight(1f),contentAlignment=Alignment.CenterEnd) { Line(r.optInt("matched").toString(),muted,10) }
        }
    }
    Line("${a.optInt("pending")} pending / ${a.optInt("missed")} missed",muted,9)
    Line(if(old) "Recorder summary old" else if(a.optInt("matched")==0) "Collecting evidence" else "Ring: ${fmt(a.number("coverage"),"%")} matched",if(old) amber else accent,9)
}
private fun chargingLabel(d:JSONObject):String = d.text("charging")?.replace('_',' ')?.take(35) ?: if(!d.isNull("plugged") && !d.optBoolean("plugged")) "Unplugged" else "State unavailable"
private fun flagLabel(d:JSONObject,key:String)=if(d.isNull(key)) "Unknown" else if(d.optBoolean(key)) "On" else "Off"
private fun points(d:JSONObject,key:String):List<Pair<Double,Double?>> {
    val a=d.optJSONArray(key) ?: return emptyList()
    return (0 until a.length()).mapNotNull { i -> a.optJSONArray(i)?.let { p -> p.optDouble(0).takeIf { it.isFinite() }?.let { t -> t to p.optDouble(1).takeIf { it.isFinite() } } } }.sortedBy { it.first }
}
private data class Slot(val hour:Int,val time:Double,val pack:Double?,val outside:Double?)
private fun slots(d:JSONObject):List<Slot> {
    val a=d.optJSONArray("forecast") ?: return emptyList(); val generated=d.number("generatedAt")
    return (0 until a.length()).mapNotNull { i ->
        val p=a.optJSONArray(i) ?: return@mapNotNull null
        val ts=p.optDouble(0); val hour=forecastHour(generated,ts,p.optDouble(2).takeIf { it.isFinite() }) ?: return@mapNotNull null
        Slot(hour,ts,p.optDouble(1).takeIf { it.isFinite() },p.optDouble(3).takeIf { it.isFinite() })
    }.distinctBy { it.hour }.sortedBy { it.hour }
}
@Composable private fun Graph(h:List<Pair<Double,Double?>>, f:List<Pair<Double,Double?>>, selected:Double?, heightDp:Int=58, timeRange:Pair<Double,Double>?=null) {
    val all=h+f; val valid=all.filter { it.second!=null }
    if(valid.isEmpty()) { Line("Temperature graph unavailable",muted,11); return }
    val minT=timeRange?.first ?: all.minOf { it.first }; val maxT=timeRange?.second ?: all.maxOf { it.first }; val lo=valid.minOf { it.second!! }; val hi=valid.maxOf { it.second!! }
    val low=lo-0.5; val high=hi+0.5
    Row(Modifier.fillMaxWidth(),verticalAlignment=Alignment.CenterVertically) {
        Column(Modifier.height(heightDp.dp).padding(end=4.dp),verticalArrangement=Arrangement.SpaceBetween) { Line(fmt(high,"°",0),muted,9); Line(fmt(low,"°",0),muted,9) }
        Canvas(Modifier.weight(1f).height(heightDp.dp)) {
            val pad=4.dp.toPx(); val width=(size.width-2*pad).coerceAtLeast(1f); val height=(size.height-2*pad).coerceAtLeast(1f)
            fun x(t:Double)=pad+((t-minT)/max(1.0,maxT-minT)*width).toFloat()
            fun pt(p:Pair<Double,Double?>)=Offset(x(p.first),pad+height-((p.second!!-low)/(high-low)*height).toFloat())
            repeat(3) { i -> val y=pad+height*i/2; drawLine(Color(0xFF345062),Offset(pad,y),Offset(size.width-pad,y),1f,pathEffect=PathEffect.dashPathEffect(floatArrayOf(3.dp.toPx(),3.dp.toPx()))) }
            fun series(rows:List<Pair<Double,Double?>>,color:Color,dashed:Boolean) {
                rows.zipWithNext().forEach { (a,b) -> if(a.second!=null && b.second!=null && (b.first-a.first<=if(dashed) 3900.0 else 900.0)) drawLine(color,pt(a),pt(b),2.dp.toPx(),cap=StrokeCap.Round,pathEffect=if(dashed) PathEffect.dashPathEffect(floatArrayOf(7f,5f)) else null) }
                if(!dashed) rows.lastOrNull { it.second!=null }?.let { drawCircle(color,3.dp.toPx(),pt(it)) }
                else rows.filter { it.second!=null }.forEach { drawCircle(color,2.dp.toPx(),pt(it)) }
            }
            h.zipWithNext().forEach { (a,b) ->
                if(a.second!=null && b.second!=null && b.first-a.first<=900) {
                    val pa=pt(a); val pb=pt(b)
                    val fill=Path().apply { moveTo(pa.x,pad+height); lineTo(pa.x,pa.y); lineTo(pb.x,pb.y); lineTo(pb.x,pad+height); close() }
                    drawPath(fill,Brush.verticalGradient(listOf(Color(0xFF65C9FF).copy(alpha=.27f),Color.Transparent),startY=pad,endY=pad+height))
                }
            }
            series(h,Color(0xFF82CFFF),false); series(f,teal,true)
            selected?.let { t -> val px=x(t); drawLine(Color.LightGray,Offset(px,pad),Offset(px,pad+height),1.dp.toPx()); valid.firstOrNull { it.first==t }?.let { drawCircle(Color.White,4.dp.toPx(),pt(it)) } }
        }
    }
}
@Composable private fun SettingsPage(c: Context, active: Boolean) {
    var revision by remember { mutableIntStateOf(0) }
    var voiceStatus by remember { mutableStateOf("") }
    LaunchedEffect(active) { while(active) { voiceStatus=AlertSettings.prefs(c).getString("voiceStatus","Not tested") ?: "Not tested"; delay(1000) } }
    val enabled=remember(revision) { AlertSettings.flag(c,"enabled") }
    val scroll=rememberScrollState()
    val focus=remember { FocusRequester() }
    LaunchedEffect(active) { if(active) focus.requestFocus() }
    Column(Modifier.fillMaxSize().onRotaryScrollEvent { scroll.dispatchRawDelta(it.verticalScrollPixels); true }.focusRequester(focus).focusable().verticalScroll(scroll).padding(horizontal=24.dp,vertical=30.dp),horizontalAlignment=Alignment.CenterHorizontally,verticalArrangement=Arrangement.spacedBy(7.dp)) {
        Line("G H O S T",cyan,10,true); Line("ALERT SETTINGS",white,13,true)
        EdgeSettings(c,revision) { revision++ }
        fun toggle(key: String,default: Boolean) { AlertSettings.set(c,key,!AlertSettings.flag(c,key,default)); revision++ }
        SettingButton("Alerts",if(enabled) "ON" else "OFF") { toggle("enabled",false); if(AlertSettings.flag(c,"enabled")) Alerts.evaluate(c,Snapshot.load(c)) }
        val muteUntil=remember(revision) { AlertSettings.prefs(c).getLong("muteUntil",0L) }
        val mutedNow=muteUntil>System.currentTimeMillis()
        SettingButton("Mute audio / alerts",if(mutedNow) "Resume" else "2 hours") { AlertSettings.prefs(c).edit().putLong("muteUntil",if(mutedNow) 0L else System.currentTimeMillis()+7200000L).apply(); revision++ }
        SettingButton("Vibration",if(AlertSettings.flag(c,"vibrate",true)) "ON" else "OFF") { toggle("vibrate",true) }
        SettingButton("Spoken alerts",if(AlertSettings.flag(c,"voice")) "ON" else "OFF") { toggle("voice",false) }
        Line("VOICE BRIEFINGS",cyan,11,true)
        SettingButton("Hourly briefing",if(AlertSettings.flag(c,"hourlyBriefing")) "ON" else "OFF") { toggle("hourlyBriefing",false); HourlyBriefings.request(c) }
        SettingButton("Briefing detail",if(AlertSettings.flag(c,"shortBriefing")) "Short" else "Full") { toggle("shortBriefing",false) }
        SettingButton("Speak stale status",if(AlertSettings.flag(c,"briefStale")) "ON" else "OFF") { toggle("briefStale",false); HourlyBriefings.request(c) }
        SettingButton("Speak briefing now","PLAY") { Voice.say(c,briefing(c)) }
        var hourlyStatus by remember { mutableStateOf("") }
        LaunchedEffect(active) { while(active) { hourlyStatus=HourlyBriefings.status(c); delay(2000) } }
        Line(hourlyStatus,muted,10)
        Line("Hourly timing may vary. Quiet hours and mute apply.",muted,9)
        SettingButton("Quiet hours 10pm–7am",if(AlertSettings.flag(c,"quiet")) "ON" else "OFF") { toggle("quiet",false) }
        SettingButton("Cold pack",if(AlertSettings.flag(c,"cold",true)) "ON" else "OFF") { toggle("cold",true) }
        SettingButton("Cold threshold","${AlertSettings.threshold(c,"coldLimit",40)}°F") { val v=AlertSettings.threshold(c,"coldLimit",40); AlertSettings.setThreshold(c,"coldLimit",if(v>=55) 25 else v+5); revision++ }
        ThermalAlertSettings(c,revision) { revision++ }
        SettingButton("Low charge",if(AlertSettings.flag(c,"lowSoc",true)) "ON" else "OFF") { toggle("lowSoc",true) }
        SettingButton("Charge threshold","${AlertSettings.threshold(c,"socLimit",20)}%") { val v=AlertSettings.threshold(c,"socLimit",20); AlertSettings.setThreshold(c,"socLimit",if(v>=40) 10 else v+5); revision++ }
        SettingButton("Departure alert",if(AlertSettings.flag(c,"departure",true)) "ON" else "OFF") { toggle("departure",true) }
        SettingButton("Readiness threshold","${AlertSettings.threshold(c,"readyLimit",70)}") { val v=AlertSettings.threshold(c,"readyLimit",70); AlertSettings.setThreshold(c,"readyLimit",if(v>=90) 50 else v+10); revision++ }
        SettingButton("Charge interruption",if(AlertSettings.flag(c,"chargeInterrupted",true)) "ON" else "OFF") { toggle("chargeInterrupted",true) }
        SettingButton("Stale data",if(AlertSettings.flag(c,"stale",true)) "ON" else "OFF") { toggle("stale",true) }
        SettingButton("Notification access","OPEN") { c.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE,c.packageName)) }
        SettingButton("Test voice","PLAY") { Voice.say(c,"GHOST Winter Intelligence voice alerts are ready.") }
        Line(voiceStatus,if(voiceStatus.contains("completed",true)) teal else amber,11)
        SettingButton("Sound settings","OPEN") { runCatching { c.startActivity(Intent(Settings.ACTION_SOUND_SETTINGS)) } }
        SettingButton("Speech settings","OPEN") { runCatching { c.startActivity(Intent("com.android.settings.TTS_SETTINGS")) }.onFailure { Voice.say(c,"GHOST voice test") } }
        Line("Swipe sideways for other panels",muted,10)
    }
}
@Composable private fun ThermalAlertSettings(c:Context,revision:Int,changed:()->Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    val selected=remember(revision) { ThermalAlerts.options.count { AlertSettings.flag(c,it.first) } }
    SettingButton("Thermal voice alerts",if(expanded) "CLOSE" else "$selected/7") { expanded=!expanded }
    if(!expanded) return
    Line("THERMAL ALERTS",cyan,11,true)
    for((key,label) in ThermalAlerts.options) {
        SettingButton(label,if(AlertSettings.flag(c,key)) "ON" else "OFF") { AlertSettings.set(c,key,!AlertSettings.flag(c,key)); changed() }
    }
    fun cycle(key:String,default:Int,choices:List<Int>) {
        val current=AlertSettings.threshold(c,key,default)
        AlertSettings.setThreshold(c,key,choices.firstOrNull { it>current } ?: choices.first()); changed()
    }
    SettingButton("Cooling threshold","${AlertSettings.threshold(c,"rapidCoolingLimit",5)}°F/hr") { cycle("rapidCoolingLimit",5,listOf(2,3,4,5,6,8,10)) }
    SettingButton("Warming threshold","${AlertSettings.threshold(c,"warmingLimit",2)}°F/hr") { cycle("warmingLimit",2,listOf(1,2,3,4,5,8,10)) }
    SettingButton("Forecast cold limit","${AlertSettings.threshold(c,"predictedColdLimit",35)}°F") { cycle("predictedColdLimit",35,(20..55 step 5).toList()) }
    SettingButton("Forecast warning lead","${AlertSettings.threshold(c,"coldForecastHours",2)} hr") { cycle("coldForecastHours",2,listOf(1,2,3,4,6)) }
    SettingButton("Module spread limit","${AlertSettings.threshold(c,"moduleSpreadLimit",5)}°F") { cycle("moduleSpreadLimit",5,listOf(2,3,5,7,10,15)) }
    SettingButton("Stable duration","${AlertSettings.threshold(c,"stableMinutes",10)} min") { cycle("stableMinutes",10,listOf(5,10,15,20,30)) }
    Line("Recovery uses cold limit + 2°F. Forecast alerts require medium or high confidence. Monitoring limits only.",muted,10)
}

@Composable private fun SettingButton(label: String,value: String,action: ()->Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min=40.dp).clip(RoundedCornerShape(16.dp)).background(Color(0xFF173344)).clickable(onClick=action).padding(horizontal=10.dp,vertical=7.dp),verticalAlignment=Alignment.CenterVertically) {
        Text(label,modifier=Modifier.weight(1f),color=white,fontSize=11.sp,maxLines=2)
        Text(value,color=cyan,fontSize=11.sp,fontWeight=FontWeight.Bold)
    }
}

@Composable private fun AmbientPanel(c:Context,d:JSONObject,clock:Long) {
    val valid=dataAge(d,clock)?.let { it<=5 }==true
    val shift=((clock/60000L)%3-1).toInt()
    Box(Modifier.fillMaxSize().background(Color.Black),contentAlignment=Alignment.Center) {
        val config=EdgeConfig.load(c)
        if(config.enabled && config.ambient) EdgeRing(edgeMetric(d,"now",config,!valid),config,Modifier.fillMaxSize().padding(8.dp).offset(x=(shift*2).dp,y=(shift*2).dp),true)
        Column(Modifier.offset(x=(shift*3).dp,y=(shift*2).dp),horizontalAlignment=Alignment.CenterHorizontally) {
            Line("GHOST",Color.Gray,11)
            Big(SimpleDateFormat("h:mm",Locale.US).format(Date(clock)),Color.LightGray,28)
            Line(if(valid) "Pack ${fmt(d.number("pack"),"°F")} / ${fmt(d.number("soc"),"%")}" else "Telemetry stale",Color.Gray,12)
        }
    }
}
@Composable private fun ForecastPage(d:JSONObject,stale:Boolean,selected:Int,onSelect:(Int)->Unit,accent:Color,ringLabel:String,position:Int,pageCount:Int) {
    val forecast=slots(d); val generated=d.number("generatedAt")
    val choices=listOf(0)+forecast.map { it.hour }
    val hour=selected.takeIf { it in choices } ?: 0
    val index=choices.indexOf(hour); val sample=forecast.firstOrNull { it.hour==hour }
    val haptic=LocalHapticFeedback.current
    fun select(i:Int) { onSelect(choices[i.coerceIn(0,choices.lastIndex)]); haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove) }
    val value=if(hour==0) d.number("pack") else sample?.pack
    val curve=generated?.let { listOf(it to d.number("pack")) }.orEmpty()+forecast.map { it.time to it.pack }
    Column(Modifier.fillMaxSize().padding(horizontal=26.dp,vertical=8.dp),horizontalAlignment=Alignment.CenterHorizontally,verticalArrangement=Arrangement.Center) {
        Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(4.dp)) { PanelIcon(6,accent); Line("GHOST FORECAST",accent,10,true) }
        Big(if(hour==0) "Now" else "+$hour hr",white,22)
        Big(if(stale) "—" else fmt(value,"°F",1),accent,22)
        Line(if(stale) "STALE TELEMETRY" else if(value==null) "Prediction unavailable" else if(hour==0) "Current pack" else "Predicted pack",if(stale || value==null) amber else muted,10)
        Graph(emptyList(),if(stale) emptyList() else curve,if(stale) null else sample?.time ?: generated,42)
        Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.SpaceEvenly,verticalAlignment=Alignment.CenterVertically) {
            Text("−",Modifier.clickable(enabled=index>0 && !stale) { select(index-1) }.padding(horizontal=9.dp,vertical=3.dp),color=if(index>0 && !stale) cyan else muted,fontSize=20.sp)
            Line(if(forecast.isEmpty()) "No hours" else "+${forecast.last().hour}h max",muted,10)
            Text("+",Modifier.clickable(enabled=index<choices.lastIndex && !stale) { select(index+1) }.padding(horizontal=9.dp,vertical=3.dp),color=if(index<choices.lastIndex && !stale) cyan else muted,fontSize=20.sp)
        }
        if(choices.size>1 && !stale) Canvas(Modifier.fillMaxWidth().height(17.dp).pointerInput(choices) { detectTapGestures { pos -> select(kotlin.math.round(pos.x/size.width.coerceAtLeast(1)*choices.lastIndex).toInt()) } }) {
            val pad=5.dp.toPx(); val w=(size.width-2*pad).coerceAtLeast(1f); val y=size.height/2
            drawLine(Color(0xFF365468),Offset(pad,y),Offset(pad+w,y),2.dp.toPx(),cap=StrokeCap.Round)
            choices.forEachIndexed { i,_ -> drawCircle(if(i==index) cyan else muted,if(i==index) 4.dp.toPx() else 1.5.dp.toPx(),Offset(pad+w*i/choices.lastIndex,y)) }
        }
        Line(if(stale) "Forecast stale" else (if(hour>0) "Out ${fmt(sample?.outside,"°F",1)} / " else "") + (d.text("confidence")?.take(18) ?: "Confidence unknown"),muted,9)
        if(ringLabel.isNotEmpty()) Line(ringLabel,accent,8)
        PageTrack(position,pageCount,accent)
    }
}

@Composable private fun EdgeSettings(c:Context,revision:Int,changed:()->Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    val config=remember(revision) { EdgeConfig.load(c) }
    val p=EdgeConfig.prefs(c)
    fun save(key:String,value:Any) {
        val e=p.edit()
        when(value) { is Boolean -> e.putBoolean(key,value); is Int -> e.putInt(key,value); is String -> e.putString(key,value) }
        e.apply(); changed(); updateSurfaces(c)
    }
    fun cycle(v:Int,choices:List<Int>):Int=choices.firstOrNull { it>v } ?: choices.firstOrNull() ?: v
    SettingButton("Edge Intelligence",if(expanded) "CLOSE" else "OPEN") { expanded=!expanded }
    if(!expanded) return
    Line("EDGE RING",cyan,12,true)
    SettingButton("Edge ring",if(config.enabled) "ON" else "OFF") { save("enabled",!config.enabled) }
    val modes=listOf("auto","ready","soc","temp")
    val modeNames=mapOf("auto" to "Auto","ready" to "Ready","soc" to "SOC","temp" to "Pack")
    SettingButton("Dashboard metric",modeNames[config.metric]?:"Auto") { save("metric",modes[(modes.indexOf(config.metric)+1)%modes.size]) }
    val tileModes=listOf("soc","now","pack","departure")
    SettingButton("Tile metric",mapOf("soc" to "Charge","now" to "Ready","pack" to "Pack","departure" to "Departure")[config.tile]?:"Charge") { save("tile",tileModes[(tileModes.indexOf(config.tile)+1)%tileModes.size]) }
    val themes=listOf("state","cyan","green")
    SettingButton("Ring colors",config.theme.replaceFirstChar { it.uppercase() }) { save("theme",themes[(themes.indexOf(config.theme)+1)%themes.size]) }
    SettingButton("Ring thickness","${config.thickness} dp") { save("thickness",cycle(config.thickness,listOf(2,4,6,8,10))) }
    SettingButton("Ring scale label",if(p.getBoolean("showScale",false)) "ON" else "OFF") { save("showScale",!p.getBoolean("showScale",false)) }
    SettingButton("Tick marks",if(config.ticks) "ON" else "OFF") { save("ticks",!config.ticks) }
    SettingButton("Animation",if(config.animate) "ON" else "OFF") { save("animate",!config.animate) }
    SettingButton("Warning pulse",if(config.pulse) "ON" else "OFF") { save("pulse",!config.pulse) }
    SettingButton("Ambient ring",if(config.ambient) "ON" else "OFF") { save("ambient",!config.ambient) }
    Line("READINESS COLORS",cyan,10,true)
    SettingButton("Red below","${config.low}") { save("low",cycle(config.low,(0 until config.high step 10).toList())) }
    SettingButton("Green from","${config.high}") { save("high",cycle(config.high,((config.low+1)..100).filter { it%10==0 })) }
    Line("CHARGE COLORS",cyan,10,true)
    SettingButton("Red below","${config.socLow}%") { save("socLow",cycle(config.socLow,(0 until config.socHigh step 10).toList())) }
    SettingButton("Green from","${config.socHigh}%") { save("socHigh",cycle(config.socHigh,((config.socLow+1)..100).filter { it%10==0 })) }
    Line("TEMPERATURE COLORS",cyan,10,true)
    SettingButton("Blue below","${config.cold}°F") { save("cold",cycle(config.cold,listOf(0,20,30,40,50,60).filter { it+5<=config.warm })) }
    SettingButton("Amber from","${config.warm}°F") { save("warm",cycle(config.warm,(70..115 step 5).filter { it>=config.cold+5 && it+5<=config.hot })) }
    SettingButton("Red from","${config.hot}°F") { save("hot",cycle(config.hot,(85..180 step 5).filter { it>=config.warm+5 })) }
    SettingButton("Pack scale start","${config.tempMin}°F") { save("tempMin",cycle(config.tempMin,listOf(-40,-20,0))) }
    SettingButton("Pack scale end","${config.tempMax}°F") { save("tempMax",cycle(config.tempMax,listOf(100,120,140,160,180))) }
    SettingButton("Spread scale end","${config.spreadMax}°F") { save("spreadMax",cycle(config.spreadMax,listOf(5,10,15,20,30))) }
    SettingButton("Voltage scale end","${config.voltsMax}V") { save("voltsMax",cycle(config.voltsMax,listOf(400,450,500,550,600))) }
    SettingButton("Cabin scale end","${config.cabinMax}°F") { save("cabinMax",cycle(config.cabinMax,listOf(90,100,120,150))) }
    Line("Visual thresholds only. Not vehicle safety limits.",muted,10)
    SettingButton("Reset ring settings","RESET") { p.edit().clear().apply(); changed(); updateSurfaces(c) }
}
