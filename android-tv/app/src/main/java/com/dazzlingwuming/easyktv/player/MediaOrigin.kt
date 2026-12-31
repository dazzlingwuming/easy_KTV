package com.dazzlingwuming.easyktv.player

import java.net.URI

/** Resolve from the document's origin, even if the current page is in a subdirectory. */
internal class MediaOrigin(page: String) {
    private val origin = URI(page).resolve("/")

    init {
        require(origin.host != null && origin.rawUserInfo == null)
        require(origin.scheme.equals("http", true) || origin.scheme.equals("https", true))
    }

    fun resolve(address: String): URI {
        require(address.isNotBlank())
        val uri = origin.resolve(address)
        require(uri.scheme.equals(origin.scheme, true) && uri.host.equals(origin.host, true))
        require(uri.rawUserInfo == null && port(uri) == port(origin))
        return uri
    }

    fun contains(page: String): Boolean = runCatching {
        URI(page).isAbsolute && resolve(page).isAbsolute
    }.getOrDefault(false)

    private fun port(uri: URI) = when {
        uri.port != -1 -> uri.port
        uri.scheme.equals("https", true) -> 443
        else -> 80
    }
}
