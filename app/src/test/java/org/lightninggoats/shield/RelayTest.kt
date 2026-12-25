package org.lightninggoats.shield

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.nio.ByteBuffer
import java.util.Base64

class RelayTest {
    @Test fun onlyExplicitCapabilityEnablesUpdateBreak() {
        val hello = ByteArray(47) + "LG-SLATE-60/1".toByteArray() + ByteArray(100)
        assertTrue(SlateProtocol.offered(hello, 47))
        assertFalse(SlateProtocol.offered(hello, 46))
        assertFalse(SlateProtocol.offered(hello, hello.size))
        assertFalse(SlateProtocol.offered(ByteArray(1536), 47))
        assertEquals("lgEnd", SlateProtocol.finish(false))
        assertEquals("lgBreak", SlateProtocol.finish(true))
    }

    @Test fun overflowRequiresFreshIdrAndRejectsLateAudio() {
        val gate = RelayRecovery()
        fun frame(pts: Long, video: Boolean, key: Boolean, time: Long) =
            Packet(video, byteArrayOf(), pts, key, time)
        gate.discard(100)
        assertFalse(gate.accept(frame(1, true, true, 99)))
        assertFalse(gate.accept(frame(2, true, false, 101)))
        assertFalse(gate.accept(frame(3, false, true, 102)))
        assertTrue(gate.accept(frame(4, true, true, 103)))
        assertFalse(gate.accept(frame(3, false, false, 104)))
        assertTrue(gate.accept(frame(5, false, false, 105)))
        assertTrue(gate.accept(frame(6, true, false, 106)))
        gate.discard(107)
        assertFalse(gate.accept(frame(7, true, false, 108)))
    }


    @Test fun relayQueueIsBoundedEvenWithSparseInput() {
        val queue = SendQueue(true)
        assertEquals(320, queue.limit)
        assertTrue(queue.offer(Packet(true, byteArrayOf(), 0, true, 0)))
        assertTrue(queue.offer(Packet(true, byteArrayOf(), 1, false, 4000000000L)))
        assertFalse(queue.offer(Packet(true, byteArrayOf(), 2, false, 4000000001L)))
    }

    @Test fun keyframeReserveUsesOnlySurplusTimeAndResetsOnPressureOrStall() {
        fun run(clear: Boolean, key: Boolean, stall: Boolean = false, gap: Long = 90_000_000L): Long {
            var now = 0L
            var blocked = false
            val sink = object : ByteArrayOutputStream() {
                override fun write(b: ByteArray, off: Int, len: Int) {
                    if (blocked) { now += 11_000_000; blocked = false }
                    super.write(b, off, len)
                }
            }
            val sender = RelayPacer(sink, 4000, { now }, { now += it })
            repeat(3) {
                sender.beginFrame(true, true, false)
                sender.write(ByteArray(100))
                sender.endFrame()
                now += gap
            }
            blocked = stall
            sender.beginFrame(true, clear, key)
            val input = ByteArray(300000) { it.toByte() }
            sender.write(input)
            sender.endFrame()
            assertArrayEquals(input, sink.toByteArray().copyOfRange(300, 300300))
            val saved = sender.savedNs
            sender.beginFrame(true, true, true)
            sender.write(input)
            sender.endFrame()
            if (key || !clear) assertEquals(0L, sender.savedNs)
            return saved
        }
        assertEquals(32768L * 2000, run(true, true))
        assertEquals(0L, run(false, true))
        assertEquals(0L, run(true, false))
        assertEquals(0L, run(true, true, stall = true))
        assertEquals(0L, run(true, true, gap = 101_000_000))
        assertEquals(0L, run(true, true, gap = 2_000_000))
    }

