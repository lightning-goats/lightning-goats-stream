package org.lightninggoats.shield

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import android.os.Bundle
import android.view.Surface
import java.io.Closeable
import java.io.File
import java.nio.ByteBuffer
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.locks.LockSupport

// A codec wait returns immediately when a buffer arrives. Allow a full
// 30 Hz frame plus jitter before checking for shutdown on a quiet codec.
internal const val VIDEO_BUFFER_WAIT_US = 50_000L

internal fun waitFor(deadlineNs: Long, running: AtomicBoolean) =
    waitUntilFrame(deadlineNs, running, System::nanoTime, LockSupport::parkNanos)

internal inline fun waitUntilFrame(
    deadlineNs: Long, running: AtomicBoolean, now: () -> Long, park: (Long) -> Unit
) {
    while (running.get()) {
        val remaining = deadlineNs - now()
        if (remaining <= 0 || Thread.interrupted()) return
        // Program.stop unparks the owner and decoder close interrupts the
        // drain. Still bound waits for a discontinuous camera timestamp.
        park(minOf(remaining, 100_000_000L))
    }
}

/** Only the verified Shield Pro AVC pair gets the real-time request. */
internal fun shieldAvc(device: String, codec: String, encode: Boolean) =
    device == "mdarcy" && codec == (if (encode) "OMX.Nvidia.h264.encoder" else "OMX.Nvidia.h264.decode")

internal inline fun <T : Any> tryScheduling(hints: Boolean, attempt: (Boolean) -> T?): T? =
    (if (hints) attempt(true) else null) ?: attempt(false)

private class StartedVideo(val codec: MediaCodec, val input: Surface?)

private fun hardwareCodec(format: MediaFormat, output: Surface?, encode: Boolean, stats: Stats): StartedVideo {
    val mime = format.getString(MediaFormat.KEY_MIME)!!
    val width = format.getInteger(MediaFormat.KEY_WIDTH)
    val height = format.getInteger(MediaFormat.KEY_HEIGHT)
    val name = if (encode) "Encoder" else "Decoder"
    stats.put("requested$name", Capabilities.format(format))
    val choices = Capabilities.hardware(mime, encode, width, height)
    for (candidate in choices) {
        if (!encode && android.os.Build.VERSION.SDK_INT >= 30) {
            val advertised = runCatching {
                candidate.getCapabilitiesForType(mime)
                    .isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency)
            }.getOrNull()
            stats.put("lowLatencyAdvertised", when (advertised) {
                true -> 1
                false -> 0
                null -> -1
            })
        }
        val hints = shieldAvc(android.os.Build.DEVICE, candidate.name, encode)
        val started = tryScheduling(hints) { realtime ->
            val request = if (realtime) MediaFormat(format).apply {
                setInteger(MediaFormat.KEY_PRIORITY, 0)
                setInteger(MediaFormat.KEY_OPERATING_RATE, FPS)
            } else format
            val codec = runCatching { MediaCodec.createByCodecName(candidate.name) }.getOrNull()
                ?: return@tryScheduling null
            var input: Surface? = null
            try {
                codec.configure(request, output, null, if (encode) MediaCodec.CONFIGURE_FLAG_ENCODE else 0)
                if (encode) input = codec.createInputSurface()
                codec.start()
                stats.put("requested$name", Capabilities.format(request))
                stats.put("selected$name", Capabilities.flags(codec.codecInfo))
                stats.put("realtime$name", if (realtime) 1 else 0)
                stats.increment("configured$name")
                StartedVideo(codec, input)
            } catch (e: Exception) {
                input?.release()
                codec.release()
                if (realtime) stats.increment("realtimeFallback$name")
                else stats.put("configureError$name", candidate.name + "/" + (e as? MediaCodec.CodecException)?.diagnosticInfo)
                null
            }
        }
        if (started != null) return started
    }
    throw CodecUnavailable(name)
}

internal class CodecUnavailable(name: String) : IllegalStateException("No hardware $name")

internal fun Throwable.retryCodec() = this is CodecUnavailable ||
    this is MediaCodec.CodecException && (isRecoverable || isTransient)

