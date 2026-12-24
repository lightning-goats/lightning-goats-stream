package org.lightninggoats.shield

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.nio.ByteBuffer

class MediaTest {
    @Test fun transformSnapshotsFollowInPlaceChangesAndNewPrograms() {
        val camera = MatrixState()
        val page = MatrixState()
        val values = FloatArray(16)
        assertTrue(camera.changed(values))
        assertFalse(camera.changed(values.copyOf()))
        assertTrue(page.changed(values))
        for (i in values.indices) {
            values[i] = i + 0.5f
            assertTrue(camera.changed(values))
            assertFalse(camera.changed(values))
        }
        // Hidden page resumes after the producer has changed its transform.
        assertTrue(page.changed(values))
        assertFalse(page.changed(values))
        assertTrue(MatrixState().changed(values))
        values.fill(0f)
        assertTrue(camera.changed(values))
        assertTrue(page.changed(values))
    }

    @Test fun repeatedAudioPrerollDoesNotDiscardPartialPacketsForever() {
        val time = PcmTimeline()
        val clock = SampleClock()
        val stamps = mutableListOf<Long>()
        var skipped = 0
        var samples = 0
        for (n in -4 until 1640) {
            when (time.begin((n * 64_000L).coerceAtLeast(0))) {
                PcmTimeline.Action.SKIP -> { skipped++; continue }
                PcmTimeline.Action.RESTART -> fail("Startup overlap must not advance time")
                else -> Unit
            }
            clock.prepare(16_000, time.correctionUs)
            repeat(1024) {
                clock.input()
                while (clock.next()) {
                    time.advance()
                    if (++samples % 1024 == 0) stamps += time.packetStartUs()
                }
            }
        }
        assertEquals(3, skipped)
        assertTrue(stamps.size in 4518..4526)
        assertTrue(stamps.zipWithNext().all { (a, b) -> b - a in 23_219L..23_220L })
    }

    @Test fun genuineForwardAudioGapIsReportedAtTheNewTimestamp() {
        val time = PcmTimeline()
        assertEquals(PcmTimeline.Action.ACCEPT, time.begin(0))
        repeat(1500) { time.advance() }
        assertEquals(PcmTimeline.Action.RESTART, time.begin(240_000))
        repeat(1024) { time.advance() }
        assertEquals(240_000L, time.packetStartUs())
    }

    @Test fun sendQueueBoundsTimeAndCountIndependentlyOfPresentationTime() {
        val queue = SendQueue()
        fun sample(ns: Long) = Packet(true, byteArrayOf(1), 0L, false, ns)
        val first = sample(7L)
        assertTrue(queue.offer(first))
        assertTrue(queue.offer(sample(2_000_000_007L)))
        assertFalse(first.expired(2_000_000_007L))
        assertFalse(queue.offer(sample(2_000_000_008L)))
        assertTrue(queue.poll()!!.expired(2_000_000_008L))
        queue.clear()
        repeat(SendQueue.LIMIT) { assertTrue(queue.offer(sample(it.toLong()))) }
        assertEquals(SendQueue.LIMIT, queue.size)
        assertFalse(queue.offer(sample(500L)))
        queue.clear()
        assertTrue(queue.offer(sample(600L)))
    }

    private val sdp = """
        v=0
        m=audio 0 RTP/AVP 97
        a=rtpmap:97 MPEG4-GENERIC/16000/1
        a=fmtp:97 mode=AAC-hbr;config=1408;sizeLength=13;indexLength=3;indexDeltaLength=3
        a=control:sound
        m=video 0 RTP/AVP 96
        a=control:picture
        a=rtpmap:96 H264/90000
        a=fmtp:96 packetization-mode=1;sprop-parameter-sets=Z0IAHw==,aM4G4g==
    """.trimIndent()

    private fun packet(seq: Int, stamp: Int, vararg payload: Int, type: Int = 96, marker: Boolean = true): ByteArray =
        ByteBuffer.allocate(12 + payload.size).apply {
            put(0x80.toByte())
            put((type or if (marker) 128 else 0).toByte())
            putShort(seq.toShort())
            putInt(stamp)
            putInt(3)
            for (n in payload) put(n.toByte())
        }.array()

