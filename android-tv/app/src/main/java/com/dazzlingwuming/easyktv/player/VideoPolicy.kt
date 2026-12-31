package com.dazzlingwuming.easyktv.player

import kotlin.math.roundToInt

/** Fit the source into the current inset viewport, independently of device orientation. */
internal fun fitVideo(width: Int, height: Int, aspect: Float): Pair<Int, Int> = when {
    width > height * aspect -> (height * aspect).roundToInt() to height
    else -> width to (width / aspect).roundToInt()
}

/** Per video. The codec is created on Media3's playback thread, sampling runs on main. */
internal class VideoPolicy(private val isTv: Boolean) {
    @Volatile
    var software = false
    val isTvSoftware get() = isTv && software

    fun allows(hardware: Boolean, width: Int, height: Int) =
        hardware || !isTv || (minOf(width, height) in 1..720 && maxOf(width, height) <= 1280)

    private var windowStart: Long? = null
    private var renderedAtStart = 0
    private var droppedAtStart = 0
    private var catchUps = 0
    private var slowWindows = 0

    fun reset() {
        windowStart = null
        slowWindows = 0
        catchUps = 0
    }

    /** Require two consecutive bad two-second windows to tolerate a transient stall. */
    fun tooSlow(nowMs: Long, rendered: Int, dropped: Int, catchingUp: Boolean): Boolean {
        if (!isTvSoftware || rendered < renderedAtStart || dropped < droppedAtStart) reset()
        if (!isTvSoftware) return false
        val start = windowStart
        if (start != null) {
            if (catchingUp) catchUps++
            if (nowMs - start < 2_000) return false
            val frames = rendered - renderedAtStart
            val losses = dropped - droppedAtStart
            val highLoss = losses >= 6 && losses * 4 >= frames + losses
            val slow = frames == 0 || highLoss || catchUps >= 2
            slowWindows = if (slow) slowWindows + 1 else 0
        }
        windowStart = nowMs
        renderedAtStart = rendered
        droppedAtStart = dropped
        catchUps = 0
        return slowWindows >= 2
    }
}
