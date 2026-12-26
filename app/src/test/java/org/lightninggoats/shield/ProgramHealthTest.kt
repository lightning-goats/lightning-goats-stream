package org.lightninggoats.shield

import org.junit.Assert.*
import org.junit.Test

class ProgramHealthTest {
    @Test fun changedAvcHeaderPrecedesTheNewEncoderIdr() {
        val media = MediaPayload()
        val header = ByteArray(11) + byteArrayOf(0, 2, 103, 77, 1, 0, 2, 104, 5)
        media.encode(Packet(true, byteArrayOf(0, 0, 0, 1, 101, 7), 42, true), header)
        assertArrayEquals(byteArrayOf(23, 1, 0, 0, 0, 0, 0, 0, 2, 103, 77,
            0, 0, 0, 2, 104, 5, 0, 0, 0, 2, 101, 7), media.toByteArray())
    }

    @Test fun frozenDecoderGetsFreshGraceOnEachConnection() {
        assertFalse(CameraRecovery.frozen(0, second, 10 * second))
        assertFalse(CameraRecovery.frozen(8 * second, second, 10 * second))
        assertTrue(CameraRecovery.frozen(second, 6 * second, 10 * second))
        assertFalse(CameraRecovery.frozen(second, 7 * second, 10 * second))
    }

    @Test fun scopedStopsRequireFullNegotiationAndNeverRetryDeniedCredentials() {
        val hello = "LG-SLATE-60/1LG-STATS/1LG-OUTAGE-300/1LG-STOP/1".toByteArray()
        assertTrue(SlateProtocol.scoped(hello, 0))
        assertFalse(SlateProtocol.scoped(hello.copyOf(hello.size - 1), 0))
        val id = ByteArray(16) { it.toByte() }
        assertArrayEquals(byteArrayOf(2, 0, 8) + "lgCancel".toByteArray() + id, SlateProtocol.request(id, true))
        assertFalse(SignalRecovery.retryRelay(true, 1, RelayDenied()))
    }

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

    @Test fun ordinaryLossDoesNotPauseAnOpenBroadcast() {
        val tls = javax.net.ssl.SSLHandshakeException("transport interrupted")
        for (n in listOf(1, 9, 10, 11, 2500)) {
            for (e in listOf(java.net.SocketException(), java.io.EOFException(), tls,
                java.net.SocketTimeoutException())) assertTrue(SignalRecovery.retryRelay(true, n, e))
        }
        assertFalse(SignalRecovery.retryRelay(false, 10, java.net.SocketException()))
        assertFalse(SignalRecovery.retryRelay(false, 1, tls))
        assertFalse(SignalRecovery.retryRelay(true, 10, IllegalStateException()))
        tls.initCause(java.security.cert.CertificateException())
        for (e in listOf(tls, RelayPinMismatch(), RelaySessionChanged(),
            javax.net.ssl.SSLPeerUnverifiedException("invalid"), java.security.cert.CertificateExpiredException()))
            assertFalse(SignalRecovery.retryRelay(true, 1, e))
    }

    @Test fun extendedGraceRequiresBothPeers() {
        val old = "LG-SLATE-60/1LG-STATS/1".toByteArray()
        assertEquals("lgContinue", SlateProtocol.enable(old, 0))
        assertEquals("lgRecover", SlateProtocol.enable(old + "LG-OUTAGE-300/1".toByteArray(), 0))
    }

    @Test fun cameraHoldDoesNotChangeOverlayHealth() {
        val stats = Stats()
        stats.put("scene", "html")
        stats.put("cameraHeld", true)
        stats.put("overlaySynchronized", true)
        assertTrue(stats.label().contains("HTML connected"))
        stats.put("overlaySynchronized", false)
        assertTrue(stats.label().contains("Waiting for HTML"))
    }

    @Test fun reconnectScreenWaitsForFifteenSecondsOfContinuousLoss() {
        val c = CameraContinuity()
        c.frame(second, true, true, 10, true, true)
        assertEquals(CameraContinuity.Mode.HOLD, c.frame(second + 1, false, false, 10, true, true))
        assertEquals(CameraContinuity.Mode.HOLD, c.frame(16 * second - 1, true, true, 10, true, true))
        assertEquals(CameraContinuity.Mode.SLATE, c.frame(16 * second, true, false, 10, true, true))
        assertEquals(CameraContinuity.Mode.LIVE, c.frame(17 * second, true, true, 11, true, true))
        assertEquals(CameraContinuity.Mode.HOLD, c.frame(30 * second, false, false, 11, true, true))
        assertEquals(CameraContinuity.Mode.LIVE, c.frame(32 * second, true, true, 12, true, true))
    }

    @Test fun briefCameraGapsNeverAccumulateIntoASlate() {
        val c = CameraContinuity()
        repeat(10) {
            val start = (1 + it * 4) * second
            val stamp = it.toLong()
            assertEquals(CameraContinuity.Mode.LIVE, c.frame(start, true, true, stamp, true, true))
            assertEquals(CameraContinuity.Mode.HOLD, c.frame(start + 3 * second, true, false, stamp, true, true))
        }
    }

    @Test fun longCameraGapRequiresFreshImageAndStillHasNightCutoff() {
        val c = CameraContinuity()
        c.frame(second, true, true, 1, true, true)
        assertEquals(CameraContinuity.Mode.SLATE, c.frame(90*second, false, false, 1, true, true))
        assertEquals(CameraContinuity.Mode.SLATE, c.frame(95*second, true, true, 1, true, true))
        assertEquals(CameraContinuity.Mode.LIVE, c.frame(96*second, true, true, 2, true, true))
        assertEquals(CameraContinuity.Mode.STOP, c.frame(277*second, false, false, 2, true, true))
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
