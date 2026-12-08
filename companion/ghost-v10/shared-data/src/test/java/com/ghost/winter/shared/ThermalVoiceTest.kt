package com.ghost.winter.shared

import org.junit.Assert.*
import org.junit.Test

class ThermalVoiceTest {
    private val t=1796438000.0
    private val cfg=ThermalVoiceConfig()
    private fun input(offset:Double=0.0,pack:Double?=50.0,rate:Double?=0.0,window:Double?=20.0,spread:Double?=1.0,heater:Boolean?=false,confidence:String?="HIGH",forecast:List<ThermalForecastPoint> = emptyList())=ThermalVoiceInput(t+offset,t+offset,pack,rate,window,spread,heater,t+offset,confidence,forecast)
    private fun step(p:ThermalVoiceState=ThermalVoiceState(),i:ThermalVoiceInput)=thermalVoiceStep(p,i,cfg)
    private fun ids(r:ThermalVoiceResult)=r.events.map { it.id }
    @Test fun trendsAndDuplicates() {
        val a=step(i=input(rate=-5.1)); assertEquals(listOf("rapidCooling"),ids(a))
        assertTrue(ids(step(a.state,input(rate=-6.0))).isEmpty())
        assertTrue(ids(step(a.state,input(120.0,rate=-4.8))).isEmpty())
        val b=step(a.state,input(120.0,rate=2.2)); assertEquals(listOf("batteryWarming"),ids(b))
        assertTrue(ids(step(i=input(rate=-8.0,window=2.0))).isEmpty())
        assertTrue(ids(step(i=input(rate=-8.0,window=null))).isEmpty())
        assertTrue(ids(step(i=input(rate=-8.0).copy(now=t+301))).isEmpty())
    }
    @Test fun stabilizationAndGap() {
        var r=step(i=input(rate=3.0)); var count=0
        for(m in 1..6) { r=step(r.state,input(m*120.0,rate=0.2)); if("thermalStable" in ids(r)) count++ }
        assertEquals(1,count)
        assertTrue(ids(step(r.state,input(840.0,rate=0.1))).isEmpty())
        val gap=step(step(i=input(rate=3.0)).state,input(1000.0,rate=0.1)); assertFalse(gap.state.moving)
    }
    @Test fun heaterRecoveryAndSpread() {
        val a=step(i=input(pack=38.0,heater=false)); assertTrue(a.state.wasCold)
        val b=step(a.state,input(120.0,pack=42.0,spread=5.5,heater=true)); assertTrue(ids(b).containsAll(listOf("thermalRecovery","moduleSpreadAlert","heaterStarted")))
        assertTrue(ids(step(b.state,input(240.0,pack=43.0,spread=5.7,heater=true))).isEmpty())
        assertFalse("heaterStarted" in ids(step(i=input(heater=true))))
        assertFalse("heaterStarted" in ids(step(a.state,input(1000.0,heater=true))))
    }
    @Test fun forecastValidity() {
        val valid=listOf(ThermalForecastPoint(t+7200,2.0,34.0)); assertEquals(listOf("predictedCold"),ids(step(i=input(forecast=valid))))
        assertTrue(ids(step(i=input(confidence="LOW",forecast=valid))).isEmpty())
        assertTrue(ids(step(i=input(confidence=null,forecast=valid))).isEmpty())
        assertTrue(ids(step(i=input(forecast=valid.map { it.copy(pack=null) }))).isEmpty())
        assertTrue(ids(step(i=input(forecast=valid.map { it.copy(declaredHour=1.0) }))).isEmpty())
        assertTrue(ids(step(i=input(forecast=listOf(ThermalForecastPoint(t+10800,3.0,30.0))))).isEmpty())
        assertTrue(ids(step(i=input(forecast=valid).copy(generated=t-360))).isEmpty())
        assertTrue(ids(step(i=input(pack=30.0,forecast=valid))).isEmpty())
    }
    @Test fun contextualRateNarration() {
        val short=thermalRateSpeech(-2.3,5.0)!!
        assertEquals("The battery is cooling at an estimated 2.3 degrees Fahrenheit per hour.",short)
        assertEquals("The battery is cooling at an estimated 6 degrees Fahrenheit per hour.",thermalRateSpeech(-6.0,5.0))
        assertEquals("The battery is warming at an estimated 2.4 degrees Fahrenheit per hour.",thermalRateSpeech(2.4,20.0))
        assertEquals("Battery temperature is relatively stable.",thermalRateSpeech(0.0,5.0))
        assertNull(thermalRateSpeech(Double.NaN,5.0))
        assertNull(thermalRateSpeech(-2.3,null)); assertNull(thermalRateSpeech(-2.3,2.0))
        assertTrue(thermalCauseSpeech(-2.3,65.3,51.8,"parked_plugged_stopped","Stopped",false,false).contains("passive heat loss"))
        assertFalse(thermalCauseSpeech(-2.3,65.3,51.8,"parked_plugged_stopped","Stopped",null,false).contains("passive heat loss"))
        assertTrue(thermalCauseSpeech(2.3,65.3,51.8,"parked_plugged_stopped","Stopped",true,false).contains("heater"))
        val points=listOf(ThermalForecastPoint(t+10800,3.0,62.1))
        assertTrue(thermalOutlookSpeech(t,t,65.3,"LOW",points).contains("62.1"))
        assertEquals("",thermalOutlookSpeech(t,t-360,65.3,"LOW",points))
        assertEquals("",thermalOutlookSpeech(t,t,65.3,"LOW",points.map { it.copy(declaredHour=1.0) }))
        val event=step(i=input(rate=-5.1,window=5.0).copy(pack=65.3,outside=51.8,state="parked_plugged_stopped",charging="Stopped",preconditioning=false)).events.single()
        assertEquals("rapidCooling",event.id); assertTrue(event.message.contains("threshold")); assertTrue(event.message.contains("passive heat loss"))
    }
}