    @Test fun keyframeAccelerationDoesNotIncreaseTheInitialBurst() {
        fun schedule(enabled: Boolean): List<Long> {
            val times = mutableListOf<Long>()
            var now = 0L
            val output = object : ByteArrayOutputStream() {
                override fun write(data: ByteArray, off: Int, len: Int) {
                    times.add(now)
                }
            }
            val pacer = RelayPacer(output, 4000, { now }, { now += it })
            repeat(3) {
                pacer.beginFrame(true, enabled, false)
                pacer.write(ByteArray(100))
                pacer.endFrame()
                now += 90_000_000
            }
            times.clear()
            pacer.beginFrame(true, enabled, true)
            pacer.write(ByteArray(2360 * 130))
            pacer.endFrame()
            return times
        }
        val normal = schedule(false)
        val faster = schedule(true)
        assertEquals(normal.size, faster.size)
        assertEquals(normal.count { it == normal.first() }, faster.count { it == faster.first() })
        for (i in 1 until normal.size) {
            assertTrue((faster[i] - faster[i - 1]) * 5 >= (normal[i] - normal[i - 1]) * 4)
        }
        assertEquals(32768L * 2000, normal.last() - faster.last())
    }

    @Test fun relayPacingPreservesBytesAndDoesNotBankIdleTime() {
        val output = ByteArrayOutputStream()
        var now = 0L
        val waits = mutableListOf<Long>()
        val pacer = RelayPacer(output, 4000, { now }, { waits.add(it); now += it })
        val source = ByteArray(4722) { it.toByte() }
        pacer.write(source, 1, 4721)
        assertEquals(listOf(4720000L, 4720000L), waits)
        now += 3000000000L
        pacer.write(source, 0, 2361)
        assertEquals(listOf(4720000L, 4720000L, 4720000L), waits)
        assertArrayEquals(source.copyOfRange(1, 4722) + source.copyOf(2361), output.toByteArray())
    }

    @Test fun healthyIdleCreditIsCappedAndCannotBeSpentTwice() {
        val output = ByteArrayOutputStream()
        var now = 0L
        val pacer = RelayPacer(output, 4000, { now }, { now += it })
        fun frame(bytes: Int, healthy: Boolean = true): Long {
            val start = now
            pacer.beginFrame(healthy)
            pacer.write(ByteArray(bytes))
            pacer.endFrame()
            return now - start
        }
        assertEquals(4_720_000L, frame(4720))
        now += 90_000_000
        // 16 chunks, the last one starts after 15 chunks less 32 KiB credit.
        assertEquals((15 * 2360 - 32768) * 2000L, frame(16 * 2360))
        assertEquals(9_440_000L, frame(4720))
        now += 90_000_000
        assertEquals(4_720_000L, frame(4720, false))
        now += 90_000_000
        assertEquals(4_720_000L, frame(4720))
        now += 101_000_000
        assertEquals(4_720_000L, frame(4720))
        assertEquals(16 * 2360 + 5 * 4720, output.size())
    }

    @Test fun combineOnlyWritesDueAtTheSameInstant() {
        for (kbps in listOf(1955, 3680, 4830, 5980, 8050)) {
            fun send(split: Boolean): Pair<List<Long>, Int> {
                var now = 0L
                val schedule = mutableListOf<Long>()
                var calls = 0
                val output = object : ByteArrayOutputStream() {
                    override fun write(data: ByteArray, off: Int, len: Int) {
                        assertTrue(len <= 9440)
                        repeat(len) { schedule.add(now) }
                        calls++
                        super.write(data, off, len)
                    }
                }
                val expected = ByteArrayOutputStream()
                val pacer = RelayPacer(output, kbps, { now }, { now += it })
                val bytes = ByteArray(90000) { it.toByte() }
                fun frame(size: Int, healthy: Boolean) {
                    pacer.beginFrame(healthy)
                    expected.write(bytes, 7, size)
                    val stride = if (split) 2360 else size
                    for (i in 0 until size step stride) pacer.write(bytes, 7 + i, minOf(stride, size - i))
                    pacer.endFrame()
                }
                frame(200, true)
                now += 90_000_000
                frame(55001, true)
                frame(6401, true)
                now += 40_000_000
                frame(8123, false)
                now += 45_000_000
                frame(5151, true)
                now += 20_000_000
                frame(5903, true)
                assertArrayEquals(expected.toByteArray(), output.toByteArray())
                return schedule to calls
            }
            val baseline = send(true)
            val combined = send(false)
            assertEquals(baseline.first, combined.first)
            assertTrue(combined.second < baseline.second)
        }
    }