    private fun RtpReader.feed(data: ByteArray) = receive(data, data.size)

    @Test fun sdpDescribesSingleSessionWithMonoAac() {
        val (video, audio) = parseSdp(sdp.replace("\n", "\r\n"))
        assertTrue(video.video)
        assertEquals(90000, video.rate)
        assertEquals("picture", video.control)
        assertEquals(2, video.config.size)
        assertArrayEquals(START_CODE + byteArrayOf(0x67, 0x42, 0, 31), video.config.first())
        assertEquals(1, audio.channels)
        assertEquals(16000, audio.rate)
        assertArrayEquals(byteArrayOf(20, 8), audio.config.single())
    }

    @Test fun noAudioAndUnsupportedAudioAreDifferent() {
        val picture = "v=0\nm=video" + sdp.substringAfter("m=video")
        assertEquals(1, parseSdp(picture).size)
        assertThrows(IllegalArgumentException::class.java) { parseSdp(sdp.replace("MPEG4-GENERIC", "unknown")) }
        assertThrows(IllegalArgumentException::class.java) { parseSdp(sdp.replace("sizeLength=13", "sizeLength=6")) }
        val pcma = parseSdp(picture + "\nm=audio 0 RTP/AVP 8\na=control:mic").last()
        assertEquals("PCMA", pcma.codec)
        assertEquals(8000, pcma.rate)
    }

    @Test fun rtpSignedDeltaAcrossWrapAndNewEpoch() {
        val time = RtpTime(90000)
        assertEquals(200L, time.time(-3000, 200))
        assertEquals(33533L, time.time(0, 40000))
        assertEquals(66866L, time.time(3000, 100000))
        time.reset(Int.MAX_VALUE - 2999, 90_000L)
        assertEquals(123333L, time.time(Int.MIN_VALUE, 100000))
    }

    @Test fun timingDoesNotAccumulateRoundingError() {
        val timeline = Timeline()
        assertEquals(3600_000_000_000L, timeline.stamp(108000))
        for (slot in listOf(1L, 3L, 256L, 107999L, 108000L)) {
            assertEquals(slot, timeline.slot(timeline.stamp(slot) + 1))
        }
        val first = timeline.start()
        assertEquals(first, timeline.start())
    }

    @Test fun onlyAdbFixtureGetsAdditionalJitterBudget() {
        val loopback = LabConfig(JSONObject())
        val direct = LabConfig(JSONObject().put("source", "192.168.1.4").put("sink", "192.168.1.4"))
        val camera = LabConfig(JSONObject().put("fixture", false).put("source", "192.168.1.5"))
        assertEquals(360_000L, loopback.playoutLeadUs)
        assertEquals(200_000L, direct.playoutLeadUs)
        assertEquals(direct.playoutLeadUs, camera.playoutLeadUs)
        for (test in listOf(loopback, direct, camera)) {
            val t = Timeline(test.playoutLeadUs)
            assertEquals(0L, t.inputEpochUs())
            val before = System.nanoTime()
            val epoch = t.start()
            val after = System.nanoTime()
            assertTrue(epoch - test.playoutLeadUs * 1000 in before..after)
            assertTrue(t.inputEpochUs() >= 0L)
        }
    }

    @Test fun delayedDecoderKeepsItsFramesDuringPoolExhaustionAndReuse() {
        val units = ArrayDeque<AccessUnit>()
        val reader = RtpReader(parseSdp(sdp).first(), Timeline(), Stats()) { units.addLast(it) }
        reader.time.reset(0, 0)
        val dst = ByteBuffer.allocateDirect(64)
        fun consume(n: Int) {
            val unit = units.removeFirst()
            assertEquals(n * 1_000_000L / 30, unit.ptsUs)
            val want = START_CODE + byteArrayOf(0x65, n.toByte()) + ByteArray(n % 25) { 55 }
            assertEquals(want.size, unit.size)
            dst.clear()
            unit.copyTo(dst)
            assertEquals(want.size, dst.position())
            dst.flip()
            assertArrayEquals(want, ByteArray(dst.remaining()).also { dst.get(it) })
            unit.release()
            unit.release()
            assertThrows(IllegalStateException::class.java) { unit.copyTo(dst) }
        }
        repeat(100) { n ->
            reader.feed(packet(n, n * 3000, 0x65, n) + ByteArray(n % 25) { 55 })
            if (n % 10 == 9) for (i in n - 9..n) consume(i)
        }
    }

