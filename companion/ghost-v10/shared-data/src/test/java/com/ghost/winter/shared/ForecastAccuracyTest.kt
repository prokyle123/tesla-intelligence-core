package com.ghost.winter.shared

import org.junit.Assert.*
import org.junit.Test

class ForecastAccuracyTest {
    private val issued=1_800_000_000.0
    private val now=issued+60
    private fun forecast(hour:Int, generated:Double?=issued, observed:Double?=issued-30,
                         target:Double=issued+hour*3600.0, declared:Double?=hour.toDouble(), pack:Double?=50.0,
                         at:Double=now)=accuracyForecast(generated,observed,target,declared,pack,at)
    @Test fun onlySelectedHorizonsAndFirstBucket() {
        for(h in accuracyHorizons) assertEquals(h,forecast(h)!!.hour)
        for(h in listOf(0,3,5,7,8,9,10,11,13)) assertNull(forecast(h))
        assertEquals(forecast(1)!!.bucket,forecast(1,generated=issued+10,target=issued+3610)!!.bucket)
        assertEquals(forecast(1)!!.bucket+1,forecast(1,generated=issued+3600,observed=issued+3600,target=issued+7200,at=issued+3660)!!.bucket)
    }
    @Test fun staleMissingAndMalformedAreRejected() {
        assertNull(forecast(1,generated=null)); assertNull(forecast(1,observed=null)); assertNull(forecast(1,pack=null))
        assertNull(forecast(1,pack=Double.NaN)); assertNull(forecast(1,observed=issued-301))
        assertNull(forecast(1,generated=issued-301)); assertNull(forecast(1,generated=now+1))
        assertNull(forecast(1,observed=now+1)); assertNull(forecast(1,declared=2.0)); assertNull(forecast(1,target=issued+7200))
        assertNull(forecast(1,target=Double.NaN)); assertNull(forecast(1,at=issued+3601))
        assertNotNull(forecast(1,declared=null))
    }
    @Test fun observationsAndSettlement() {
        assertTrue(validAccuracyObservation(now-300,60.0,now)); assertFalse(validAccuracyObservation(now-301,60.0,now))
        assertFalse(validAccuracyObservation(now+1,60.0,now)); assertFalse(validAccuracyObservation(now,null,now))
        assertFalse(validAccuracyObservation(null,60.0,now)); assertFalse(validAccuracyObservation(now,Double.POSITIVE_INFINITY,now))
        val target=issued+3600
        assertFalse(accuracyDue(target,target+899)); assertTrue(accuracyDue(target,target+900))
        assertEquals(2.0,accuracyError(60.0,58.0),0.0); assertEquals(-2.0,accuracyError(58.0,60.0),0.0)
    }
}
