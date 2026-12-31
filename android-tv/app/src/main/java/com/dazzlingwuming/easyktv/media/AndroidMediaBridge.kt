package com.dazzlingwuming.easyktv.media

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMuxer
import android.os.SystemClock
import android.util.Log
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.DataInputStream
import java.io.File
import java.io.FileOutputStream
import java.io.RandomAccessFile
import java.nio.ByteOrder
import java.util.Locale
import kotlin.math.floor
import kotlin.math.roundToInt

fun interface EncodingProgressListener {
    fun onProgress(percent: Int)
}

object AndroidMediaBridge {
    private const val TAG = "EasyKtvMedia"
    private const val MODEL_SAMPLE_RATE = 44_100
    private const val MODEL_CHANNELS = 2
    private const val CODEC_TIMEOUT_US = 10_000L
    private const val AAC_FRAME_SAMPLES = 1_024L
    private const val ENCODING_PROGRESS_STEP_PERCENT = 5

    @JvmStatic
    fun decodeToModelWav(sourcePath: String, destinationPath: String): String =
        runBridgeOperation {
            val source = File(sourcePath)
            val destination = File(destinationPath)
            require(source.isFile) { "输入媒体不存在：$source" }
            destination.parentFile?.mkdirs()
            val rawPcm = File(
                destination.parentFile,
                ".${destination.name}.${System.nanoTime()}.pcm",
            )
            try {
                val format = decodeToPcm16(source, rawPcm)
                writeResampledWav(
                    rawPcm = rawPcm,
                    destination = destination,
                    sourceSampleRate = format.sampleRate,
                    sourceChannels = format.channels,
                )
            } finally {
                rawPcm.delete()
            }
        }

    @JvmStatic
    fun encodeWavToM4a(
        sourcePath: String,
        destinationPath: String,
        bitrateKbps: Int,
        progressListener: EncodingProgressListener?,
    ): String = runBridgeOperation {
        require(bitrateKbps in 48..192) { "AAC 码率必须在 48–192 kbps 之间" }
        val source = File(sourcePath)
        val destination = File(destinationPath)
        require(source.isFile) { "输入 WAV 不存在：$source" }
        destination.parentFile?.mkdirs()
        destination.delete()
        encodePcm16Wav(
            source,
            destination,
            bitrateKbps * 1_000,
            progressListener,
        )
        validateM4a(destination)
    }

    private inline fun runBridgeOperation(operation: () -> Unit): String =
        try {
            operation()
            ""
        } catch (error: Throwable) {
            "${error.javaClass.simpleName}: ${error.message.orEmpty()}"
        }

    private data class DecodedPcmFormat(
        val sampleRate: Int,
        val channels: Int,
    )

