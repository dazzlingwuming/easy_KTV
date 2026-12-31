package com.dazzlingwuming.easyktv.player

import android.content.Context
import android.os.Handler
import android.os.SystemClock
import android.view.SurfaceView
import android.view.View
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer

/** Centered by the parent FrameLayout, with letterboxing outside the surface. */
internal class VideoSurface(context: Context) : SurfaceView(context) {
    var aspect = 0f
        set(value) {
            field = value
            requestLayout()
        }

    init {
        visibility = INVISIBLE
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        if (aspect <= 0f) return super.onMeasure(widthMeasureSpec, heightMeasureSpec)
        val (width, height) = fitVideo(
            MeasureSpec.getSize(widthMeasureSpec), MeasureSpec.getSize(heightMeasureSpec), aspect,
        )
        setMeasuredDimension(width, height)
    }
}

/** Video never gates audio readiness, owns the clock, or terminates a song. */
@UnstableApi
internal class VideoLayer(
    private val surface: VideoSurface,
    private val setTransparent: (Boolean) -> Unit,
    private val handler: Handler,
    isTv: Boolean,
    private val onError: (String) -> Unit,
) : Player.Listener {
    private val policy = VideoPolicy(isTv)
    private var player: ExoPlayer? = null
    val available get() = player != null
    private var visible = false

    fun prepare(factory: TrackPlayers, address: String, start: Long, tempo: Float) {
        try {
            val video = factory.create(address, start, video = policy)
            player = video
            video.addListener(this)
            video.setVideoSurfaceView(surface)
            video.playbackParameters = PlaybackParameters(tempo)
            video.prepare()
        } catch (error: Exception) {
            fail(error.message ?: "Video initialization failed")
        }
    }

    override fun onPlayerError(error: PlaybackException) {
        handler.post { if (available) fail(error.errorCodeName) }
    }

    override fun onPlaybackStateChanged(playbackState: Int) {
        if ((playbackState == Player.STATE_READY || playbackState == Player.STATE_ENDED) &&
            player?.currentTracks?.isTypeSelected(C.TRACK_TYPE_VIDEO) == false
        ) {
            handler.post { if (available) fail("No supported video track") }
        }
    }

    override fun onVideoSizeChanged(videoSize: VideoSize) {
        if (videoSize.width <= 0 || videoSize.height <= 0) return
        // An adaptive size change can reuse the decoder without creating a new adapter.
        if (!policy.allows(!policy.software, videoSize.width, videoSize.height)) {
            handler.post { if (available) fail("Video exceeds TV software decoding limit") }
            return
        }
        surface.aspect = videoSize.width * videoSize.pixelWidthHeightRatio / videoSize.height
    }

    override fun onRenderedFirstFrame() {
        if (visible && available) setTransparent(true)
    }

    fun show(requested: Boolean) {
        val show = requested && available
        if (visible == show) return
        visible = show
        policy.reset()
        if (!show) setTransparent(false)
        surface.visibility = if (show) View.VISIBLE else View.INVISIBLE
    }

    fun seekTo(positionMs: Long) {
        policy.reset()
        player?.seekTo(positionMs)
    }

    fun follow(audioMs: Long, playing: Boolean, tempo: Float) {
        val video = player ?: return
        val run = visible && playing
        val decision = if (visible && video.playbackState == Player.STATE_READY) {
            VideoDrift.decide(audioMs, video.currentPosition, tempo)
        } else {
            VideoDrift(tempo)
        }
        val counters = if (run && policy.isTvSoftware && video.playbackState != Player.STATE_ENDED) {
            video.videoDecoderCounters
        } else null
        if (counters == null) {
            policy.reset()
        } else {
            counters.ensureUpdated()
            val slow = policy.tooSlow(
                SystemClock.elapsedRealtime(),
                counters.renderedOutputBufferCount,
                counters.droppedBufferCount,
                catchingUp = decision.seekToMs != null && audioMs > video.currentPosition,
            )
            if (slow) return fail("TV software video cannot keep up with audio")
        }
        val speed = if (run) decision.speed else tempo
        if (video.playbackParameters.speed != speed) {
            video.playbackParameters = PlaybackParameters(speed)
        }
        decision.seekToMs?.let { video.seekTo(it) }
        if (video.playWhenReady != run) video.playWhenReady = run
    }

    private fun fail(message: String) {
        release()
        onError(message)
    }

    fun release() {
        show(false)
        player?.let {
            it.removeListener(this)
            it.clearVideoSurfaceView(surface)
            it.release()
        }
        player = null
        surface.aspect = 0f
    }
}
