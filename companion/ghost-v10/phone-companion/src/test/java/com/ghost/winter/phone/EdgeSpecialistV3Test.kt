package com.ghost.winter.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import org.junit.Assert.*
import kotlin.math.abs

class EdgeSpecialistV3Test {
    private fun model(width: Int, count: Int = 16): JSONObject {
        val definitions = JSONObject()
        repeat(count) { i ->
            definitions.put("expanded_r${i}_1", JSONObject()
                .put("indices", JSONArray((0 until width).toList()))
                .put("ridge", 0.1 + i * 0.05))
        }
        return JSONObject().put("campaign", "specialist-residual-v1")
            .put("protocol", EdgeStudy.INTELLIGENCE).put("feature_schema", EdgeStudy.FEATURE_SCHEMA)
            .put("columns", JSONArray(List(width) { "feature_$it" })).put("families", definitions)
    }

    @Test fun specialistWidthsAndCertificate() {
        for (width in listOf(9, 17, 27, 32)) {
            val m = model(width)
            assertTrue(EdgeStudy.specialistWidth(m) == width)
            val plan = EdgeStudy.plan(m)
            assertEquals(16, plan.size)
            val rows = Array(64) { r -> DoubleArray(width + 1) { c ->
                if (c == width) kotlin.math.sin(r * 0.11) else kotlin.math.cos((r + 1) * (c + 1) * 0.07)
            } }
            for ((_, fit) in plan) {
                val weights = EdgeStudy.fit(rows, fit.indices, fit.ridge, specialist = true)
                val residual = rows.map { row -> fit.indices.indices.sumOf { j -> row[fit.indices[j]] * weights[j] } - row.last() }
                val gradient = fit.indices.indices.map { j -> rows.indices.sumOf { r -> rows[r][fit.indices[j]] * residual[r] } / rows.size + fit.ridge * weights[j] }
                assertTrue(kotlin.math.sqrt(gradient.sumOf { it * it }) / fit.ridge < 1e-8)
            }
        }
    }

    @Test fun limitsAndLegacyRemainEnforced() {
        val legacy = JSONObject().put("protocol", EdgeStudy.PROTOCOL).put("ridge", EdgeStudy.RIDGE)
        val families = JSONObject()
        for ((name, indices) in EdgeStudy.families) families.put(name, JSONArray(indices))
        legacy.put("families", families)
        assertEquals(EdgeStudy.families, EdgeStudy.plan(legacy).mapValues { it.value.indices })
        assertTrue(runCatching { EdgeStudy.plan(model(33)) }.isFailure)
        assertTrue(runCatching { EdgeStudy.plan(model(27, 17)) }.isFailure)
        assertTrue(runCatching { EdgeStudy.plan(model(27).put("campaign", "other")) }.isFailure)
        val bad = model(27)
        bad.getJSONObject("families").getJSONObject("expanded_r0_1").put("indices", JSONArray(listOf(27)))
        assertTrue(runCatching { EdgeStudy.plan(bad) }.isFailure)
        assertTrue(runCatching { EdgeStudy.fit(Array(8) { DoubleArray(28) }, listOf(0)) }.isFailure)
    }
}