package org.lightninggoats.shield

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MediaSocketTest {
    private val secret = "a".repeat(64)
    private fun fixture() = JSONObject().put("source", "192.168.8.2").put("sink", "192.168.8.2")
        .put("acceptOn", "192.168.8.3").put("lanSecret", secret)

    @Test fun onlyExplicitPrivateLanInvitationsAreAccepted() {
        assertNull(LabConfig(JSONObject()).invitation)
        assertNotNull(LabConfig(fixture()).invitation)
        for (ip in listOf("127.0.0.1", "0.0.0.0", "192.168.8.2", "203.0.113.90", "example.test")) {
            assertThrows(IllegalArgumentException::class.java) { LabConfig(fixture().put("acceptOn", ip)) }
        }
        assertThrows(IllegalArgumentException::class.java) { LabConfig(fixture().put("lanSecret", "short")) }
        assertThrows(IllegalArgumentException::class.java) { LabConfig(fixture().put("sourcePort", 1935)) }
        assertThrows(IllegalArgumentException::class.java) {
            LabConfig(fixture().put("encode", true).put("localMux", true).put("limit", 60))
        }
        assertThrows(IllegalArgumentException::class.java) {
            LabConfig(fixture().put("fixture", false).put("source", "192.168.8.1"))
        }
    }

    @Test fun pairedMediaProofMatchesHostAndSeparatesPortsAndDirections() {
        val invite = LabConfig(fixture()).invitation!!
        val nonce = ByteArray(16) { it.toByte() }
        fun hex(role: String, port: Int = RECEIVER_PORT) =
            invite.proof(port, role, nonce).joinToString("") { "%02x".format(it) }
        assertEquals("3f4dda65d2cd13b96e53090a3d36722908401f6f08c00e52373cab58d8d9ad46", hex("shield"))
        assertEquals("f8156c0a7d28c48c38f239c946ad9bfcc6a337c3509649918886d551148df7ab", hex("fedora"))
        assertNotEquals(hex("shield"), hex("shield", LAB_PORT))
        assertThrows(IllegalArgumentException::class.java) { hex("fedora", 1935) }
    }
}
