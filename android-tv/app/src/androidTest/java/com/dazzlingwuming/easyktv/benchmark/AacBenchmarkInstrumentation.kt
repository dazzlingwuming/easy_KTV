package com.dazzlingwuming.easyktv.benchmark

import android.app.Activity
import android.app.Instrumentation
import android.os.Bundle
import android.os.SystemClock
import com.dazzlingwuming.easyktv.media.AndroidMediaBridge
import com.dazzlingwuming.easyktv.media.EncodingProgressListener
import java.io.File
import java.io.RandomAccessFile
import java.util.Locale

/**
 * Device-only benchmark for the exact AAC/M4A bridge used by import jobs.
 *
 * This class is packaged only in the separate androidTest APK. It is never
 * included in the user-facing Easy KTV APK and never touches the media library.
 */
class AacBenchmarkInstrumentation : Instrumentation() {
    private var requestedSourcePath: String? = null
    private var requestedDurationSeconds: Double? = null

    override fun onCreate(arguments: Bundle?) {
        super.onCreate(arguments)
        requestedSourcePath = arguments
            ?.getString("source_path")
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
        requestedDurationSeconds = arguments
            ?.getString("duration_seconds")
            ?.toDoubleOrNull()
            ?.takeIf { it > 0.0 }
        start()
    }

    override fun onStart() {
        val result = Bundle()
        val benchmarkRoot = File(targetContext.cacheDir, "aac-benchmark")
        val usesExistingSource = requestedSourcePath != null
        val source = requestedSourcePath
            ?.let(::File)
            ?: File(benchmarkRoot, "pcm16-stereo-60s.wav")
        val destination = File(benchmarkRoot, "pcm16-stereo-60s.m4a")
        try {
            benchmarkRoot.mkdirs()
            destination.delete()
            val durationSeconds = if (usesExistingSource) {
                check(source.isFile && source.length() > WAV_HEADER_BYTES) {
                    "Existing WAV benchmark source is missing or empty: $source"
                }
                checkNotNull(requestedDurationSeconds) {
                    "duration_seconds is required with source_path"
                }
            } else {
                source.delete()
                writeSilentPcmWav(source)
                SYNTHETIC_DURATION_SECONDS.toDouble()
            }

            val progress = mutableListOf<Int>()
            val startedAtMs = SystemClock.elapsedRealtime()
            val error = AndroidMediaBridge.encodeWavToM4a(
                source.absolutePath,
                destination.absolutePath,
                BITRATE_KBPS,
                EncodingProgressListener { percent -> progress += percent },
            )
            val elapsedMs = (SystemClock.elapsedRealtime() - startedAtMs)
                .coerceAtLeast(1L)
            check(error.isBlank()) { error }
            check(destination.isFile && destination.length() > 0L) {
                "AAC benchmark did not create a playable M4A"
            }
            check(progress.firstOrNull() == 0 && progress.lastOrNull() == 100) {
                "Unexpected progress callbacks: $progress"
            }

            val speed = durationSeconds * 1_000.0 / elapsedMs
            result.putString("status", "PASS")
            result.putString(
                "audio_seconds",
                String.format(Locale.US, "%.3f", durationSeconds),
            )
            result.putString(
                "source_kind",
                if (usesExistingSource) "existing-wav" else "synthetic-silence",
            )
            result.putString("elapsed_ms", "$elapsedMs")
            result.putString(
                "realtime_speed",
                String.format(Locale.US, "%.2fx", speed),
            )
            result.putString("output_bytes", destination.length().toString())
            result.putString("progress", progress.joinToString(","))
            finish(Activity.RESULT_OK, result)
        } catch (error: Throwable) {
            result.putString("status", "FAIL")
            result.putString(
                "error",
                "${error.javaClass.simpleName}: ${error.message.orEmpty()}",
            )
            finish(Activity.RESULT_CANCELED, result)
        } finally {
            if (!usesExistingSource) {
                source.delete()
            }
            destination.delete()
            benchmarkRoot.delete()
        }
    }

    private fun writeSilentPcmWav(destination: File) {
        val frames = SAMPLE_RATE.toLong() * SYNTHETIC_DURATION_SECONDS
        val dataBytes = frames * CHANNELS * SAMPLE_WIDTH_BYTES
        RandomAccessFile(destination, "rw").use { output ->
            output.setLength(WAV_HEADER_BYTES + dataBytes)
            output.seek(0L)
            output.writeBytes("RIFF")
            writeIntLe(output, (36L + dataBytes).toInt())
            output.writeBytes("WAVE")
            output.writeBytes("fmt ")
            writeIntLe(output, 16)
            writeShortLe(output, 1)
            writeShortLe(output, CHANNELS)
            writeIntLe(output, SAMPLE_RATE)
            writeIntLe(
                output,
                SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH_BYTES,
            )
            writeShortLe(output, CHANNELS * SAMPLE_WIDTH_BYTES)
            writeShortLe(output, SAMPLE_WIDTH_BYTES * 8)
            output.writeBytes("data")
            writeIntLe(output, dataBytes.toInt())
        }
    }

    private fun writeIntLe(output: RandomAccessFile, value: Int) {
        output.write(value and 0xff)
        output.write(value ushr 8 and 0xff)
        output.write(value ushr 16 and 0xff)
        output.write(value ushr 24 and 0xff)
    }

    private fun writeShortLe(output: RandomAccessFile, value: Int) {
        output.write(value and 0xff)
        output.write(value ushr 8 and 0xff)
    }

    private companion object {
        const val SYNTHETIC_DURATION_SECONDS = 60
        const val SAMPLE_RATE = 44_100
        const val CHANNELS = 2
        const val SAMPLE_WIDTH_BYTES = 2
        const val BITRATE_KBPS = 96
        const val WAV_HEADER_BYTES = 44L
    }
}
