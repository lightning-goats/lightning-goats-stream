package org.lightninggoats.shield

/** Sampled on the encoder thread. The first observation of a new connection
 * starts a fresh recovery interval, even after a long pause. */
internal data class Pressure(val connection: Any, val ageMs: Long, val overflows: Int)

internal class AdaptiveRate(private val ceiling: Int) {
    private val steps = listOf(2500, 3000, 3500, 4000, 5000)
    private var index = steps.indexOf(4000)
    val target get() = steps[index]
    private var connection: Any? = null
    private var overflows = 0
    private var cleanSince: Long? = null
    private var busySince: Long? = null
    private var nextDrop = 0L
    private var disabled = false

    init { require(ceiling == 4000 || ceiling == 5000) }

    fun update(ms: Long, input: Pressure?, apply: (Int) -> Boolean) {
        if (disabled) return
        if (input == null || input.connection !== connection) {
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
        val next = when {
            lost || age >= 2400 -> 0
            ms >= nextDrop && (age >= 1300 || ms - (busySince ?: ms) >= 500) -> maxOf(0, index - 1)
            target < ceiling && ms - (cleanSince ?: ms) >= (if (target == 4000) 120000 else 30000) -> index + 1
            else -> index
        }
        if (next == index) return
        if (!apply(steps[next])) {
            disabled = true
            return
        }
        index = next
        nextDrop = ms + 1500
        busySince = null
        cleanSince = null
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