internal class VideoDecoder(
    track: InputTrack, config: LabConfig, output: Surface, private val timeline: Timeline,
    private val timing: InputTiming, private val stats: Stats, private val fail: (String, Throwable) -> Unit
) : Closeable {
    private val active = AtomicBoolean(true)
    private val frames = ArrayBlockingQueue<AccessUnit>(24)
    private val arrivals = DecodeArrivals()
    private val codec: MediaCodec
    private val feed = Thread({ guarded("videoInput", ::queue) }, "G1-VideoIn")
    private val drain = Thread({ guarded("videoOutput", ::decode) }, "G1-VideoOut")

    init {
        val format = MediaFormat.createVideoFormat(if (track.hevc) HEVC else AVC, config.width, config.height)
        if (track.hevc && track.config.isNotEmpty()) {
            format.setByteBuffer("csd-0", ByteBuffer.wrap(track.config.reduce { a, b -> a + b }))
        } else track.config.forEachIndexed { i, bytes -> format.setByteBuffer("csd-$i", ByteBuffer.wrap(bytes)) }
        format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 2 * 1024 * 1024)
        if (!config.fixture && android.os.Build.VERSION.SDK_INT >= 30) {
            format.setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
        }
        codec = hardwareCodec(format, output, false, stats).codec
        try {
            feed.start()
            drain.start()
        } catch (error: Exception) {
            codec.release()
            throw error
        }
    }

    fun input(unit: AccessUnit) {
        unit.receivedNs = System.nanoTime()
        if (!frames.offer(unit)) {
            unit.release()
            stats.increment("decoderOverflow")
            error("Video queue full")
        }
        stats.put("videoQueue", frames.size)
    }

    private fun guarded(stage: String, action: () -> Unit) {
        try {
            action()
        } catch (e: Exception) {
            if (active.get()) fail(stage, e)
        }
    }

    private fun queue() {
        while (active.get()) {
            val unit = frames.take() // close() interrupts this wait.
            try {
                while (active.get()) {
                    val index = codec.dequeueInputBuffer(VIDEO_BUFFER_WAIT_US)
                    if (index < 0) continue
                    val input = checkNotNull(codec.getInputBuffer(index))
                    input.clear()
                    unit.copyTo(input)
                    arrivals.record(unit.ptsUs, unit.receivedNs, System.nanoTime())
                    codec.queueInputBuffer(index, 0, unit.size, unit.ptsUs, 0)
                    break
                }
            } finally {
                unit.release()
            }
        }
    }

    private fun decode() {
        val info = MediaCodec.BufferInfo()
        val schedule = VideoSchedule()
        while (active.get()) {
            val index = codec.dequeueOutputBuffer(info, VIDEO_BUFFER_WAIT_US)
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                stats.put("decoded", Capabilities.format(codec.outputFormat))
            } else if (index >= 0) {
                val available = System.nanoTime()
                val slot = schedule.choose(info.presentationTimeUs + timing.adjustmentUs)
                if (slot < 0) {
                    codec.releaseOutputBuffer(index, false)
                    stats.increment("scheduledDecimation")
                    continue
                }
                val target = timeline.originNs + timeline.stamp(slot) - 500_000_000L / FPS
                // Distinguish late codec output from a late wake after a timely decode.
                if (available > target) {
                    stats.increment("decodePastTarget")
                    stats.increment(arrivals.stage(info.presentationTimeUs, target))
                }
                waitFor(target, active)
                if (System.nanoTime() > target + 20_000_000L) stats.increment("lateDecode")
                codec.releaseOutputBuffer(index, active.get())
                stats.trace { "d,${info.presentationTimeUs},$available,${System.nanoTime()}" }
                stats.increment("decodedFrames")
            }
        }
    }

    override fun close() {
        active.set(false)
        feed.interrupt()
        drain.interrupt()
        feed.join(1200)
        drain.join(1200)
        runCatching { codec.stop() }
        codec.release()
        while (true) (frames.poll() ?: break).release()
    }
}

