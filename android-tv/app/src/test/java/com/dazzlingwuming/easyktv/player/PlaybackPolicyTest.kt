package com.dazzlingwuming.easyktv.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.sqrt

class PlaybackPolicyTest {
    @Test fun pitchTempoAndLevelsAreIndependentAndBounded() {
        assertEquals(1f, AudioParameters.pitchFactor(0), 0f)
        assertEquals(sqrt(2f), AudioParameters.pitchFactor(12), 0.000001f)
        assertEquals(sqrt(0.5f), AudioParameters.pitchFactor(-12), 0.000001f)
        assertEquals(0.8f, AudioParameters.speed(0.4), 0f)
        assertEquals(1.2f, AudioParameters.speed(1.8), 0f)
        assertEquals(0.05f, AudioParameters.level(0.5, -20.0, false), 0.000001f)
        assertEquals(0.2f, AudioParameters.level(1.0, 12.0, true), 0f)
        assertEquals(0f, AudioParameters.level(-1.0, 0.0, false), 0f)
    }

    @Test fun dualTrackStartWaitsForBothAndOnlyFiresOnce() {
        val clock = AudioClock(Track.ACCOMPANIMENT, true)
        assertFalse(clock.markReady(true, false))
        assertFalse(clock.markReady(false, true))
        assertTrue(clock.markReady(true, true))
        assertFalse(clock.markReady(true, true))
        assertEquals(Track.ACCOMPANIMENT, clock.master)
        assertEquals(Track.ORIGINAL, clock.silentFollower(0))
    }

    @Test fun absentAccompanimentAlwaysUsesOriginal() {
        val clock = AudioClock(Track.ACCOMPANIMENT, false)
        assertTrue(clock.markReady(true, false))
        clock.switchTo(Track.ACCOMPANIMENT, 400)
        assertEquals(Mix(1f, 0f), clock.mix(440))
        assertNull(clock.silentFollower(440))
        assertEquals(Track.ORIGINAL, clock.master)
    }

    @Test fun preparationFailureBeforeOrAfterPeerIsReadyNeverResetsStartOrEmitsReadyTwice() {
        for (failed in Track.entries) {
            val survivor = Track.entries.single { it != failed }
            val originalReady = survivor == Track.ORIGINAL
            for (peerReady in listOf(false, true)) {
                val clock = AudioClock(failed, true)
                assertFalse(clock.markReady(peerReady && originalReady, peerReady && !originalReady))
                val failure = checkNotNull(clock.fail(failed, 0))
                assertFalse(failure.fatal)
                assertNull(failure.seekToMs)
                assertEquals(survivor, clock.master)
                assertFalse(clock.markReady(false, false))
                assertTrue(clock.markReady(originalReady, !originalReady))
                assertFalse(clock.markReady(true, true))
                assertNull(clock.fail(failed, 0))
            }
        }
    }

    @Test fun masterFailureDuringFadeHandsOffPositionAndRejectsSubsequentSwitches() {
        val clock = AudioClock(Track.ORIGINAL, true)
        assertTrue(clock.markReady(true, true))
        clock.switchTo(Track.ACCOMPANIMENT, 100)
        clock.mix(140)
        assertEquals(TrackFailure("original", false, 23_456), clock.fail(Track.ORIGINAL, 23_456))
        assertEquals(Track.ACCOMPANIMENT, clock.master)
        assertFalse(clock.fading(140))
        assertEquals(Mix(0f, 1f), clock.mix(140))
        clock.switchTo(Track.ORIGINAL, 200, aligned = false)
        clock.switchTo(Track.ORIGINAL, 201)
        assertNull(clock.pending)
        assertNull(clock.silentFollower(300))
        assertEquals(Mix(0f, 1f), clock.mix(300))
        assertFalse(clock.markReady(false, true))
        assertFalse(clock.markEnded(Track.ORIGINAL))
        assertTrue(clock.markEnded(Track.ACCOMPANIMENT))
    }

    @Test fun failedFollowerCancelsPendingOrActiveSwitchWithoutSeekingTheMaster() {
        for (aligned in listOf(true, false)) {
            val clock = AudioClock(Track.ORIGINAL, true)
            clock.markReady(true, true)
            clock.switchTo(Track.ACCOMPANIMENT, 0, aligned)
            clock.mix(40)
            assertEquals(TrackFailure("accompaniment", false), clock.fail(Track.ACCOMPANIMENT, 9_000))
            assertNull(clock.pending)
            assertEquals(Mix(1f, 0f), clock.mix(40))
            assertEquals(Track.ORIGINAL, clock.master)
            assertFalse(clock.needsAlignment(150, 15_000, 9_000))
        }
    }

    @Test fun failedAccompanimentPromotesOriginalWithoutRebufferingForClockJitter() {
        val clock = AudioClock(Track.ACCOMPANIMENT, true)
        clock.markReady(true, true)
        clock.switchTo(Track.ORIGINAL, 100, aligned = false)
        val failure = checkNotNull(clock.fail(Track.ACCOMPANIMENT, 12_500))
        assertEquals(TrackFailure("accompaniment", false, 12_500), failure)
        assertFalse(failure.needsSeek(12_539, playing = true))
        assertTrue(failure.needsSeek(12_460, playing = true))
        assertTrue(failure.needsSeek(12_499, playing = false))
        assertEquals(Track.ORIGINAL, clock.master)
        assertNull(clock.pending)
        assertEquals(Mix(1f, 0f), clock.mix(100))
    }

