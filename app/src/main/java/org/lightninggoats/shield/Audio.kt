package org.lightninggoats.shield

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import java.io.Closeable
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** PCM is tapped before the optional local AudioTrack. Never request microphone access. */
internal class Audio(
    private val track: InputTrack, private val publisher: Publisher?,
    private val timing: InputTiming, private val stats: Stats,
    private val muted: AtomicBoolean, private val fail: (String, Throwable) -> Unit
) : Closeable {
    private val active = AtomicBoolean(true)
    private val queue = ArrayBlockingQueue<AccessUnit>(80)
    private val worker = Thread(::process, "G1-Audio")
    private var decoder: MediaCodec? = null
    private var encoder: MediaCodec? = null
    private var speaker: AudioTrack? = null
    private var sampleRate = track.rate
    private var channels = track.channels
    private val outputTime = PcmTimeline()
    private val sampleClock = SampleClock()
    private val pcm = ByteBuffer.allocate(4096).order(ByteOrder.LITTLE_ENDIAN)
    private val decoded = MediaCodec.BufferInfo()
    private val encoded = MediaCodec.BufferInfo()

    fun start() = worker.start()
    fun input(unit: AccessUnit) {
        if (!queue.offer(unit)) stats.increment("audioOverflow")
        stats.put("audioQueue", queue.size)
    }

    private fun process() {
        try {
            if (track.aac) {
                val format = MediaFormat.createAudioFormat(AAC, sampleRate, channels).apply {
                    setByteBuffer("csd-0", ByteBuffer.wrap(track.config.first()))
                }
                decoder = MediaCodec.createDecoderByType(AAC)
                decoder!!.configure(format, null, null, 0)
                decoder!!.start()
                stats.put("audioDecoder", decoder!!.name)
            }
            if (publisher != null) {
                val format = MediaFormat.createAudioFormat(AAC, RATE, 2).apply {
                    setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
                    setInteger(MediaFormat.KEY_BIT_RATE, 128000)
                    setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 4096)
                }
                encoder = MediaCodec.createEncoderByType(AAC)
                encoder!!.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                encoder!!.start()
                stats.put("audioEncoder", encoder!!.name)
            }
            while (active.get()) {
                val unit = queue.poll(5, TimeUnit.MILLISECONDS)
                if (unit != null) {
                    if (track.aac) {
                        submit(decoder!!, unit.bytes, unit.ptsUs, ::drainDecoder)
                    } else {
                        val buffer = ByteBuffer.wrap(unit.bytes).order(ByteOrder.BIG_ENDIAN)
                        consume(buffer, unit.ptsUs)
                    }
                }
                drainDecoder()
                drainEncoder()
            }
        } catch (e: Exception) {
            if (active.get()) fail("audio", e)
        } finally {
            for (codec in listOfNotNull(decoder, encoder)) {
                runCatching { codec.stop() }
                codec.release()
            }
            speaker?.release()
        }
    }

    private fun submit(codec: MediaCodec, data: ByteArray, ptsUs: Long, drain: () -> Unit) {
        while (active.get()) {
            val index = codec.dequeueInputBuffer(3000)
            if (index < 0) {
                drain()
                continue
            }
            codec.getInputBuffer(index)!!.apply { clear(); put(data) }
            codec.queueInputBuffer(index, 0, data.size, ptsUs, 0)
            return
        }
    }

    private fun drainDecoder() {
        val codec = decoder ?: return
        while (active.get()) {
            val index = codec.dequeueOutputBuffer(decoded, 0)
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                val format = codec.outputFormat
                stats.put("audioInput", Capabilities.format(format))
                sampleRate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                channels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                require(channels in 1..2)
                require(!format.containsKey(MediaFormat.KEY_PCM_ENCODING) ||
                    format.getInteger(MediaFormat.KEY_PCM_ENCODING) == AudioFormat.ENCODING_PCM_16BIT)
            } else if (index >= 0) {
                try {
                    if (decoded.size > 0) {
                        val buffer = codec.getOutputBuffer(index)!!.order(ByteOrder.LITTLE_ENDIAN)
                        buffer.position(decoded.offset)
                        buffer.limit(decoded.offset + decoded.size)
                        consume(buffer, decoded.presentationTimeUs)
                    }
                } finally {
                    codec.releaseOutputBuffer(index, false)
                }
            } else return
        }
    }

    private fun drainEncoder() {
        val codec = encoder ?: return
        while (active.get()) {
            val index = codec.dequeueOutputBuffer(encoded, 0)
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                val format = codec.outputFormat
                stats.put("audioOutput", Capabilities.format(format))
                publisher!!.format(false, format)
            } else if (index >= 0) {
                val packet = try {
                    if (encoded.size > 0 && encoded.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0) {
                        val buffer = codec.getOutputBuffer(index)!!
                        buffer.position(encoded.offset)
                        buffer.limit(encoded.offset + encoded.size)
                        Packet(false, buffer.copyBytes(), encoded.presentationTimeUs, false)
                    } else null
                } finally {
                    codec.releaseOutputBuffer(index, false)
                }
                if (packet != null) publisher!!.offer(packet)
            } else return
        }
    }

    private fun sample(data: ByteBuffer): Short = when (track.codec) {
        "PCMA" -> {
            val x = (data.get().toInt() and 255) xor 0x55
            val exponent = x shr 4 and 7
            val value = (x and 15) * 16 + 8
            val magnitude = if (exponent == 0) value else (value + 256) shl (exponent - 1)
            (if (x and 128 == 0) -magnitude else magnitude).toShort()
        }
        "PCMU" -> {
            val x = data.get().toInt().inv() and 255
            val magnitude = (((x and 15) * 8 + 132) shl (x shr 4 and 7)) - 132
            (if (x and 128 != 0) -magnitude else magnitude).toShort()
        }
        else -> data.short
    }

    private var previousLeft = 0
    private var previousRight = 0

    private fun consume(data: ByteBuffer, ptsUs: Long) {
        when (outputTime.begin(ptsUs + timing.adjustmentUs)) {
            PcmTimeline.Action.SKIP -> {
                stats.increment("audioOverlapDrops")
                return
            }
            PcmTimeline.Action.RESTART -> {
                stats.increment("audioDiscontinuities")
                pcm.clear()
                sampleClock.reset()
            }
            PcmTimeline.Action.ACCEPT -> Unit
        }
        sampleClock.prepare(sampleRate, outputTime.correctionUs)
        // Rational linear interpolation with the remainder carried across packet boundaries.
        while (data.hasRemaining()) {
            val left = sample(data).toInt()
            val right = if (channels == 1) left else sample(data).toInt()
            sampleClock.input()
            while (sampleClock.next()) {
                val phase = sampleClock.fractionNumerator
                val denominator = sampleClock.fractionDenominator
                pcm.putShort((left + (previousLeft - left) * phase / denominator).toShort())
                pcm.putShort((right + (previousRight - right) * phase / denominator).toShort())
                outputTime.advance()
                if (!pcm.hasRemaining()) {
                    val stamp = outputTime.packetStartUs()
                    encoder?.let { submit(it, pcm.array(), stamp, ::drainEncoder) }
                    try {
                        monitor(pcm.array())
                    } catch (_: RuntimeException) {
                        // A TV output error must not interrupt the encoder.
                        muted.set(true)
                        runCatching { speaker?.release() }
                        speaker = null
                        stats.increment("monitorErrors")
                    }
                    stats.increment("pcmSamples", 1024)
                    pcm.clear()
                }
            }
            previousLeft = left
            previousRight = right
        }
    }

    private fun monitor(data: ByteArray) {
        if (muted.get()) {
            speaker?.release()
            speaker = null
            return
        }
        if (speaker == null) {
            speaker = AudioTrack.Builder()
                .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build())
                .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO).build())
                .setBufferSizeInBytes(maxOf(16384, AudioTrack.getMinBufferSize(RATE,
                    AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT)))
                .build().also { it.play() }
        }
        val written = speaker!!.write(data, 0, data.size, AudioTrack.WRITE_NON_BLOCKING)
        if (written < 0) error("AudioTrack unavailable")
        if (written > 0) stats.increment("monitorSamples", written.toLong() / 4)
        if (written != data.size) stats.increment("monitorDrops")
    }

    override fun close() {
        active.set(false)
        worker.interrupt()
        worker.join(2000)
    }
}
