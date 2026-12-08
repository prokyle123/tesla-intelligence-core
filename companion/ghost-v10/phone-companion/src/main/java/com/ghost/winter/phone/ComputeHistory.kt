package com.ghost.winter.phone

/** Receipt time is acceptance time, not a reconstructed processor timeline. */
internal enum class ResearchBackend(val title: String) {
    CPU("CPU"), GPU("GPU"), NPU("NPU"), OTHER("Other / unknown");
    companion object {
        fun from(raw: String): ResearchBackend {
            val name = raw.trim().lowercase(java.util.Locale.ROOT)
            return when {
                name in setOf("arm cpu", "cpu", "arm64 cpu") -> CPU
                name in setOf("opengl es gpu", "adreno gpu", "gpu", "adreno") -> GPU
                name in setOf("qualcomm hexagon htp", "hexagon htp", "qnn htp", "htp", "npu", "qualcomm htp", "hexagon npu") -> NPU
                else -> OTHER
            }
        }
    }
}

internal data class ResearchEvent(val at: Long, val backend: ResearchBackend, val millis: Double?, val inferences: Long = 0)
internal data class ResearchBucket(val start: Long, val end: Long, val events: List<ResearchEvent>)
internal fun researchBucketWidth(start: Long, end: Long): Long {
    val span = (end - start).coerceAtLeast(1)
    // A five-minute window must never use an hour-wide bin.
    return listOf(5_000L, 15_000L, 30_000L, 60_000L, 300_000L, 900_000L, 1_800_000L,
        3_600_000L, 21_600_000L, 43_200_000L, 86_400_000L).firstOrNull { it >= span / 48 } ?: 86_400_000L
}
internal fun researchBuckets(events: List<ResearchEvent>, start: Long, end: Long): List<ResearchBucket> {
    if (end <= start) return emptyList()
    val width = researchBucketWidth(start, end)
    val groups = events.filter { it.at in start..end }.groupBy { ((it.at - start).coerceAtMost(end - start - 1)) / width }
    return groups.toSortedMap().map { (index, rows) ->
        ResearchBucket(start + index * width, minOf(end, start + (index + 1) * width), rows)
    }
}
internal fun researchMillis(rows: List<ResearchEvent>): Double? =
    rows.mapNotNull { it.millis?.takeIf { v -> v.isFinite() && v >= 0.0 } }.takeIf { it.isNotEmpty() }?.sum()
