package com.dazzlingwuming.easyktv.player

import android.graphics.Color
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import android.view.View
import android.webkit.JavascriptInterface
import android.webkit.WebView
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.Tracks
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import com.dazzlingwuming.easyktv.KtvRuntimeService
import com.dazzlingwuming.easyktv.R
import com.dazzlingwuming.easyktv.tryEvaluateJavascript
import org.json.JSONObject

/** Activity-scoped players. Only the JavaScript bridge belongs to an individual WebView. */
@UnstableApi
internal class KtvNativePlayer(
    private val root: View,
    private val surface: VideoSurface,
    private val isTv: Boolean,
) {
    private val main = Handler(Looper.getMainLooper())
    private val trustedOrigin = MediaOrigin(KtvRuntimeService.LOCAL_URL)
    private var webView: WebView? = null
    private val remote = TvRemote(root.context) { webView }
    private var song: Song? = null
    private var foreground = false
    private var videoRequested = false
    private var destroyed = false

    fun attach(view: WebView) {
        webView = view
        view.addJavascriptInterface(Bridge(view), "KtvNativePlayer")
    }

    fun detach() {
        webView = null
        main.removeCallbacksAndMessages(null)
        song?.detach()
        setSinging(false)
    }

    fun pauseForRetry() {
        song?.stopForBackground()
    }

    private inner class Bridge(private val owner: WebView) {
        private fun dispatch(action: () -> Unit) {
            // A pagehide/unload can arrive on the bridge thread even after detach.
            main.post { if (owner === webView && !destroyed) action() }
        }

        @JavascriptInterface
        fun getCapabilities(): String = """{"version":1,"pitch":true,"tempo":true,"video":true}"""

        @JavascriptInterface
        fun load(json: String) = dispatch {
            val page = owner.url ?: return@dispatch
            if (!trustedOrigin.contains(page)) return@dispatch
            val request = runCatching { JSONObject(json) }.getOrNull()
            if (request == null) {
                clearSong()
                return@dispatch
            }
            val media = SongHandoff.Media(
                request.nonBlank("songId").orEmpty(), request.nonBlank("original"),
                request.nonBlank("accompaniment"), request.nonBlank("video"),
            )
            val loadId = request.opt("loadId") ?: JSONObject.NULL
            if (song?.claim(media, loadId, request.optBoolean("autoplay", true)) == true) return@dispatch
            clearSong()
            val next = Song(request, SongHandoff(media, loadId))
            song = next
            try {
                next.prepare(TrackPlayers(root.context.applicationContext, MediaOrigin(page)))
            } catch (error: Exception) {
                next.fatal("AUDIO_LOAD", error.message ?: "Audio initialization failed")
            }
        }

        @JavascriptInterface
        fun play() = dispatch { song?.play() }

        @JavascriptInterface
        fun pause() = dispatch { song?.pause() }

        @JavascriptInterface
        fun seekTo(positionMs: Double) = dispatch {
            if (positionMs.isFinite()) song?.seek(positionMs.toLong().coerceAtLeast(0))
        }

        @JavascriptInterface
        fun setMode(mode: String) = dispatch {
            when (mode) {
                "original" -> song?.switchTo(Track.ORIGINAL)
                "accompaniment" -> song?.switchTo(Track.ACCOMPANIMENT)
            }
        }

        @JavascriptInterface
        fun setVolume(value: Double) = dispatch {
            if (value.isFinite()) song?.volume = value
        }

        @JavascriptInterface
        fun setPitch(semitones: Int) = dispatch { song?.pitch = semitones }

        @JavascriptInterface
        fun setTempo(rate: Double) = dispatch {
            if (rate.isFinite()) song?.tempo = AudioParameters.speed(rate)
        }

        @JavascriptInterface
        fun setVideoVisible(visible: Boolean) = dispatch { setSinging(visible) }

        @JavascriptInterface
        fun unload() = dispatch { clearSong() }
    }

    private fun JSONObject.nonBlank(key: String): String? =
        if (isNull(key)) null else optString(key).takeIf { it.isNotBlank() }

    private val background get() = if (videoRequested) R.color.ktv_video_background else R.color.ktv_background

    private fun setSinging(visible: Boolean) {
        if (videoRequested == visible) return
        videoRequested = visible
        root.setBackgroundResource(background)
        setTransparent(false)
        song?.updateVideo()
    }

    private fun setTransparent(transparent: Boolean) {
        webView?.setBackgroundColor(if (transparent) Color.TRANSPARENT else root.context.getColor(background))
    }

    fun onResume() {
        foreground = true
        remote.setActive(true)
        song?.resume()
    }

    fun onStop() {
        foreground = false
        remote.setActive(false)
        song?.stopForBackground()
    }

    fun dispatchMediaKey(event: KeyEvent) = remote.dispatch(event)

    fun onPageStarted() {
        if (destroyed) return
        main.removeCallbacksAndMessages(null)
        setSinging(false)
        if (song?.handoff?.onPageStarted() != true) clearSong()
    }

    fun destroy() {
        destroyed = true
        webView = null
        main.removeCallbacksAndMessages(null)
        clearSong()
        remote.release()
    }

    private fun clearSong() {
        val previous = song
        song = null
        previous?.release()
        root.keepScreenOn = false
        remote.update(false, 0, 1f)
    }

    /** Listeners, timers and focus belong to this load, even if JS reuses a numeric ID. */
    private inner class Song(private val request: JSONObject, val handoff: SongHandoff) {
        private val handler = Handler(Looper.getMainLooper())
        private val audio = mutableMapOf<Track, ExoPlayer>()
        private val sources = Track.entries.mapNotNull { track ->
            request.nonBlank(track.code)?.let { track to it }
        }.toMap()
        private val clock = AudioClock(
            if (request.optString("mode") == "accompaniment") Track.ACCOMPANIMENT else Track.ORIGINAL,
            hasAccompaniment = Track.ACCOMPANIMENT in sources,
            hasOriginal = Track.ORIGINAL in sources,
        )
        private val master get() = audio.getValue(clock.master)
        private val video = VideoLayer(surface, ::setTransparent, handler, isTv) {
            error(false, "VIDEO", it)
        }
        private val focus = PlaybackFocus(
            root.context.applicationContext, handler, ::focusChanged, ::pause,
        )
        private var wantsPlay = request.optBoolean("autoplay", false)
        private var focusHeld = false
        private var suspended = false
        private var ducked = false
        private var lastMaster: Track? = null
        private var lastState = Player.STATE_IDLE
        private var lastPlaying = false
        private val gainDb = request.optDouble("gainDb", 0.0)

        var volume = request.optDouble("volume", 1.0)
            set(value) {
                field = value
                applyMix()
            }
        var pitch = request.optInt("pitch", 0)
            set(value) {
                field = value
                applyParameters()
            }
        var tempo = AudioParameters.speed(request.optDouble("tempo", 1.0))
            set(value) {
                field = value
                applyParameters()
                reportState()
            }

        // If bootstrap never loads a song (e.g. the queue was cleared remotely), don't
        // leave audio running without controls. Keep the exact paused position for retry.
        private val pauseUnclaimed = Runnable { stopForBackground() }

        fun detach() {
            handoff.detach()
            handler.removeCallbacks(pauseUnclaimed)
            handler.postDelayed(pauseUnclaimed, 15_000L)
        }

        fun claim(media: SongHandoff.Media, loadId: Any, autoplay: Boolean): Boolean {
            if (!handoff.claim(media, loadId)) return false
            handler.removeCallbacks(pauseUnclaimed)
            // Preserve the actual master, play intent, mix and focus. The room's
            // positionMs is only its last command, not a sample of the audio clock.
            if (clock.ready) emitReady()
            // Either side can veto playback. A room pause during recovery takes effect,
            // and stale autoplay cannot undo a local pause or loss of audio focus.
            if (autoplay) resume() else pause()
            if (clock.ended) emit("ended")
            return true
        }

        fun prepare(factory: TrackPlayers) {
            val start = request.optLong("positionMs", 0).coerceAtLeast(0)
            require(sources.isNotEmpty()) { "Missing audio track" }
            for ((track, address) in sources) {
                try {
                    val player = factory.create(address, start)
                    audio[track] = player
                    player.playbackParameters = playbackParameters()
                    player.addListener(audioListener)
                    player.prepare()
                } catch (error: Exception) {
                    if (!failTrack(track, error.message ?: "Audio initialization failed")) return
                }
            }
            applyMix()
            request.nonBlank("video")?.let { video.prepare(factory, it, start, tempo) }
            updateVideo()
            queueState()
        }

        private val audioListener = object : Player.Listener {
            override fun onPlayerError(error: PlaybackException) = queueState()
            override fun onTracksChanged(tracks: Tracks) = queueState()
            override fun onPlaybackStateChanged(playbackState: Int) = queueState()
            override fun onIsPlayingChanged(isPlaying: Boolean) = queueState()
        }

        private fun failTrack(track: Track, message: String): Boolean {
            val failed = audio[track]
            val failure = clock.fail(track, failed?.currentPosition ?: 0) ?: return true
            if (failure.fatal) {
                fatal("AUDIO", message)
                return false
            }
            audio.remove(track)
            failed?.removeListener(audioListener)
            failure.seekToMs?.let { position ->
                if (failure.needsSeek(master.currentPosition, master.isPlaying)) {
                    master.seekTo(position)
                }
            }
            applyMix()
            failed?.release()
            error(false, failure.code, message)
            return true
        }

        private fun audioError(player: ExoPlayer): String? {
            player.playerError?.let { return it.errorCodeName }
            // Files with no playable streams can go straight to ENDED.
            if (player.playbackState != Player.STATE_READY && player.playbackState != Player.STATE_ENDED) {
                return null
            }
            if (player.currentTracks.isTypeSelected(C.TRACK_TYPE_AUDIO)) return null
            return "No supported audio track"
        }

        // Media3 may deliver callbacks synchronously from play/pause. Coalesce them after
        // the whole group has been updated, never mutating a player inside its listener.
        private val stateChanged = Runnable {
            if (song !== this) return@Runnable
            for (track in Track.entries) {
                val player = audio[track] ?: continue
                val message = audioError(player) ?: continue
                if (!failTrack(track, message)) return@Runnable
            }
            val becameReady = clock.markReady(
                audio[Track.ORIGINAL]?.playbackState == Player.STATE_READY,
                audio[Track.ACCOMPANIMENT]?.playbackState == Player.STATE_READY,
            )
            if (becameReady) {
                emitReady()
                alignStandby()
                resume()
            } else if (master.playbackState == Player.STATE_ENDED) {
                pause()
                if (clock.markEnded(clock.master)) emit("ended")
            } else if (clock.ready) {
                if (clock.pending != null) alignStandby()
                if (lastMaster != clock.master || lastState != master.playbackState ||
                    lastPlaying != master.isPlaying
                ) {
                    reportState()
                }
            }
        }

        private fun queueState() {
            handler.removeCallbacks(stateChanged)
            handler.post(stateChanged)
        }

        fun play() {
            if (master.playbackState == Player.STATE_ENDED) seek(0)
            wantsPlay = true
            resume()
        }

        fun resume() {
            if (wantsPlay && foreground && clock.ready && !suspended && handoff.eventLoadId != null) {
                if (!focusHeld) {
                    focusHeld = focus.acquire()
                    if (!focusHeld) {
                        wantsPlay = false
                        emitFocus("lost")
                        reportState()
                        return
                    }
                    emitFocus("gained")
                }
                audio.values.forEach { if (!it.playWhenReady) it.play() }
            }
            reportState()
        }

        fun pause() {
            wantsPlay = false
            stopForBackground()
        }

        fun stopForBackground() {
            audio.values.forEach { if (it.playWhenReady) it.pause() }
            focus.abandon()
            focusHeld = false
            suspended = false
            ducked = false
            applyMix()
            reportState()
        }

        private fun focusChanged(change: Int) {
            when (change) {
                AudioManager.AUDIOFOCUS_LOSS -> {
                    emitFocus("lost")
                    pause()
                }
                AudioManager.AUDIOFOCUS_LOSS_TRANSIENT -> {
                    suspended = true
                    audio.values.forEach { it.pause() }
                    emitFocus("lost")
                    reportState()
                }
                AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> {
                    ducked = true
                    applyMix()
                    emitFocus("ducked")
                }
                AudioManager.AUDIOFOCUS_GAIN -> {
                    suspended = false
                    ducked = false
                    applyMix()
                    emitFocus("gained")
                    resume()
                }
            }
        }

        fun seek(positionMs: Long) {
            val duration = master.duration
            val target = if (duration > 0) minOf(positionMs, duration) else positionMs
            audio.values.forEach { it.seekTo(target) }
            video.seekTo(target)
            reportState()
        }

        private fun playbackParameters() = PlaybackParameters(tempo, AudioParameters.pitchFactor(pitch))

        private fun applyParameters() {
            val parameters = playbackParameters()
            audio.values.forEach { it.playbackParameters = parameters }
        }

        fun switchTo(track: Track) {
            val now = SystemClock.uptimeMillis()
            val next = audio[track] ?: return
            val aligned = next.playbackState == Player.STATE_READY &&
                !clock.needsAlignment(now, master.currentPosition, next.currentPosition)
            clock.switchTo(track, now, aligned)
            applyMix()
            if (clock.pending != null && !master.isPlaying) alignStandby()
        }

        private val fadeStep = Runnable { applyMix() }

        private fun applyMix() {
            val now = SystemClock.uptimeMillis()
            val before = clock.master
            val mix = clock.mix(now)
            val scale = AudioParameters.level(volume, gainDb, ducked)
            audio[Track.ORIGINAL]?.volume = mix.original * scale
            audio[Track.ACCOMPANIMENT]?.volume = mix.accompaniment * scale
            handler.removeCallbacks(fadeStep)
            if (clock.fading(now)) handler.postDelayed(fadeStep, 10)
            if (before != clock.master) queueState()
        }

        private fun alignStandby() {
            val now = SystemClock.uptimeMillis()
            val silent = audio[clock.silentFollower(now)] ?: return
            if (master.playbackState != Player.STATE_READY || silent.playbackState != Player.STATE_READY) return
            val position = master.currentPosition
            if (clock.needsAlignment(now, position, silent.currentPosition)) {
                silent.seekTo(position)
            } else {
                clock.pending?.let {
                    clock.switchTo(it, now)
                    applyMix()
                }
            }
        }

        private val tick = Runnable {
            if (master.isPlaying) {
                alignStandby()
                reportState(periodic = true)
            }
        }

        fun updateVideo() {
            video.show(foreground && videoRequested)
            video.follow(master.currentPosition, master.isPlaying, tempo)
        }

        private fun reportState(periodic: Boolean = false) {
            val playing = master.isPlaying
            val positionMs = master.currentPosition
            updateVideo()
            if (!periodic) {
                lastMaster = clock.master
                lastState = master.playbackState
                lastPlaying = playing
                root.keepScreenOn = foreground && playing
                remote.update(playing, positionMs, tempo)
            }
            emit("position") {
                put("positionMs", positionMs)
                put("playing", playing)
                put("tempo", tempo)
            }
            handler.removeCallbacks(tick)
            if (playing) handler.postDelayed(tick, 250)
        }

        private fun emitReady() = emit("ready") {
            put("durationMs", master.duration.coerceAtLeast(0))
            put("hasVideo", video.available)
        }

        private fun emitFocus(state: String) = emit("focus") { put("state", state) }

        private fun error(fatal: Boolean, code: String, message: String) = emit("error") {
            put("fatal", fatal)
            put("code", code)
            put("message", message)
        }

        fun fatal(code: String, message: String) {
            if (song !== this) return
            error(true, code, message)
            clearSong()
        }

        private fun emit(type: String, fields: JSONObject.() -> Unit = {}) {
            if (destroyed || song !== this) return
            val view = webView ?: return
            val loadId = handoff.eventLoadId ?: return
            val event = JSONObject().put("type", type).put("loadId", loadId).apply(fields)
            view.tryEvaluateJavascript(
                "window.__ktvNativePlayerEvent && window.__ktvNativePlayerEvent($event)",
            )
        }

        fun release() {
            handler.removeCallbacksAndMessages(null)
            focus.abandon()
            audio.values.forEach { it.removeListener(audioListener) }
            audio.values.forEach { it.release() }
            audio.clear()
            video.release()
        }
    }
}
