package com.ghost.winter.wear

import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import androidx.wear.tiles.TileService
import androidx.wear.tiles.TileBuilders
import androidx.wear.tiles.RequestBuilders
import androidx.wear.protolayout.LayoutElementBuilders.*
import androidx.wear.protolayout.DimensionBuilders.*
import androidx.wear.protolayout.ColorBuilders.argb
import androidx.wear.protolayout.ModifiersBuilders.*
import androidx.wear.protolayout.ActionBuilders.*
import androidx.wear.protolayout.TimelineBuilders
import androidx.wear.protolayout.ResourceBuilders
import androidx.wear.watchface.complications.data.*
import androidx.wear.watchface.complications.datasource.*
import com.google.common.util.concurrent.ListenableFuture
import androidx.concurrent.futures.CallbackToFutureAdapter
import com.ghost.winter.shared.*
import org.json.JSONObject
import java.util.Locale

private fun <T> immediate(v:T): ListenableFuture<T> = CallbackToFutureAdapter.getFuture { it.set(v); "GHOST surface" }
private fun fresh(d: JSONObject) = dataAge(d, System.currentTimeMillis())?.let { it <= 5 } == true
private fun value(d: JSONObject,k:String,suffix:String) = if (fresh(d)) d.number(k)?.let { String.format(Locale.US,"%.0f",it)+suffix } ?: "—" else "—"
class GhostTile : TileService() {
    override fun onTileRequest(requestParams: RequestBuilders.TileRequest): ListenableFuture<TileBuilders.Tile> {
        val d = Snapshot.load(this)
        val launch = LaunchAction.Builder().setAndroidActivity(AndroidActivity.Builder().setPackageName(packageName).setClassName(MainActivity::class.java.name).build()).build()
        val click = Clickable.Builder().setId("open_ghost").setOnClick(launch).build()
        fun text(s:String,size:Int,color:Int) = Text.Builder().setText(s).setMaxLines(1).setFontStyle(FontStyle.Builder().setSize(sp(size.toFloat())).setColor(argb(color)).build()).build()
        val config=EdgeConfig.load(this)
        val primary=config.tile.takeIf { it in listOf("soc","now","pack","departure") } ?: "soc"
        val isFresh=fresh(d)
        val edge=edgeMetric(d,primary,config,!isFresh && dataAge(d,System.currentTimeMillis())!=null).let { if(dataAge(d,System.currentTimeMillis())==null) it.copy(reading=EdgeReading(null,EdgeState.UNKNOWN)) else it }
        val cyan=0xff50d5ea.toInt(); val white=0xffeaf6ff.toInt(); val amber=0xffebc478.toInt()
        val accent=edgeColor(edge.reading,config)
        val label=when(primary) { "now" -> "WINTER READINESS"; "pack" -> "PACK TEMPERATURE"; "departure" -> "DEPARTURE READINESS"; else -> "STATE OF CHARGE" }
        val suffix=when(primary) { "soc" -> "%"; "pack" -> "°F"; else -> "" }
        val secondary=when(primary) {
            "pack" -> "Charge ${value(d,"soc","%")}  /  Ready ${value(d,"now","")}"
            "now" -> "Pack ${value(d,"pack","°F")}  /  ${value(d,"soc","%")}" 
            else -> "Pack ${value(d,"pack","°F")}  /  Ready ${value(d,"now","")}"
        }
        val col=Column.Builder().setHorizontalAlignment(HORIZONTAL_ALIGN_CENTER)
            .addContent(text("G H O S T",13,cyan))
            .addContent(text(label,11,white))
            .addContent(text(value(d,primary,suffix),38,accent))
            .addContent(text(secondary,12,white))
            .addContent(text(if(primary=="departure") "Charge ${value(d,"soc","%")} " else "Departure ${value(d,"departure","")}",11,white))
            .addContent(text(if(isFresh) "TAP TO OPEN" else "STALE / NO DATA - OPEN",10,if(isFresh) cyan else amber)).build()
        val box=Box.Builder().setWidth(expand()).setHeight(expand()).setHorizontalAlignment(HORIZONTAL_ALIGN_CENTER).setVerticalAlignment(VERTICAL_ALIGN_CENTER)
            .setModifiers(Modifiers.Builder().setClickable(click).setBackground(Background.Builder().setColor(argb(0xff06121e.toInt())).build()).build())
        fun ring(angle:Float,color:Int)=Arc.Builder().setAnchorAngle(degrees(0f)).setAnchorType(ARC_ANCHOR_START)
            .addContent(ArcLine.Builder().setLength(degrees(angle)).setThickness(dp(config.thickness.toFloat())).setColor(argb(color)).build()).build()
        if(config.enabled) {
            box.addContent(ring(360f,when(edge.reading.state) { EdgeState.STALE -> 0xff735a32.toInt(); EdgeState.UNKNOWN -> 0xff65717b.toInt(); else -> 0xff253641.toInt() }))
            edge.reading.fraction?.takeIf { it>0f }?.let { box.addContent(ring(it*360f,accent)) }
        }
        val root=box.addContent(col).build()
        val timeline=TimelineBuilders.Timeline.Builder().addTimelineEntry(TimelineBuilders.TimelineEntry.Builder().setLayout(Layout.Builder().setRoot(root).build()).build()).build()
        return immediate(TileBuilders.Tile.Builder().setResourcesVersion("7").setTileTimeline(timeline).setFreshnessIntervalMillis(120000).build())
    }
    override fun onTileResourcesRequest(requestParams: RequestBuilders.ResourcesRequest): ListenableFuture<ResourceBuilders.Resources> = immediate(ResourceBuilders.Resources.Builder().setVersion("7").build())
}
abstract class GhostComplication(private val key:String,private val suffix:String,private val label:String): SuspendingComplicationDataSourceService() {
    private fun data(s:String): ComplicationData = ShortTextComplicationData.Builder(PlainComplicationText.Builder(s).build(),PlainComplicationText.Builder("GHOST $label $s").build())
        .setTitle(PlainComplicationText.Builder(label).build())
        .setTapAction(PendingIntent.getActivity(this,key.hashCode(),Intent(this,MainActivity::class.java),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)).build()
    override suspend fun onComplicationRequest(request: ComplicationRequest): ComplicationData? = if(request.complicationType==ComplicationType.SHORT_TEXT) data(value(Snapshot.load(this),key,suffix)) else null
    override fun getPreviewData(type:ComplicationType): ComplicationData? = if(type==ComplicationType.SHORT_TEXT) data("—") else null
}
class PackComplication: GhostComplication("pack","°F","PACK")
class SocComplication: GhostComplication("soc","%","TESLA")
class ReadyComplication: GhostComplication("now","","READY")
internal fun updateSurfaces(c:Context) {
    runCatching { TileService.getUpdater(c).requestUpdate(GhostTile::class.java) }
    listOf(PackComplication::class.java,SocComplication::class.java,ReadyComplication::class.java).forEach { cls ->
        runCatching { ComplicationDataSourceUpdateRequester.create(c,ComponentName(c,cls)).requestUpdateAll() }
    }
}
