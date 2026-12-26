package org.lightninggoats.shield

/** Sampled on the encoder thread. The first observation of a new connection
 * starts a fresh recovery interval, even after a long pause. */
internal data class Pressure(val connection: Any, val ageMs: Long, val overflows: Int, val ackOverdueMs: Long = 0,
                             val providerBusy: Boolean = false, val sustained: Boolean = false,
                             val clear: Boolean = true, val repeated: Boolean = false)

/** One writer on the authenticated receipt thread. A legacy relay has no
 * queue tag and retains the original pacing and recovery behavior. */
internal class ProviderFeedback {
    private data class Sample(val time: Long, val clear: Boolean, val confirmed: Boolean, val streak: Int) {
        fun fresh(now: Long) = now - time in 0L..2_000_000_000L
    }
    @Volatile private var last: Sample? = null

    fun receive(now: Long, tag: Int, flags: Int, youtube: Int, zap: Int): Int {
        val levels = if (tag == 0x4c47 && flags in 0..15) flags else 0
        val clear = levels == 5 && youtube == 3 && zap == 3
        val previous = last
        val confirmed = clear && previous != null && previous.clear && previous.fresh(now)
        // Count separate LG1 observations, never frame polls or an offline destination.
        val busy = levels shr 2 == 3 && youtube == 3 || levels and 3 == 3 && zap == 3
        val streak = if (busy) 1 + (previous?.takeIf { it.fresh(now) }?.streak ?: 0) else 0
        last = Sample(now, clear, confirmed, streak)
        return levels
    }

    fun clear(now: Long) = last?.let { it.confirmed && it.fresh(now) } == true
    fun sustained(now: Long) = last?.let { it.streak >= 3 && it.fresh(now) } == true
    fun busy(now: Long) = last?.let { it.streak > 0 && it.fresh(now) } == true
}

internal class AdaptiveRate(private val ceiling: Int) {
    private val steps = listOf(2500, 3000, 3500, 4000, 5000)
    private var index = steps.indexOf(4000)
    val target get() = steps[index]
    private var connection: Any? = null
    private var overflows = 0
    private var busySince: Long? = null
    private var nextDrop = 0L
    private var nextRemoteDrop = 0L

    // Called by the GL owner only after the old drain worker has stopped.
    fun rollback(kbps: Int) {
        index = steps.indexOf(kbps).also { require(it >= 0 && kbps <= ceiling) }
        recovery.reset()
        disabled = true
    }
    private val recovery = RecoveryWindow()
    private var disabled = false
    val recoveryMs get() = recovery.elapsedMs
    val recoveryDelayMs get() = recovery.delayedMs
    val recoveryReset get() = recovery.reason

    init { require(ceiling == 4000 || ceiling == 5000) }

    fun update(ms: Long, input: Pressure?, apply: (Int) -> Boolean) {
        recovery.reason = null
        if (disabled) return
        val reconnect = input != null && input.connection !== connection && input.repeated
        if (input == null || input.connection !== connection) {
            recovery.reset()
            connection = input?.connection
            overflows = input?.overflows ?: 0
            busySince = null
            if (input == null) return
        }
        val lost = input.overflows != overflows
        overflows = input.overflows
        val age = input.ageMs
        if (age >= 700) busySince = busySince ?: ms else busySince = null
        if (lost) recovery.reset()
        val windowMs = if (target == 4000) 120_000L else 30_000L
        val promote = target < ceiling && !lost && recovery.ready(ms, input, windowMs)
        val next = when {
            lost || age >= 2400 -> 0
            ms >= nextDrop && (age >= 1300 || ms - (busySince ?: ms) >= 500) -> maxOf(0, index - 1)
            ms >= nextRemoteDrop && reconnect -> minOf(index, steps.indexOf(3000))
            ms >= nextRemoteDrop && input.sustained -> maxOf(0, index - 1)
            promote && (target < 4000 || input.clear) -> index + 1
            else -> index
        }
        if (next == index) return
        if (!apply(steps[next])) {
            disabled = true
            return
        }
        recovery.reset()
        index = next
        nextDrop = ms + 1500
        nextRemoteDrop = ms + 10_000
        busySince = null
    }
}

internal enum class RecoveryReset(val counter: String) {
    PROVIDER("recoveryProviderResets"), GAP("recoveryGapResets"), ACK("recoveryAckResets"), QUEUE("recoveryQueueResets"),
    BURST("recoveryBurstResets"), BUDGET("recoveryBudgetResets")
}

/** Allow brief local bursts for up to a quarter of each recovery interval.
 * Charge elapsed time to the previous sample, independent of encoder FPS. */
private class RecoveryWindow {
    private var start: Long? = null
    private var previous = 0L
    private var burst: Long? = null
    private var lateAck = false
    private var lastLate: Long? = null
    private var incidents = 0
    var delayedMs = 0L
        private set
    val elapsedMs get() = start?.let { previous - it } ?: 0L
    var reason: RecoveryReset? = null

    fun reset(cause: RecoveryReset? = null) {
        if (start != null) reason = cause
        start = null
        lastLate = null
        incidents = 0
        lateAck = false
        burst = null
        delayedMs = 0
    }

    fun ready(ms: Long, input: Pressure, windowMs: Long): Boolean {
        if (start != null && ms - previous !in 0L..1000L) reset(RecoveryReset.GAP)
        if (burst != null) delayedMs += ms - previous
        previous = ms
        // Only the two-minute boost may absorb two small, isolated ACK delays.
        val late = input.ackOverdueMs > 200
        if (late && !lateAck) {
            if (lastLate?.let { ms - it < 10_000 } == true) incidents = 3 else incidents++
        }
        lateAck = late
        if (late) lastLate = ms
        val cause = when {
            input.providerBusy -> RecoveryReset.PROVIDER
            late && (windowMs != 120_000L || input.ackOverdueMs >= 450 || incidents > 2) -> RecoveryReset.ACK
            input.ageMs >= 700 -> RecoveryReset.QUEUE
            ms - (burst ?: ms) >= 1000 -> RecoveryReset.BURST
            delayedMs > windowMs / 4 -> RecoveryReset.BUDGET
            else -> null
        }
        if (cause != null) {
            reset(cause)
            return false
        }
        if (late || input.ageMs > 200) {
            if (start != null && burst == null) burst = ms
            return false
        }
        burst = null
        val since = start ?: ms.also { start = it }
        return ms - since >= windowMs && lastLate?.let { ms - it >= 5000 } != false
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
