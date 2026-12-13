package com.ghost.winter.phone

import android.app.Activity
import android.app.Dialog
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import java.util.Locale
import java.util.concurrent.Executors

/** Native companion extension: no web server, no new permissions, no fabricated chip counters. */
internal object EdgeAdaptivePanel {
    private val bg=Color.rgb(6,19,27); private val panel=Color.rgb(10,34,48)
    private val cyan=Color.rgb(63,212,255); private val violet=Color.rgb(150,128,255)
    private val green=Color.rgb(89,224,165); private val muted=Color.rgb(134,169,189); private val white=Color.rgb(235,247,252)
    private fun dp(a: Activity,n: Int)=(n*a.resources.displayMetrics.density+.5f).toInt()
    private fun card(a: Activity)=GradientDrawable().apply { setColor(panel); cornerRadius=dp(a,12).toFloat(); setStroke(dp(a,1),Color.rgb(29,76,97)) }
    private fun label(a: Activity,s: String, size: Float=14f,c: Int=white)=TextView(a).apply { text=s; textSize=size; setTextColor(c); setPadding(dp(a,8),dp(a,5),dp(a,8),dp(a,5)) }
    private fun button(a: Activity,s: String, click: ()->Unit)=Button(a).apply { text=s; isAllCaps=false; setTextColor(cyan); background=card(a); setOnClickListener { click() } }
    fun attach(a: Activity) {
        val content=a.findViewById<View>(android.R.id.content) as? FrameLayout ?: return
        if(content.childCount != 1 || content.findViewWithTag<View>("ghost-adaptive-button")!=null) return
        val old=content.getChildAt(0)
        val wrapper=LinearLayout(a).apply { orientation=LinearLayout.VERTICAL; setBackgroundColor(bg) }
        content.removeView(old)
        wrapper.addView(button(a,"Adaptive compute / research productivity") { open(a) }.apply { tag="ghost-adaptive-button" },LinearLayout.LayoutParams(-1,dp(a,44)))
        wrapper.addView(old,LinearLayout.LayoutParams(-1,0,1f))
        content.addView(wrapper,FrameLayout.LayoutParams(-1,-1))
    }
    private data class Summary(val details:String,val backend:String,val work:String,val energy:String,val bars:Array<IntArray>,val probe:String)
    private fun number(v: Long)=String.format(Locale.US,"%,d",v)
    private fun read(a: Activity, period:Long): Summary {
        val t=ComputeTelemetry.get(a); val now=System.currentTimeMillis(); val start=now-period
        val jobs=t.jobs(start,10000); val accepted=jobs.filter { it.state=="Accepted" && it.at<=now }
        val certified=accepted.filter { it.data.optString("validation").startsWith("PI_") }
        val bars=Array(3){IntArray(12)}; val names=listOf("CPU","GPU","NPU")
        fun group(d:JSONObject): Int = when(d.optString("backend")) { "ARM CPU"->0; "OpenGL ES GPU"->1; "Qualcomm HTP"->2; else->-1 }
        val totals=LongArray(3); val counts=LongArray(3); val elapsed=LongArray(3)
        var fits=0L; var inferences=0L; var timedInferences=0L; var inferenceNs=0L; var measured=0L
        for(j in certified) {
            val d=j.data; val group=group(d); val n=d.optLong("inferences",0).coerceAtLeast(0)
            val ns=d.optLong("compute_ns",0).takeIf { it>0 } ?: (d.optLong("duration_ms",0).coerceAtLeast(0)*1_000_000L)
            fits+=d.optLong("candidate_count",0).coerceAtLeast(0); inferences+=n; measured+=ns
            if(n>0 && ns>0) { timedInferences+=n; inferenceNs+=ns }
            if(group>=0) { counts[group]++; if(n>0 && ns>0){totals[group]+=n;elapsed[group]+=ns}; EdgeAdaptiveMath.bucket(j.at,start,now,12)?.let { bars[group][it]++ } }
        }
        val combinedRate=EdgeAdaptiveMath.rate(timedInferences,inferenceNs)?.let { String.format(Locale.US,"%,.0f",it) } ?: "Unavailable"
        val rows=names.indices.joinToString("\n") { i -> "${names[i]}: ${number(counts[i])} certified · "+(EdgeAdaptiveMath.rate(totals[i],elapsed[i])?.let { String.format(Locale.US,"%,.0f inference/s",it) } ?: "no timed inference") }
        val w=t.work; val p=edgePower(a); val temp=p.fahrenheit?.let { String.format(Locale.US,"%.1f °F",it) } ?: "Unavailable"
        val last=t.getRecord("adaptive-last-dispatch-v1")
        val probe=t.getRecord(EdgeAdaptiveCompute.PROBE_KEY)
        val power=t.energy(start)
        val energy=if(power!=null && power.isFinite() && power>0) String.format(Locale.US,"%.3f Wh sampled whole-phone discharge. Not chip/research energy; charging intervals excluded.",power) else "Discharge energy unavailable for selected period. No chip-level Wh estimate."
        val pr=if(probe==null) "No comparison recorded. Run after a real replay has been accepted." else {
            val b=probe.optJSONObject("backends") ?: JSONObject()
            "${probe.optInt("rows")} matched cached rows · ${probe.optString("status")}\n"+listOf("CPU","GPU","NPU requested").joinToString("\n") { n ->
                val v=b.optJSONObject(n); val ms=v?.optLong("wall_ns",0)?.takeIf{it>0}?.let{String.format(Locale.US,"%.3f ms",it/1e6)}?:"—"
                "$n: $ms · ${v?.optString("status")?:"Not measured"}" }
        }
        val reason=EdgePreferences.get(a).getString("reason","Unknown")
        return Summary("${number(certified.size.toLong())} Pi-certified receipts · ${number(accepted.size.toLong())} accepted\n${number(fits)} reported candidate fits · ${number(inferences)} verified inferences\nTimed inference throughput: $combinedRate /s\n${String.format(Locale.US,"%.2f",measured/3.6e12)} h recorded certified compute time\n${number((jobs.size-accepted.size).toLong())} non-accepted recorded events${if(jobs.size==10000) " · latest 10,000 only" else ""}", rows,
            "Battery ${p.percent}% · $temp\nPolicy: $reason\n${w?.let{"${it.category}\n${it.backend} · ${it.phase} · ${it.steps}/${it.total} steps"}?:"No active local assignment"}\n${last?.let{"Last replay: ${it.optString("backend")} · ${it.optString("reason")}"}?:"No adaptive replay measured yet"}",energy,bars,pr)
    }
    fun open(a: Activity) {
        val d=Dialog(a); val handler=Handler(Looper.getMainLooper()); val executor=Executors.newSingleThreadExecutor()
        val root=LinearLayout(a).apply { orientation=LinearLayout.VERTICAL; setBackgroundColor(bg); setPadding(dp(a,12),dp(a,12),dp(a,12),dp(a,12)) }
        root.addView(label(a,"GHOST EDGE / ADAPTIVE COMPUTE",12f,cyan)); root.addView(label(a,"Research command center",22f))
        val tabs=LinearLayout(a); root.addView(tabs); var period=86400000L
        val scroll=ScrollView(a); val body=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL};scroll.addView(body);root.addView(scroll,LinearLayout.LayoutParams(-1,0,1f))
        fun section(title:String):TextView { val box=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;background=card(a)}; val lp=LinearLayout.LayoutParams(-1,-2).apply{topMargin=dp(a,9)};body.addView(box,lp);box.addView(label(a,title,12f,cyan));return label(a,"Reading local observations...",14f).also{box.addView(it)} }
        val active=section("LIVE WORKER / POWER POLICY");val stats=section("SCIENTIFIC CONTRIBUTION");val backend=section("CERTIFIED BACKEND PRODUCTIVITY")
        val plot=object: View(a){var bars=Array(3){IntArray(12)};private val paint=Paint(Paint.ANTI_ALIAS_FLAG);override fun onDraw(c:Canvas){super.onDraw(c);val colors=intArrayOf(cyan,violet,green);val max=bars[0].indices.maxOf { i->bars.sumOf{it[i]} }.coerceAtLeast(1);val dx=width/12f;for(i in 0..11){var y=height-8f;for(j in 0..2){val h=(height-16f)*bars[j][i]/max;paint.color=colors[j];c.drawRect(i*dx+2,y-h,(i+1)*dx-2,y,paint);y-=h}}}}
        body.addView(plot,LinearLayout.LayoutParams(-1,dp(a,100)));body.addView(label(a,"Certified jobs by time bucket · CPU cyan / GPU violet / HTP green",11f,muted))
        val energy=section("ENERGY / MEASUREMENT LIMITS");val probe=section("MATCHED CPU / GPU / HTP COMPARISON")
        body.addView(button(a,"Request comparison when worker is idle + plugged in") { EdgePreferences.get(a).edit().putBoolean(EdgeAdaptiveCompute.REQUEST,true).apply(); probe.text="Comparison requested. Waiting for an idle, thermally eligible worker and cached replay." })
        body.addView(label(a,"GPU/NPU utilization counters are unavailable here. Backend attribution uses actual receipts, not estimated chip load.",12f,muted));root.addView(button(a,"Close") { d.dismiss() })
        d.setContentView(root);d.setOnDismissListener{handler.removeCallbacksAndMessages(null);executor.shutdownNow()};d.show();d.window?.setLayout(-1,-1)
        var busy=false
        fun refresh(){if(!d.isShowing||busy)return;busy=true;val requested=period;executor.execute{val s=runCatching{read(a,requested)};handler.post{busy=false;if(d.isShowing&&requested==period){s.onSuccess{active.text=it.work;stats.text=it.details;backend.text=it.backend;energy.text=it.energy;probe.text=it.probe;plot.bars=it.bars;plot.invalidate()}.onFailure{active.text="Telemetry read failed: ${it.javaClass.simpleName}"}}}}}
        for((name,ms) in listOf("15m" to 900000L,"1h" to 3600000L,"24h" to 86400000L,"7d" to 604800000L,"30d" to 2592000000L)) tabs.addView(button(a,name){period=ms;refresh()},LinearLayout.LayoutParams(0,dp(a,44),1f))
        val loop=object:Runnable{override fun run(){if(d.isShowing){refresh();handler.postDelayed(this,5000)}}};handler.post(loop)
    }
}