package com.ghost.winter.shared

import org.junit.Assert.*
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

class BriefingPolicyTest {
    private val zone=ZoneId.of("America/Chicago")
    private val now=Instant.parse("2026-12-05T15:02:00Z").toEpochMilli()
    private fun allowed(time:Long=now,last:Long=Long.MIN_VALUE,enabled:Boolean=true,quiet:Boolean=false,mute:Long=0,dnd:Boolean=false,fresh:Boolean=true,allowStale:Boolean=false)=briefingAllowed(time,zone,last,enabled,quiet,mute,dnd,fresh,allowStale)
    @Test fun onePerHour() {
        val hour=briefingHour(now,zone)
        assertTrue(allowed()); assertFalse(allowed(last=hour)); assertFalse(allowed(time=now+600000,last=hour)); assertTrue(allowed(time=now+3600000,last=hour))
        assertFalse(allowed(last=hour+3600000))
    }
    @Test fun guards() {
        assertFalse(allowed(enabled=false)); assertFalse(allowed(mute=now+1)); assertFalse(allowed(dnd=true)); assertFalse(allowed(fresh=false)); assertTrue(allowed(fresh=false,allowStale=true))
        assertTrue(allowed(quiet=true)); assertFalse(allowed(time=Instant.parse("2026-12-05T05:00:00Z").toEpochMilli(),quiet=true))
    }
    @Test fun localHourAndDst() {
        val z=ZoneId.of("Asia/Kolkata")
        assertEquals(Instant.parse("2026-12-05T14:30:00Z").toEpochMilli(),briefingHour(now,z))
        val first=Instant.parse("2026-11-01T06:10:00Z").toEpochMilli(); val second=first+3600000
        assertEquals(3600000L,briefingHour(second,zone)-briefingHour(first,zone))
    }
}