    @Test fun blockedSinkDiscardsCreditAcrossFrames() {
        var now = 0L
        var block = false
        val output = object : ByteArrayOutputStream() {
            override fun write(data: ByteArray, off: Int, len: Int) {
                if (block) { now += 20_000_000; block = false }
                super.write(data, off, len)
            }
        }
        val pacer = RelayPacer(output, 4000, { now }, { now += it })
        pacer.beginFrame(true)
        pacer.write(ByteArray(2360))
        pacer.endFrame()
        now += 90_000_000
        block = true
        pacer.beginFrame(true)
        pacer.write(ByteArray(7080))
        pacer.endFrame()
        assertEquals(114_720_000L, now)
        now += 90_000_000
        pacer.beginFrame(true)
        pacer.write(ByteArray(4720))
        assertEquals(209_440_000L, now)
    }

    @Test fun monitoringRetriesPartialWritesAndNeverReusesTheEncodersPcmBuffer() {
        val block = MonitorBlock()
        val original = ByteArray(4096) { it.toByte() }
        val encoder = original.clone()
        block.load(encoder, 123456L)
        encoder.fill(0)
        val played = ByteArrayOutputStream()
        for (size in listOf(132, 0, 0, 620, 2048, 1296)) {
            played.write(block.pcm, block.offset, size)
            block.advance(size)
        }
        assertEquals(0, block.remaining)
        assertArrayEquals(original, played.toByteArray())
        assertThrows(IllegalArgumentException::class.java) { block.advance(4) }
        block.load(encoder, 223456L)
        assertEquals(0, block.offset)
        assertEquals(223456L, block.ptsUs)
        assertThrows(IllegalArgumentException::class.java) { block.advance(-4) }
        assertThrows(IllegalArgumentException::class.java) { block.advance(3) }
    }

    private fun certificate(address: String): String {
        // Throwaway, one-day test identity. The private part never touches disk.
        val proc = ProcessBuilder("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
            "ec_paramgen_curve:P-256", "-nodes", "-days", "1", "-subj", "/CN=Fixture",
            "-addext", "subjectAltName=IP:$address", "-addext", "basicConstraints=critical,CA:FALSE",
            "-keyout", "/dev/null", "-outform", "DER").redirectError(java.io.File("/dev/null")).start()
        val der = proc.inputStream.readBytes()
        assertEquals(0, proc.waitFor())
        return Base64.getEncoder().encodeToString(der)
    }

    private fun profile(ip: String = "127.0.0.1", via: String = ip): JSONObject = JSONObject()
        .put("version", 1).put("address", ip).put("via", via).put("port", RELAY_PORT).put("cert", certificate(ip))

    private fun plan(profile: JSONObject, lab: Boolean, flags: Int = 3, seconds: Int = 120) =
        RelayPlan(RelayGrant(RelayIdentity(profile, lab), "f".repeat(64)),
            ByteArray(17).apply { this[0] = flags.toByte() }, seconds)

    @Test fun directRoutePreservesThePinnedPairingAndScopesTheVpn() {
        val original = RelayIdentity(profile("10.0.0.4", "10.0.0.2"), false)
        val direct = original.direct { error("no network in unit test") }
        assertEquals(original.fingerprint, direct.fingerprint)
        assertEquals(original.server, direct.via)
        assertEquals(original.via, RelayIdentity(direct.json(), false).via)
        assertThrows(IllegalArgumentException::class.java) { RelayIdentity(profile(), true).direct {} }
        assertTrue(mediaRoute(original.server, original.server, 32))
        assertFalse(mediaRoute(original.server, original.server, 24))
        assertFalse(mediaRoute(original.server, original.via, 32))
        assertFalse(mediaRoute(original.server, java.net.InetAddress.getByName("0.0.0.0"), 0))
    }