    @Test fun concurrentDecoderSeesOnlyItsOwnSequenceAndPayload() {
        val queue = java.util.concurrent.ArrayBlockingQueue<AccessUnit>(24)
        val reader = RtpReader(parseSdp(sdp).first(), Timeline(), Stats()) {
            check(queue.offer(it, 5, java.util.concurrent.TimeUnit.SECONDS))
        }
        reader.time.reset(0, 0)
        val worker = java.util.concurrent.Executors.newSingleThreadExecutor()
        try {
            val decoder = worker.submit {
                val dst = ByteBuffer.allocateDirect(1024)
                repeat(2000) { n ->
                    val unit = queue.take()
                    dst.clear()
                    unit.copyTo(dst)
                    unit.release()
                    dst.flip()
                    assertEquals(n * 1_000_000L / 30, unit.ptsUs)
                    assertEquals(1, dst.int)
                    assertEquals(0x65.toByte(), dst.get())
                    assertEquals(n, dst.int)
                    assertEquals(n % 997, dst.remaining())
                    while (dst.hasRemaining()) assertEquals(n.toByte(), dst.get())
                }
            }
            repeat(2000) { n ->
                val payload = ByteBuffer.allocate(4 + n % 997).putInt(n)
                while (payload.hasRemaining()) payload.put(n.toByte())
                reader.feed(packet(n, n * 3000, 0x65) + payload.array())
            }
            decoder.get(5, java.util.concurrent.TimeUnit.SECONDS)
        } finally {
            worker.shutdownNow()
        }
    }

    @Test fun oversizedFragmentedFrameAndNextSmallFrameAreIndependent() {
        val units = mutableListOf<AccessUnit>()
        val reader = RtpReader(parseSdp(sdp).first(), Timeline(), Stats()) { units += it }
        reader.time.reset(-1500, 0)
        repeat(10) { n ->
            val flags = when (n) { 0 -> 0x85; 9 -> 0x45; else -> 5 }
            reader.feed(packet(n, -1500, 0x7c, flags, marker = n == 9) + ByteArray(60000) { n.toByte() })
        }
        reader.feed(packet(10, 1500, 0x41, 5))
        assertEquals(2, units.size)
        assertEquals(600005, units.first().size)
        val data = units.first().bytes
        assertEquals(600005, data.size)
        for (i in 0..9) assertEquals(i.toByte(), data[5 + i * 60000])
        assertEquals(33333L, units.last().ptsUs)
        assertArrayEquals(START_CODE + byteArrayOf(0x41, 5), units.last().bytes)
        units.forEach { it.release() }
    }

    @Test fun h264FragmentationSequenceWrapAndRecovery() {
        val units = mutableListOf<AccessUnit>()
        val reader = RtpReader(parseSdp(sdp).first(), Timeline(), Stats()) { units += it }
        reader.feed(packet(65534, 0, 0x41, 0))
        assertTrue(units.isEmpty())
        reader.feed(packet(65535, 3000, 0x7c, 0x85, 23, 25, marker = false))
        reader.feed(packet(0, 3000, 0x7c, 0x45, 70, 72))
        assertTrue(units.single().key)
        assertArrayEquals(START_CODE + byteArrayOf(0x65, 23, 25, 70, 72), units.single().bytes)
        reader.feed(packet(2, 6000, 0x41, 22))
        assertEquals(1, units.size)
        reader.feed(packet(3, 9000, 24, 0, 2, 0x67, 4, 0, 2, 0x65, 16))
        assertArrayEquals(START_CODE + byteArrayOf(0x67, 4) + START_CODE + byteArrayOf(0x65, 16),
                          units.last().bytes)
    }

