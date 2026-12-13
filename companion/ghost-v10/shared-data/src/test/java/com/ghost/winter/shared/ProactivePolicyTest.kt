package com.ghost.winter.shared
import org.json.JSONObject
import org.junit.Test
import org.junit.Assert.*
class ProactivePolicyTest {
    @Test fun gates() {
        val p=JSONObject().put("fresh",true).put("generatedAt",1000).put("observedAt",990).put("vehicleKey","test")
        assertTrue(ProactivePolicy.fresh(p,990.0,1001.0))
        assertFalse(ProactivePolicy.fresh(p,990.0,1211.0))
        assertFalse(ProactivePolicy.fresh(p,700.0,1001.0))
        assertFalse(ProactivePolicy.fresh(p,990.0,950.0))
        assertFalse(ProactivePolicy.fresh(p.put("fresh",false),990.0,1001.0))
    }
    @Test fun eventsAndChanges() {
        val e=JSONObject().put("id",1).put("observedAt",1000).put("at",1001)
        assertTrue(ProactivePolicy.eligibleEvent(e,1100.0))
        assertFalse(ProactivePolicy.eligibleEvent(e,2000.0))
        assertFalse(ProactivePolicy.eligibleEvent(e,900.0))
        assertEquals("WARNING",ProactivePolicy.severity("SUDDEN CHANGE"))
        assertEquals("INFO",ProactivePolicy.severity("RECOVERY"))
        assertNull(ProactivePolicy.change(50.1,50.0,0.5))
        assertEquals(-2.0,ProactivePolicy.change(48.0,50.0,0.5)!!,0.001)
    }
}
