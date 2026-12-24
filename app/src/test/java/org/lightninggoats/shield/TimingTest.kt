package org.lightninggoats.shield

import org.junit.Assert.*
import org.junit.Test
import kotlin.math.abs

class TimingTest {
    @Test fun normalFrameNeedsOneWaitAndEarlyWakesKeepTheOriginalDeadline() {
        val active = java.util.concurrent.atomic.AtomicBoolean(true)
        var now = 0L
        val waits = mutableListOf<Long>()
        val period = 1_000_000_000L / FPS
        waitUntilFrame(period, active, { now }) { waits.add(it); now += it }
        assertEquals(listOf(period), waits)
        waits.clear()
        waitUntilFrame(period * 2, active, { now }) {
            waits.add(it)
            now += if (waits.size == 1) 123L else it
        }
        assertEquals(listOf(period, period - 123), waits)
        assertEquals(period * 2, now)
        waitUntilFrame(now - 1, active, { now }) { fail("Past deadline") }
    }

    @Test fun quietVideoWorkersCanStopWithoutWaitingForAnotherFrame() {
        val active = java.util.concurrent.atomic.AtomicBoolean(true)
        var calls = 0
        waitUntilFrame(10_000_000_000L, active, { 0L }) {
            assertTrue(it <= 100_000_000L)
            active.set(false)
            calls++
        }
        assertEquals(1, calls)
        assertTrue(VIDEO_BUFFER_WAIT_US > 1_000_000L / FPS)
        assertTrue(VIDEO_BUFFER_WAIT_US < 250_000L)
    }

    @Test fun lateStageUsesActualOutputPtsEvenWhenReorderedOrEvicted() {
        val history = DecodeArrivals()
        assertEquals("lateUnmatched", history.stage(0, 100))
        history.record(0, 101, 105)
        history.record(2, 90, 100)
        history.record(1, 100, 101)
        assertEquals("lateAtInput", history.stage(0, 100))
        assertEquals("lateAtSubmit", history.stage(1, 100))
        assertEquals("lateAtOutput", history.stage(2, 100))
        history.record(1, 101, 102)
        assertEquals("lateUnmatched", history.stage(1, 100))
        repeat(64) { history.record(it + 3L, 80, 90) }
        assertEquals("lateUnmatched", history.stage(0, 100))
        assertEquals("lateAtOutput", history.stage(66, 100))
    }

    @Test fun onlyShieldProAvcRequestsRealTimeScheduling() {
        val encoder = "OMX.Nvidia.h264.encoder"
        val decoder = "OMX.Nvidia.h264.decode"
        assertTrue(shieldAvc("mdarcy", encoder, true))
        assertTrue(shieldAvc("mdarcy", decoder, false))
        assertFalse(shieldAvc("mdarcy", decoder, true))
        assertFalse(shieldAvc("mdarcy", "OMX.Nvidia.h265.decode", false))
        assertFalse(shieldAvc("sif", encoder, true))
        assertFalse(shieldAvc("mdarcy", "OMX.google.h264.decoder", false))
    }

    @Test fun schedulingRetriesOnlyAfterTheHintedAttemptFails() {
        val attempts = mutableListOf<Boolean>()
        fun start(hints: Boolean, accept: Boolean): String? {
            attempts.clear()
            return tryScheduling(hints) { realtime ->
                attempts.add(realtime)
                if (accept || !realtime) "started" else null
            }
        }
        assertEquals("started", start(true, true))
        assertEquals(listOf(true), attempts)
        assertEquals("started", start(true, false))
        assertEquals(listOf(true, false), attempts)
        assertEquals("started", start(false, false))
        assertEquals(listOf(false), attempts)
        assertNull(tryScheduling<String>(true) { null })
    }

    @Test fun audioWaitStaysShortUntilBothCodecsDrain() {
        val poll = AudioPoll()
        assertEquals(20L, poll.waitMs)
        poll.submitted(true)
        poll.submitted(true)
        poll.decoded()
        repeat(3) { poll.submitted(false) }
        repeat(3) { poll.encoded() }
        assertEquals(5L, poll.waitMs)
        poll.decoded()
        assertEquals(20L, poll.waitMs)
        // Extra output must never cancel a later submission.
        poll.encoded()
        poll.decoded()
        poll.submitted(false)
        assertEquals(5L, poll.waitMs)
        poll.submitted(true)
        poll.decoded()
        assertEquals(5L, poll.waitMs)
        poll.encoded()
        assertEquals(20L, poll.waitMs)
    }

