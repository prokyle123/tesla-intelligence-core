package com.ghost.winter.phone

import org.junit.Assert.*
import org.junit.Test

class EdgeTest {
    private val power = EdgePower(90, 86.0, false, true, 0, false, false, false, 0, false)

    @Test
    fun externalPowerUsesAverageWithoutIgnoringDischargeStateOrSuddenLargeDrain() {
        val oneSample = power.copy(plugged=true, currentUa=-200_000, averageCurrentUa=-25_000)
        assertEquals(4, EdgePolicy().decide(oneSample,"Automatic",25,0).tier)
        assertEquals(1, EdgePolicy().decide(oneSample.copy(averageCurrentUa=-200_000),"Automatic",25,0).tier)
        assertEquals(1, EdgePolicy().decide(oneSample.copy(discharging=true),"Automatic",25,0).tier)
        assertEquals(1, EdgePolicy().decide(oneSample.copy(currentUa=-500_000),"Automatic",25,0).tier)
        assertEquals(1, EdgePolicy().decide(oneSample.copy(averageCurrentUa=null),"Automatic",25,0).tier)
    }

    @Test fun chargingAndBatteryTiers() {
        val governor = EdgePolicy()
        fun tier(sample: EdgePower, mode: String = "Automatic", minimum: Int = 25) =
            governor.decide(sample, mode, minimum, 0).tier
        assertEquals(4, tier(power.copy(plugged = true)))
        assertEquals(3, tier(power))
        assertEquals(2, tier(power.copy(percent = 80)))
        assertEquals(1, tier(power.copy(percent = 39)))
        assertEquals(0, tier(power.copy(percent = 24)))
        assertEquals(0, tier(power.copy(percent = 59), minimum = 60))
        assertEquals(0, tier(power, "Charging research"))
        assertEquals(1, tier(power.copy(plugged = true), "Battery-saving"))
        assertEquals(1, tier(power.copy(plugged = true, currentUa = -200_000)))
        assertEquals(1, tier(power.copy(currentUa = -600_000)))
        assertEquals(0, tier(power.copy(saver = true, plugged = true)))
        assertEquals(0, tier(power.copy(lowMemory = true)))
    }

    @Test fun thermalLimitsRequireStableRecovery() {
        val governor = EdgePolicy()
        fun tier(temperature: Double?, time: Long, system: Int? = 0) = governor.decide(
            power.copy(plugged = true, fahrenheit = temperature, systemThermal = system),
            "Automatic", 25, time).tier
        assertEquals(2, tier(100.0, 0))
        assertEquals(1, tier(104.0, 1000))
        assertEquals(0, tier(109.0, 2000))
        assertEquals(0, tier(97.0, 3000))
        assertEquals(0, tier(null, 90000))
        assertEquals(0, tier(97.0, 140000))
        assertEquals(0, tier(97.0, 259999))
        assertEquals(4, tier(97.0, 260000))
        assertEquals(0, tier(86.0, 261000, 3))
        assertEquals(0, tier(86.0, 262000, null))
    }

    @Test fun interruptedGradientTrainingMatchesUninterruptedRun() {
        val rows = Array(20) { i -> doubleArrayOf(i / 10.0, .6, .2, 38.0, 41.0 + i / 20.0) }
        val initial = EdgeModel.initialize(21)
        val weights = initial.copyOf()
        val firstLoss = EdgeModel.step(rows, weights, .012, .005)
        repeat(79) { EdgeModel.step(rows, weights, .012, .005) }
        val restored = weights.map { it.toString().toDouble() }.toDoubleArray()
        var lastLoss = firstLoss
        repeat(80) { lastLoss = EdgeModel.step(rows, restored, .012, .005) }
        val uninterrupted = initial.copyOf()
        repeat(160) { EdgeModel.step(rows, uninterrupted, .012, .005) }
        assertFalse(initial.contentEquals(restored))
        assertTrue(lastLoss < firstLoss)
        assertArrayEquals(uninterrupted, restored, 0.0)
    }

    @Test fun sensitivityMatchesFiniteDifference() {
        val rows = arrayOf(doubleArrayOf(.2, .5, .4, 42.0), doubleArrayOf(-.3, .7, .2, 36.0))
        val weights = EdgeModel.initialize(21)
        val analytic = EdgeModel.sensitivity(rows, weights)
        for (i in analytic.indices) {
            val numeric = rows.map { row ->
                val adjusted = row.copyOf()
                adjusted[i] += 1e-5
                kotlin.math.abs(EdgeModel.predict(adjusted, weights) - EdgeModel.predict(row, weights)) / 1e-5
            }.average()
            assertEquals(numeric, analytic[i], 1e-8)
        }
    }
}