    @Test fun repeatedSdpHeadersAtDistinctTimestampsDoNotDropPictures() {
        val units = mutableListOf<AccessUnit>()
        val reader = RtpReader(parseSdp(sdp).first(), Timeline(), Stats()) { units += it }
        reader.feed(packet(0, 0, 0x65, 1))
        reader.feed(packet(1, 2900, 0x67, 0x42, 0, 31, marker = false))
        reader.feed(packet(2, 2950, 0x68, 0xce, 6, 0xe2, marker = false))
        reader.feed(packet(3, 3000, 0x41, 2))
        assertEquals(2, units.size)
        reader.feed(packet(4, 6000, 0x41, 3, marker = false))
        reader.feed(packet(5, 9000, 0x41, 4))
        assertEquals(2, units.size)
        reader.feed(packet(6, 12000, 0x65, 5))
        assertEquals(3, units.size)
    }

    @Test fun hevcFragmentedIdrAndDonRejection() {
        val hevc = sdp.replace("H264", "H265").replace("packetization-mode=1", "sprop-max-don-diff=0")
        assertThrows(IllegalArgumentException::class.java) { parseSdp(hevc.replace("diff=0", "diff=1")) }
        val units = mutableListOf<AccessUnit>()
        val reader = RtpReader(parseSdp(hevc).first(), Timeline(), Stats()) { units += it }
        reader.feed(packet(0, 0, 98, 1, 0x93, 66, marker = false))
        reader.feed(packet(1, 0, 98, 1, 0x53, 22))
        assertTrue(units.single().key)
        assertArrayEquals(START_CODE + byteArrayOf(38, 1, 66, 22), units.single().bytes)
    }

    @Test fun multiAccessUnitAudioHasSampleDerivedTimestamps() {
        val units = mutableListOf<AccessUnit>()
        val reader = RtpReader(parseSdp(sdp).last(), Timeline(), Stats()) { units += it }
        reader.time.reset(0, 0L)
        reader.feed(packet(4, 0, 0, 32, 0, 16, 0, 24, 10, 11, 12, 13, 14, type = 97))
        assertEquals(listOf(0L, 64000L), units.map { it.ptsUs })
        assertArrayEquals(byteArrayOf(12, 13, 14), units.last().bytes)
        assertThrows(IllegalArgumentException::class.java) {
            reader.feed(packet(5, 2048, 0, 16, 0, 50, 4, type = 97))
        }
    }

    @Test fun nestedAdtsValidatesAscLengthAndOptionalCrc() {
        val units = mutableListOf<AccessUnit>()
        val reader = RtpReader(parseSdp(sdp).last(), Timeline(), Stats()) { units += it }
        reader.feed(packet(0, 0, 0, 16, 0, 80, 255, 241, 96, 64, 1, 95, 252, 10, 11, 12, type = 97))
        reader.feed(packet(1, 1024, 0, 16, 0, 96, 255, 240, 96, 64, 1, 159, 252, 0, 0,
            10, 11, 12, type = 97))
        assertEquals(2, units.size)
        for (unit in units) assertArrayEquals(byteArrayOf(10, 11, 12), unit.bytes)
        assertThrows(IllegalArgumentException::class.java) {
            reader.feed(packet(2, 2048, 0, 16, 0, 80, 255, 241, 80, 64, 1, 95, 252, 10, 11, 12, type = 97))
        }
        assertThrows(IllegalArgumentException::class.java) {
            reader.feed(packet(3, 3072, 0, 16, 0, 80, 255, 241, 96, 64, 1, 159, 252, 10, 11, 12, type = 97))
        }
    }

