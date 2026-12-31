package com.dazzlingwuming.easyktv.player

/** A new page can reuse a numeric loadId. Only a replacement's first load may adopt audio. */
internal class SongHandoff(private val media: Media, loadId: Any) {
    data class Media(
        val songId: String,
        val original: String?,
        val accompaniment: String?,
        val video: String?,
    )

    var eventLoadId: Any? = loadId
        private set
    private var awaitingPage = false
    private var awaitingLoad = false

    fun detach() {
        eventLoadId = null
        awaitingPage = true
        awaitingLoad = false
    }

    /** False means normal navigation: the caller must release this song. */
    fun onPageStarted(): Boolean {
        awaitingLoad = awaitingPage
        awaitingPage = false
        return awaitingLoad
    }

    fun claim(next: Media, loadId: Any): Boolean {
        if (!awaitingLoad) return false
        awaitingLoad = false
        if (media.songId.isBlank() || next != media) return false
        eventLoadId = loadId
        return true
    }
}