internal class VideoEncoder(
    private val stats: Stats, private val publisher: Delivery?, private val local: File?, rate: VideoRate, private val adaptive: AdaptiveRate?,
    private val fail: (String, Throwable) -> Unit
) : Closeable {
    private val codec: MediaCodec
    val input: Surface
    private val running = AtomicBoolean(true)
    private val worker = Thread(::drain, "G1-AVC")
    private val buffers = if (local == null) EncodedBuffers(true) else null
    private val videoWindow = VideoWindow()
    private val restartForRate: Boolean
    @Volatile var reconfigure = false
        private set

    private fun adjust(now: Long) {
        val controller = adaptive ?: return
        if (reconfigure) return
        val pressure = publisher?.pressure(now)
        controller.update(now / 1_000_000L, pressure) { kbps ->
            // Shield OMX accepts dynamic bitrate requests but keeps encoding at
            // the initial rate. Publish the handoff only after update commits.
            if (restartForRate) return@update true
            try {
                codec.setParameters(Bundle().apply {
                    putInt(MediaCodec.PARAMETER_KEY_VIDEO_BITRATE, kbps * 1000)
                })
                stats.videoTarget(kbps)
                stats.increment("rateChanges")
                true
            } catch (_: RuntimeException) {
                stats.put("rateRejected", true)
                false
            }
        }
        stats.pressure(pressure, controller)
        if (restartForRate && controller.target != stats.targetKbps) {
            stats.increment("rateChanges")
            reconfigure = true
        }
    }

    init {
        stats.put("ceilingKbps", rate.ceiling)
        stats.put("adaptive", rate.adaptive)
        val initial = adaptive?.target ?: rate.kbps
        stats.videoTarget(initial)
        val format = MediaFormat.createVideoFormat(AVC, WIDTH, HEIGHT).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, SURFACE)
            setInteger(MediaFormat.KEY_BIT_RATE, initial * 1000)
            setInteger(MediaFormat.KEY_BITRATE_MODE, CBR)
            setInteger(MediaFormat.KEY_FRAME_RATE, FPS)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 2)
            setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
            setInteger(MediaFormat.KEY_COLOR_STANDARD, MediaFormat.COLOR_STANDARD_BT709)
            setInteger(MediaFormat.KEY_COLOR_TRANSFER, MediaFormat.COLOR_TRANSFER_SDR_VIDEO)
            setInteger(MediaFormat.KEY_COLOR_RANGE, MediaFormat.COLOR_RANGE_LIMITED)
        }
        val started = hardwareCodec(format, null, true, stats)
        codec = started.codec
        restartForRate = local == null && shieldAvc(android.os.Build.DEVICE, codec.name, true)
        input = checkNotNull(started.input)
        try {
            worker.start()
        } catch (e: Exception) {
            input.release()
            codec.release()
            throw e
        }
    }

    fun sync() {
        runCatching { codec.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) }) }
    }

    private fun drain() {
        var mux: MediaMuxer? = null
        var track = -1
        var header: ByteArray? = null
        val info = MediaCodec.BufferInfo()
        try {
            if (local != null) mux = MediaMuxer(local.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
            while (running.get()) {
                val index = codec.dequeueOutputBuffer(info, VIDEO_BUFFER_WAIT_US)
                if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val format = codec.outputFormat
                    stats.put("encoded", Capabilities.format(format))
                    if (publisher != null) header = avcHeader(format)
                    publisher?.format(true, format)
                    if (mux != null) {
                        track = mux.addTrack(format)
                        mux.start()
                    }
                } else if (index >= 0) {
                    val eos = info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
                    val sample = try {
                        if (info.size > 0 && info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0) {
                            val buffer = codec.getOutputBuffer(index)!!
                            buffer.position(info.offset)
                            buffer.limit(info.offset + info.size)
                            val key = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
                            // The optional lab muxer reads after publication and needs its own array.
                            buffers?.copy(buffer, info.presentationTimeUs, key)
                                ?: Packet(true, buffer.copyBytes(), info.presentationTimeUs, key)
                        } else null
                    } finally {
                        codec.releaseOutputBuffer(index, false)
                    }
                    if (sample != null) {
                        stats.trace { "e,${sample.ptsUs},${System.nanoTime()},${sample.size}" }
                        stats.increment("encodedFrames")
                        val now = System.nanoTime()
                        val target = stats.targetKbps
                        videoWindow.sample(now, sample.size, target)?.let { stats.videoRate("encodedKbps", target, it) }
                        if (sample.key) sample.avc = header
                        publisher?.offer(sample)
                        adjust(now)
                        if (mux != null) {
                            info.offset = 0
                            mux.writeSampleData(track, ByteBuffer.wrap(sample.bytes), info)
                        }
                    }
                    if (eos) break
                }
            }
        } catch (e: Exception) {
            if (running.get()) fail("encoderDrain", e)
        } finally {
            if (track >= 0) runCatching { mux?.stop() }
            mux?.release()
        }
    }

    override fun close() {
        if (worker.isAlive) runCatching { codec.signalEndOfInputStream() }
        worker.join(1500)
        running.set(false)
        worker.join(250)
        runCatching { codec.stop() }
        codec.release()
        input.release()
    }
}
