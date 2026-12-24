package org.lightninggoats.shield

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.nio.ByteBuffer
import java.util.Base64

class RelayTest {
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
        val publicKey = Base64.getEncoder().encodeToString(ByteArray(32) { it.toByte() })
        val fields = JSONObject().put("server", "10.0.0.4").put("client", "10.0.0.6")
            .put("endpoint", "203.0.113.4").put("port", 51820).put("publicKey", publicKey)
        val profile = DirectProfile(fields, original)
        val config = profile.config(com.wireguard.crypto.KeyPair(), "org.test")
        assertEquals(setOf("org.test"), config.`interface`.includedApplications)
        assertTrue(config.`interface`.dnsServers.isEmpty())
        assertEquals("10.0.0.6/32", config.`interface`.addresses.single().toString())
        assertEquals("10.0.0.4/32", config.peers.single().allowedIps.single().toString())
        for ((field, value) in listOf("client" to "10.0.0.2", "client" to "127.0.0.1",
                "client" to "10.0.0.4", "server" to "10.0.0.5", "endpoint" to "localhost",
                "endpoint" to "192.168.1.1", "allowed" to "0.0.0.0/0", "privateKey" to publicKey,
                "port" to 0, "port" to "51820")) {
            assertThrows(IllegalArgumentException::class.java) {
                DirectProfile(JSONObject(fields.toString()).put(field, value), original)
            }
        }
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
        assertEquals(5000, preview.videoRate.kbps)
        assertEquals(VideoRate.DEFAULT, VideoRate.saved(-1))
        assertEquals(listOf(1500, 2000, 2500, 3000, 4000, 5000, 6800), VideoRate.values().map { it.kbps })
        for (rate in VideoRate.values()) {
            val saved = StationProfile.preview(StationProfile.serialize(camera), VideoRate.saved(rate.kbps))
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

    @Test fun extendedTimestampsAreRepeatedOnEachContinuationForLongRuns() {
        for (stamp in listOf(0, 0xfffffe, 0xffffff, 0x1000000, 43_200_000, 64_800_000)) {
            val data = ByteArray(9000) { it.toByte() }
            val out = ByteArrayOutputStream()
            DataOutputStream(out).writeChunks(6, 9, 1, stamp, data, 4096)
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
