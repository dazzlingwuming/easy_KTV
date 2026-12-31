package com.dazzlingwuming.easyktv.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class VideoPolicyTest {
    @Test fun rotationFitsTheSameMovieIntoEachInsetViewportWithoutStretching() {
        val aspect = 16f / 9
        assertEquals(1920 to 1080, fitVideo(2280, 1080, aspect))
        assertEquals(1080 to 608, fitVideo(1080, 2280, aspect))
        assertEquals(1600 to 900, fitVideo(1600, 1200, aspect))
        assertEquals(608 to 1080, fitVideo(2280, 1080, 9f / 16))
    }

    @Test fun onlyTvSoftwareRequiresKnownDimensionsInside720pInEitherOrientation() {
        val tv = VideoPolicy(isTv = true)
        val mobile = VideoPolicy(isTv = false)
        for ((width, height) in listOf(1280 to 720, 720 to 1280, 640 to 480)) {
            assertTrue(tv.allows(false, width, height))
        }
        for ((width, height) in listOf(1281 to 720, 721 to 1280, 1920 to 1080, -1 to 720, 0 to 0)) {
            assertFalse(tv.allows(false, width, height))
            assertTrue(tv.allows(true, width, height))
            assertTrue(mobile.allows(false, width, height))
        }
    }

    @Test fun neverDropsHardwareOrMobileVideoForPoorPerformance() {
        for (policy in listOf(VideoPolicy(true), VideoPolicy(false).apply { software = true })) {
            for (ms in 0L..8_000 step 250) {
                assertFalse(policy.tooSlow(ms, 0, 100, true))
            }
        }
    }

    @Test fun oneSlowWindowRecoversButSustainedFrameLossStopsTvSoftwareVideo() {
        val policy = VideoPolicy(true).apply { software = true }
        assertFalse(policy.tooSlow(0, 0, 0, false))
        assertFalse(policy.tooSlow(2_000, 30, 30, false))
        assertFalse(policy.tooSlow(4_000, 90, 30, false))
        assertFalse(policy.tooSlow(6_000, 135, 45, false))
        assertTrue(policy.tooSlow(8_000, 180, 60, false))
    }

    @Test fun pausesAndUserSeeksResetTheStallTimer() {
        val policy = VideoPolicy(true).apply { software = true }
        assertFalse(policy.tooSlow(0, 10, 0, false))
        assertFalse(policy.tooSlow(2_000, 10, 0, false))
        policy.reset()
        assertFalse(policy.tooSlow(30_000, 10, 0, false))
        assertFalse(policy.tooSlow(32_000, 10, 0, false))
        assertTrue(policy.tooSlow(34_000, 10, 0, false))
    }

    @Test fun repeatedCatchUpSeeksCanDetectLagEvenWithoutReportedDrops() {
        val policy = VideoPolicy(true).apply { software = true }
        assertFalse(policy.tooSlow(0, 0, 0, false))
        for (second in 1..3) {
            assertFalse(policy.tooSlow(second * 1_000L, second * 10, 0, true))
        }
        assertTrue(policy.tooSlow(4_000, 40, 0, true))
    }
}
