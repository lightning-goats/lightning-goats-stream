package org.lightninggoats.shield

import android.media.MediaFormat
import java.io.Closeable

/** A publisher is disposable. Preview, decoder, HTML, local sound and the
 * camera connection belong to Program and survive a pause. No packet queue
 * survives a pause, and no old completion can cancel a replacement sender. */
internal class Delivery(
    private val initial: LabConfig, private val stats: Stats, private val timeline: Timeline,
    private val sync: () -> Unit
) : Closeable {
    private class Active(val writer: Publisher, val config: LabConfig, val afterUs: Long)
    @Volatile private var active: Active? = null
    @Volatile var paused = false
        private set
    @Volatile var audioReady = false
        private set
    private var stopped = false
    private var videoFormat: MediaFormat? = null
    private var audioFormat: MediaFormat? = null
    private var lastWriter: Publisher? = null
    val canBreak get() = active?.writer?.canBreak == true
    val sending get() = active != null
    val broadcast get() = active?.config?.broadcast == true
    val relay get() = active?.config?.relay != null

    @Synchronized fun camera(hasAudio: Boolean, first: Boolean) {
        if (stopped) return
        audioReady = hasAudio
        if (first) {
            if (initial.publish) start(initial, -1L)
        } else if (!hasAudio || !relay) active?.writer?.reset()
    }

    @Synchronized fun resume(plan: RelayPlan) {
        check(!stopped && active == null && audioReady && plan.current)
        val config = if (plan.lab) initial.rechecked(plan) else LabConfig.confirmed(initial, plan)
        start(config, timeline.nowUs().coerceAtLeast(0))
        stats.increment("relayStarts")
    }

    private fun start(config: LabConfig, afterUs: Long) {
        lateinit var writer: Publisher
        writer = Publisher(config, stats, { _, _ -> lost(writer) }, sync)
        videoFormat?.let { writer.format(true, it) }
        audioFormat?.let { writer.format(false, it) }
        paused = false
        stats.put("broadcast", config.broadcast)
        stats.put("breakUntilNs", 0L)
        stats.put("streamPaused", false)
        stats.put("streamProblem", false)
        stats.put("encoderEnabled", true)
        stats.put("publish", "Connecting")
        lastWriter = writer
        active = Active(writer, config, afterUs)
        writer.start(audioReady)
        if (afterUs >= 0) sync()
    }

    // Called from the publisher only for a changed session, TLS failure or
    // exhausted retries. Recovery always requires a fresh TV confirmation.
    @Synchronized private fun lost(writer: Publisher) {
        if (active?.writer === writer) pause(true)
    }

    @Synchronized fun pause(problem: Boolean = false, update: Boolean = false): Boolean {
        val previous = active ?: return false
        if (previous.config.relay == null || stopped || update && !previous.writer.canBreak) return false
        active = null
        paused = true
        previous.writer.cancel(update)
        stats.put("broadcast", false)
        stats.put("encoderEnabled", false)
        stats.put("breakUntilNs", if (update) System.nanoTime() + 60_000_000_000L else 0L)
        stats.put("streamPaused", true)
        stats.put("streamProblem", problem)
        stats.put("publish", "Paused")
        stats.increment("relayPauses")
        stats.receipt(0, 0, 0)
        return true
    }

    fun checkExpiry() {
        val current = active ?: return
        val plan = current.config.relay ?: return
        if (!plan.openEnded && plan.remaining <= 0) synchronized(this) {
            if (active === current) pause(true)
        }
    }

    @Synchronized fun format(video: Boolean, value: MediaFormat) {
        if (video) videoFormat = value else audioFormat = value
        active?.writer?.format(video, value)
    }

    fun pressure(now: Long) = active?.writer?.pressure(now)

    fun offer(packet: Packet) {
        val recipient = active ?: return
        if (packet.ptsUs >= recipient.afterUs) recipient.writer.offer(packet)
    }

    @Synchronized fun cancel() {
        stopped = true
        val current = active
        active = null
        current?.writer?.cancel()
    }

    override fun close() {
        cancel()
        lastWriter?.close()
        lastWriter = null
    }
}
