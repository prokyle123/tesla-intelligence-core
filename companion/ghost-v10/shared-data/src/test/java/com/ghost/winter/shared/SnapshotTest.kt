package com.ghost.winter.shared
import org.json.JSONObject
import org.junit.Test
import org.junit.Assert.*
class SnapshotTest {
    @Test fun unavailableScoreRemainsNull() {
        val w = JSONObject("""{"current":{"soc":82,"pack_f":86.9,"wall_kw":0},"now_score":{"available":true,"score":100},"score_available":false,"score":0,"departure":{"departure_pack_f":null},"hourly_pack_forecast":[{"target_ts":10,"pack_f":null}]}""")
        val d=Snapshot.fromWinter(w,null,123L)
        assertEquals(100.0,d.number("now")!!,0.0)
        assertTrue(d.isNull("departure")); assertTrue(d.isNull("departurePack"))
        assertEquals(0.0,d.number("power")!!,0.0)
        assertTrue(d.getJSONArray("forecast").getJSONArray(0).isNull(1))
        w.put("score_available",true); w.put("score",0)
        assertEquals(0.0,Snapshot.fromWinter(w,null,124L).number("departure")!!,0.0)
    }
    @Test fun hourlySlotsUseRealGenerationAndKeepMissingValues() {
        val w=JSONObject("""{"current":{"module_min_f":86,"module_max_f":88},"now_score":{},"generated_at":100000,"hourly_pack_forecast":[{"hours":1,"target_ts":103600,"pack_f":null,"outside_f":45},{"hours":2,"target_ts":107200,"pack_f":70}]}""")
        val d=Snapshot.fromWinter(w,null,123L)
        val first=d.getJSONArray("forecast").getJSONArray(0)
        assertTrue(first.isNull(1)); assertEquals(1.0,first.getDouble(2),0.0)
        assertEquals(45.0,first.getDouble(3),0.0)
        assertEquals(86.0,d.number("moduleMin")!!,0.0)
        assertEquals(1,forecastHour(100000.0,103600.0,1.0))
        assertEquals(2,forecastHour(100000.0,107200.0,null))
        assertNull(forecastHour(100000.0,186400.0,24.0))
        assertNull(forecastHour(100000.0,107200.0,1.0))
        assertNull(forecastHour(null,107200.0,2.0))
    }
    @Test fun schemaMismatchRejected() { try { Snapshot.fromWinter(JSONObject(),null,0); fail() } catch (_: IllegalArgumentException) {} }
}
