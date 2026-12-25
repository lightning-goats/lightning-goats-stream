package org.lightninggoats.shield

import org.junit.Assert.*
import org.junit.Test

class ProgramHealthTest {
    @Test fun displayWakeHonorsManualDetachAndActivityLifecycle() {
        assertTrue(previewWanted(true, true, false))
        assertFalse(previewWanted(true, false, false))
        assertFalse(previewWanted(true, true, true))
        assertFalse(previewWanted(false, true, false))
    }

    @Test fun watchdogWaitsForEstablishedCameraAndPreservesBackoff() {
        assertFalse(CameraRecovery.stalled(0, 10 * second))
        assertFalse(CameraRecovery.stalled(second, 3 * second - 1))
        assertTrue(CameraRecovery.stalled(second, 3 * second))
        assertEquals(200000000L, CameraRecovery.retryNs(1, true))
        assertEquals(800000000L, CameraRecovery.retryNs(1, false))
        assertEquals(1600000000L, CameraRecovery.retryNs(2, false))
        assertEquals(4000000000L, CameraRecovery.retryNs(5, false))
    }

    @Test fun privateReportRequiresCapabilityAndContainsOnlyFixedCounters() {
        val old = "LG-SLATE-60/1".toByteArray()
        assertFalse(SlateProtocol.historyOffered(old, 0))
        assertTrue(SlateProtocol.historyOffered(old + "LG-STATS/1".toByteArray(), 0))
        val stats = Stats()
        stats.videoTarget(5000)
        stats.put("ignored", "never transmitted")
        val packet = SlateProtocol.report(stats)
        assertEquals(54, packet.size)
        assertEquals(5000, java.nio.ByteBuffer.wrap(packet, 10, 4).int)
        assertTrue(packet.drop(14).all { it == 0.toByte() })
    }

    @Test fun queueDiscardCountsVideoOnly() {
        val queue = SendQueue(true)
        val stats = Stats()
        for (video in listOf(true, false, true)) {
            assertTrue(queue.offer(Packet(video, ByteArray(12), 1, false)))
        }
        queue.clear(stats)
        queue.clear(stats)
        assertEquals(0, queue.size)
        assertEquals(2, stats.performance()[6])
    }

    private val second = 1_000_000_000L

    @Test fun invalidPageHidesImmediatelyAndRecoversOnlyAfterPaint() {
        val page = PageHealth()
        page.open(second)
        val now = 7200 * second
        page.report(true, now)
        assertTrue(page.visible(now, now))
        page.report(true, now + 1)
        assertTrue(page.visible(now + 2, now))
        page.report(false, now + 3)
        assertFalse(page.visible(now + 4, now))
        assertFalse(page.expired(now + second))
        page.report(true, now + 5)
        assertFalse(page.visible(now + 6, now + 4))
        assertTrue(page.visible(now + 6, now + 6))
        assertFalse(page.visible(now + 2 * second + 6, now + 6))
        assertFalse(page.visible(now + 4 * second + 6, now + 4 * second))
        page.report(false, now + 29 * second)
        assertTrue(page.expired(now + 30 * second + 5))
    }

    @Test fun holdRequiresExistingImageAndRelayAndStopsAtDeadline() {
        val c = CameraContinuity()
        assertEquals(CameraContinuity.Mode.WAIT, c.frame(second, false, false, 0, true))
        assertEquals(CameraContinuity.Mode.LIVE, c.frame(second, true, true, 1, true))
        assertEquals(CameraContinuity.Mode.LIVE, c.frame(second + second / 2, true, false, 1, true))
        assertEquals(CameraContinuity.Mode.HOLD, c.frame(second * 2, true, true, 1, true))
        assertEquals(CameraContinuity.Mode.WAIT, c.frame(second * 3, false, false, 1, false))
        assertEquals(CameraContinuity.Mode.STOP, c.frame(second * 11 + 1, true, true, 2, true))
    }

    @Test fun handshakeDoesNotClearHoldBeforeNewImage() {
        val c = CameraContinuity()
        c.frame(second, true, true, 10, true)
        assertEquals(CameraContinuity.Mode.HOLD, c.frame(second + 1, false, false, 10, true))
        assertEquals(CameraContinuity.Mode.HOLD, c.frame(second + 2, true, true, 10, true))
        assertEquals(CameraContinuity.Mode.LIVE, c.frame(second + 3, true, true, 11, true))
    }

    @Test fun overlappingAacCannotMoveRelayClockBackward() {
        val c = AudioOrder()
        assertEquals(0, c.next(0))
        assertEquals(23, c.next(23220))
        assertEquals(-1, c.next(23400))
        assertEquals(-1, c.next(20000))
        assertEquals(6024, c.next(6023500))
    }

    @Test fun distinguishSilenceClippingAndTransportLoss() {
        val m = CameraMeter()
        var t = second
        fun measure(peak: Int, clipped: Int = 0): CameraMeter.Level {
            t += second / 2
            m.packet(t)
            m.pcm(t, 48000, 24000, peak, clipped)
            return m.status(t, second)
        }
        assertEquals(CameraMeter.Level.WAITING, m.status(t, t))
        repeat(9) { assertEquals(CameraMeter.Level.NORMAL, measure(0)) }
        assertEquals(CameraMeter.Level.QUIET, measure(8))
        assertEquals(CameraMeter.Level.NORMAL, measure(100))
        assertEquals(CameraMeter.Level.CLIPPING, measure(32768, 240))
        t += second * 2
        assertEquals(CameraMeter.Level.MISSING, m.status(t, second))
        m.packet(t)
        assertEquals(CameraMeter.Level.STALLED, m.status(t, second))
        assertEquals(CameraMeter.Level.NORMAL, measure(0))
    }

    @Test fun rateExcludesOldTargetAndGaps() {
        val w = VideoWindow()
        for (i in 1..9) assertNull(w.sample(second * i, 625000, 5000))
        for (i in 10..19) assertNull(w.sample(second * i, 500000, 4000))
        assertEquals(4000, w.sample(20 * second, 500000, 4000))
        for (i in 23..32) assertNull(w.sample(second * i, 490000, 4000))
        assertEquals(3920, w.sample(33 * second, 490000, 4000))
    }
}