    private fun decodeToPcm16(source: File, rawPcm: File): DecodedPcmFormat {
        val extractor = MediaExtractor()
        var decoder: MediaCodec? = null
        try {
            extractor.setDataSource(source.absolutePath)
            val trackIndex = (0 until extractor.trackCount).firstOrNull { index ->
                extractor.getTrackFormat(index)
                    .getString(MediaFormat.KEY_MIME)
                    ?.startsWith("audio/") == true
            } ?: error("媒体中没有音轨")

            extractor.selectTrack(trackIndex)
            val inputFormat = extractor.getTrackFormat(trackIndex)
            val mime = inputFormat.getString(MediaFormat.KEY_MIME)
                ?: error("音轨缺少 MIME 类型")
            inputFormat.setInteger(
                MediaFormat.KEY_PCM_ENCODING,
                AudioFormat.ENCODING_PCM_16BIT,
            )
            decoder = MediaCodec.createDecoderByType(mime)
            decoder.configure(inputFormat, null, null, 0)
            decoder.start()

            var inputEnded = false
            var outputEnded = false
            var outputSampleRate =
                inputFormat.integerOr(MediaFormat.KEY_SAMPLE_RATE, 0)
            var outputChannels =
                inputFormat.integerOr(MediaFormat.KEY_CHANNEL_COUNT, 0)
            var pcmEncoding = AudioFormat.ENCODING_PCM_16BIT
            val bufferInfo = MediaCodec.BufferInfo()

            BufferedOutputStream(FileOutputStream(rawPcm), 256 * 1024).use { output ->
                while (!outputEnded) {
                    if (!inputEnded) {
                        val inputIndex = decoder.dequeueInputBuffer(CODEC_TIMEOUT_US)
                        if (inputIndex >= 0) {
                            val inputBuffer = decoder.getInputBuffer(inputIndex)
                                ?: error("解码器输入缓冲区不可用")
                            inputBuffer.clear()
                            val sampleSize = extractor.readSampleData(inputBuffer, 0)
                            if (sampleSize < 0) {
                                decoder.queueInputBuffer(
                                    inputIndex,
                                    0,
                                    0,
                                    0,
                                    MediaCodec.BUFFER_FLAG_END_OF_STREAM,
                                )
                                inputEnded = true
                            } else {
                                decoder.queueInputBuffer(
                                    inputIndex,
                                    0,
                                    sampleSize,
                                    extractor.sampleTime.coerceAtLeast(0L),
                                    0,
                                )
                                extractor.advance()
                            }
                        }
                    }

                    when (
                        val outputIndex = decoder.dequeueOutputBuffer(
                            bufferInfo,
                            CODEC_TIMEOUT_US,
                        )
                    ) {
                        MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                            val outputFormat = decoder.outputFormat
                            outputSampleRate = outputFormat.integerOr(
                                MediaFormat.KEY_SAMPLE_RATE,
                                outputSampleRate,
                            )
                            outputChannels = outputFormat.integerOr(
                                MediaFormat.KEY_CHANNEL_COUNT,
                                outputChannels,
                            )
                            pcmEncoding = outputFormat.integerOr(
                                MediaFormat.KEY_PCM_ENCODING,
                                AudioFormat.ENCODING_PCM_16BIT,
                            )
                        }

                        MediaCodec.INFO_TRY_AGAIN_LATER,
                        MediaCodec.INFO_OUTPUT_BUFFERS_CHANGED -> Unit

                        else -> if (outputIndex >= 0) {
                            val outputBuffer = decoder.getOutputBuffer(outputIndex)
                            if (bufferInfo.size > 0 &&
                                bufferInfo.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0
                            ) {
                                requireNotNull(outputBuffer) {
                                    "解码器输出缓冲区不可用"
                                }
                                outputBuffer.position(bufferInfo.offset)
                                outputBuffer.limit(bufferInfo.offset + bufferInfo.size)
                                outputBuffer.order(ByteOrder.LITTLE_ENDIAN)
                                when (pcmEncoding) {
                                    AudioFormat.ENCODING_PCM_16BIT -> {
                                        val chunk = ByteArray(outputBuffer.remaining())
                                        outputBuffer.get(chunk)
                                        output.write(chunk)
                                    }

                                    AudioFormat.ENCODING_PCM_FLOAT -> {
                                        while (outputBuffer.remaining() >= 4) {
                                            val sample = outputBuffer.float
                                            val pcm = (
                                                sample.coerceIn(-1f, 1f) * 32_767f
                                            ).roundToInt()
                                            output.write(pcm and 0xff)
                                            output.write((pcm shr 8) and 0xff)
                                        }
                                    }

                                    else -> error(
                                        "设备解码器输出了不支持的 PCM 格式：$pcmEncoding",
                                    )
                                }
                            }
                            outputEnded =
                                bufferInfo.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
                            decoder.releaseOutputBuffer(outputIndex, false)
                        }
                    }
                }
            }

            require(outputSampleRate > 0) { "无法确定解码采样率" }
            require(outputChannels > 0) { "无法确定解码声道数" }
            require(rawPcm.length() > 0) { "解码后没有 PCM 数据" }
            return DecodedPcmFormat(outputSampleRate, outputChannels)
        } finally {
            runCatching { decoder?.stop() }
            runCatching { decoder?.release() }
            extractor.release()
        }
    }

    private fun writeResampledWav(
        rawPcm: File,
        destination: File,
        sourceSampleRate: Int,
        sourceChannels: Int,
    ) {
        require(sourceChannels > 0) { "源声道数无效" }
        val bytesPerSourceFrame = sourceChannels * 2L
        val sourceFrames = rawPcm.length() / bytesPerSourceFrame
        require(sourceFrames > 0) { "PCM 数据为空" }
        val outputFrames = (
            sourceFrames * MODEL_SAMPLE_RATE + sourceSampleRate / 2L
        ) / sourceSampleRate
        val outputDataBytes = outputFrames * MODEL_CHANNELS * 2L
        require(outputDataBytes <= 0xffff_ffffL) {
            "音轨过长，标准 WAV 容器无法保存"
        }

        DataInputStream(
            BufferedInputStream(rawPcm.inputStream(), 256 * 1024),
        ).use { input ->
            BufferedOutputStream(
                FileOutputStream(destination),
                256 * 1024,
            ).use { output ->
                writeWavHeader(
                    output = output,
                    dataBytes = outputDataBytes,
                    sampleRate = MODEL_SAMPLE_RATE,
                    channels = MODEL_CHANNELS,
                )

                var current = IntArray(sourceChannels)
                var next = IntArray(sourceChannels)
                require(readPcmFrame(input, current)) { "PCM 数据为空" }
                if (!readPcmFrame(input, next)) {
                    current.copyInto(next)
                }
                var sourceIndex = 0L
                var outputIndex = 0L
                while (outputIndex < outputFrames) {
                    val sourcePosition =
                        outputIndex.toDouble() * sourceSampleRate / MODEL_SAMPLE_RATE
                    val baseIndex = floor(sourcePosition).toLong()
                    while (sourceIndex < baseIndex && sourceIndex + 1 < sourceFrames) {
                        val oldCurrent = current
                        current = next
                        next = oldCurrent
                        if (!readPcmFrame(input, next)) {
                            current.copyInto(next)
                        }
                        sourceIndex += 1
                    }
                    val fraction = sourcePosition - sourceIndex
                    val left = interpolate(current[0], next[0], fraction)
                    val right = if (sourceChannels == 1) {
                        left
                    } else {
                        interpolate(current[1], next[1], fraction)
                    }
                    output.write(left and 0xff)
                    output.write((left shr 8) and 0xff)
                    output.write(right and 0xff)
                    output.write((right shr 8) and 0xff)
                    outputIndex += 1
                }
            }
        }
    }

    private fun interpolate(first: Int, second: Int, fraction: Double): Int =
        (first + (second - first) * fraction)
            .roundToInt()
            .coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())

    private fun readPcmFrame(input: DataInputStream, frame: IntArray): Boolean {
        for (channel in frame.indices) {
            val low = input.read()
            val high = input.read()
            if (low < 0 || high < 0) {
                return false
            }
            frame[channel] = ((high shl 8) or low).toShort().toInt()
        }
        return true
    }

    private data class WavDescriptor(
        val sampleRate: Int,
        val channels: Int,
        val dataOffset: Long,
        val dataSize: Long,
    )

    private fun encodePcm16Wav(
        source: File,
        destination: File,
        bitrate: Int,
        progressListener: EncodingProgressListener?,
    ) {
        val wave = inspectWav(source)
        val bytesPerFrame = wave.channels * 2
        val totalFrames = wave.dataSize / bytesPerFrame
        val mime = MediaFormat.MIMETYPE_AUDIO_AAC
        val encoder = MediaCodec.createEncoderByType(mime)
        val encoderName = encoder.name
        val startedAtMs = SystemClock.elapsedRealtime()
        var lastReportedProgress = -ENCODING_PROGRESS_STEP_PERCENT

        fun reportProgress(percent: Int) {
            val bounded = percent.coerceIn(0, 100)
            if (bounded == lastReportedProgress) {
                return
            }
            if (
                bounded < 100 &&
                bounded < lastReportedProgress + ENCODING_PROGRESS_STEP_PERCENT
            ) {
                return
            }
            lastReportedProgress = bounded
            // Progress display must never be able to invalidate a completed
            // media encode, so a UI/database callback failure is best-effort.
            runCatching { progressListener?.onProgress(bounded) }
        }

        fun reportOutputTimestamp(presentationTimeUs: Long) {
            if (totalFrames <= 0L) {
                return
            }
            val encodedFrames = (
                presentationTimeUs.coerceAtLeast(0L) * wave.sampleRate /
                    1_000_000L + AAC_FRAME_SAMPLES
                ).coerceAtMost(totalFrames)
            reportProgress((encodedFrames * 100L / totalFrames).toInt())
        }

        var muxer: MediaMuxer? = null
        var muxerStarted = false
        try {
            val outputFormat = MediaFormat.createAudioFormat(
                mime,
                wave.sampleRate,
                wave.channels,
            ).apply {
                setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
                setInteger(
                    MediaFormat.KEY_AAC_PROFILE,
                    MediaCodecInfo.CodecProfileLevel.AACObjectLC,
                )
                setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 256 * 1024)
            }
            encoder.configure(
                outputFormat,
                null,
                null,
                MediaCodec.CONFIGURE_FLAG_ENCODE,
            )
            encoder.start()
            muxer = MediaMuxer(
                destination.absolutePath,
                MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4,
            )
            reportProgress(0)

            RandomAccessFile(source, "r").use { input ->
                input.seek(wave.dataOffset)
                var bytesRemaining = wave.dataSize
                var submittedFrames = 0L
                var inputEnded = false
                var outputEnded = false
                var muxerTrack = -1
                val info = MediaCodec.BufferInfo()
                val scratch = ByteArray(256 * 1024)

                while (!outputEnded) {
                    // Fill every input buffer which is immediately available,
                    // but never wait for one while encoded output may already
                    // be queued. The previous loop used a 10 ms input timeout
                    // on every pass and then consumed only one ~1024-sample
                    // AAC packet. A four-minute track therefore accumulated
                    // over ten thousand avoidable waits. Greedy non-blocking
                    // input also keeps devices with unusually small codec
                    // buffers from paying one output timeout per PCM block.
                    while (!inputEnded) {
                        val inputIndex = encoder.dequeueInputBuffer(0L)
                        if (inputIndex < 0) {
                            break
                        }
                        val inputBuffer = encoder.getInputBuffer(inputIndex)
                            ?: error("编码器输入缓冲区不可用")
                        inputBuffer.clear()
                        if (bytesRemaining <= 0L) {
                            val presentationUs =
                                submittedFrames * 1_000_000L / wave.sampleRate
                            encoder.queueInputBuffer(
                                inputIndex,
                                0,
                                0,
                                presentationUs,
                                MediaCodec.BUFFER_FLAG_END_OF_STREAM,
                            )
                            inputEnded = true
                        } else {
                            val alignedCapacity =
                                (inputBuffer.remaining() / bytesPerFrame) * bytesPerFrame
                            require(alignedCapacity > 0) {
                                "AAC 编码器输入缓冲区过小"
                            }
                            val requested = minOf(
                                alignedCapacity.toLong(),
                                bytesRemaining,
                                scratch.size.toLong(),
                            ).toInt().let { it - it % bytesPerFrame }
                            input.readFully(scratch, 0, requested)
                            inputBuffer.put(scratch, 0, requested)
                            val presentationUs =
                                submittedFrames * 1_000_000L / wave.sampleRate
                            encoder.queueInputBuffer(
                                inputIndex,
                                0,
                                requested,
                                presentationUs,
                                0,
                            )
                            bytesRemaining -= requested
                            submittedFrames += requested / bytesPerFrame
                        }
                    }

                    // Wait at most once for the first output packet, then
                    // drain every packet which is already available without
                    // another timeout. This both removes artificial latency
                    // and prevents Codec2's output stash from growing.
                    var outputIndex = encoder.dequeueOutputBuffer(
                        info,
                        CODEC_TIMEOUT_US,
                    )
                    while (
                        outputIndex != MediaCodec.INFO_TRY_AGAIN_LATER &&
                        !outputEnded
                    ) {
                        when (outputIndex) {
                            MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                                check(!muxerStarted) { "AAC 输出格式重复变化" }
                                muxerTrack = muxer.addTrack(encoder.outputFormat)
                                muxer.start()
                                muxerStarted = true
                            }

                            MediaCodec.INFO_OUTPUT_BUFFERS_CHANGED -> Unit

                            else -> if (outputIndex >= 0) {
                                val outputBuffer = encoder.getOutputBuffer(outputIndex)
                                if (
                                    info.flags and
                                    MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                                ) {
                                    info.size = 0
                                }
                                if (info.size > 0) {
                                    check(muxerStarted && muxerTrack >= 0) {
                                        "AAC 容器尚未开始写入"
                                    }
                                    requireNotNull(outputBuffer) {
                                        "编码器输出缓冲区不可用"
                                    }
                                    outputBuffer.position(info.offset)
                                    outputBuffer.limit(info.offset + info.size)
                                    muxer.writeSampleData(
                                        muxerTrack,
                                        outputBuffer,
                                        info,
                                    )
                                    reportOutputTimestamp(info.presentationTimeUs)
                                }
                                outputEnded =
                                    info.flags and
                                    MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
                                encoder.releaseOutputBuffer(outputIndex, false)
                            }
                        }
                        if (!outputEnded) {
                            outputIndex = encoder.dequeueOutputBuffer(info, 0L)
                        }
                    }
                }
            }
            check(muxerStarted) { "AAC 编码没有生成媒体轨道" }
            reportProgress(100)
        } finally {
            runCatching { encoder.stop() }
            encoder.release()
            if (muxerStarted) {
                runCatching { muxer?.stop() }
            }
            runCatching { muxer?.release() }
        }
        val elapsedMs = (SystemClock.elapsedRealtime() - startedAtMs)
            .coerceAtLeast(1L)
        val audioDurationMs = totalFrames * 1_000L / wave.sampleRate
        val realtimeMultiple = audioDurationMs.toDouble() / elapsedMs
        Log.i(
            TAG,
            "AAC/M4A encoded ${source.name}: audio=${audioDurationMs}ms, " +
                "elapsed=${elapsedMs}ms, speed=" +
                String.format(Locale.US, "%.2fx", realtimeMultiple) +
                ", encoder=$encoderName",
        )
    }

    private fun inspectWav(source: File): WavDescriptor {
        RandomAccessFile(source, "r").use { input ->
            require(readFourCc(input) == "RIFF") { "不是 RIFF WAV 文件" }
            readUnsignedIntLe(input)
            require(readFourCc(input) == "WAVE") { "不是 WAVE 文件" }

            var sampleRate = 0
            var channels = 0
            var bitsPerSample = 0
            var audioFormat = 0
            var dataOffset = -1L
            var dataSize = -1L

            while (input.filePointer + 8 <= input.length()) {
                val chunkId = readFourCc(input)
                val chunkSize = readUnsignedIntLe(input)
                val chunkStart = input.filePointer
                when (chunkId) {
                    "fmt " -> {
                        require(chunkSize >= 16) { "WAV fmt 区块损坏" }
                        audioFormat = readUnsignedShortLe(input)
                        channels = readUnsignedShortLe(input)
                        sampleRate = readUnsignedIntLe(input).toInt()
                        readUnsignedIntLe(input)
                        readUnsignedShortLe(input)
                        bitsPerSample = readUnsignedShortLe(input)
                    }

                    "data" -> {
                        dataOffset = chunkStart
                        dataSize = minOf(chunkSize, input.length() - chunkStart)
                    }
                }
                val next = chunkStart + chunkSize + (chunkSize and 1L)
                if (next > input.length()) {
                    break
                }
                input.seek(next)
            }

            require(audioFormat == 1) { "仅支持 PCM WAV，格式=$audioFormat" }
            require(bitsPerSample == 16) { "仅支持 16-bit PCM WAV" }
            require(channels in 1..2) { "AAC 输出仅支持单声道或双声道" }
            require(sampleRate > 0) { "WAV 采样率无效" }
            require(dataOffset >= 0 && dataSize > 0) { "WAV 没有音频数据" }
            val alignedSize = dataSize - dataSize % (channels * 2)
            return WavDescriptor(
                sampleRate = sampleRate,
                channels = channels,
                dataOffset = dataOffset,
                dataSize = alignedSize,
            )
        }
    }

    private fun validateM4a(destination: File) {
        require(destination.isFile && destination.length() > 0) {
            "AAC/M4A 输出为空"
        }
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(destination.absolutePath)
            val hasAudio = (0 until extractor.trackCount).any { index ->
                extractor.getTrackFormat(index)
                    .getString(MediaFormat.KEY_MIME)
                    ?.startsWith("audio/") == true
            }
            require(hasAudio) { "M4A 中没有可播放音轨" }
        } finally {
            extractor.release()
        }
    }

    private fun writeWavHeader(
        output: BufferedOutputStream,
        dataBytes: Long,
        sampleRate: Int,
        channels: Int,
    ) {
        output.write("RIFF".toByteArray(Charsets.US_ASCII))
        writeIntLe(output, (36L + dataBytes).toInt())
        output.write("WAVEfmt ".toByteArray(Charsets.US_ASCII))
        writeIntLe(output, 16)
        writeShortLe(output, 1)
        writeShortLe(output, channels)
        writeIntLe(output, sampleRate)
        writeIntLe(output, sampleRate * channels * 2)
        writeShortLe(output, channels * 2)
        writeShortLe(output, 16)
        output.write("data".toByteArray(Charsets.US_ASCII))
        writeIntLe(output, dataBytes.toInt())
    }

    private fun writeIntLe(output: BufferedOutputStream, value: Int) {
        repeat(4) { shift -> output.write((value ushr (shift * 8)) and 0xff) }
    }

    private fun writeShortLe(output: BufferedOutputStream, value: Int) {
        output.write(value and 0xff)
        output.write((value ushr 8) and 0xff)
    }

    private fun readFourCc(input: RandomAccessFile): String {
        val bytes = ByteArray(4)
        input.readFully(bytes)
        return bytes.toString(Charsets.US_ASCII)
    }

    private fun readUnsignedShortLe(input: RandomAccessFile): Int {
        val low = input.read()
        val high = input.read()
        require(low >= 0 && high >= 0) { "WAV 意外结束" }
        return low or (high shl 8)
    }

    private fun readUnsignedIntLe(input: RandomAccessFile): Long {
        var result = 0L
        repeat(4) { shift ->
            val value = input.read()
            require(value >= 0) { "WAV 意外结束" }
            result = result or (value.toLong() shl (shift * 8))
        }
        return result
    }

    private fun MediaFormat.integerOr(key: String, fallback: Int): Int =
        if (containsKey(key)) getInteger(key) else fallback
}
