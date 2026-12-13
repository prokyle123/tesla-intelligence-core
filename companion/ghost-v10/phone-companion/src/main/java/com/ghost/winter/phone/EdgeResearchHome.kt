package com.ghost.winter.phone

import android.app.Activity
import android.content.Intent
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.util.Locale
import java.util.concurrent.Executors

/** Presentation only. Original MainActivity and its service/bootstrap lifecycle remain intact. */
internal object EdgeResearchHome {
    private const val TAG="ghost-research-home-v1"
    fun attach(a: Activity) {
        val content=a.findViewById<View>(android.R.id.content) as? FrameLayout ?: return
        if(content.findViewWithTag<View>(TAG)!=null) return
        if(content.childCount!=1) { Log.w("GhostResearchHome","Original layout not singular; retaining existing screen"); return }
        val old=content.getChildAt(0)
        val oldParams=old.layoutParams
        val ui=Home(a,old)
        content.removeView(old)
        try {
            ui.install(oldParams)
            content.addView(ui.root,FrameLayout.LayoutParams(-1,-1))
        } catch (e:Exception) {
            (old.parent as? ViewGroup)?.removeView(old)
            (ui.root.parent as? ViewGroup)?.removeView(ui.root)
            content.addView(old,oldParams)
            Log.e("GhostResearchHome","Research home unavailable; original restored",e)
        }
    }

