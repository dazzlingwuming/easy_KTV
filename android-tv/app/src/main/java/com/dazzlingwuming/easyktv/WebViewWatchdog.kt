package com.dazzlingwuming.easyktv

/** Main-thread policy. Handler deadlines use uptime. The sliding budget includes time asleep. */
internal class WebViewWatchdog {
    sealed interface Action {
        data class Ping(val id: Long) : Action
        data object Timeout : Action
    }

    var nextCheckAtMs: Long? = null
        private set
    private var sleepMs: Long? = null
    private var sequence = 0L
    private var pending: Long? = null
    private var sentAtMs = 0L
    private val rebuilds = ArrayDeque<Long>()

    fun check(
        uptimeMs: Long,
        elapsedMs: Long,
        resumed: Boolean,
        focused: Boolean,
        loaded: Boolean,
        interactive: Boolean,
    ): Action? {
        if (!resumed || !focused || !loaded || !interactive) {
            pending = null
            sleepMs = null
            // Screen off without a lifecycle/focus callback. Check again on wake.
            nextCheckAtMs = if (resumed && focused && loaded) uptimeMs + INTERVAL_MS else null
            return null
        }

        // Deep sleep advances elapsedRealtime but not uptime. Allow for clock read jitter.
        val slept = elapsedMs - uptimeMs
        val previous = sleepMs
        sleepMs = slept
        val deadline = nextCheckAtMs
        // A very late handler can also mean the whole device/VM was suspended. Give
        // the renderer a fresh chance when the main thread couldn't run the check.
        if (previous == null || slept - previous > 250L ||
            deadline == null || (pending != null && uptimeMs - deadline > INTERVAL_MS)
        ) {
            pending = null
            nextCheckAtMs = uptimeMs + INTERVAL_MS
            return null
        }
        if (uptimeMs < deadline) return null
        if (pending != null) {
            pending = null
            sleepMs = null
            nextCheckAtMs = null
            return Action.Timeout
        }
        // Never queue more JS behind an unanswered ping or slide its deadline forward.
        sentAtMs = uptimeMs
        nextCheckAtMs = uptimeMs + TIMEOUT_MS
        pending = ++sequence
        return Action.Ping(sequence)
    }

    fun answered(id: Long): Boolean {
        if (pending != id) return false
        pending = null
        nextCheckAtMs = sentAtMs + INTERVAL_MS
        return true
    }

    /** Shared by renderer death and ping timeout. An explicit reopen leaves this history intact. */
    fun allowAutomaticRebuild(elapsedMs: Long): Boolean {
        while (rebuilds.isNotEmpty() && elapsedMs - rebuilds.first() >= WINDOW_MS) {
            rebuilds.removeFirst()
        }
        if (rebuilds.size >= 3) return false
        rebuilds.addLast(elapsedMs)
        return true
    }

    private companion object {
        const val INTERVAL_MS = 5_000L
        const val TIMEOUT_MS = 12_000L
        const val WINDOW_MS = 600_000L
    }
}
