package com.ghost.winter.phone

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import com.ghost.winter.shared.*
import org.json.JSONArray
import org.json.JSONObject

/** Local, append-only predictions; no writeback to GHOST Pi. All times are epoch seconds. */
internal class ForecastRecorder(context:Context):SQLiteOpenHelper(context.applicationContext,"ghost_forecast_accuracy.db",null,1) {
    override fun onCreate(db:SQLiteDatabase) {
        db.execSQL("CREATE TABLE observations (ts REAL PRIMARY KEY NOT NULL, pack REAL NOT NULL)")
        db.execSQL("""CREATE TABLE predictions (
            horizon INTEGER NOT NULL, bucket INTEGER NOT NULL, issued REAL NOT NULL,
            target REAL NOT NULL, predicted REAL NOT NULL, captured REAL NOT NULL,
            status INTEGER NOT NULL DEFAULT 0, actual_ts REAL, actual REAL,
            PRIMARY KEY (horizon,bucket))""")
        db.execSQL("CREATE INDEX prediction_due ON predictions(status,target)")
        db.execSQL("CREATE INDEX prediction_window ON predictions(target,horizon)")
    }
    override fun onUpgrade(db:SQLiteDatabase,oldVersion:Int,newVersion:Int) { error("Unsupported accuracy database migration") }

    fun record(snapshot:JSONObject,now:Double):JSONObject {
        val db=writableDatabase
        db.beginTransaction()
        try {
            val observed=snapshot.number("observedAt")
            val pack=snapshot.number("pack")
            if(validAccuracyObservation(observed,pack,now)) {
                db.insertWithOnConflict("observations",null,ContentValues().apply {
                    put("ts",observed!!); put("pack",pack!!)
                },SQLiteDatabase.CONFLICT_IGNORE)
                val forecasts=snapshot.optJSONArray("forecast")
                for(i in 0 until (forecasts?.length() ?: 0)) {
                    val row=forecasts?.optJSONArray(i) ?: continue
                    val f=accuracyForecast(snapshot.number("generatedAt"),observed,row.optDouble(0),
                        row.optDouble(2).takeIf { it.isFinite() },row.optDouble(1).takeIf { it.isFinite() },now) ?: continue
                    db.insertWithOnConflict("predictions",null,ContentValues().apply {
                        put("horizon",f.hour); put("bucket",f.bucket); put("issued",f.issued); put("target",f.target)
                        put("predicted",f.pack); put("captured",now)
                    },SQLiteDatabase.CONFLICT_IGNORE)
                }
            }
            // Finalize only after the full observation window and delivery grace period have elapsed.
            // No interpolation, extrapolation, historical forecast substitution or late revision.
            val due=mutableListOf<Triple<Int,Long,Double>>()
            db.rawQuery("SELECT horizon,bucket,target FROM predictions WHERE status=0 AND target<=?",arrayOf((now-ACCURACY_SETTLE_SECONDS).toString())).use { c ->
                while(c.moveToNext()) due.add(Triple(c.getInt(0),c.getLong(1),c.getDouble(2)))
            }
            for((h,b,target) in due) {
                val result=ContentValues()
                db.rawQuery("SELECT ts,pack FROM observations WHERE ts>=? AND ts<=? ORDER BY ABS(ts - CAST(? AS REAL)),ts LIMIT 1",
                    arrayOf((target-ACCURACY_MATCH_SECONDS).toString(),(target+ACCURACY_MATCH_SECONDS).toString(),target.toString())).use { c ->
                    if(c.moveToFirst()) { result.put("status",1); result.put("actual_ts",c.getDouble(0)); result.put("actual",c.getDouble(1)) }
                    else result.put("status",2)
                }
                db.update("predictions",result,"horizon=? AND bucket=? AND status=0",arrayOf(h.toString(),b.toString()))
            }
            // Keep raw evidence for 90 days; matched actual timestamp/value remain in predictions.
            db.delete("predictions","target<?",arrayOf((now-90*86400.0).toString()))
            db.delete("observations","ts<?",arrayOf((now-90*86400.0).toString()))
            val summary=summary(db,now)
            db.setTransactionSuccessful()
            return summary
        } finally { db.endTransaction() }
    }
    private fun summary(db:SQLiteDatabase,now:Double):JSONObject {
        val rows=JSONArray()
        val cutoff=(now-ACCURACY_WINDOW_DAYS*86400.0).toString()
        var matched=0; var missed=0; var pending=0
        for(h in accuracyHorizons) {
            val r=JSONObject().put("hour",h)
            db.rawQuery("""SELECT SUM(CASE WHEN status=1 THEN 1 ELSE 0 END),
                SUM(CASE WHEN status=2 THEN 1 ELSE 0 END), SUM(CASE WHEN status=0 THEN 1 ELSE 0 END),
                AVG(CASE WHEN status=1 THEN ABS(predicted-actual) END),
                AVG(CASE WHEN status=1 THEN predicted-actual END)
                FROM predictions WHERE horizon=? AND target>=?""",arrayOf(h.toString(),cutoff)).use { c ->
                c.moveToFirst()
                val n=c.getInt(0); val m=c.getInt(1); val p=c.getInt(2)
                r.put("matched",n).put("missed",m).put("pending",p)
                r.put("mae",if(c.isNull(3)) JSONObject.NULL else c.getDouble(3))
                r.put("bias",if(c.isNull(4)) JSONObject.NULL else c.getDouble(4))
                matched+=n; missed+=m; pending+=p
            }
            rows.put(r)
        }
        return JSONObject().put("windowDays",ACCURACY_WINDOW_DAYS).put("updatedAt",now)
            .put("matched",matched).put("missed",missed).put("pending",pending)
            .put("coverage",if(matched+missed==0) JSONObject.NULL else 100.0*matched/(matched+missed))
            .put("horizons",rows)
    }
}
