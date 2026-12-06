package com.ghost.winter.phone

import org.junit.Assert.*
import org.junit.Test

class ComputeDashboardTest {
    @Test fun integratesSignedBatteryDischargeWithTrapezoidalSampling() {
        assertEquals(.05, requireNotNull(sampledWh(-2.0, -4.0, 60_000, true)), 1e-10)
        assertNull(sampledWh(-2.0, 4.0, 60_000, true))
        assertNull(sampledWh(-2.0, -4.0, 60_000, false))
        assertNull(sampledWh(-2.0, -4.0, 90_001, true))
        assertNull(sampledWh(null, -4.0, 60_000, true))
        assertNull(sampledWh(Double.NaN, -4.0, 60_000, true))
    }

    @Test fun onlyReportsComparableCpuCounters() {
        assertEquals(20.0, requireNotNull(CpuTicks(30, 150).deltaSince(CpuTicks(20, 100))), 1e-10)
        assertNull(CpuTicks(10, 100).deltaSince(CpuTicks(20, 150)))
        assertNull(CpuTicks(20, 150).deltaSince(null))
        assertNull(CpuTicks(90, 150).deltaSince(CpuTicks(20, 100)))
    }

    @Test fun profilesNeverRaiseTheUnderlyingSafetyTier() {
        for (tier in 0..4) for (profile in ComputeProfile.entries) {
            val decision = EdgeDecision(tier, "Existing policy", 0)
            assertTrue(profile.apply(decision).tier <= tier)
            if (tier == 0) assertEquals(decision, profile.apply(decision))
        }
        assertEquals(0, ComputeProfile.STANDBY.apply(EdgeDecision(4, "External power", 0)).tier)
        assertEquals(1, ComputeProfile.ECO.apply(EdgeDecision(4, "External power", 0)).tier)
        assertEquals(3, ComputeProfile.BALANCED.apply(EdgeDecision(4, "External power", 0)).tier)
    }

    @Test fun conservativeModeDeratesAndSuspendsEarlier() {
        val state = EdgePower(85, 98.0, true, true, 0, false, false, false, 0, false)
        assertEquals(4, EdgePolicy().decide(state, "Automatic", 25, 0).tier)
        assertEquals(2, EdgePolicy().decide(state, "Automatic", 25, 0, conservative = true).tier)
        assertEquals(0, EdgePolicy().decide(state.copy(fahrenheit = 107.0), "Automatic", 25, 0, conservative = true).tier)
    }
}
