package com.ghost.winter.phone
import org.junit.Test
import org.junit.Assert.*
class EdgeAdaptiveMathTest {
    @Test fun selection() {
        assertTrue(EdgeAdaptiveMath.acceleratorWorthwhile(1000,899,.0005))
        assertFalse(EdgeAdaptiveMath.acceleratorWorthwhile(1000,900,.0005))
        assertFalse(EdgeAdaptiveMath.acceleratorWorthwhile(1000,100,.00051))
        assertFalse(EdgeAdaptiveMath.acceleratorWorthwhile(1000,100,Double.NaN))
        assertFalse(EdgeAdaptiveMath.acceleratorWorthwhile(0,100,0.0))
    }
    @Test fun bucketsAndThroughput() {
        assertEquals(0,EdgeAdaptiveMath.bucket(100,100,200,12))
        assertEquals(11,EdgeAdaptiveMath.bucket(200,100,200,12))
        assertNull(EdgeAdaptiveMath.bucket(99,100,200,12))
        assertEquals(1000.0,EdgeAdaptiveMath.rate(100,100_000_000L)!!,0.0)
        assertNull(EdgeAdaptiveMath.rate(1,0))
    }
}