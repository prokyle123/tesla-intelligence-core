package com.ghost.winter.phone

import kotlin.math.sqrt
import org.json.JSONObject

internal object EdgeStudy {
    const val PROTOCOL = "edge-ridge-study-v1"
    const val RIDGE = .20
    const val FEATURE_SCHEMA = "ghost-telemetry-1"
    const val EXPANDED = "edge-ridge-study-v2"
    const val INTELLIGENCE = "intelligence-residual-v1"
    data class Fit(val indices: List<Int>, val ridge: Double)

    // GHOST SPECIALIST V3 PHONE COMPATIBILITY
    // New specialist studies use the existing certified residual protocol.
    // Keep the strict legacy limits for all other campaigns.
    fun specialistWidth(model: JSONObject): Int? {
        val campaign = model.optString("campaign")
        if (campaign == "genesis-shared-development-v1") {
            require(model.optString("specialist_feature_revision") == "genesis-shared-development-v1" &&
                model.optString("tier") == "A" && model.optString("purpose") == "exploratory") {
                "Shared research assignment missing the qualified development contract"
            }
        } else if (campaign != "specialist-residual-v1") return null
        require(model.getString("protocol") == INTELLIGENCE &&
            model.getString("feature_schema") == FEATURE_SCHEMA)
        val columns = model.getJSONArray("columns")
        val width = columns.length()
        require(width in 1..32) { "Specialist feature width out of bounds" }
        val names = List(width) { columns.getString(it) }
        require(names.distinct().size == width && names.all { it.isNotBlank() && it.length <= 80 })
        return width
    }

    fun plan(model: JSONObject): Map<String, Fit> {
        val definitions = model.getJSONObject("families")
        if (model.getString("protocol") == PROTOCOL) {
            require(model.getDouble("ridge") == RIDGE)
            require(definitions.length() == families.size)
            return families.mapValues { (name, indices) ->
                val published = definitions.getJSONArray(name)
                require(published.length() == indices.size && indices.indices.all { published.getInt(it) == indices[it] })
                Fit(indices, RIDGE)
            }
        }
        require(model.getString("protocol") in setOf(EXPANDED, INTELLIGENCE) &&
            model.getString("feature_schema") == FEATURE_SCHEMA)
        val specialist = specialistWidth(model)
        val width = specialist ?: 16
        val maxFamilies = if (specialist != null) 16 else 12
        val maxIndices = if (specialist != null) width else 12
        require(model.getJSONArray("columns").length() == width && definitions.length() in 2..maxFamilies)
        return definitions.keys().asSequence().associateWith { name ->
            val pattern = if (specialist != null) "[a-z_][a-z0-9_]{0,47}" else "[a-z_]{1,48}"
            require(name.matches(Regex(pattern)))
            val definition = definitions.getJSONObject(name)
            val published = definition.getJSONArray("indices")
            val indices = List(published.length()) { published.getInt(it) }
            val ridge = definition.getDouble("ridge")
            require(indices.size in 1..maxIndices && indices.distinct().size == indices.size &&
                indices.all { it in 0 until width } && ridge in .05..2.0)
            Fit(indices, ridge)
        }
    }
    val families = linkedMapOf(
        "bias" to listOf(0),
        "linear" to listOf(0, 1, 2, 3),
        "physics" to listOf(0, 1, 2, 4, 5),
        "two_relu" to listOf(0, 1, 2, 6, 7)
    )

    fun fit(rows: Array<DoubleArray>, indices: List<Int>, ridge: Double = RIDGE, specialist: Boolean = false): DoubleArray {
        require(rows.size in 5..1024)
        val target = rows.first().lastIndex
        require((if (specialist) target in 1..32 else target in setOf(8, 16)) && ridge in .05..2.0 && rows.all { row ->
            row.lastIndex == target && row[target].isFinite() &&
                indices.all { column -> column in 0 until target && row[column].isFinite() }
        })
        val width = indices.size
        val factor = Array(width) { DoubleArray(width) }
        val right = DoubleArray(width)
        for (i in 0 until width) {
            val column = indices[i]
            right[i] = rows.sumOf { it[column] * it[target] } / rows.size
            for (j in 0..i) {
                var value = rows.sumOf { it[column] * it[indices[j]] } / rows.size
                if (i == j) value += ridge
                for (k in 0 until j) value -= factor[i][k] * factor[j][k]
                factor[i][j] = if (i == j) sqrt(value) else value / factor[j][j]
            }
        }
        val solution = DoubleArray(width)
        for (i in solution.indices) {
            var value = right[i]
            for (j in 0 until i) value -= factor[i][j] * solution[j]
            solution[i] = value / factor[i][i]
        }
        for (i in solution.indices.reversed()) {
            var value = solution[i]
            for (j in i + 1 until width) value -= factor[j][i] * solution[j]
            solution[i] = value / factor[i][i]
        }
        check(solution.all(Double::isFinite))
        return solution
    }
}
