package com.ghost.winter.phone

import org.junit.Assert.*
import org.junit.Test

class ComputeHistoryTest {
    @Test fun shortWindowsAndBoundaryEvents() {
        val start=1_000_000L; val end=start+300_000
        val rows=listOf(ResearchEvent(start+20,ResearchBackend.CPU,.019),
            ResearchEvent(start+3000,ResearchBackend.CPU,.003),
            ResearchEvent(start+30_000,ResearchBackend.NPU,null),
            ResearchEvent(end,ResearchBackend.GPU,.02),ResearchEvent(end+1,ResearchBackend.CPU,999.0))
        val buckets=researchBuckets(rows,start,end)
        assertTrue(researchBucketWidth(start,end)<60_000)
        assertEquals(4,buckets.sumOf { it.events.size })
        assertEquals(end,buckets.last().end)
        assertEquals(.022,requireNotNull(researchMillis(buckets.first().events)),1e-12)
        assertNull(researchMillis(buckets[1].events))
    }
    @Test fun unknownBackendNeverCountsAsAccelerator() {
        assertEquals(ResearchBackend.CPU,ResearchBackend.from("ARM CPU"))
        assertEquals(ResearchBackend.GPU,ResearchBackend.from("OpenGL ES GPU"))
        assertEquals(ResearchBackend.NPU,ResearchBackend.from("Qualcomm Hexagon HTP"))
        assertEquals(ResearchBackend.OTHER,ResearchBackend.from("NNAPI available"))
        assertNull(researchMillis(emptyList()))
        assertNull(researchMillis(listOf(ResearchEvent(0,ResearchBackend.CPU,Double.NaN))))
    }
}
