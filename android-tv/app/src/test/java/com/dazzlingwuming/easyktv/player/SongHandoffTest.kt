package com.dazzlingwuming.easyktv.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SongHandoffTest {
    private val media = SongHandoff.Media("song", "/original", "/accompaniment", "/video")

    @Test fun eventsStayMutedUntilTheReplacementClaimsTheSongWithItsOwnId() {
        val handoff = SongHandoff(media, 42)
        assertEquals(42, handoff.eventLoadId)
        handoff.detach()
        assertNull(handoff.eventLoadId)
        assertFalse(handoff.claim(media, 42))
        assertTrue(handoff.onPageStarted())
        assertNull(handoff.eventLoadId)
        assertTrue(handoff.claim(media, 1))
        assertEquals(1, handoff.eventLoadId)
        // A later load of the same song (replay or repeated queue entry) must start fresh.
        assertFalse(handoff.claim(media, 2))
        assertFalse(handoff.onPageStarted())
    }

    @Test fun ordinaryNavigationOrASecondPageStartCannotKeepTheOldSong() {
        val handoff = SongHandoff(media, 1)
        assertFalse(handoff.claim(media, 1))
        assertFalse(handoff.onPageStarted())
        handoff.detach()
        assertTrue(handoff.onPageStarted())
        assertFalse(handoff.onPageStarted())
        assertFalse(handoff.claim(media, 1))
    }

    @Test fun repeatedRendererDeathsCanCarryTheSameSongEvenWhenIdsRestartAtOne() {
        val handoff = SongHandoff(media, 1)
        handoff.detach()
        handoff.detach()
        assertTrue(handoff.onPageStarted())
        handoff.detach()
        assertTrue(handoff.onPageStarted())
        assertTrue(handoff.claim(media.copy(), 1))
        assertEquals(1, handoff.eventLoadId)
    }

    @Test fun changedSongOrSourcesConsumeTheExceptionWithoutAdopting() {
        for (next in listOf(
            media.copy(songId = "other"), media.copy(original = "/different"),
            media.copy(accompaniment = null), media.copy(video = null),
        )) {
            val handoff = SongHandoff(media, 1)
            handoff.detach()
            assertTrue(handoff.onPageStarted())
            assertFalse(handoff.claim(next, 1))
            assertNull(handoff.eventLoadId)
            assertFalse(handoff.claim(media, 2))
        }
    }

    @Test fun missingSongIdCannotMatchEvenWithIdenticalSources() {
        val unknown = media.copy(songId = "")
        val handoff = SongHandoff(unknown, 1)
        handoff.detach()
        assertTrue(handoff.onPageStarted())
        assertFalse(handoff.claim(unknown, 1))
    }
}
