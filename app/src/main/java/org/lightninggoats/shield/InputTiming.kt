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

    fun input() { phase += increment }

    fun next(): Boolean {
        if (phase < threshold) return false
        phase -= threshold
        return true
    }
}
