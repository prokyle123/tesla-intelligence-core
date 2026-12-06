package com.ghost.winter.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class EdgeStudyTest {
    @Test fun interceptOnlyMatchesKnownRidgeSolution() {
        val rows = Array(12) { doubleArrayOf(1.0, .5, .4, .3, -.2, .1, .5, 0.0, 2.4) }
        assertEquals(2.0, EdgeStudy.fit(rows, EdgeStudy.families.getValue("bias")).single(), 1e-12)
    }

    @Test fun allFamilySolutionsSatisfyNormalEquations() {
        val rows = Array(18) { i ->
            val x = (i-8)*.1
            doubleArrayOf(1.0, x, i % 4 * .2, x*.5, -x*.3, i % 4 *.06,
                maxOf(0.0,x),maxOf(0.0,-x),.7+x*.4)
        }
        for (indices in EdgeStudy.families.values) {
            val weights = EdgeStudy.fit(rows,indices)
            val residuals = rows.map { row -> indices.zip(weights.toList()).sumOf { (index, weight) ->
                row[index] * weight
            } - row[8] }
            for ((i,column) in indices.withIndex()) {
                val derivative = rows.indices.sumOf { rows[it][column]*residuals[it] } / rows.size +
                    EdgeStudy.RIDGE*weights[i]
                assertTrue(kotlin.math.abs(derivative)<1e-12)
            }
        }
    }
}