    @Test fun confirmationRequiresFreshProductionGrantForThisCamera() {
        val camera = LabConfig(JSONObject().put("fixture", false).put("source", "10.0.0.3")
            .put("user", "fixture").put("password", "test").put("overlay", "http://10.0.0.2:8000/overlay.html"))
        val session = plan(profile("10.0.0.4", "10.0.0.2"), false, 7)
        val confirmed = LabConfig.confirmed(camera, session)
        assertTrue(confirmed.broadcast && confirmed.publish && confirmed.preview)
        assertEquals(RELAY_PORT, confirmed.sinkPort)
        assertEquals("10.0.0.2", confirmed.sink.hostAddress)
        assertTrue(session.notes)
        assertFalse(session.plaintext)
        val preview = StationProfile.preview(StationProfile.serialize(confirmed))
        assertFalse(preview.broadcast || preview.publish)
        assertEquals(VideoRate.AUTO, preview.videoRate)
        assertEquals(VideoRate.DEFAULT, VideoRate.saved(-1))
        assertEquals(listOf(0, 1, 1500, 2000, 2500, 3000, 4000, 5000, 6800), VideoRate.values().map { it.id })
        for (rate in VideoRate.values()) {
            val saved = StationProfile.preview(StationProfile.serialize(camera), VideoRate.saved(rate.id))
            val fresh = plan(profile("10.0.0.4", "10.0.0.2"), false, 7)
            assertEquals(rate, LabConfig.confirmed(saved, fresh).videoRate)
        }
        val restored = RelayGrant.restore(session.grant.sealedInput())
        assertEquals(session.grant.identity.fingerprint, restored.identity.fingerprint)
        assertThrows(IllegalArgumentException::class.java) { LabConfig.diagnostic(JSONObject(), session) }
        assertThrows(IllegalArgumentException::class.java) { LabConfig.confirmed(camera, plan(profile(), true)) }
        assertThrows(IllegalArgumentException::class.java) { LabConfig.confirmed(confirmed, session) }
    }

    @Test fun openEndedOffersRequireThePairedStationAndFreshConfirmation() {
        val site = profile("10.0.0.4", "10.0.0.2")
        for (flags in listOf(7, 15)) {
            val session = plan(site, false, flags, -1)
            assertTrue(session.openEnded && session.current)
            val camera = LabConfig(JSONObject().put("fixture", false).put("source", "10.0.0.3")
                .put("user", "fixture").put("password", "test").put("overlay", "http://10.0.0.2:8000/overlay.html"))
            assertTrue(LabConfig.confirmed(camera, session).broadcast)
            assertThrows(IllegalArgumentException::class.java) { LabConfig.confirmed(camera, session) }
        }
        assertThrows(IllegalArgumentException::class.java) { plan(profile(), true, 3, -1) }
        assertThrows(IllegalArgumentException::class.java) { plan(site, false, 7, 0) }
        assertThrows(IllegalArgumentException::class.java) { plan(site, false, 3, -1) }
        assertThrows(IllegalArgumentException::class.java) { LabConfig(JSONObject().put("limit", -1)) }
    }

    @Test fun strictIdentityAndGrantBounds() {
        val local = profile()
        val site = profile("10.0.0.4", "10.0.0.2")
        for (input in listOf(local, profile("10.0.0.3"), JSONObject(site.toString()).put("port", 1935),
                JSONObject(site.toString()).put("provider", "fake"), JSONObject(site.toString()).put("via","8.8.8.8"),
                JSONObject(site.toString()).put("address", "10.0.0.6"),
                JSONObject(site.toString()).put("version", "1")))
            assertThrows(IllegalArgumentException::class.java) { RelayIdentity(input, false) }
        assertThrows(IllegalArgumentException::class.java) { RelayIdentity(site, true) }
        assertThrows(IllegalArgumentException::class.java) { RelayGrant(RelayIdentity(local, true), "simulated") }
        assertThrows(IllegalArgumentException::class.java) { plan(local, true, 7) }
        assertThrows(IllegalArgumentException::class.java) { plan(local, true, seconds = 601) }
        assertThrows(IllegalArgumentException::class.java) { plan(site, false, seconds = 5) }
    }

