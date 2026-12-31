package com.dazzlingwuming.easyktv.player

import android.content.Context
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.mediacodec.MediaCodecAdapter
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import java.io.IOException

/** The MIME-only selector can't see resolution or which fallback actually initialized. */
@UnstableApi
private class VideoRenderers(context: Context, private val policy: VideoPolicy) : DefaultRenderersFactory(context) {
    override fun getCodecAdapterFactory(): MediaCodecAdapter.Factory {
        val factory = super.getCodecAdapterFactory()
        return MediaCodecAdapter.Factory { config ->
            val format = config.format
            if (!MimeTypes.isVideo(format.sampleMimeType)) return@Factory factory.createAdapter(config)
            val hardware = config.codecInfo.hardwareAccelerated
            if (!policy.allows(hardware, format.width, format.height)) {
                throw IOException("TV software video requires a known size up to 1280x720")
            }
            factory.createAdapter(config).also { policy.software = !hardware }
        }
    }
}

@UnstableApi
internal class TrackPlayers(private val context: Context, private val origin: MediaOrigin) {
    private val sources = ProgressiveMediaSource.Factory(DataSource.Factory { OriginDataSource(origin) })

    /** Every player gets a separate allocator. Media3 defaults assume just one player. */
    fun create(address: String, positionMs: Long, video: VideoPolicy? = null): ExoPlayer {
        val url = origin.resolve(address).toASCIIString()
        val source = sources.createMediaSource(MediaItem.fromUri(url))
        val buffers = DefaultLoadControl.Builder()
            .setBufferDurationsMs(1_500, 6_000, 300, 750)
            .setTargetBufferBytes((if (video != null) 6 else 1) * 1024 * 1024)
            .setPrioritizeTimeOverSizeThresholds(false)
            .setBackBuffer(0, false)
            .build()
        val renderers = if (video != null) VideoRenderers(context, video) else DefaultRenderersFactory(context)
        renderers.setEnableDecoderFallback(true)
            .setMediaCodecSelector { mime, secure, tunneling ->
                val codecs = MediaCodecSelector.DEFAULT.getDecoderInfos(mime, secure, tunneling)
                codecs.sortedByDescending { it.hardwareAccelerated }
            }
        val player = ExoPlayer.Builder(context, renderers).setLoadControl(buffers).build()
        try {
            player.volume = 0f
            player.trackSelectionParameters = player.trackSelectionParameters.buildUpon()
                .setTrackTypeDisabled(if (video != null) C.TRACK_TYPE_AUDIO else C.TRACK_TYPE_VIDEO, true)
                .setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)
                .build()
            player.setMediaSource(source, positionMs)
            return player
        } catch (error: Exception) {
            player.release()
            throw error
        }
    }
}
