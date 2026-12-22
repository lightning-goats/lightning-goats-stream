package org.lightninggoats.shield

import org.junit.Assert.*
import org.junit.Test
import kotlin.math.abs

class TimingTest {
    @Test fun hourOfFasterOrSlowerRtpWithNetworkBursts() {
        for (ppm in listOf(-47L, 47L, 150L, -150L)) {
            val timing = InputTiming()
            repeat(3600 * FPS) { slot ->
                val pts = slot * 1_000_000L / FPS
                val noise = when {
                    slot % 300 < 22 -> 120_000
                    slot % 59 == 5 -> 12_000
                    else -> slot * 87 % 800
                }
                val local = pts + pts * ppm / 1_000_000 - 240_000 + noise
                val prev = timing.adjustmentUs
                timing.observe(pts, local)
                assertTrue(abs(timing.adjustmentUs - prev) <= 17)
            }
            assertTrue(abs(3600 * ppm - timing.adjustmentUs) < 3500)
        }
    }

    @Test fun boundedSlewAfterDelaySpike() {
        val timing = InputTiming()
        repeat(900) { slot ->
            val pts = slot * 1_000_000L / FPS
            timing.observe(pts, pts + if (slot in 151..300) 800_000L else 0L)
            assertTrue(abs(timing.adjustmentUs) <= 2500L)
        }
        assertTrue(abs(timing.adjustmentUs) < 1500)
    }

    @Test fun exactRationalPcmCountAtCommonSourceRates() {
        for (rate in listOf(8000, 16000, 44100, 48000)) {
            val clock = SampleClock()
            var count = 0
            repeat(rate * 3) { sample ->
                if (sample % 1024 == 0) clock.prepare(rate, 0L)
                clock.input()
                while (clock.next()) {
                    assertTrue(clock.fractionNumerator < clock.fractionDenominator)
                    count++
                }
            }
            assertEquals(3 * RATE, count)
        }
    }

    @Test fun mono16kClockTracksSlowlyChangingInput() {
        val rate = 16000
        for (ppm in listOf(-47L, 47L, 150L, -150L)) {
            val clock = SampleClock()
            var samples = 0L
            repeat(3_000) { packet ->
                val sourceUs = packet * 64000L
                val desiredUs = sourceUs + sourceUs * ppm / 1_000_000L
                clock.prepare(rate, desiredUs - samples * 1_000_000L / RATE)
                repeat(1024) {
                    clock.input()
                    while (clock.next()) samples++
                }
            }
            val endUs = 192_000_000L + 192 * ppm
            assertTrue(abs(endUs - samples * 1_000_000L / RATE) < 1700L)
        }
    }
}
