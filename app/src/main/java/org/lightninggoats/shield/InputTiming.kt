package org.lightninggoats.shield

import kotlin.math.abs

/**
 * Assign the image to a GL tick, leaving half a frame for SurfaceTexture delivery.
 * A smoothly slewed clock must not move decoder releases across the GL wake-up
 * boundary for hundreds of consecutive frames. Keep the next slot while within
 * three quarters of a frame, then advance or discard once. PTS stay unchanged.
 */
internal class VideoSchedule {
    private var last = -1L

    fun choose(mappedUs: Long): Long {
        val scaled = mappedUs.coerceAtLeast(0L) * FPS
        val next = last + 1
        val slot = if (abs(scaled - next * 1_000_000) <= 750_000) next
                   else (scaled + 500_000) / 1_000_000
        if (slot <= last) return -1L
        last = slot
        return slot
    }
}

/**
 * Compare RTP source progress to local monotonic time. Use the low end of
 * several seconds of packet arrival errors to ignore bursts of TCP latency.
 * One common correction keeps video and PCM in the same time domain. The
 * original input timestamps and output frame clock stay untouched.
 */
internal class InputTiming {
    private val errors = LongArray(512)
    private var samples = 0
    private var reference: Long? = null
    private var periodStart = Long.MIN_VALUE
    private var previous = Long.MIN_VALUE
    private var targetUs = 0L
    @Volatile var adjustmentUs = 0L
        private set

    // Only the interleaved RTSP input thread calls observe().
    fun observe(ptsUs: Long, localUs: Long) {
        if (previous != Long.MIN_VALUE) {
            // Limit slew to 500 parts per million. No sudden timestamp steps.
            val step = (ptsUs - previous).coerceIn(0L, 100_000L) / 2000
            adjustmentUs += (targetUs - adjustmentUs).coerceIn(-step, step)
        }
        previous = ptsUs
        if (periodStart == Long.MIN_VALUE) periodStart = ptsUs
        if (samples < errors.size) errors[samples++] = localUs - ptsUs
        if (ptsUs - periodStart >= 5_000_000L || samples == errors.size) {
            if (samples >= 15) {
                errors.sort(0, samples)
                val low = errors[samples / 5]
                val base = reference ?: low.also { reference = it }
                // A sustained discontinuity triggers RTSP recovery elsewhere.
                // Never chase a single congested bucket by more than 2.5 ms.
                val residual = low - base - targetUs
                targetUs += (residual / 3).coerceIn(-2500, 2500)
            }
            periodStart = ptsUs
            samples = 0
        }
    }
}

/**
 * Overlapping startup timestamps must not continually reset the resampler.
 * A 64 ms camera AU creates 2.75625 AAC packets. Clearing the partial packet
 * every time loses 27% of the PCM and leaves the time error in place.
 * Discard overlapping input until it catches up, preserving the partial PCM
 * and the actual number of samples already scheduled. A forward gap starts
 * a new epoch and must never compress the missing time out of the program.
 */
internal class PcmTimeline {
    enum class Action { ACCEPT, SKIP, RESTART }
    private var baseUs = -1L
    private var samples = 0L
    var correctionUs = 0L
        private set

    fun begin(mappedUs: Long): Action {
        val input = mappedUs.coerceAtLeast(0L)
        if (baseUs < 0L) baseUs = input
        val delta = input - (baseUs + samples * 1_000_000L / RATE)
        if (delta < -80_000L) return Action.SKIP
        if (delta > 80_000L) {
            baseUs = input
            samples = 0
            correctionUs = 0
            return Action.RESTART
        }
        correctionUs = delta
        return Action.ACCEPT
    }

    fun advance() { samples++ }
    fun packetStartUs(): Long {
        check(samples >= 1024)
        return baseUs + (samples - 1024) * 1_000_000L / RATE
    }
}

/** Rational sample count with a bounded correction for the input clock. */
internal class SampleClock {
    private var phase = 0L
    private var increment = RATE * 1_000_000L
    private var threshold = increment
    val fractionNumerator get() = phase
    val fractionDenominator get() = increment

    fun reset() { phase = 0 }

    // Align to the source over about ten seconds. Never vary the AAC sample
    // clock or output packet spacing. Adjust the resampled PCM count instead.
    fun prepare(sampleRate: Int, timingErrorUs: Long) {
        val ppm = (timingErrorUs / 10).coerceIn(-1000L, 1000L)
        increment = RATE * (1_000_000L + ppm)
        threshold = sampleRate * 1_000_000L
    }

    // The output is little-endian interleaved PCM. Share the calculation
    // only when both interpolation endpoints match, including format changes.
    fun writeStereo(pcm: java.nio.ByteBuffer, left: Int, right: Int, previousLeft: Int, previousRight: Int) {
        val l = left + ((previousLeft - left) * phase / increment).toInt()
        if (left == right && previousLeft == previousRight) {
            pcm.putInt((l and 0xffff) or (l shl 16))
        } else {
            pcm.putShort(l.toShort())
            pcm.putShort((right + (previousRight - right) * phase / increment).toShort())
        }
    }

    fun input() { phase += increment }

    fun next(): Boolean {
        if (phase < threshold) return false
        phase -= threshold
        return true
    }
}

/** Bounded PTS history for late-output diagnostics only. Never assign a
 * deadline until the decoder supplies the actual presentation timestamp.
 * No media references survive queue handoff here. */
internal class DecodeArrivals {
    private val pts = LongArray(64)
    private val arrivals = LongArray(pts.size)
    private val submits = LongArray(pts.size)
    private var count = 0
    private var next = 0

    @Synchronized fun record(ptsUs: Long, receivedNs: Long, submitNs: Long) {
        pts[next] = ptsUs
        arrivals[next] = receivedNs
        submits[next] = submitNs
        next = (next + 1) % pts.size
        if (count < pts.size) count++
    }

    @Synchronized fun stage(ptsUs: Long, targetNs: Long): String {
        var match = -1
        for (i in 0 until count) {
            if (pts[i] != ptsUs) continue
            if (match >= 0) return "lateUnmatched"
            match = i
        }
        return when {
            match < 0 -> "lateUnmatched"
            arrivals[match] > targetNs -> "lateAtInput"
            submits[match] > targetNs -> "lateAtSubmit"
            else -> "lateAtOutput"
        }
    }
}
