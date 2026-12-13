package com.ghost.winter.phone
import org.junit.Assert.*
import org.junit.Test

class EdgeLiveComputeTest {
    @Test fun batteryHtpGuardIsConservative() {
        val p=EdgePower(66,86.18,false,true,0,false,false,false,-260156,true,-260156)
        assertTrue(EdgeLiveCompute.batterySafe(p))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(percent=59)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(fahrenheit=95.0)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(fahrenheit=null)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(systemThermal=1)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(currentUa=-450001)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(currentUa=null)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(averageCurrentUa=-450001)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(lowMemory=true)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(saver=true)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(healthy=false)))
        assertFalse(EdgeLiveCompute.batterySafe(p.copy(plugged=true)))
    }
}
