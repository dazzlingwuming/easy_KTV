package com.dazzlingwuming.easyktv.player

import android.content.Context
import android.content.Intent
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.view.KeyEvent
import android.view.View
import android.webkit.WebView
import com.dazzlingwuming.easyktv.tryEvaluateJavascript

/** The page owns the song queue. Neither hardware nor transport controls skip a player directly. */
internal class TvRemote(context: Context, private val currentView: () -> WebView?) {
    private val session = MediaSession(context, "EasyKtv").apply {
        setCallback(object : MediaSession.Callback() {
            @Suppress("DEPRECATION")
            override fun onMediaButtonEvent(mediaButtonIntent: Intent): Boolean {
                val event = mediaButtonIntent.getParcelableExtra<KeyEvent>(Intent.EXTRA_KEY_EVENT)
                return event != null && dispatch(event)
            }

            override fun onPlay() = send("MediaPlay")
            override fun onPause() = send("MediaPause")
            override fun onSkipToNext() = send("MediaTrackNext")
            override fun onStop() = send("MediaStop")
        })
    }

    fun setActive(active: Boolean) {
        session.isActive = active
    }

    fun update(playing: Boolean, positionMs: Long, tempo: Float) {
        val state = if (playing) PlaybackState.STATE_PLAYING else PlaybackState.STATE_PAUSED
        session.setPlaybackState(
            PlaybackState.Builder()
                .setActions(
                    PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or
                        PlaybackState.ACTION_PLAY_PAUSE or PlaybackState.ACTION_SKIP_TO_NEXT or
                        PlaybackState.ACTION_STOP,
                )
                .setState(state, positionMs, if (playing) tempo else 0f)
                .build(),
        )
    }

    fun dispatch(event: KeyEvent): Boolean {
        val key = when (event.keyCode) {
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_HEADSETHOOK -> "MediaPlayPause"
            KeyEvent.KEYCODE_MEDIA_PLAY -> "MediaPlay"
            KeyEvent.KEYCODE_MEDIA_PAUSE -> "MediaPause"
            KeyEvent.KEYCODE_MEDIA_NEXT -> "MediaTrackNext"
            KeyEvent.KEYCODE_MEDIA_STOP -> "MediaStop"
            else -> return false
        }
        if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) send(key)
        return true
    }

    private fun send(key: String) {
        val webView = currentView() ?: return
        if (!session.isActive || webView.visibility != View.VISIBLE) return
        webView.tryEvaluateJavascript(
            """
            (function() {
              var target = document.activeElement || document;
              ['keydown','keyup'].forEach(function(type) {
                target.dispatchEvent(new KeyboardEvent(type, {
                  key:'$key', code:'$key', bubbles:true, cancelable:true
                }));
              });
            })()
            """.trimIndent(),
        )
    }

    fun release() {
        session.isActive = false
        session.setCallback(null)
        session.release()
    }
}
