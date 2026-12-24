package org.lightninggoats.shield

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import java.io.Closeable
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.locks.LockSupport

/** A TV write may consume only part of a PCM block, including zero bytes.
 * Keep the unwritten tail until the next write or an explicit mute. */
internal class MonitorBlock {
    val pcm = ByteArray(4096)
    var offset = 0
        private set
    val remaining get() = pcm.size - offset
    var ptsUs: Long = 0
        private set

    fun load(source: ByteArray, stamp: Long) {
        require(source.size == pcm.size)
        source.copyInto(pcm)
        ptsUs = stamp
        offset = 0
    }

    fun advance(written: Int) {
        require(written in 0..remaining && written % 4 == 0)
        offset += written
    }
}

/** An optional bounded tap after the encoder input. No TV driver call runs
 * on the camera, codec or GL workers. Starvation affects monitoring only. */
internal class TvAudio(
    private val muted: AtomicBoolean,
    private val stats: Stats,
    private val timeline: Timeline
) : Closeable {
    private val active = AtomicBoolean(true)
    private val ready = ArrayBlockingQueue<MonitorBlock>(24)
    private val available = ArrayBlockingQueue<MonitorBlock>(24).apply {
        repeat(24) { add(MonitorBlock()) }
    }
    private val worker = Thread(::run, "Studio-TV-Audio").apply { isDaemon = true }
    private var speaker: AudioTrack? = null

    fun start() = worker.start()

    fun offer(pcm: ByteArray, ptsUs: Long) {
        if (muted.get() || !active.get()) return
        val block = available.poll() ?: ready.poll()?.also { stats.increment("monitorDrops") } ?: run {
            stats.increment("monitorDrops")
            return
        }
        block.load(pcm, ptsUs)
        ready.add(block)
        stats.maximum("monitorQueueHighWater", ready.size)
    }

    private fun releaseSpeaker() {
        val track = speaker ?: return
        speaker = null
        runCatching { track.pause() }
        runCatching { track.flush() }
        runCatching { track.release() }
    }

    private fun open(): AudioTrack {
        val track = AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build())
            .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO).build())
            .setBufferSizeInBytes(maxOf(16384, AudioTrack.getMinBufferSize(RATE,
                AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT)))
            .build()
        speaker = track
        track.play()
        return track
    }

    private fun play(block: MonitorBlock) {
        val track = speaker ?: open()
        var stalledSince = System.nanoTime()
        while (active.get() && !muted.get() && block.remaining > 0) {
            val lead = block.ptsUs - timeline.nowUs()
            // Clock the tap against the same presentation timeline. Never
            // catch up by playing very old data after a driver interruption.
            if (lead < -250_000L || lead > 1_000_000L) {
                stats.increment("monitorDrops")
                break
            }
            if (lead > 85_000L) {
                LockSupport.parkNanos(minOf((lead - 85_000L) * 1000, 5_000_000L))
                continue
            }
            val written = track.write(block.pcm, block.offset, block.remaining, AudioTrack.WRITE_NON_BLOCKING)
            if (written == 0) {
                check(System.nanoTime() - stalledSince < 300_000_000L)
                LockSupport.parkNanos(2_000_000L)
                continue
            }
            block.advance(written)
            stalledSince = System.nanoTime()
            stats.increment("monitorSamples", written / 4L)
            if (block.remaining > 0) stats.increment("monitorPartialWrites")
        }
    }

    private fun run() {
        try {
            while (active.get()) {
                val block = if (muted.get()) {
                    releaseSpeaker()
                    ready.drainTo(available)
                    // Unmuting resumes offers. Shutdown interrupts this wait.
                    ready.take()
                } else {
                    // Recheck mute even when the camera has stopped delivering.
                    ready.poll(20, TimeUnit.MILLISECONDS) ?: continue
                }
                try {
                    if (!muted.get()) play(block)
                } catch (_: RuntimeException) {
                    muted.set(true)
                    stats.increment("monitorErrors")
                    releaseSpeaker()
                } finally {
                    available.add(block)
                }
            }
        } catch (_: InterruptedException) {
            // Session closed. No UI, network or codec callbacks from here.
        } finally {
            releaseSpeaker()
        }
    }

    override fun close() {
        active.set(false)
        worker.interrupt()
        worker.join(1000)
        if (worker.isAlive) stats.increment("monitorShutdownStalled")
    }
}