    @Test fun diagnosticRouteCanNeverBeArmedOrSaved() {
        val session = plan(profile(), true)
        val raw = JSONObject().put("relayTest", true).put("encode", true).put("limit", 20)
        assertThrows(IllegalArgumentException::class.java) { LabConfig(raw) }
        val diagnostic = LabConfig.diagnostic(raw, session)
        assertTrue(diagnostic.publish && !diagnostic.broadcast && diagnostic.sink.isLoopbackAddress)
        assertThrows(IllegalStateException::class.java) { session.grant.sealedInput() }
        for (bad in listOf("route", "sinkPort", "sink", "localMux", "nsec", "token", "broadcast", "relay", "videoKbps"))
            assertThrows(IllegalArgumentException::class.java) {
                LabConfig.diagnostic(JSONObject(raw.toString()).put(bad, "x"), session)
            }
    }

    @Test fun startingFromPreviewNeedsAFreshGrantForTheSameTestReceiver() {
        val initial = plan(profile(), true)
        val settings = JSONObject().put("relayTest", true).put("encode", false).put("limit", 150)
        val preview = LabConfig.diagnostic(settings, initial, VideoRate.HIGH)
        assertFalse(preview.publish || preview.broadcast || preview.encode)
        assertThrows(IllegalArgumentException::class.java) { preview.rechecked(initial) }
        assertThrows(IllegalArgumentException::class.java) { preview.rechecked(plan(profile(), true)) }
        val fresh = RelayPlan(initial.grant, ByteArray(17).apply { this[0] = 3 }, 90)
        val active = preview.rechecked(fresh)
        assertEquals(6800, active.videoRate.kbps)
        assertTrue(active.publish && active.preview && active.sink.isLoopbackAddress)
        assertFalse(active.broadcast || preview.encode || settings.getBoolean("encode"))
        assertThrows(IllegalArgumentException::class.java) { preview.rechecked(fresh) }
    }

    @Test fun routeFlagsRequireAtLeastOneDestinationAndNotesRequireBoth() {
        for (flags in 0..255) {
            if (flags in setOf(1, 2, 3, 7, 10, 11, 15)) {
                assertEquals(flags and 1 != 0, RelayPlan.routeDescription(flags).contains("YouTube"))
                assertEquals(flags and 2 != 0, RelayPlan.routeDescription(flags).contains("zap.stream"))
            } else assertThrows(IllegalArgumentException::class.java) { RelayPlan.routeDescription(flags) }
        }
    }

    @Test fun diagnosticsUseLiveCountersAndPreserveOperatorLabels() {
        val stats = Stats()
        stats.put("startedNs", System.nanoTime() + 1_000_000_000L)
        stats.put("adaptive", true)
        stats.put("targetVideoKbps", 4000)
        for (name in listOf("source", "rendered", "swaps")) stats.increment(name, 30)
        stats.increment("overlayLatches", 29)
        stats.increment("overlayRepeats")
        stats.increment("sentVideoBytes", 500000)
        assertEquals("Session  1 s    •    FPS    Camera 30.0    Program 30.0    HTML 29.0    TV 30.0\n" +
            "Missed 0    Repeated 0    HTML repeats 1    Video 4000 kb/s   •   Target 4000 kb/s",
            stats.diagnostics())
        stats.put("rateRejected", true)
        assertTrue(stats.diagnostics().endsWith("Auto unavailable"))
    }

    @Test fun countersStayConsistentAcrossSnapshotsAndConcurrentWriters() {
        val stats = Stats()
        stats.put("sentVideoBytes", 4_000_000_000L)
        stats.increment("sentVideoBytes", 1000)
        stats.increment("rendered")
        val first = stats.snapshot()
        val workers = List(4) {
            kotlin.concurrent.thread {
                repeat(1000) {
                    stats.increment("rendered")
                    stats.increment("sentVideoBytes", 2500)
                }
            }
        }
        workers.forEach { it.join() }
        assertEquals(1L, first.getLong("rendered"))
        assertEquals(4_000_001_000L, first.getLong("sentVideoBytes"))
        assertEquals(4001L, stats.snapshot().getLong("rendered"))
        assertTrue(stats.mediaCounters().contains("sentVideoBytes=4010001000 "))
        assertTrue(stats.label().contains("Program 4001 "))
        stats.put("rendered", 3)
        stats.increment("rendered")
        stats.maximum("rendered", 2)
        assertEquals(4L, stats.snapshot().getLong("rendered"))
        stats.maximum("rendered", 5)
        assertEquals(5L, stats.snapshot().getLong("rendered"))
    }

