package com.ghost.winter.phone

import kotlin.math.abs
import kotlin.math.max

internal object EdgeModel {
    const val VERSION = "edge-thermal-relu-v1"
    const val SCHEMA = "archive-thermal-features-v1"
    const val WIDTH = 6
    const val PARAMETERS = 5 * WIDTH + 1

    fun initialize(seed: Int): DoubleArray {
        var state = seed.toLong() + 1
        return DoubleArray(PARAMETERS) {
            state = state * 48271 % 2147483647
            if (it == PARAMETERS - 1) 0.0 else .36 * state / 2147483647 - .18
        }
    }

    private fun activation(row: DoubleArray, w: DoubleArray, offset: Int) =
        max(0.0, w[offset] * row[0] + w[offset + 1] * row[1] + w[offset + 2] * row[2] + w[offset + 3])

    fun predict(row: DoubleArray, w: DoubleArray): Double {
        var prediction = row[3] + w.last()
        for (j in 0 until WIDTH) prediction += w[24 + j] * activation(row, w, 4 * j)
        return prediction
    }

    fun sensitivity(rows: Array<DoubleArray>, w: DoubleArray): DoubleArray {
        val totals = DoubleArray(3)
        for (row in rows) {
            val slope = DoubleArray(3)
            for (j in 0 until WIDTH) {
                if (activation(row, w, 4 * j) > 0) {
                    for (i in 0..2) slope[i] += w[24 + j] * w[4 * j + i]
                }
            }
            for (i in 0..2) totals[i] += abs(slope[i])
        }
        return DoubleArray(3) { totals[it] / rows.size }
    }

    fun step(rows: Array<DoubleArray>, w: DoubleArray, rate: Double, regularization: Double): Double {
        val gradient = DoubleArray(PARAMETERS)
        val hidden = DoubleArray(WIDTH)
        var loss = 0.0
        for (row in rows) {
            var error = row[3] + w.last() - row[4]
            for (j in 0 until WIDTH) {
                hidden[j] = activation(row, w, 4 * j)
                error += w[24 + j] * hidden[j]
            }
            val derivative = error.coerceIn(-2.0, 2.0)
            loss += if (abs(error) <= 2) .5 * error * error else 2 * abs(error) - 2
            gradient[w.lastIndex] += derivative
            for (j in 0 until WIDTH) {
                gradient[24 + j] += derivative * hidden[j]
                if (hidden[j] > 0) {
                    val slope = derivative * w[24 + j]
                    for (i in 0..2) gradient[4 * j + i] += slope * row[i]
                    gradient[4 * j + 3] += slope
                }
            }
        }
        for (i in w.indices) w[i] -= rate * (gradient[i] / rows.size + if (i == w.lastIndex) 0.0 else regularization * w[i])
        return loss / rows.size
    }
}
