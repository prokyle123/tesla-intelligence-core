package com.ghost.winter.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class CoreEndpointTest {
    @Test fun validatesOnlyBaseUrlsAndPrivateCleartext() {
        assertEquals("https://core.example", CoreEndpoint.validate("https://core.example/"))
        assertNull(CoreEndpoint.validate("http://core.example"))
        assertNull(CoreEndpoint.validate("https://user@core.example"))
        assertNull(CoreEndpoint.validate("https://core.example/api"))
        assertNull(CoreEndpoint.validate("https://core.example?token=private"))
        val privateHost=listOf(100,64,0,9).joinToString(".")
        assertEquals("http://$privateHost:8766", CoreEndpoint.validate("http://$privateHost:8766/"))
    }
}