    @Test fun traceStringsAreOnlyBuiltForLabDiagnostics() {
        var calls = 0
        Stats().trace { calls++; "trace" }
        assertEquals(if (BuildConfig.DEBUG) 1 else 0, calls)
    }

    @Test fun encodedSlicesRetainOnlyLiveBytesAndPreserveMuxOwnership() {
        val payload = MediaPayload()
        fun packed(packet: Packet): ByteArray {
            payload.encode(packet)
            return payload.toByteArray()
        }
        val video = EncodedBuffers(true)
        val first = video.copy(ByteBuffer.wrap(ByteArray(400) { 1 }), 0, true)
        val storage = first.bytes
        first.recycle()
        first.recycle()
        assertThrows(IllegalStateException::class.java) { first.bytes }
        val nal = byteArrayOf(0x41, 32, 0, 0)
        for (data in listOf(START_CODE + nal, nal, byteArrayOf(0, 0, 0, 4) + nal)) {
            val src = ByteBuffer.allocateDirect(80)
            src.position(3)
            src.put(data)
            src.flip()
            src.position(3)
            val item = video.copy(src, 920L, false)
            assertSame(storage, item.bytes)
            assertEquals(data.size, item.size)
            assertEquals(0, src.remaining())
            assertArrayEquals(packed(Packet(true, data, 920L, false)), packed(item))
            item.recycle()
        }
        val audio = EncodedBuffers(false)
        audio.copy(ByteBuffer.wrap(ByteArray(700) { 34 }), 0, false).recycle()
        val sample = audio.copy(ByteBuffer.wrap(nal), 1, false)
        assertArrayEquals(byteArrayOf(-81, 1) + nal, packed(sample))
        val mux = Packet(true, nal, 0, false)
        mux.recycle()
        assertSame(nal, mux.bytes)
    }

    @Test fun delayedSenderNeverOverwritesQueuedFramesOrSendsStaleTail() {
        val buffers = EncodedBuffers(true)
        val payload = MediaPayload()
        val queue = java.util.concurrent.ArrayBlockingQueue<Packet>(48)
        val worker = java.util.concurrent.Executors.newSingleThreadExecutor()
        try {
            val sender = worker.submit {
                repeat(1500) { i ->
                    val packet = queue.take()
                    assertEquals(i.toLong(), packet.ptsUs)
                    payload.encode(packet)
                    packet.recycle()
                    val n = 2 + i % 150
                    assertEquals(9 + n, payload.size())
                    assertEquals(n, ByteBuffer.wrap(payload.storage).getInt(5))
                    assertEquals(0x41.toByte(), payload.storage[9])
                    for (j in 10 until payload.size()) assertEquals(i.toByte(), payload.storage[j])
                }
            }
            val src = ByteBuffer.allocateDirect(256)
            repeat(1500) { i ->
                src.clear()
                src.put(0x41.toByte())
                repeat(1 + i % 150) { src.put(i.toByte()) }
                src.flip()
                check(queue.offer(buffers.copy(src, i.toLong(), false), 5, java.util.concurrent.TimeUnit.SECONDS))
            }
            sender.get(5, java.util.concurrent.TimeUnit.SECONDS)
        } finally {
            worker.shutdownNow()
        }
        val large = ByteBuffer.allocate(524289)
        val standalone = buffers.copy(large, 0, true)
        standalone.recycle()
        assertEquals(524289, standalone.bytes.size)
    }

