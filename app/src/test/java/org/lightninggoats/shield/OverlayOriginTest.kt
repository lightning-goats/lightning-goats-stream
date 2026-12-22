package org.lightninggoats.shield

import org.junit.Assert.*
import org.junit.Test
import org.json.JSONObject
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel
import com.google.zxing.qrcode.encoder.Encoder

class OverlayOriginTest {
    @Test fun rememberedCameraCannotReopenInPublishingMode() {
        val raw = JSONObject().put("fixture", false).put("source", "10.0.0.3").put("sourcePort", 554)
            .put("path", "/camera").put("user", "demo").put("password", "synthetic")
            .put("overlay", "http://10.0.0.2:8000/overlay.html").put("preview", false)
            .put("encode", true).put("sinkPort", RECEIVER_PORT).put("route", "poc-" + "a".repeat(24))
        val bytes = StationProfile.serialize(LabConfig(raw))
        val loaded = StationProfile.preview(bytes)
        assertFalse(loaded.encode)
        assertTrue(loaded.preview)
        assertFalse(loaded.fixture)
        assertTrue(loaded.route.isBlank())
        assertEquals("/camera", loaded.path)
        assertEquals(554, loaded.port)
        val bad = JSONObject(bytes.toString(Charsets.UTF_8)).put("publish", true).toString().toByteArray()
        assertThrows(IllegalArgumentException::class.java) { StationProfile.preview(bad) }
        assertThrows(IllegalArgumentException::class.java) { StationProfile.serialize(LabConfig(JSONObject())) }
    }

    @Test fun moduleProofPreservesCaseWithoutPublishingPaymentStrings() {
        fun matrix(value: String): String {
            val image = Encoder.encode(value, ErrorCorrectionLevel.M).matrix
            return buildString {
                for (y in 0 until image.height) for (x in 0 until image.width)
                    append(if (image.get(x, y).toInt() == 1) '1' else '0')
            }
        }
        val synthetic = "creqAFakeMixedCase"
        val hash = OverlayProof.digest(matrix(synthetic), false)
        assertEquals(64, hash?.length)
        assertNotEquals(hash, OverlayProof.digest(matrix("creqAFAKEMIXEDCASE"), false))
        assertNull(OverlayProof.digest(matrix(synthetic), true))
        assertNull(OverlayProof.digest(matrix("invalid"), false))
        assertNull(OverlayProof.digest("0".repeat(65536), true))
    }

    private val origin = "http://10.0.0.2:8000"
    private val site = OverlayOrigin("$origin/overlay.html", false)

    @Test fun onlyTheLocalPortraitProxyWithOnePubkeyAndOneRetryIsAllowed() {
        val path = origin + "/obs-avatar/" + "a".repeat(64)
        assertTrue(site.permits(path, false, "GET"))
        assertTrue(site.permits(path + "?retry=1", false, "GET"))
        assertFalse(site.permits(path, true, "GET"))
        assertFalse(site.permits(path, false, "POST"))
        assertFalse(site.permits(path.replace(origin, "https://example.org"), false, "GET"))
        for (bad in listOf(path.dropLast(1), path + "0", path + "?v=1", path + "?retry=1&more=2",
                path + "?retry=2", path + "/other", path.replace("aa", "!!"))) {
            assertFalse(site.permits(bad, false, "GET"))
        }
    }

    @Test fun onlyApprovedPageAndReadOnlyAssets() {
        assertTrue(site.permits("$origin/overlay.html", true, "GET"))
        for (path in listOf("/images/logo.png?v=test-1", "/vendor/qrcode.js", "/overlay.css?v=15",
                            "/overlay.js?v=18", "/overlay-data.json", "/api/v1/status")) {
            assertTrue(site.permits(origin + path, false, "GET"))
            assertFalse(site.permits(origin + path, true, "GET"))
            assertFalse(site.permits(origin + path, false, "POST"))
        }
        for (candidate in listOf("/images/../other", "/images/%2e%2e/control", "/images/a?token=1",
                                 "/api/v1/command", "/overlay.html", "/ws/overlay"))
            assertFalse(site.permits(origin + candidate, false, "GET"))
        assertFalse(site.permits("http://10.0.0.3:8000/overlay.js", false, "GET"))
        assertTrue(site.policy().contains("ws://10.0.0.2:8000/ws/overlay"))
    }

    @Test fun noCredentialsOrPublicAndLoopbackDestinations() {
        for (url in listOf("http://example.com:8000/overlay.html", "https://user@10.0.0.2:8000/overlay.html",
                           "file:///overlay.html", "http://127.0.0.1:8000/overlay.html",
                           "$origin/overlay.html?query", "$origin/overlay.html#fragment", "$origin/other"))
            assertThrows(Exception::class.java) { OverlayOrigin(url, false) }
        assertThrows(Exception::class.java) { OverlayOrigin("$origin/overlay.html", true) }
        assertTrue(OverlayOrigin("http://127.0.0.1:8000/overlay.html", true)
            .permits("http://127.0.0.1:8000/overlay.js", false, "GET"))
    }
}
