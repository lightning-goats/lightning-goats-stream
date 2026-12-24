package org.lightninggoats.shield

import org.junit.Assert.*
import org.junit.Test

class AdaptiveRateTest {
    @Test fun downstreamDelayExcludesPartialWindowsAndHandlesWrap() {
        val base = 0xffffffffL - 30
        val ack = AckWindow(base)
        ack.wrote(1000000, 0)
        assertEquals(0L, ack.overdueMs(6000000000))
        ack.wrote(5000, 6000000000)
        assertEquals(900L, ack.overdueMs(6900000000))
        ack.receipt(5)
        assertEquals(1000L, ack.overdueMs(7000000000))
        ack.receipt((base + 1001000) and 0xffffffffL)
        assertEquals(0L, ack.overdueMs(7100000000))
        ack.wrote(2003000, 7200000000)
        ack.receipt((base + 2002000) and 0xffffffffL)
        assertEquals(800L, ack.overdueMs(8000000000))
        ack.receipt((base + 3003000) and 0xffffffffL)
        assertEquals(0L, ack.overdueMs(8100000000))
    }

    private val session = Any()
    private fun AdaptiveRate.sample(ms: Long, age: Long, losses: Int = 0): Int {
        update(ms, Pressure(session, age, losses)) { true }
        return target
    }

    @Test fun briefBurstsDoNotOscillate() {
        val rate = AdaptiveRate(4000)
        assertEquals(4000, rate.sample(0, 900))
        assertEquals(4000, rate.sample(450, 0))
        assertEquals(4000, rate.sample(500, 750))
        assertEquals(3500, rate.sample(1000, 750))
        assertEquals(3500, rate.sample(1200, 1500))
        assertEquals(3000, rate.sample(2500, 1500))
        assertEquals(2500, rate.sample(2550, 2500))
        assertEquals(2500, rate.sample(5000, 3000))
    }

    @Test fun overflowAndRecoveryAreBounded() {
        val rate = AdaptiveRate(4000)
        rate.sample(0, 0)
        assertEquals(2500, rate.sample(200, 0, 1))
        for (t in 500L until 30500L step 500) rate.sample(t, 0, 1)
        assertEquals(2500, rate.sample(30499, 0, 1))
        assertEquals(3000, rate.sample(30500, 0, 1))
        for (t in 30600L until 60600L step 500) rate.sample(t, 0, 1)
        assertEquals(3500, rate.sample(60600, 0, 1))
        for (t in 60700L until 90700L step 500) rate.sample(t, 0, 1)
        assertEquals(4000, rate.sample(90700, 0, 1))
        rate.sample(90800, 0, 1)
        assertEquals(4000, rate.sample(300000, 0, 1))
    }

    @Test fun lowerStepsRecoverThroughPeriodicBurstsWithoutSkipping() {
        for (ceiling in listOf(4000, 5000)) {
            val rate = AdaptiveRate(ceiling)
            assertEquals(2500, rate.sample(0, 2400))
            for (step in 0..2) {
                val start = 100L + 30100L * step
                for (offset in 0L until 30000L step 100) {
                    val age = if (offset % 2000 in 100L..400L) 450L else 0L
                    assertEquals(2500 + 500 * step, rate.sample(start + offset, age))
                }
                assertEquals(3000 + 500 * step, rate.sample(start + 30000, 0))
            }
        }
    }

    @Test fun noRecoveryThroughPressureOrMissingSamplesAtMinimumRate() {
        for (fault in listOf("overflow", "receipt", "frequent", "sustained", "gap")) {
            val rate = AdaptiveRate(4000)
            rate.sample(0, 2400)
            for (t in 100L..31000L step 100) {
                if (fault == "gap" && t in 20000L..22000L) continue
                val late = if (fault == "receipt" && t == 20000L) 201L else 0L
                val age = when {
                    fault == "frequent" && t % 2000 in 100L..600L -> 300L
                    fault == "sustained" && t in 20000L..20900L -> 300L
                    else -> late
                }
                val losses = if (fault == "overflow" && t >= 20000L) 1 else 0
                rate.update(t, Pressure(session, age, losses, late)) { fail(fault); false }
                assertEquals(2500, rate.target)
            }
        }
    }

    @Test fun boostAllowsBriefLocalBurstsAndWaitsForDrain() {
        val rate = AdaptiveRate(5000)
        for (t in 0L..120000L step 100) {
            val burst = t % 2000 in 100L..400L || t == 120000L
            assertEquals(4000, rate.sample(t, if (burst) 548 else 10))
        }
        assertEquals(5000, rate.sample(120100, 10))
        assertEquals(4000, rate.sample(121600, 1500))
        assertEquals(2500, rate.sample(121700, 0, 1))
    }

    @Test fun frequentOrSustainedPressureBlocksBoost() {
        for (width in listOf(600, 1100)) {
            val rate = AdaptiveRate(5000)
            val period = if (width == 600) 2000 else 10000
            for (t in 0L..240000L step 100) {
                val busy = t % period in 100L..width.toLong()
                assertEquals(4000, rate.sample(t, if (busy) 300 else 0))
            }
        }
    }

    @Test fun boostRequiresContinuousEvidenceAndTimelyReceipts() {
        for (fault in listOf(null, Pressure(Any(), 0, 0), Pressure(session, 700, 0),
                Pressure(session, 250, 0, 250))) {
            val rate = AdaptiveRate(5000)
            for (t in 0L..119900L step 100) rate.sample(t, 0)
            rate.update(120000, fault) { fail(); false }
            for (t in 120100L..240000L step 100) assertEquals(4000, rate.sample(t, 0))
            assertEquals(5000, rate.sample(240100, 0))
        }
        val rate = AdaptiveRate(5000)
        rate.sample(0, 0)
        assertEquals(4000, rate.sample(120000, 0))
    }

    @Test fun rejectedChangeDoesNotRetryOrClaimSuccess() {
        val rate = AdaptiveRate(4000)
        var attempts = 0
        repeat(100) { rate.update(it * 1000L, Pressure(session, 3000, 0)) { attempts++; false } }
        assertEquals(1, attempts)
        assertEquals(4000, rate.target)
        assertFalse(VideoRate.saved(4000).adaptive)
        assertTrue(VideoRate.saved(0).adaptive)
    }
}
