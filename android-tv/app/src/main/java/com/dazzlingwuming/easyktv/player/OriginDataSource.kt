package com.dazzlingwuming.easyktv.player

import android.net.Uri
import android.webkit.CookieManager
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSpec
import java.io.EOFException
import java.io.FileNotFoundException
import java.io.IOException
import java.io.InputStream
import java.io.InterruptedIOException
import java.net.HttpURLConnection
import java.net.Proxy

/** Direct progressive files only. Do not let an HTTP redirect forward the host session. */
@UnstableApi
internal class OriginDataSource(private val origin: MediaOrigin) : BaseDataSource(true) {
    private var connection: HttpURLConnection? = null
    private var input: InputStream? = null
    private var uri: Uri? = null
    private var remaining = UNKNOWN

    override fun getUri() = uri

    override fun open(dataSpec: DataSpec): Long {
        transferInitializing(dataSpec)
        val url = try {
            origin.resolve(dataSpec.uri.toString()).toURL()
        } catch (e: IllegalArgumentException) {
            throw IOException("Invalid media origin", e)
        }
        val http = url.openConnection(Proxy.NO_PROXY) as HttpURLConnection
        connection = http
        http.instanceFollowRedirects = false
        http.useCaches = false
        http.connectTimeout = 5_000
        http.readTimeout = 10_000
        http.setRequestProperty("Accept-Encoding", "identity")
        CookieManager.getInstance().getCookie(url.toString())?.let {
            http.setRequestProperty("Cookie", it)
        }
        val start = dataSpec.position
        val length = dataSpec.length
        if (start > 0 || length != UNKNOWN) {
            val end = if (length == UNKNOWN) "" else (start + length - 1).toString()
            http.setRequestProperty("Range", "bytes=$start-$end")
        }
        val status = http.responseCode
        // A probe at exactly EOF is a successful zero-length open for Media3.
        if (status == 416 && http.getHeaderField("Content-Range") == "bytes */$start") {
            remaining = 0
            uri = dataSpec.uri
            transferStarted(dataSpec)
            return 0
        }
        if (status != HttpURLConnection.HTTP_OK && status != HttpURLConnection.HTTP_PARTIAL) {
            // Media3 retries a plain IOException for seconds, but never a missing file.
            // A 4xx from our own server is final, so fail over to the other track at once.
            if (status in 400..499) throw FileNotFoundException("Media HTTP $status")
            throw IOException("Media HTTP $status")
        }
        val stream = http.inputStream
        input = stream
        // A server may ignore Range and return the whole file.
        var skip = if (status == HttpURLConnection.HTTP_OK) start else 0L
        remaining = if (length != UNKNOWN) length else {
            http.getHeaderField("Content-Length")?.toLongOrNull()?.let { it - skip } ?: UNKNOWN
        }
        while (skip > 0) {
            if (Thread.currentThread().isInterrupted) throw InterruptedIOException()
            val count = stream.skip(skip)
            if (count > 0) {
                skip -= count
            } else {
                if (stream.read() == -1) throw EOFException()
                skip--
            }
        }
        uri = dataSpec.uri
        transferStarted(dataSpec)
        return remaining
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (remaining == 0L) return C.RESULT_END_OF_INPUT
        val limit = if (remaining == UNKNOWN) length else minOf(remaining, length.toLong()).toInt()
        val count = checkNotNull(input).read(buffer, offset, limit)
        if (count == -1) {
            if (remaining > 0) throw EOFException()
            return C.RESULT_END_OF_INPUT
        }
        if (remaining != UNKNOWN) remaining -= count
        bytesTransferred(count)
        return count
    }

    override fun close() {
        try {
            input?.close()
        } finally {
            input = null
            connection?.disconnect()
            connection = null
            if (uri != null) {
                uri = null
                transferEnded()
            }
        }
    }

    private companion object {
        val UNKNOWN = C.LENGTH_UNSET.toLong()
    }
}
