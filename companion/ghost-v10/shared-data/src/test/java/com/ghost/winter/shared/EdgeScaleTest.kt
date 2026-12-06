package com.ghost.winter.shared

import org.junit.Assert.*
import org.junit.Test

class EdgeScaleTest {
    @Test fun percentThresholdsAndZero() {
        assertEquals(EdgeReading(0f,EdgeState.LOW),edgePercent(0.0,40,70))
        assertEquals(EdgeState.LOW,edgePercent(39.0,40,70).state)
        assertEquals(EdgeState.CAUTION,edgePercent(40.0,40,70).state)
        assertEquals(EdgeState.CAUTION,edgePercent(69.0,40,70).state)
        assertEquals(EdgeState.GOOD,edgePercent(70.0,40,70).state)
        assertEquals(EdgeReading(1f,EdgeState.GOOD),edgePercent(100.0,40,70))
        assertEquals(EdgeReading(.82f,EdgeState.GOOD),edgePercent(82.0,20,40))
    }
    @Test fun unavailableAndStaleDoNotBecomeZero() {
        for(v in listOf(null,Double.NaN,Double.POSITIVE_INFINITY,-1.0,101.0))
            assertEquals(EdgeReading(null,EdgeState.UNKNOWN),edgePercent(v,40,70))
        assertEquals(EdgeReading(null,EdgeState.STALE),edgePercent(100.0,40,70,true))
    }
    @Test fun temperatureThresholdsAndRanges() {
        assertEquals(EdgeState.COLD,edgeTemperature(39.0,0,120,40,100,110).state)
        assertEquals(EdgeState.GOOD,edgeTemperature(40.0,0,120,40,100,110).state)
        assertEquals(EdgeState.CAUTION,edgeTemperature(100.0,0,120,40,100,110).state)
        assertEquals(EdgeState.LOW,edgeTemperature(110.0,0,120,40,100,110).state)
        assertEquals(EdgeReading(1f,EdgeState.LOW),edgeTemperature(140.0,0,120,40,100,110))
        assertEquals(EdgeReading(.25f,EdgeState.COLD),edgeTemperature(0.0,-40,120,40,100,110))
    }
    @Test fun neutralScales() {
        assertEquals(EdgeReading(.5f,EdgeState.NEUTRAL),edgeScale(225.0,0.0,450.0,EdgeState.NEUTRAL))
        assertEquals(EdgeReading(null,EdgeState.UNKNOWN),edgeScale(1.0,2.0,2.0,EdgeState.NEUTRAL))
    }
}