    @Test fun reusedMediaStorageSendsOnlyCurrentFrameAcrossChunkBoundaries() {
        val payload = MediaPayload()
        val big = ByteArray(300000) { 0x65 }
        val small = byteArrayOf(0x41, 0, 0, 3, 1)
        val prefix = byteArrayOf(0, 0, 0, 1)
        val idr = prefix + byteArrayOf(0x67, 1) + prefix + byteArrayOf(0x68, 1) +
            prefix + byteArrayOf(9, 1) + prefix + big + byteArrayOf(0, 0, 1) + small
        fun length(bytes: ByteArray) = ByteBuffer.allocate(4).putInt(bytes.size).array() + bytes
        fun checkWire(packet: Packet, expected: ByteArray) {
            payload.encode(packet)
            fun wire(bytes: ByteArray, count: Int): ByteArray {
                val out = ByteArrayOutputStream()
                RtmpChunks().write(out, if (packet.video) 6 else 4,
                    if (packet.video) 9 else 8, 1, 43_200_000, bytes, 4096, count)
                return out.toByteArray()
            }
            assertArrayEquals(wire(expected, expected.size), wire(payload.storage, payload.size()))
        }
        checkWire(Packet(true, idr, 0, true), byteArrayOf(0x17, 1, 0, 0, 0) + length(big) + length(small))
        val storage = payload.storage
        checkWire(Packet(false, small, 0, false), byteArrayOf(-81, 1) + small)
        for (input in listOf(small, length(small), prefix + small)) {
            checkWire(Packet(true, input, 0, false), byteArrayOf(0x27, 1, 0, 0, 0) + length(small))
        }
        assertSame(storage, payload.storage)
        assertThrows(IllegalArgumentException::class.java) {
            payload.encode(Packet(true, byteArrayOf(0, 0, 0, 5, 1), 0, false))
        }
        assertThrows(IllegalArgumentException::class.java) {
            RtmpChunks().write(ByteArrayOutputStream(), 6, 9, 1, 0, small, 4096, small.size + 1)
        }
    }

    @Test fun batchedHeadersMatchFieldByFieldAcrossMessageTypes() {
        val chunks = RtmpChunks()
        val actual = ByteArrayOutputStream()
        val expected = ByteArrayOutputStream()
        val ref = DataOutputStream(expected)
        val data = ByteArray(65537) { it.toByte() }
        for (chunk in listOf(64, 128, 4096, 65536)) {
            for (size in listOf(1, chunk - 1, chunk, chunk + 1, data.size)) {
                for (kind in listOf(1, 20, 8, 9)) {
                    val channel = when (kind) { 1 -> 2; 20 -> 3; 8 -> 4; else -> 6 }
                    val stream = if (channel < 4) 0 else 0x12345678
                    val time = if (kind == 8) Int.MAX_VALUE else 0x123456
                    chunks.write(actual, channel, kind, stream, time, data, chunk, size)
                    ref.writeByte(channel)
                    for (field in listOf(minOf(time, 0xffffff), size)) {
                        ref.writeByte(field shr 16)
                        ref.writeShort(field)
                    }
                    ref.writeByte(kind)
                    repeat(4) { ref.writeByte(stream ushr (8 * it)) }
                    for (offset in 0 until size step chunk) {
                        if (offset > 0) ref.writeByte(192 or channel)
                        if (time >= 0xffffff) ref.writeInt(time)
                        ref.write(data, offset, minOf(chunk, size - offset))
                    }
                }
            }
        }
        assertArrayEquals(expected.toByteArray(), actual.toByteArray())
    }

    @Test fun extendedTimestampsAreRepeatedOnEachContinuationForLongRuns() {
        val chunks = RtmpChunks()
        for (stamp in listOf(0, 0xfffffe, 0xffffff, 0x1000000, 43_200_000, 64_800_000, 1)) {
            val data = ByteArray(9000) { it.toByte() }
            val out = ByteArrayOutputStream()
            chunks.write(out, 6, 9, 1, stamp, data, 4096)
            val reader = ByteBuffer.wrap(out.toByteArray())
            assertEquals(0x06000000 + minOf(stamp, 0xffffff), reader.int)
            assertEquals(9000 * 256 + 9, reader.int)
            assertEquals(0x01000000, reader.int)
            for (at in data.indices step 4096) {
                if (at > 0) assertEquals(0xc6.toByte(), reader.get())
                if (stamp >= 0xffffff) assertEquals(stamp, reader.int)
                val amount = minOf(4096, data.size - at)
                val part = ByteArray(amount)
                reader.get(part)
                assertArrayEquals(data.copyOfRange(at, at + amount), part)
            }
            assertFalse(reader.hasRemaining())
        }
    }
}
