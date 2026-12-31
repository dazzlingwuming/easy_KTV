package com.dazzlingwuming.easyktv.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaOriginTest {
    private val origin = MediaOrigin("http://127.0.0.1:8765/ui/index.html?host=1")

    @Test fun resolveAtOriginAndKeepEncodedPathAndQuery() {
        val expected = "http://127.0.0.1:8765/api/a%20b?track=2"
        for (path in listOf("api/a%20b?track=2", "/api/a%20b?track=2", expected)) {
            assertEquals(expected, origin.resolve(path).toASCIIString())
        }
        assertTrue(MediaOrigin("https://example.org").contains("https://EXAMPLE.org:443/path"))
    }

    @Test fun rejectMismatchedSchemeHostPortCredentialsAndNonHttpResources() {
        for (address in listOf(
            "https://127.0.0.1:8765/x", "//localhost:8765/x", "http://127.0.0.1:8766/x",
            "http://127.0.0.1/x", "//127.0.0.1:8765@other.example/x", "//user@127.0.0.1:8765/x",
            "file:///tmp/x", "content://media/x", "data:text/plain,x", "\\\\other.example/x",
        )) {
            assertTrue(address, runCatching { origin.resolve(address) }.isFailure)
        }
        assertFalse(origin.contains("/api/x"))
    }
}