    @Test fun cameraAudioArrivalsInterruptIdleWaits() {
        // 16 kHz camera, 1,024 samples per AU. Model one worker tick
        // each for decoding and encoding, with three encoded blocks per AU.
        val poll = AudioPoll()
        var wakeups = 0
        repeat(1000) {
            var elapsed = 0L
            poll.submitted(true)
            while (elapsed + poll.waitMs < 64) {
                elapsed += poll.waitMs
                wakeups++
                when (elapsed) {
                    5L -> {
                        poll.decoded()
                        repeat(3) { poll.submitted(false) }
                    }
                    10L -> repeat(3) { poll.encoded() }
                }
            }
            assertEquals(20L, poll.waitMs)
        }
        assertEquals(4000, wakeups)
    }

    @Test fun clockCrossingsCostOneSlotInsteadOfAlternatingSkipsAndRepeats() {
        for (ppm in listOf(-47L, 47L, -150L, 150L)) {
            val schedule = VideoSchedule()
            var last = -1L
            var dropped = 0
            var held = 0L
            repeat(3600 * FPS) { i ->
                val pts = i * 1_000_000L / FPS
                val jitter = if (i % 2 == 0) 2_000L else -2_000L
                val mapped = pts + pts * ppm / 1_000_000 + jitter
                val slot = schedule.choose(mapped)
                if (slot == -1L) {
                    dropped++
                } else {
                    assertTrue(slot > last)
                    assertTrue(abs(slot * 1_000_000L / FPS - mapped) <= 25_001)
                    held += slot - last - 1
                    last = slot
                }
            }
            assertTrue(abs(dropped + held - abs(3600.0 * FPS * ppm / 1_000_000L)) <= 1.0)
            assertTrue(if (ppm < 0) held == 0L else dropped == 0)
        }
    }

    @Test fun slowAndFastSourcesRetainTheirOwnCadence() {
        val slow = VideoSchedule()
        assertEquals(listOf(0L, 2L, 4L, 6L), (0..3).map { slow.choose(it * 1_000_000L / 15) })
        val fast = VideoSchedule()
        val slots = (0 until 600).map { fast.choose(it * 1_000_000L / 60) }.filter { it >= 0 }
        assertTrue(slots.size in 300..301)
        assertTrue(slots.zipWithNext().all { (a, b) -> b == a + 1 })
        assertEquals(600L, fast.choose(20_000_000L))
    }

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

    @Test fun packedPcmMatchesIndependentChannelInterpolation() {
        val expected = java.nio.ByteBuffer.allocate(4).order(java.nio.ByteOrder.LITTLE_ENDIAN)
        val actual = java.nio.ByteBuffer.allocate(4).order(java.nio.ByteOrder.LITTLE_ENDIAN)
        val values = intArrayOf(-32768, 32767, 0, -1, 1, 12345, -12345)
        for (rate in listOf(8000, 16000, 44100, 48000, 96000)) {
            val clock = SampleClock()
            var previousLeft = 0
            var previousRight = 0
            for (error in listOf(-15000L, 0L, 120L, 15000L)) {
                clock.prepare(rate, error)
                repeat(1024) { n ->
                    val left = values[n % values.size]
                    val right = if (n % 8 < 4) left else values[(n + 2) % values.size]
                    clock.input()
                    while (clock.next()) {
                        val phase = clock.fractionNumerator
                        val divisor = clock.fractionDenominator
                        expected.clear()
                        expected.putShort((left + (previousLeft - left) * phase / divisor).toShort())
                        expected.putShort((right + (previousRight - right) * phase / divisor).toShort())
                        actual.clear()
                        clock.writeStereo(actual, left, right, previousLeft, previousRight)
                        assertEquals(4, actual.position())
                        assertArrayEquals(expected.array(), actual.array())
                    }
                    previousLeft = left
                    previousRight = right
                }
            }
        }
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
