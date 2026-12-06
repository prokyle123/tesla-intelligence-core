package com.ghost.winter.shared

import org.junit.Assert.*
import org.junit.Test

class PanelLayoutTest {
    @Test fun orderPreservesAllPanelIds() {
        assertEquals(listOf(0,6,2,9,1),dashboardPanelOrder.take(5))
        assertEquals((0..11).toList(),dashboardPanelOrder.sorted())
    }
    @Test fun timestampWindow() {
        val rows=listOf(10000.0 to 90.0,2800.0 to 80.0,2799.0 to 79.0,10001.0 to 91.0,5000.0 to null)
        val w=recentThermalWindow(rows,10000.0)!!
        assertEquals(2800.0,w.start,0.0)
        assertEquals(10000.0,w.end,0.0)
        assertEquals(listOf(2800.0,5000.0,10000.0),w.rows.map { it.first })
        assertNull(w.rows[1].second)
    }
    @Test fun missingAndOldData() {
        assertNull(recentThermalWindow(emptyList(),null))
        assertTrue(recentThermalWindow(listOf(1.0 to 70.0),10000.0)!!.rows.isEmpty())
        assertEquals(10000.0,recentThermalWindow(listOf(10000.0 to 70.0),null)!!.end,0.0)
        assertTrue(recentThermalWindow(emptyList(),10000.0)!!.rows.isEmpty())
    }
}
