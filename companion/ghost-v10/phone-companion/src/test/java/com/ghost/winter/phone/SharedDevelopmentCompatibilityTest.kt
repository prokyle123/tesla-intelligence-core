package com.ghost.winter.phone
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import org.junit.Assert.*
class SharedDevelopmentCompatibilityTest {
    private fun model(): JSONObject {
        val families=JSONObject()
        for(i in 0 until 12) families.put("shared_${i}_0",JSONObject().put("indices",JSONArray(listOf(0,3,26))).put("ridge",.45))
        return JSONObject().put("campaign","genesis-shared-development-v1").put("specialist_feature_revision","genesis-shared-development-v1")
            .put("protocol",EdgeStudy.INTELLIGENCE).put("feature_schema",EdgeStudy.FEATURE_SCHEMA).put("tier","A").put("purpose","exploratory")
            .put("columns",JSONArray((0 until 27).map { "feature_$it" })).put("families",families)
    }
    @Test fun sharedWidthAndNumericalFit() {
        val m=model(); assertEquals(27,EdgeStudy.specialistWidth(m) ?: -1)
        val plan=EdgeStudy.plan(m); assertEquals(12,plan.size)
        val rows=Array(961){r->DoubleArray(28){c->if(c==27) 0.0 else (r+c)%7/7.0}}
        for(fit in plan.values) assertTrue(EdgeStudy.fit(rows,fit.indices,fit.ridge,true).all { it==0.0 })
    }
    @Test(expected=IllegalArgumentException::class) fun rejectsUnqualifiedContract() { EdgeStudy.plan(model().put("tier","B")) }
    @Test(expected=IllegalArgumentException::class) fun rejectsOversizedWidth() { EdgeStudy.plan(model().put("columns",JSONArray((0..32).map { "f_$it" }))) }
}