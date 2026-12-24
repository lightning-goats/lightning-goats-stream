package org.lightninggoats.shield

/** A short ring of frame IDs owned entirely by the TV thread. No pixel copying. */
internal class Presentation(private val stats: Stats) {
    private external fun enable(): Int
    private external fun next(): Long
    private external fun read(id: Long, mask: Int, output: LongArray): Boolean

    private val ids = LongArray(10)
    private val slots = LongArray(ids.size)
    private val times = LongArray(2)
    private var mask = 0
    private var count = 0
    private var head = 0

    fun attach() {
        if (!BuildConfig.DEBUG) return
        mask = runCatching {
            System.loadLibrary("g1_present")
            enable()
        }.getOrDefault(0)
        stats.put("displayPresentSupported", mask and 1 != 0)
        stats.put("latchTimeSupported", mask and 2 != 0)
        // Shield firmware returns present times earlier than the frame request.
        // Measure compositor latches alone where both clocks are advertised.
        if (mask == 3 && android.os.Build.MODEL.contains("SHIELD", ignoreCase = true)) {
            mask = 2
            stats.put("presentClockRejected", true)
        }
    }

    fun beforeSwap(): Long = if (mask == 0) -1 else next()

    fun record(slot: Long, id: Long) {
        if (mask == 0) return
        if (id < 0) {
            stats.increment("frameIdUnavailable")
            return
        }
        val tail = (head + count) % ids.size
        slots[tail] = slot
        ids[tail] = id
        count++
        drain(3)
    }

    private fun drain(keep: Int) {
        while (count > keep) {
            if (read(ids[head], mask, times)) {
                // -2 is pending. Try again on a subsequent swap, never spin.
                if (keep > 0 && count < ids.size && (times[0] == -2L || times[1] == -2L)) return
                stats.trace { "t,${slots[head]},${times[0]},${times[1]}" }
            } else stats.increment("timestampUnavailable")
            head = (head + 1) % ids.size
            count--
        }
    }

    fun detach() {
        drain(0)
        mask = 0
    }
}
