package com.ghost.winter.phone

import org.junit.Test
import org.junit.Assert.*

class ResearchAlertPreferenceMigrationTest {
    private val defaults = mapOf("registry" to true, "milestone" to false, "promotion" to true, "recovery" to true)
    @Test fun snapshotsAndCountersAreNotSwitches() {
        val values = mapOf("registry" to "{\"model\":\"v2\"}", "milestone" to 4L, "promotion" to false, "history" to "[]")
        val plan = ResearchAlertPreferenceMigration.plan(values, defaults)
        assertEquals(true, plan.switches["notify_category_registry"])
        assertEquals(false, plan.switches["notify_category_milestone"])
        assertEquals(false, plan.switches["notify_category_promotion"])
        assertTrue(plan.remove.isEmpty())
        assertFalse(plan.switches.containsKey("history"))
    }
    @Test fun legacySwitchesSurviveAndInvalidStateIsCleared() {
        val values = mapOf("registry" to false, "milestone" to true, "recovery" to false)
        val plan = ResearchAlertPreferenceMigration.plan(values, defaults)
        assertEquals(false, plan.switches["notify_category_registry"])
        assertEquals(true, plan.switches["notify_category_milestone"])
        assertEquals(false, plan.switches["notify_category_recovery"])
        assertEquals(setOf("registry", "milestone"), plan.remove)
    }
    @Test fun newSettingsTakePriorityOverLegacyValues() {
        val values = mapOf("registry" to true, "notify_category_registry" to false, "notify_category_milestone" to true)
        val plan = ResearchAlertPreferenceMigration.plan(values, defaults)
        assertEquals(false, plan.switches["notify_category_registry"])
        assertEquals(true, plan.switches["notify_category_milestone"])
    }
}