package com.dazzlingwuming.easyktv.player

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.pow
import kotlin.math.sin

internal enum class Track(val code: String) { ORIGINAL("original"), ACCOMPANIMENT("accompaniment") }

internal object AudioParameters {
    fun pitchFactor(semitones: Int) = 2.0.pow(semitones.coerceIn(-6, 6) / 12.0).toFloat()

    fun speed(rate: Double) = rate.coerceIn(0.8, 1.2).toFloat()

    fun level(volume: Double, gainDb: Double, ducked: Boolean): Float {
        val level = volume.coerceIn(0.0, 1.0) * 10.0.pow(gainDb / 20.0)
        return level.coerceIn(0.0, 1.0).toFloat() * if (ducked) 0.2f else 1f
    }
}

internal data class Mix(val original: Float, val accompaniment: Float)

/** A linear sweep of the angle keeps the sum of the squared gains at one. */
internal class Crossfade(initial: Track) {
    private var from = angle(initial)
    private var to = from
    private var startMs = 0L

    fun switchTo(track: Track, nowMs: Long) {
        if (to == angle(track)) return
        from = angleAt(nowMs)
        to = angle(track)
        startMs = nowMs
    }

    fun finished(nowMs: Long) = from == to || nowMs - startMs >= DURATION_MS

    fun mix(nowMs: Long): Mix {
        val angle = angleAt(nowMs)
        return when (angle) {
            0.0 -> Mix(1f, 0f)
            PI / 2 -> Mix(0f, 1f)
            else -> Mix(cos(angle).toFloat(), sin(angle).toFloat())
        }
    }

    private fun angle(track: Track) = if (track == Track.ORIGINAL) 0.0 else PI / 2

    private fun angleAt(nowMs: Long): Double {
        if (finished(nowMs)) return to
        return from + (to - from) * (nowMs - startMs).coerceAtLeast(0) / DURATION_MS
    }

    private companion object {
        const val DURATION_MS = 80L
    }
}

internal data class TrackFailure(val code: String, val fatal: Boolean, val seekToMs: Long? = null) {
    // Avoid rebuffering an already synchronized player for a few milliseconds of jitter.
    fun needsSeek(positionMs: Long, playing: Boolean): Boolean {
        val target = seekToMs ?: return false
        return if (playing) abs(target - positionMs) >= 40 else positionMs != target
    }
}

/** One instance per load. The outgoing audio owns time until its gain reaches zero. */
internal class AudioClock(initial: Track, hasAccompaniment: Boolean, hasOriginal: Boolean = true) {
    private val available = mutableSetOf<Track>().apply {
        if (hasOriginal) add(Track.ORIGINAL)
        if (hasAccompaniment) add(Track.ACCOMPANIMENT)
    }

    var master = if (initial in available) initial else available.firstOrNull() ?: initial
        private set
    var pending: Track? = null
        private set
    private var target = master
    private var fade = Crossfade(master)
    private var overlapping = false
    var ready = false
        private set
    var ended = false
        private set

    fun markReady(originalReady: Boolean, accompanimentReady: Boolean): Boolean {
        if (ready || available.isEmpty()) return false
        if (Track.ORIGINAL in available && !originalReady) return false
        if (Track.ACCOMPANIMENT in available && !accompanimentReady) return false
        ready = true
        return true
    }

    fun fail(track: Track, positionMs: Long): TrackFailure? {
        if (!available.remove(track)) return null
        pending = null
        if (available.isEmpty()) return TrackFailure(track.code, fatal = true)

        // Both players already have the requested start/seek while preparing. A failed
        // decoder can report zero there, even for a nonzero starting position.
        val handoff = if (ready && track == master) positionMs else null
        master = available.single()
        target = master
        fade = Crossfade(master)
        overlapping = false
        return TrackFailure(track.code, fatal = false, seekToMs = handoff)
    }

    fun markEnded(track: Track): Boolean {
        if (track != master || ended) return false
        ended = true
        return true
    }

    fun switchTo(track: Track, nowMs: Long, aligned: Boolean = true) {
        if (track !in available) return
        if (track != master && !aligned && !fading(nowMs)) {
            pending = track
            return
        }
        pending = null
        target = track
        fade.switchTo(target, nowMs)
    }

    fun fading(nowMs: Long) = !fade.finished(nowMs)

    fun mix(nowMs: Long): Mix {
        if (!fading(nowMs)) master = target
        val mix = fade.mix(nowMs)
        overlapping = mix.original > 0f && mix.accompaniment > 0f
        return mix
    }

    // Never correct either audible track, including the entire overlap.
    fun silentFollower(nowMs: Long): Track? = when {
        available.size < 2 || overlapping || fading(nowMs) || master != target -> null
        master == Track.ORIGINAL -> Track.ACCOMPANIMENT
        else -> Track.ORIGINAL
    }

    fun needsAlignment(nowMs: Long, masterMs: Long, followerMs: Long) =
        silentFollower(nowMs) != null && abs(masterMs - followerMs) > 80
}

internal data class VideoDrift(val speed: Float, val seekToMs: Long? = null) {
    companion object {
        fun decide(audioMs: Long, videoMs: Long, tempo: Float): VideoDrift {
            val behindMs = audioMs - videoMs
            return when {
                abs(behindMs) < 40 -> VideoDrift(tempo)
                abs(behindMs) > 500 -> VideoDrift(tempo, audioMs)
                else -> {
                    val correction = (1f + behindMs / 5_000f).coerceIn(0.95f, 1.05f)
                    VideoDrift(tempo * correction)
                }
            }
        }
    }
}
