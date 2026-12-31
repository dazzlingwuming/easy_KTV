package com.dazzlingwuming.easyktv.player

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.Handler

/** Both audio tracks share one focus request. Ignore callbacks queued before abandon. */
internal class PlaybackFocus(
    private val context: Context,
    private val handler: Handler,
    private val onChange: (Int) -> Unit,
    private val onNoisy: () -> Unit,
) {
    private val audio = context.getSystemService(AudioManager::class.java)
    private var listener: AudioManager.OnAudioFocusChangeListener? = null
    private var request: AudioFocusRequest? = null
    private val noisy = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (listener != null && intent.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) {
                onNoisy()
            }
        }
    }

    @Suppress("DEPRECATION")
    fun acquire(): Boolean {
        if (listener != null) return true
        val callback = object : AudioManager.OnAudioFocusChangeListener {
            override fun onAudioFocusChange(change: Int) {
                if (listener === this) onChange(change)
            }
        }
        val result = if (Build.VERSION.SDK_INT >= 26) {
            val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                        .build(),
                )
                // Request the callback instead of system ducking so both gains and JS agree.
                .setWillPauseWhenDucked(true)
                .setOnAudioFocusChangeListener(callback, handler)
                .build()
            request = focus
            audio.requestAudioFocus(focus)
        } else {
            audio.requestAudioFocus(callback, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN)
        }
        if (result != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
            request = null
            return false
        }
        listener = callback
        val filter = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
        if (Build.VERSION.SDK_INT >= 33) {
            context.registerReceiver(noisy, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            context.registerReceiver(noisy, filter)
        }
        return true
    }

    @Suppress("DEPRECATION")
    fun abandon() {
        val callback = listener ?: return
        listener = null
        context.unregisterReceiver(noisy)
        if (Build.VERSION.SDK_INT >= 26) {
            request?.let { audio.abandonAudioFocusRequest(it) }
            request = null
        } else {
            audio.abandonAudioFocus(callback)
        }
    }
}