    private val bg=Color.rgb(6,19,27); private val card=Color.rgb(10,34,48)
    private val line=Color.rgb(29,66,82); private val ink=Color.rgb(238,248,252)
    private val muted=Color.rgb(134,169,189); private val cyan=Color.rgb(63,212,255)
    private val purple=Color.rgb(148,130,255); private val green=Color.rgb(89,224,165)
    private val amber=Color.rgb(255,193,87)
    private val palette=intArrayOf(cyan,purple,green,muted)
    private fun fmt(n:Long)=String.format(Locale.US,"%,d",n)
    private fun decimal(n:Double?,digits:Int=1)=n?.takeIf{it.isFinite()}?.let{String.format(Locale.US,"%.${digits}f",it)} ?: "—"
    private fun duration(ns:Long):String { val s=ns.coerceAtLeast(0)/1_000_000_000; return if(s>=3600) "${s/3600}h ${(s%3600)/60}m" else if(s>=60) "${s/60}m ${s%60}s" else if(s>0) "${s}s" else if(ns>0) "<1s" else "—" }
    private enum class Series(val title:String,val short:String,val timing:Boolean=false) {
        JOBS("Pi-accepted jobs","Jobs"), FITS("Reported candidate fits","Fits"), INFERENCE("Verified inferences","Inference"), COMPUTE("Recorded compute time","Compute",true),
        CERTIFIED("Pi-certified jobs","Certified"), REPLAY("Accepted replay jobs","Replays"), TRAINING("Accepted training gradient steps","Train steps"), STUDIES("Accepted study jobs","Studies"),
        FAILURES("Recorded local failure events","Failures"), ELAPSED("Recorded job elapsed time","Elapsed",true), VERIFY("Recorded Pi verification time","Pi verify",true), QUEUE("Recorded first queue wait time","Queue wait",true),
        SIMULATIONS("Reported simulation evaluations","Simulations"), UPDATES("Reported row-gradient updates","Grad updates"), TIMED("Accepted jobs with compute timing","Timed jobs"), REJECTED("Recorded rejected submissions","Rejected")
    }
    private fun age(at:Long,now:Long=System.currentTimeMillis()):String { if(at<=0||at>now)return "Unavailable";val m=(now-at)/60000;return when { m<1 -> "Just now";m<60 -> "${m}m ago";m<1440 -> "${m/60}h ${m%60}m ago";else -> "${m/1440}d ago" } }
    private data class History(val certified:Int,val accepted:Int,val rejected:Int,val failures:Int,val fits:Long,val inference:Long,val computeNs:Long,val elapsedNs:Long,val charts:Array<Array<LongArray>>,val counts:LongArray,val rate:DoubleArray,val energy:Double?,val capped:Boolean,val recent:String,val lastCert:Long,val timed:Int,val failuresRecent:String,val coverageByMetric:IntArray,val kindCounts:IntArray,val medianMs:Double?,val p95Ms:Double?)
    private fun history(t:ComputeTelemetry,start:Long,end:Long):History {
        val jobs=t.jobs(start,10000).filter{it.at<=end}
        val accepted=jobs.filter{it.state=="Accepted"}
        val cert=accepted.filter{it.data.optString("validation").startsWith("PI_")}
        // A locally persisted Accepted receipt is a Pi acknowledgement; count replay
        // observations even if the validation label is from a different protocol.
        val charts=Array(Series.values().size){Array(4){LongArray(24)}};val coverageByMetric=IntArray(Series.values().size);val kindCounts=IntArray(4);val times=ArrayList<Double>();val counts=LongArray(4);val inf=LongArray(4);val ns=LongArray(4)
        var fits=0L;var inferences=0L;var compute=0L;var elapsed=0L;var timed=0
        for(j in accepted) {
            val d=j.data;val b=EdgeResearchUiMath.backend(d.optString("backend"))
            val n=if(d.optString("kind")=="replay") d.optLong("inferences",0).coerceAtLeast(0) else 0L
            inferences+=n
            val time=d.optLong("compute_ns",0).coerceAtLeast(0)
            if(n>0&&time>0){inf[b]+=n;ns[b]+=time}
            val kind=d.optString("kind")
            kindCounts[when(kind){"study"->0;"replay"->1;"train"->2;else->3}]++
            val bucket=EdgeResearchUiMath.bucket(j.at,start,end,24)
            fun record(metric:Series,value:Long){ if(bucket!=null){charts[metric.ordinal][b][bucket]+=value.coerceAtLeast(0);coverageByMetric[metric.ordinal]++} }
            fun field(metric:Series,key:String,scale:Double=1.0){
                val value=d.optDouble(key,Double.NaN)
                if(value.isFinite()&&value>=0&&value*scale<1e18)record(metric,(value*scale).toLong())
            }
            record(Series.JOBS,1);if(kind=="replay"){record(Series.REPLAY,1);if(d.has("inferences")&&!d.isNull("inferences"))record(Series.INFERENCE,n)}
            if(kind=="study")record(Series.STUDIES,1)
            if(kind=="train")field(Series.TRAINING,"steps")
            if(time>0){record(Series.TIMED,1);times.add(time/1e6)}
            field(Series.ELAPSED,"duration_ms",1e6);field(Series.VERIFY,"verification_ms",1e6);field(Series.QUEUE,"first_queue_wait_s",1e9)
            field(Series.SIMULATIONS,"simulations");field(Series.UPDATES,"row_gradient_updates")
        }
        for(j in cert){
            val d=j.data;val b=EdgeResearchUiMath.backend(d.optString("backend"));counts[b]++
            val n=d.optLong("inferences",0).coerceAtLeast(0);val time=d.optLong("compute_ns",0).coerceAtLeast(0)
            val f=d.optLong("candidate_count",0).coerceAtLeast(0)
            fits+=f;compute+=time;if(time>0)timed++
            EdgeResearchUiMath.bucket(j.at,start,end,24)?.let { i ->
                charts[Series.CERTIFIED.ordinal][b][i]++;coverageByMetric[Series.CERTIFIED.ordinal]++
                charts[Series.FITS.ordinal][b][i]+=f;if(d.has("candidate_count")&&!d.isNull("candidate_count"))coverageByMetric[Series.FITS.ordinal]++
                charts[Series.COMPUTE.ordinal][b][i]+=time;if(time>0)coverageByMetric[Series.COMPUTE.ordinal]++
            }
            elapsed+=d.optLong("duration_ms",0).coerceAtLeast(0)*1_000_000L
        }
        for(j in jobs.filter{it.state!="Accepted"}){
            val b=EdgeResearchUiMath.backend(j.data.optString("backend"))
            EdgeResearchUiMath.bucket(j.at,start,end,24)?.let{i->
                charts[Series.FAILURES.ordinal][b][i]++;coverageByMetric[Series.FAILURES.ordinal]++
                if(j.state=="Rejected"){charts[Series.REJECTED.ordinal][b][i]++;coverageByMetric[Series.REJECTED.ordinal]++}
            }
        }
        times.sort()
        fun quantile(p:Double):Double?=if(times.isEmpty())null else times[kotlin.math.ceil(p*times.size).toInt().coerceIn(1,times.size)-1]
        val recent=cert.take(8).joinToString("\n\n"){j->
            val d=j.data
            val live=d.optString("campaign")==EdgeLiveCompute.POLICY
            val summary=d.optJSONObject("live_sensitivity")
            val detail=if(live && summary!=null) {
                val nominal=summary.optDouble("nominal_f",Double.NaN)
                val low=summary.optDouble("min_f",Double.NaN)
                val high=summary.optDouble("max_f",Double.NaN)
                if(listOf(nominal,low,high).all{it.isFinite()}) {
                    "\nNominal ${"%.2f".format(nominal)}°F · sensitivity ${"%.2f".format(low)}–${"%.2f".format(high)}°F · experimental${if(d.optBoolean("stale_at_submission")) " · delayed receipt" else ""}"
                } else ""
            } else ""
            "${if(live) "Live sensitivity · " else ""}${d.optString("scope","Research").replace('_',' ')} · ${d.optString("horizon","")} · ${age(j.at,end)}\n${d.optString("backend","Unknown backend")} · ${fmt(d.optLong("candidate_count",0))} fits · ${fmt(d.optLong("inferences",0))} inferences\n${d.optString("validation").replace('_',' ')} · ${duration(d.optLong("compute_ns",0))}$detail"
        }.ifEmpty{"No locally recorded Pi-certified studies in this period."}
        return History(cert.size,accepted.size,jobs.count{it.state=="Rejected"},jobs.size-accepted.size,fits,inferences,compute,elapsed,charts,counts,DoubleArray(4){EdgeResearchUiMath.rate(inf[it],ns[it])?:Double.NaN},t.energy(start),jobs.size>=10000,recent,cert.maxOfOrNull{it.at}?:0L,timed,jobs.filter{it.state!="Accepted"}.take(4).joinToString("\n"){"${it.state} · ${it.data.optString("scope","Research").replace('_',' ')} · ${age(it.at,end)}"}.ifEmpty{"No failure events recorded in this period."},coverageByMetric,kindCounts,quantile(.5),quantile(.95))
    }
    private class Home(val a:Activity,val old:View) {
        private val handler=Handler(Looper.getMainLooper());private val executor=Executors.newSingleThreadExecutor()
        private val t=ComputeTelemetry.get(a);private var disposed=false;private var busy=false;private var generation=0
        private var tab=0;private var period=86_400_000L;private var lastHistory:History?=null;private var lastHistoryAt=0L
        private var lastSample:ComputeSample?=null;private var lastWork:ComputeWork?=null
        val root=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;setBackgroundColor(bg);tag=TAG}
        private val stack=FrameLayout(a);private val scroll=ScrollView(a).apply{isFillViewport=false;isVerticalScrollBarEnabled=false}
        private val body=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;setPadding(dp(16),dp(8),dp(16),dp(20))}
        private val legacy=FrameLayout(a);private val nav=LinearLayout(a).apply{setBackgroundColor(card);setPadding(dp(8),dp(5),dp(8),dp(5))}
        private val navButtons=ArrayList<Button>();private lateinit var headerState:TextView
        private var rings:Rings?=null;private var graph:Bars?=null;private var barGraph:Bars?=null;private val extraGraphs=ArrayList<Triple<Series,Bars,Boolean>>();private val values=HashMap<String,TextView>();private var progress:Progress?=null
        private var hardwareDetail=false;private var showingLegacy=false;private var series=Series.JOBS
        private var lastDispatch:org.json.JSONObject?=null;private var comparison:org.json.JSONObject?=null
        private var detailsPanel:LinearLayout?=null
        private var statusDetail:LinearLayout?=null
        private var seriesButtons=ArrayList<Button>()
        fun dp(n:Int)=(n*a.resources.displayMetrics.density+.5f).toInt()
        private fun shape(color:Int=card,r:Int=16,stroke:Int=line)=GradientDrawable().apply{setColor(color);cornerRadius=dp(r).toFloat();setStroke(dp(1),stroke)}
        private fun text(s:String,size:Float=14f,color:Int=ink,bold:Boolean=false)=TextView(a).apply{text=s;textSize=size;setTextColor(color);if(bold)setTypeface(Typeface.DEFAULT,Typeface.BOLD);setPadding(0,dp(2),0,dp(2))}
        private fun section():LinearLayout=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;background=shape();setPadding(dp(14),dp(12),dp(14),dp(12));body.addView(this,LinearLayout.LayoutParams(-1,-2).apply{bottomMargin=dp(10)})}
        private fun heading(parent:LinearLayout,s:String){parent.addView(text(s,11f,cyan,true))}
        private fun bind(parent:LinearLayout,key:String,initial:String="—",size:Float=14f,color:Int=ink,bold:Boolean=false):TextView=text(initial,size,color,bold).also{values[key]=it;parent.addView(it)}
        private fun button(s:String,click:()->Unit)=Button(a).apply{text=s;isAllCaps=false;textSize=13f;setTextColor(cyan);background=shape(bg,10,line);minimumHeight=dp(48);setOnClickListener{click()}}
        private fun link(parent:LinearLayout,s:String,click:()->Unit){parent.addView(button(s,click),LinearLayout.LayoutParams(-1,-2).apply{topMargin=dp(8)})}
        private fun metrics(parent:LinearLayout,entries:List<Pair<String,String>>){val row=LinearLayout(a).apply{orientation=LinearLayout.HORIZONTAL};parent.addView(row);for((key,label) in entries){val item=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;setPadding(dp(3),dp(4),dp(3),dp(4))};row.addView(item,LinearLayout.LayoutParams(0,-2,1f));bind(item,key,"—",20f,ink,true);item.addView(text(label,11f,muted))}}
        fun install(oldParams:ViewGroup.LayoutParams){
            val header=LinearLayout(a).apply{orientation=LinearLayout.HORIZONTAL;gravity=Gravity.CENTER_VERTICAL;setPadding(dp(16),dp(12),dp(16),dp(8))}
            val title=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL};title.addView(text("GHOST TESLA",23f,cyan,true));title.addView(text("Winter Readiness · GENESIS",11f,muted));header.addView(title,LinearLayout.LayoutParams(0,-2,1f));headerState=text("Checking…",11f,cyan,true);header.addView(headerState);root.addView(header)
            scroll.addView(body);stack.addView(scroll,FrameLayout.LayoutParams(-1,-1));legacy.addView(old,oldParams);legacy.visibility=View.GONE;stack.addView(legacy,FrameLayout.LayoutParams(-1,-1));root.addView(stack,LinearLayout.LayoutParams(-1,0,1f));root.addView(nav,LinearLayout.LayoutParams(-1,-2))
            listOf("Research","Science","Settings").forEachIndexed{i,s->val b=button(s){select(i)};navButtons.add(b);nav.addView(b,LinearLayout.LayoutParams(0,dp(48),1f).apply{marginEnd=dp(3)})}
            root.addOnAttachStateChangeListener(object:View.OnAttachStateChangeListener{override fun onViewAttachedToWindow(v:View){handler.post(loop)};override fun onViewDetachedFromWindow(v:View){disposed=true;handler.removeCallbacksAndMessages(null);executor.shutdownNow()}})
            select(0)
        }
        private fun select(index:Int){tab=index;showingLegacy=false;legacy.visibility=View.GONE;scroll.visibility=View.VISIBLE;generation++;lastHistoryAt=0;lastHistory=null;values.clear();rings=null;graph=null;barGraph=null;extraGraphs.clear();progress=null;detailsPanel=null;statusDetail=null;seriesButtons.clear();body.removeAllViews();scroll.scrollTo(0,0)
            navButtons.forEachIndexed{i,b->b.background=shape(if(i==index) Color.rgb(16,46,62) else bg,10,if(i==index)cyan else line);b.setTextColor(if(i==index)cyan else muted)}
            when(tab){0->research();1->science();else->settings()};render();refresh()
        }
        private fun research(){
            val hero=section();rings=Rings(a).also{hero.addView(it,LinearLayout.LayoutParams(-1,dp(222)))}
            val chips=LinearLayout(a);hero.addView(chips)
            for((i,n) in listOf("CPU","GPU","NPU").withIndex()){val v=text(n,13f,palette[i],true).apply{gravity=Gravity.CENTER;setPadding(0,dp(8),0,dp(8));setOnClickListener{hardwareDetail=!hardwareDetail;render()}};chips.addView(v,LinearLayout.LayoutParams(0,-2,1f))}
            bind(hero,"hardware","Tap a processor for details",11f,muted)
            detailsPanel=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;visibility=View.GONE;hero.addView(this)}
            bind(detailsPanel!!,"deviceDetails","—",12f,muted)
            link(detailsPanel!!,"Full hardware diagnostics  ›"){a.startActivity(Intent(a,ComputeActivity::class.java))}
            metrics(hero,listOf("temp" to "Battery temp","battery" to "Battery","power" to "Net power"))
            val job=section();heading(job,"ACTIVE ASSIGNMENT");bind(job,"assignment","Checking worker…",18f,ink,true);bind(job,"phase","",12f,muted);progress=Progress(a).also{job.addView(it,LinearLayout.LayoutParams(-1,dp(12)))};bind(job,"steps","—",12f,muted);bind(job,"jobTiming","—",11f,muted)
            val state=section();heading(state,"WORKER INTELLIGENCE");bind(state,"explanation","Checking policy…",15f,ink,true);bind(state,"connectionAge","—",11f,muted)
            link(state,"Connection, policy and dispatch details  ›"){statusDetail?.let{it.visibility=if(it.visibility==View.VISIBLE)View.GONE else View.VISIBLE}}
            statusDetail=LinearLayout(a).apply{orientation=LinearLayout.VERTICAL;visibility=View.GONE;state.addView(this)}
            bind(statusDetail!!,"dispatch","—",12f,muted);bind(statusDetail!!,"policy","—",12f,muted);bind(statusDetail!!,"profile","—",12f,muted)
            val h=section();heading(h,"RESEARCH ACTIVITY · LAST 24 HOURS");bind(h,"cert","—",32f,ink,true);h.addView(text("Pi-certified receipts recorded locally; both graphs show all Pi-accepted jobs",12f,muted));h.addView(text("Completion trend",12f,muted));graph=Bars(a).also{h.addView(it,LinearLayout.LayoutParams(-1,dp(176)))};h.addView(text("Stacked activity by processor",12f,muted));barGraph=Bars(a,true).also{h.addView(it,LinearLayout.LayoutParams(-1,dp(142)))};h.addView(text("24 hours ago                                      Now",10f,muted));metrics(h,listOf("compute" to "Recorded compute","fail" to "Failure events"));bind(h,"lastCert","—",12f,muted);bind(h,"coverage","",11f,muted)
            link(body,"Original compute dashboard  ›"){a.startActivity(Intent(a,ComputeActivity::class.java))}
            link(body,"Scientific productivity  ›"){select(1)}
        }
        private fun science(){body.addView(text("Research productivity",26f,ink,true));body.addView(text("Certified outcomes and measured performance",13f,muted));val row=LinearLayout(a);body.addView(row,LinearLayout.LayoutParams(-1,-2).apply{bottomMargin=dp(10)})
            for((s,p) in listOf("15m" to 900_000L,"1h" to 3_600_000L,"24h" to 86_400_000L,"7d" to 604_800_000L,"30d" to 2_592_000_000L)) {row.addView(button(s){period=p;lastHistoryAt=0;generation++;lastHistory=null;select(1)},LinearLayout.LayoutParams(0,dp(46),1f).apply{marginEnd=dp(3)});(row.getChildAt(row.childCount-1) as Button).setTextColor(if(p==period)green else muted)}
            val h=section();heading(h,"RESEARCH HISTORY")
            for(group in Series.values().toList().chunked(4)){
                val modes=LinearLayout(a);h.addView(modes)
                for(option in group){val b=button(option.short){series=option;render()}.apply{textSize=11f;setPadding(dp(2),0,dp(2),0)};seriesButtons.add(b);modes.addView(b,LinearLayout.LayoutParams(0,dp(48),1f).apply{marginEnd=dp(2)})}
            }
            bind(h,"chartTotal","—",32f,ink,true);bind(h,"chartTitle","—",12f,muted)
            h.addView(text("TREND / TOTAL + PROCESSOR LINES",11f,cyan,true))
            graph=Bars(a).also{h.addView(it,LinearLayout.LayoutParams(-1,dp(220)))}
            h.addView(text("STACKED BARS / SAME INTERVALS",11f,cyan,true))
            barGraph=Bars(a,true).also{h.addView(it,LinearLayout.LayoutParams(-1,dp(200)))}
            val legend=LinearLayout(a);h.addView(legend)
            for((i,label) in listOf("CPU","GPU","HTP","Other").withIndex()){legend.addView(text("● $label",11f,palette[i],true),LinearLayout.LayoutParams(0,-2,1f))}
            h.addView(text("White: total per bucket. Colored lines: processor. Zero means no receipt recorded, not measured hardware inactivity.",11f,muted));bind(h,"chartLegend","24 time buckets",11f,muted);metrics(h,listOf("cert" to "Certified","fits" to "Candidate fits"));metrics(h,listOf("compute" to "Recorded compute","fail" to "Failure events"));bind(h,"coverage","",11f,muted)
            val performance=section();heading(performance,"RESEARCH DIAGNOSTICS")
            bind(performance,"mix","Awaiting receipts",13f);bind(performance,"timingStats","Awaiting timing",13f,muted)
            bind(performance,"fieldCoverage","",11f,muted)
            fun extra(metric:Series,title:String,cumulative:Boolean,stacked:Boolean){
                val box=section();heading(box,title)
                bind(box,"extra-"+metric.name,"Awaiting local receipts",15f,ink,true)
                val view=Bars(a,stacked);box.addView(view,LinearLayout.LayoutParams(-1,dp(175)))
                extraGraphs.add(Triple(metric,view,cumulative))
            }
            extra(Series.JOBS,"CUMULATIVE JOBS IN SELECTED WINDOW",true,false)
            extra(Series.INFERENCE,"CUMULATIVE VERIFIED INFERENCES",true,false)
            extra(Series.FAILURES,"LOCAL FAILURE EVENTS OVER TIME",false,true)
            val efficiency=section();heading(efficiency,"BACKEND PRODUCTIVITY");bind(efficiency,"rates","Awaiting recorded results",14f);efficiency.addView(text("Observed inference rate from certified receipts; workload mixes may differ. Not a controlled benchmark.",11f,muted));bind(efficiency,"energy","—",12f,muted);link(efficiency,"Hardware comparisons and detailed graphs  ›"){a.startActivity(Intent(a,ComputeActivity::class.java))}
            val comparisonCard=section();heading(comparisonCard,"ADAPTIVE HARDWARE DECISION");bind(comparisonCard,"dispatch","—",13f);bind(comparisonCard,"comparison","No matched comparison recorded",12f,muted);link(comparisonCard,"Open original accelerator lab  ›"){a.startActivity(Intent(a,ComputeActivity::class.java))}
            val results=section();heading(results,"RECENT CERTIFIED STUDIES");bind(results,"recent","—",13f);results.addView(text("Certification verifies results; it does not establish production model improvement.",11f,muted))
            val errors=section();heading(errors,"RECENT WORKER EVENTS");bind(errors,"errors","—",12f,muted)
        }
        private fun settings(){body.addView(text("Settings",26f,ink,true));val s=section();heading(s,"COMPUTE POLICY");bind(s,"policy","—",16f,ink,true);bind(s,"profile","—",13f,muted);link(s,"Existing compute profiles and diagnostics  ›"){a.startActivity(Intent(a,ComputeActivity::class.java))};val c=section();heading(c,"COMPANION & WATCH BRIDGE");c.addView(text("Existing enrollment, synchronization, voice and alert controls remain unchanged.",14f));link(c,"Open original companion settings  ›"){showingLegacy=true;scroll.visibility=View.GONE;legacy.visibility=View.VISIBLE;generation++};val p=section();heading(p,"ABOUT MEASUREMENTS");p.addView(text("CPU: app CPU time, one core = 100%. GPU/NPU: only observed dispatch states or certified backend history. Battery energy is whole-phone discharge, not chip energy. No vehicle or Watch7 changes.",13f,muted))}
        private val loop=object:Runnable{override fun run(){if(disposed)return;if(root.isShown&&root.windowVisibility==View.VISIBLE&&!showingLegacy)refresh();handler.postDelayed(this,2000)}}
        private fun refresh(){if(disposed||busy||showingLegacy||!root.isAttachedToWindow)return;busy=true;val gen=generation;val now=System.currentTimeMillis();val range=if(tab==0)86_400_000L else period;val need=tab!=2&&(lastHistory==null||now-lastHistoryAt>=15_000);executor.execute{val data=runCatching{val sample=t.sample(false);val work=t.work;val hist=if(need)history(t,now-range,now) else null;val records=if(need) Pair(runCatching{t.getRecord("adaptive-last-dispatch-v1")}.getOrNull(),runCatching{t.getRecord("adaptive-compare-v1")}.getOrNull()) else null;Pair(Triple(sample,work,hist),records)};handler.post{busy=false;if(disposed||gen!=generation)return@post;data.onSuccess{lastSample=it.first.first;lastWork=it.first.second;if(it.first.third!=null){lastHistory=it.first.third;lastHistoryAt=now};it.second?.let{r->lastDispatch=r.first;comparison=r.second};render()}.onFailure{headerState.text="Data unavailable";Log.w("GhostResearchHome","Dashboard read failed: ${it.javaClass.simpleName}")}}}}
        private fun render(){val s=lastSample;val w=lastWork.takeIf{EdgeService.running};val prefs=EdgePreferences.get(a);val enabled=EdgePreferences.active(a);val running=EdgeService.running;val phase=w?.phase.orEmpty();val computing=running&&enabled&&phase.equals("Computing",true);val gpu=EdgeInference.gpuDispatching;val backend=w?.backend.orEmpty();val reason=prefs.getString("reason","Policy not reported")?:"Policy not reported";val connection=prefs.getString("connection","").orEmpty()
            val status=when{!enabled->"DISABLED";!running->"STOPPED";gpu||computing->"COMPUTING";w!=null->"ASSIGNED";else->"IDLE"};headerState.text=if(running&&enabled)"WORKER ON" else "WORKER OFF";headerState.setTextColor(if(running&&enabled)green else muted)
            fun put(key:String,v:String){values[key]?.text=v}
            rings?.apply{contentDescription="Research $status. CPU activity sampled; GPU ${if(gpu)"dispatch observed" else "no dispatch observed"}. NPU utilization unavailable.";state=status;detail=if(computing||gpu)"Research in progress" else reason.take(36);cpu=EdgeResearchUiMath.cpuFraction(s?.cpuPercent,Runtime.getRuntime().availableProcessors());gpuActive=gpu; npuActive=computing&&backend.equals("Qualcomm HTP",true);invalidate()}
            detailsPanel?.visibility=if(hardwareDetail)View.VISIBLE else View.GONE;put("hardware",if(hardwareDetail)"App CPU ${decimal(s?.cpuPercent)}% (one core = 100%) · GPU ${if(gpu)"dispatch observed" else "no live dispatch observed"} · NPU counter unavailable" else "CPU: app share of available cores · GPU/NPU: observed dispatch only. Tap for details.")
            put("temp",s?.power?.fahrenheit?.let{"${decimal(it)}°F"}?:"—");put("battery",s?.power?.percent?.takeIf{it in 0..100}?.let{"$it%"}?:"—");put("power",s?.netWatts?.let{"${if(it>=0)"+" else ""}${decimal(it)} W"}?:"—")
            put("deviceDetails",s?.let{"Network: ${it.network} · RAM available ${fmt(it.availableMiB)} MiB\nApp memory ${fmt(it.pssMiB)} MiB · ${decimal(it.availableGiB)} GiB free\n${it.chargeStatus} · ${decimal(it.milliamps,0)} mA · thermal status ${it.power.systemThermal?:"unknown"}"}?:"Awaiting phone telemetry")
            val lastContact=t.labSeen;put("connectionAge",if(lastContact>0)"Last recorded lab response: ${age(lastContact)}" else "No lab response observed in this process")
            val workload=prefs.getString("workload","").orEmpty();put("explanation",when{!enabled->"Research disabled or paused";!running->"Research service not running";gpu||computing->"Executing research on ${if(gpu)"Adreno GPU" else w?.backend?:"selected hardware"}";workload.isNotBlank()->workload;else->reason})
            put("dispatch",lastDispatch?.let{"Last adaptive replay · ${age(it.optLong("at"))}\n${it.optString("backend","Unknown")} · ${it.optInt("rows")} rows · ${duration(it.optLong("wall_ns"))}\n${it.optString("reason","Reason unavailable")}"}?:"No adaptive dispatch recorded yet")
            put("comparison",comparison?.let{p->val b=p.optJSONObject("backends");"Matched ${p.optInt("rows")} rows · ${age(p.optLong("at"))}\n"+listOf("CPU","GPU","NPU requested").joinToString("\n"){n->val m=b?.optJSONObject(n);"$n: ${m?.optLong("wall_ns")?.takeIf{it>0}?.let{decimal(it/1e6,3)+" ms"}?:"—"} · ${m?.optString("status")?:"Not measured"}"}}?:"No matched comparison recorded; open accelerator lab to request one.")
            put("assignment",w?.category?.replace('_',' ')?:if(enabled)"No active local assignment" else "Research disabled");put("phase",if(w!=null)"${w.backend} · ${w.phase}" else reason+if(connection.isNotBlank())" · $connection" else "");val pct=w?.let{EdgeResearchUiMath.percent(it.steps,it.total)};progress?.apply{fraction=pct?.div(100f);invalidate()};put("steps",if(pct!=null&&w!=null)"${w.steps} of ${w.total} steps · $pct%" else if(w!=null)"Progress unavailable for this assignment" else "Waiting for worker activity")
            put("jobTiming",w?.let{"Recorded compute ${duration(it.computeNs)} · started ${age(it.started)}"}?:"No local job timing")
            put("policy",reason);put("profile","Profile: ${prefs.getString("computeProfile","Automatic")} · ${if(s?.power?.plugged==true)"Plugged in" else if(s!=null)"On battery" else "Power unknown"}")
            val h=lastHistory;if(h==null){graph?.bars=null;graph?.invalidate();barGraph?.bars=null;barGraph?.invalidate();extraGraphs.forEach{it.second.bars=null;it.second.invalidate()};return};put("cert",fmt(h.certified.toLong()));put("inferences",fmt(h.inference));put("fits",fmt(h.fits));put("compute",duration(h.computeNs));put("fail",fmt(h.failures.toLong()));put("coverage","${h.accepted} accepted · ${h.rejected} rejected · local history${if(h.capped)" (latest 10,000 records)" else ""}. Compute time excludes receipts without compute timing.");put("recent",h.recent);put("errors",h.failuresRecent);put("lastCert",if(h.lastCert>0)"Last Pi-certified result: ${age(h.lastCert)}" else "No Pi-certified result in this period");
            val chosen=if(tab==0)Series.JOBS else series
            fun sum(metric:Series)=h.charts[metric.ordinal].sumOf{it.sum()}
            fun total(metric:Series):String {
                val n=sum(metric)
                if(h.coverageByMetric[metric.ordinal]==0 && metric in setOf(Series.COMPUTE,Series.ELAPSED,Series.VERIFY,Series.QUEUE,Series.SIMULATIONS,Series.UPDATES))return "Not recorded"
                return if(metric.timing) { if(n==0L)"0 s" else duration(n) } else fmt(n)
            }
            val chartSum=total(chosen)
            put("mix","Studies ${fmt(h.kindCounts[0].toLong())} | Replays ${fmt(h.kindCounts[1].toLong())} | Training ${fmt(h.kindCounts[2].toLong())} | Other ${fmt(h.kindCounts[3].toLong())}")
            put("timingStats","Recorded compute per job: median ${decimal(h.medianMs,2)} ms | P95 ${decimal(h.p95Ms,2)} ms")
            put("fieldCoverage","Compute timing: ${h.coverageByMetric[Series.TIMED.ordinal]}/${h.accepted} accepted jobs | Pi verification: ${h.coverageByMetric[Series.VERIFY.ordinal]} | Queue wait: ${h.coverageByMetric[Series.QUEUE.ordinal]}. Timing totals include only recorded values; older receipts may lack fields.")
            extraGraphs.forEach{(metric,view,cumulative)->
                val data=h.charts[metric.ordinal]
                view.bars=if(cumulative)Array(data.size){k->var sum=0L;LongArray(data[k].size){i->sum+=data[k][i];sum}} else data
                view.unit=metric;view.contentDescription=metric.title+": "+total(metric);view.invalidate();put("extra-"+metric.name,total(metric))
            }
            put("chartTotal",chartSum);put("chartTitle",chosen.title);put("chartLegend","24 time buckets · ${when(period){900_000L->"15m ago";3_600_000L->"1h ago";86_400_000L->"24h ago";604_800_000L->"7d ago";else->"30d ago"}} to now${if(chosen==Series.COMPUTE)" · ${h.timed}/${h.certified} receipts timed" else ""}")
            seriesButtons.forEachIndexed{i,b->b.setTextColor(if(i==series.ordinal)cyan else muted)};put("rates",listOf("ARM CPU","Adreno GPU","Qualcomm HTP","Other").indices.joinToString("\n\n"){i->"${listOf("ARM CPU","Adreno GPU","Qualcomm HTP","Other")[i]} · ${fmt(h.counts[i])} certified\n${if(h.rate[i].isFinite())"${decimal(h.rate[i],0)} inference/s" else "No timed inference result"}"});put("energy",h.energy?.takeIf{it.isFinite()}?.let{"${decimal(it,3)} Wh sampled whole-phone discharge (unplugged intervals only)"}?:"Discharge energy unavailable");graph?.apply{contentDescription="${chosen.title}: $chartSum in selected period";bars=h.charts[chosen.ordinal];unit=chosen;invalidate()};barGraph?.apply{contentDescription="Stacked ${chosen.title}: $chartSum";bars=h.charts[chosen.ordinal];unit=chosen;invalidate()}
        }
    }
    private class Rings(a:Activity):View(a){var state="CHECKING";var detail="Waiting for telemetry";var cpu:Float?=null;var gpuActive=false;var npuActive=false;private val p=Paint(Paint.ANTI_ALIAS_FLAG)
        override fun onDraw(c:Canvas){super.onDraw(c);val scale=minOf(width,height)/230f;if(scale<=0)return;c.save();c.translate(width/2f,height/2f);c.scale(scale,scale)
            for(i in 0..59){val angle=i*Math.PI/30;val cs=kotlin.math.cos(angle).toFloat();val sn=kotlin.math.sin(angle).toFloat();p.color=line;p.strokeWidth=if(i%5==0)1.6f else .7f;c.drawLine(cs*105,sn*105,cs*110,sn*110,p)}
            val fractions=listOf(cpu,if(gpuActive)1f else null,if(npuActive)1f else null);for(i in 0..2){val r=93f-14*i;val rect=RectF(-r,-r,r,r);p.style=Paint.Style.STROKE;p.strokeWidth=7f;p.strokeCap=Paint.Cap.ROUND;p.color=line;c.drawArc(rect,0f,360f,false,p);fractions[i]?.takeIf{it>0f}?.let{p.color=palette[i];c.drawArc(rect,-90f,360f*it,false,p)}}
            p.style=Paint.Style.FILL;p.textAlign=Paint.Align.CENTER;p.typeface=Typeface.DEFAULT;p.textSize=9f;p.color=muted;c.drawText("RESEARCH ENGINE",0f,-19f,p);p.typeface=Typeface.DEFAULT_BOLD;p.textSize=17f;p.color=if(state=="COMPUTING")green else ink;c.drawText(state,0f,5f,p);p.typeface=Typeface.DEFAULT;p.textSize=8.5f;p.color=muted;c.drawText(detail.take(29),0f,22f,p);c.restore()}
    }
    private class Bars(a:Activity,private val stacked:Boolean=false):View(a) {
        var bars:Array<LongArray>?=null
        var unit=Series.JOBS
        private val p=Paint(Paint.ANTI_ALIAS_FLAG)
        private val density=resources.displayMetrics.density
        override fun onDraw(c:Canvas) {
            super.onDraw(c)
            val b=bars
            val left=52*density; val right=width-10*density
            val top=15*density; val bottom=height-25*density
            if(right<=left||bottom<=top)return
            if(b==null || b.isEmpty() || b[0].isEmpty()) {
                p.color=muted;p.textSize=12*density;p.textAlign=Paint.Align.CENTER
                c.drawText("Loading history",width/2f,height/2f,p);return
            }
            val total=LongArray(b[0].size){i->b.sumOf{it[i]}}
            val peak=total.maxOrNull()?.coerceAtLeast(1L)?:1L
            fun x(i:Int)=left+(right-left)*(i+.5f)/total.size
            fun y(v:Long)=bottom-(bottom-top)*(v.toDouble()/peak).toFloat()
            fun tick(v:Double):String {
                val n=if(unit.timing)v/1e9 else v
                return when { n>=1e6 -> String.format(Locale.US,"%.1fM",n/1e6);n>=1000 -> String.format(Locale.US,"%.1fk",n/1000);unit.timing -> String.format(Locale.US,"%.1fs",n);else -> String.format(Locale.US,"%.0f",n) }
            }
            p.style=Paint.Style.FILL;p.strokeWidth=density;p.textSize=10*density;p.typeface=Typeface.MONOSPACE
            for(i in 0..4){val yy=top+(bottom-top)*i/4f;p.color=line;c.drawLine(left,yy,right,yy,p);p.color=muted;p.textAlign=Paint.Align.RIGHT;c.drawText(tick(peak*(1-i/4.0)),left-5*density,yy+3*density,p)}
            for(i in 0..4){val xx=left+(right-left)*i/4f;p.color=line;c.drawLine(xx,top,xx,bottom,p)}
            p.textAlign=Paint.Align.LEFT;p.color=muted;c.drawText("Earlier",left,bottom+16*density,p)
            p.textAlign=Paint.Align.RIGHT;c.drawText("Now",right,bottom+16*density,p)
            fun path(values:LongArray):android.graphics.Path=android.graphics.Path().apply{
                values.forEachIndexed{i,v->if(i==0)moveTo(x(i),y(v)) else lineTo(x(i),y(v))}
            }
            if(total.any{it>0} && stacked) {
                val half=(right-left)/total.size*.36f
                p.style=Paint.Style.FILL
                for(i in total.indices){var running=0L;for(j in b.indices){val v=b[j][i];if(v<=0)continue;p.color=palette[j];c.drawRect(x(i)-half,y(running+v),x(i)+half,y(running),p);running+=v}}
            } else if(total.any{it>0}) {
                val fill=path(total).apply{lineTo(x(total.lastIndex),bottom);lineTo(x(0),bottom);close()}
                p.shader=android.graphics.LinearGradient(0f,top,0f,bottom,0x553fd4ff,0x003fd4ff,android.graphics.Shader.TileMode.CLAMP)
                c.drawPath(fill,p);p.shader=null
                p.style=Paint.Style.STROKE;p.strokeJoin=Paint.Join.ROUND;p.strokeCap=Paint.Cap.ROUND;p.strokeWidth=1.7f*density
                for(j in b.indices){if(b[j].any{it>0}){p.color=palette[j];c.drawPath(path(b[j]),p)}}
                p.color=ink;p.strokeWidth=2.4f*density;c.drawPath(path(total),p)
                p.style=Paint.Style.FILL;c.drawCircle(x(total.lastIndex),y(total.last()),3*density,p)
            } else {
                p.color=muted;p.textAlign=Paint.Align.CENTER;p.textSize=12*density
                c.drawText("No receipts for this metric in range",(left+right)/2,(top+bottom)/2,p)
            }
        }
    }
    private class Progress(a:Activity):View(a){var fraction:Float?=null;private val p=Paint(Paint.ANTI_ALIAS_FLAG);override fun onDraw(c:Canvas){p.color=line;c.drawRoundRect(0f,height*.2f,width.toFloat(),height*.8f,height*.3f,height*.3f,p);fraction?.let{p.color=green;c.drawRoundRect(0f,height*.2f,width*it,height*.8f,height*.3f,height*.3f,p)}}}
}