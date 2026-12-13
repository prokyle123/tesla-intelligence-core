package com.ghost.winter.phone
import org.junit.Test
import org.junit.Assert.*
class EdgeResearchUiMathTest {
    @Test fun timeBuckets(){
        assertNull(EdgeResearchUiMath.bucket(9,10,20,24))
        assertEquals(0,EdgeResearchUiMath.bucket(10,10,20,24))
        assertEquals(23,EdgeResearchUiMath.bucket(20,10,20,24))
        assertNull(EdgeResearchUiMath.bucket(21,10,20,24))
    }
    @Test fun missingAndValidMeasurements(){
        assertNull(EdgeResearchUiMath.percent(0,0));assertNull(EdgeResearchUiMath.percent(17,16))
        assertEquals(75,EdgeResearchUiMath.percent(12,16));assertNull(EdgeResearchUiMath.rate(2,0))
        assertEquals(1000.0,EdgeResearchUiMath.rate(100,100_000_000)!!,0.0)
        assertNull(EdgeResearchUiMath.cpuFraction(null,8));assertNull(EdgeResearchUiMath.cpuFraction(Double.NaN,8))
        assertEquals(.25f,EdgeResearchUiMath.cpuFraction(200.0,8)!!,0f)
    }
    @Test fun classifyOnlyKnownBackends(){
        assertEquals(0,EdgeResearchUiMath.backend("ARM CPU"));assertEquals(1,EdgeResearchUiMath.backend("OpenGL ES GPU"))
        assertEquals(2,EdgeResearchUiMath.backend("Qualcomm HTP"));assertEquals(3,EdgeResearchUiMath.backend("Auto · inference"))
    }
}