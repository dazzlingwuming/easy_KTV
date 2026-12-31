package com.dazzlingwuming.easyktv

import com.dazzlingwuming.easyktv.WebViewWatchdog.Action
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WebViewWatchdogTest {
    private val watchdog = WebViewWatchdog()

    private fun check(
        now: Long,
        elapsed: Long = now,
        resumed: Boolean = true,
        focused: Boolean = true,
        loaded: Boolean = true,
        interactive: Boolean = true,
    ) = watchdog.check(now, elapsed, resumed, focused, loaded, interactive)

    @Test fun healthyPingsAreSpacedFromSendTimeAndDuplicateRepliesAreIgnored() {
        assertNull(check(0))
        assertNull(check(4_999))
        val first = check(5_000) as Action.Ping
        assertTrue(watchdog.answered(first.id))
        assertNull(check(5_300))
        assertEquals(10_000L, watchdog.nextCheckAtMs)
        val second = check(10_000) as Action.Ping
        assertFalse(watchdog.answered(first.id))
        assertTrue(watchdog.answered(second.id))
    }

    @Test fun oneOutstandingPingTimesOutExactlyTwelveSecondsAfterDispatch() {
        check(1_000)
        val ping = check(6_000) as Action.Ping
        assertEquals(18_000L, watchdog.nextCheckAtMs)
        assertNull(check(11_000))
        assertNull(check(17_999))
        assertEquals(Action.Timeout, check(18_000))
        assertNull(watchdog.nextCheckAtMs)
        assertFalse(watchdog.answered(ping.id))
    }

    @Test fun aReplyJustBeforeTimeoutDoesNotTriggerRecovery() {
        check(0)
        val first = check(5_000) as Action.Ping
        assertNull(check(16_999))
        assertTrue(watchdog.answered(first.id))
        assertTrue(check(17_000) is Action.Ping)
    }

    @Test fun pauseFocusLossLoadingAndScreenOffCancelPendingAndRequireAFreshPing() {
        for (gate in 0..3) {
            val start = gate * 100_000L
            check(start, loaded = false)
            assertNull(watchdog.nextCheckAtMs)
            check(start)
            val old = check(start + 5_000) as Action.Ping
            assertNull(check(start + 17_000, resumed = gate != 0, focused = gate != 1,
                loaded = gate != 2, interactive = gate != 3))
            assertNull(check(start + 50_000))
            assertNull(check(start + 54_999))
            assertTrue(check(start + 55_000) is Action.Ping)
            assertFalse(watchdog.answered(old.id))
        }
    }

    @Test fun sleepWithoutLifecycleCallbacksInvalidatesTheOldDeadline() {
        check(0, 300)
        val old = check(5_000, 5_301) as Action.Ping
        assertNull(check(17_000, 117_301))
        assertEquals(22_000L, watchdog.nextCheckAtMs)
        assertFalse(watchdog.answered(old.id))
        assertTrue(check(22_000, 122_301) is Action.Ping)
        assertEquals(Action.Timeout, check(34_000, 134_301))
    }

    @Test fun overdueHandlerAfterSuspensionRequiresANewPingEvenIfBothClocksAdvanced() {
        check(0)
        val old = check(5_000) as Action.Ping
        assertNull(check(65_000))
        assertFalse(watchdog.answered(old.id))
        assertTrue(check(70_000) is Action.Ping)
        assertEquals(Action.Timeout, check(82_000))
    }

    @Test fun rollingLimitExpiresOneAttemptAtATimeAndDenialsDoNotExtendIt() {
        assertTrue(watchdog.allowAutomaticRebuild(0))
        assertTrue(watchdog.allowAutomaticRebuild(10_000))
        assertTrue(watchdog.allowAutomaticRebuild(20_000))
        check(30_000, loaded = false)
        assertFalse(watchdog.allowAutomaticRebuild(30_000))
        assertFalse(watchdog.allowAutomaticRebuild(599_999))
        assertTrue(watchdog.allowAutomaticRebuild(600_000))
        assertFalse(watchdog.allowAutomaticRebuild(609_999))
        assertTrue(watchdog.allowAutomaticRebuild(610_000))
        assertTrue(watchdog.allowAutomaticRebuild(2_000_000))
    }
}