    @Test fun onlyLosingTheLastTrackIsFatal() {
        val clock = AudioClock(Track.ACCOMPANIMENT, true)
        assertFalse(checkNotNull(clock.fail(Track.ORIGINAL, 0)).fatal)
        assertTrue(checkNotNull(clock.fail(Track.ACCOMPANIMENT, 0)).fatal)
        assertFalse(clock.markReady(true, true))
        assertNull(clock.fail(Track.ACCOMPANIMENT, 0))

        val single = AudioClock(Track.ORIGINAL, hasAccompaniment = true, hasOriginal = false)
        assertTrue(single.markReady(false, true))
        assertEquals(Mix(0f, 1f), single.mix(0))
        assertEquals(TrackFailure("accompaniment", true), single.fail(Track.ACCOMPANIMENT, 1_000))
    }

    @Test fun onlyTheMasterCanEndALoadAndOnlyOnce() {
        val clock = AudioClock(Track.ORIGINAL, true)
        assertFalse(clock.markEnded(Track.ACCOMPANIMENT))
        assertTrue(clock.markEnded(Track.ORIGINAL))
        assertFalse(clock.markEnded(Track.ORIGINAL))
        assertTrue(AudioClock(Track.ORIGINAL, true).markEnded(Track.ORIGINAL))
    }

    @Test fun noCorrectionOfEitherTrackDuringFade() {
        val clock = AudioClock(Track.ORIGINAL, true)
        clock.switchTo(Track.ACCOMPANIMENT, 100)
        for (at in 100L..179L) {
            clock.mix(at)
            assertEquals(Track.ORIGINAL, clock.master)
            assertNull(clock.silentFollower(at))
            assertFalse(clock.needsAlignment(at, 1000, 1200))
        }
        assertEquals(Mix(0f, 1f), clock.mix(180))
        assertEquals(Track.ACCOMPANIMENT, clock.master)
        assertEquals(Track.ORIGINAL, clock.silentFollower(180))
    }

    @Test fun waitForTheSilentTrackWithoutInterruptingAudioAndAllowCancellation() {
        val clock = AudioClock(Track.ORIGINAL, true)
        assertTrue(clock.needsAlignment(0, 1000, 900))
        clock.switchTo(Track.ACCOMPANIMENT, 0, aligned = false)
        assertEquals(Track.ACCOMPANIMENT, clock.pending)
        assertEquals(Mix(1f, 0f), clock.mix(120))
        clock.switchTo(Track.ORIGINAL, 130)
        assertNull(clock.pending)
        clock.switchTo(Track.ACCOMPANIMENT, 150, aligned = false)
        assertFalse(clock.needsAlignment(160, 1160, 1165))
        clock.switchTo(checkNotNull(clock.pending), 160, aligned = true)
        assertNull(clock.pending)
        assertEquals(Mix(0f, 1f), clock.mix(240))
        assertEquals(Track.ACCOMPANIMENT, clock.master)
    }

    @Test fun constantPowerAndExactEndpointsAt80ms() {
        val fade = Crossfade(Track.ORIGINAL)
        fade.switchTo(Track.ACCOMPANIMENT, 10)
        assertEquals(Mix(1f, 0f), fade.mix(10))
        for (at in 10L..90L) {
            val (a, b) = fade.mix(at)
            assertEquals(1f, a * a + b * b, 0.000001f)
        }
        val half = sqrt(0.5f)
        assertEquals(half, fade.mix(50).original, 0.000001f)
        assertEquals(half, fade.mix(50).accompaniment, 0.000001f)
        assertEquals(Mix(0f, 1f), fade.mix(90))
    }

    @Test fun rapidReversalIsContinuousAndDuplicateCommandsDoNotRestartFade() {
        val fade = Crossfade(Track.ACCOMPANIMENT)
        fade.switchTo(Track.ORIGINAL, 0)
        val before = fade.mix(34)
        fade.switchTo(Track.ACCOMPANIMENT, 34)
        assertEquals(before, fade.mix(34))
        fade.switchTo(Track.ACCOMPANIMENT, 64)
        assertEquals(Mix(0f, 1f), fade.mix(114))
    }

    @Test fun delayedFinalFadeStepStillProtectsTheAudibleTracks() {
        val clock = AudioClock(Track.ORIGINAL, true)
        clock.switchTo(Track.ACCOMPANIMENT, 0)
        clock.mix(40)
        clock.switchTo(Track.ORIGINAL, 40)
        clock.mix(110)
        assertNull(clock.silentFollower(125))
        clock.mix(125)
        assertEquals(Track.ACCOMPANIMENT, clock.silentFollower(125))
    }

    @Test fun driftBoundariesAreSymmetricAndRelativeToTempo() {
        for (tempo in listOf(0.8f, 1f, 1.2f)) {
            fun decision(behind: Long) = VideoDrift.decide(1_000, 1_000 - behind, tempo)
            for (side in listOf(-1L, 1L)) {
                assertEquals(VideoDrift(tempo), decision(side * 39))
                for (delta in 40L..500L) {
                    val result = decision(side * delta)
                    assertNull(result.seekToMs)
                    assertTrue((result.speed - tempo) * side > 0)
                    assertTrue(result.speed in (0.95f * tempo)..(1.05f * tempo))
                }
                assertEquals(VideoDrift(tempo, 1_000), decision(side * 501))
            }
        }
    }
}