    @Test fun annexBPrefixesAtEveryScanAlignmentAndTail() {
        val markers = listOf(byteArrayOf(0, 0, 1), START_CODE)
        for (first in markers) for (next in markers) {
            for (size in 1..36) for (tail in 0..13) {
                val a = ByteArray(size) { 0xff.toByte() }
                val b = ByteArray(tail) { 2 }
                val units = nalUnits(first + a + next + b)
                assertEquals(if (tail == 0) 1 else 2, units.size)
                assertArrayEquals(a, units.first())
                if (tail > 0) assertArrayEquals(b, units.last())
            }
        }
    }

    @Test fun fastAnnexBScanMatchesBytewiseScanAcrossBoundaries() {
        val random = kotlin.random.Random(823)
        val short = byteArrayOf(0, 0, 1)
        repeat(1000) {
            val bytes = (if (it % 2 == 0) START_CODE else short) +
                ByteArray(random.nextInt(0, 256)) {
                    when (random.nextInt(6)) {
                        0, 1 -> 0
                        2 -> 1
                        else -> random.nextInt(2, 256).toByte()
                    }
                }
            val expected = mutableListOf<List<Byte>>()
            var start = 0
            var index = 0
            while (index < bytes.size) {
                val prefix = listOf(START_CODE, short).firstOrNull { marker ->
                    index + marker.size <= bytes.size && marker.indices.all { bytes[index + it] == marker[it] }
                }
                if (prefix == null) index++ else {
                    if (index > start) expected.add(bytes.copyOfRange(start, index).toList())
                    index += prefix.size
                    start = index
                }
            }
            if (start < bytes.size) expected.add(bytes.copyOfRange(start, bytes.size).toList())
            assertEquals(expected, nalUnits(bytes).map { it.toList() })
        }
    }

    @Test fun annexBAndLengthPrefixedAvcRetainNalBoundaries() {
        val annexB = START_CODE + byteArrayOf(0x67, 1, 0, 0, 3, 1, 0, 0, 1, 0x68, 2)
        val length = byteArrayOf(0, 0, 0, 6, 0x67, 1, 0, 0, 3, 1, 0, 0, 0, 2, 0x68, 2)
        assertEquals(nalUnits(annexB).map { it.toList() }, nalUnits(length).map { it.toList() })
        assertEquals(2, nalUnits(length).size)
        assertThrows(IllegalArgumentException::class.java) { nalUnits(byteArrayOf(0, 0, 0, 50, 7)) }
    }

    @Test fun privatePreviewAndBoundedPublishingOnly() {
        val idle = LabConfig(JSONObject())
        assertTrue(idle.preview)
        assertFalse(idle.encode)
        assertFalse(idle.publish)
        val request = JSONObject().put("encode", true).put("sinkPort", 21935)
            .put("route", "poc-" + "a".repeat(24))
        assertTrue(LabConfig(request).publish)
        for (port in listOf(443, 1935, 8089, 21936)) {
            assertThrows(IllegalArgumentException::class.java) { LabConfig(request.put("sinkPort", port)) }
        }
        request.put("sinkPort", 21935)
        assertThrows(IllegalArgumentException::class.java) { LabConfig(request.put("route", "live")) }
        assertThrows(IllegalArgumentException::class.java) { LabConfig(JSONObject().put("limit", 4201)) }
    }

    @Test fun noPublicNamesAddressesOrCredentialBearingPaths() {
        for (target in listOf("example.org", "203.0.113.40", "8.8.8.8", "localhost", "::1", "10.1.1.999",
                            "127.0.0.1", "169.254.1.1", "10.0.00.1")) {
            assertThrows(IllegalArgumentException::class.java) { privateIp(target, false) }
        }
        for (target in listOf("10.0.0.10", "172.16.2.5", "192.168.0.2"))
            assertEquals(target, privateIp(target, false).hostAddress)
        val camera = JSONObject().put("fixture", false).put("source", "192.168.20.2")
        for (path in listOf("/stream?secret", "/user:pw@host", "rtsp://user@host", "/a//x", "/a\r\nb"))
            assertThrows(IllegalArgumentException::class.java) { LabConfig(camera.put("path", path)) }
    }
}
