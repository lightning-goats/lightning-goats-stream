package org.lightninggoats.shield

/** Sampled on the encoder thread. The first observation of a new connection
 * starts a fresh recovery interval, even after a long pause. */
internal data class Pressure(val connection: Any, val ageMs: Long, val overflows: Int, val ackOverdueMs: Long = 0)

internal class AdaptiveRate(private val ceiling: Int) {
    private val steps = listOf(2500, 3000, 3500, 4000, 5000)
    private var index = steps.indexOf(4000)
    val target get() = steps[index]
    private var connection: Any? = null
    private var overflows = 0
    private var cleanSince: Long? = null
    private var busySince: Long? = null
    private var nextDrop = 0L
    private val boost = BoostWindow()
    private var disabled = false

    init { require(ceiling == 4000 || ceiling == 5000) }

    fun update(ms: Long, input: Pressure?, apply: (Int) -> Boolean) {
        if (disabled) return
        if (input == null || input.connection !== connection) {
            boost.reset()
            connection = input?.connection
            overflows = input?.overflows ?: 0
            busySince = null
            cleanSince = null
            if (input == null) return
        }
        val lost = input.overflows != overflows
        overflows = input.overflows
        val age = input.ageMs
        if (age >= 700) busySince = busySince ?: ms else busySince = null
        if (age <= 200 && !lost) cleanSince = cleanSince ?: ms else cleanSince = null
        val promote = target == 4000 && ceiling == 5000 && !lost && boost.ready(ms, input)
        val next = when {
            lost || age >= 2400 -> 0
            ms >= nextDrop && (age >= 1300 || ms - (busySince ?: ms) >= 500) -> maxOf(0, index - 1)
            promote || (target < 4000 && ms - (cleanSince ?: ms) >= 30000) -> index + 1
            else -> index
        }
        if (next == index) return
        if (!apply(steps[next])) {
            disabled = true
            return
        }
        boost.reset()
        index = next
        nextDrop = ms + 1500
        busySince = null
        cleanSince = null
    }
}

/** Only the optional 4 -> 5 step tolerates local keyframe bursts.
 * Charge elapsed time to the previous sample, independent of encoder FPS. */
private class BoostWindow {
    private var start: Long? = null
    private var previous = 0L
    private var burst: Long? = null
    private var delayedMs = 0L

    fun reset() {
        start = null
        burst = null
        delayedMs = 0
    }

    fun ready(ms: Long, input: Pressure): Boolean {
        if (start != null && ms - previous !in 0L..1000L) reset()
        if (burst != null) delayedMs += ms - previous
        previous = ms
        if (input.ackOverdueMs > 200 || input.ageMs >= 700 ||
            ms - (burst ?: ms) >= 1000 || delayedMs > 30000) {
            reset()
            return false
        }
        if (input.ageMs > 200) {
            if (start != null && burst == null) burst = ms
            return false
        }
        burst = null
        val since = start ?: ms.also { start = it }
        return ms - since >= 120000
    }
}

/** LG1 acknowledges after >1,000,000 RTMP bytes, on a chunk boundary.
 * Wait through one extra complete chunk. Track elapsed time only once a
 * receipt is due. Unlike local queue age this sees buffering beyond HOME. */
internal class AckWindow(private var acknowledged: Long = 0L) {
    private var written = acknowledged
    private var dueSince: Long? = null
    private val threshold = 1_000_000 + 4096 + 16

    @Synchronized fun wrote(bytes: Int, now: Long) {
        written += bytes
        if (written - acknowledged >= threshold && dueSince == null) dueSince = now
    }

    @Synchronized fun receipt(unsigned: Long) {
        // The relay's byte counter wraps several times in an all-day stream.
        val delta = (unsigned - acknowledged) and 0xffffffffL
        if (delta !in 1_000_001L..threshold.toLong()) return
        acknowledged += delta
        if (written - acknowledged < threshold) dueSince = null
    }

    @Synchronized fun overdueMs(now: Long) = dueSince?.let { maxOf(0L, now - it) / 1_000_000L } ?: 0L
}
