package org.lightninggoats.shield

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** The camera profile cannot store publishing state, destinations, control
 * tokens or lab endpoints. Reopening it always creates a muted private view. */
internal object StationProfile {
    private val fields = setOf("version", "source", "port", "path", "user", "password", "overlay")

    fun serialize(config: LabConfig): ByteArray {
        require(!config.fixture && config.width == WIDTH && config.height == HEIGHT)
        val json = JSONObject().put("version", 1).put("source", config.camera.hostAddress)
            .put("port", config.port).put("path", config.path)
            .put("user", config.user).put("password", config.password)
            .put("overlay", requireNotNull(config.overlay).page)
        return json.toString().toByteArray().also { preview(it) }
    }

    fun preview(plain: ByteArray, rate: VideoRate = VideoRate.DEFAULT) = LabConfig(settings(plain), rate)

    fun settings(plain: ByteArray): JSONObject {
        require(plain.size in 1..4096)
        val json = JSONObject(plain.toString(Charsets.UTF_8))
        require(json.keys().asSequence().toSet() == fields && json.get("version") == 1)
        require(json.get("port") is Int)
        for (field in fields - setOf("version", "port")) require(json.get(field) is String)
        require(json.getString("user").isNotEmpty() && json.getString("password").isNotEmpty())
        json.remove("version")
        return json.put("fixture", false).put("sourcePort", json.remove("port"))
            .put("encode", false).put("preview", true).put("limit", 43200)
    }
}

/** Non-exportable per-installation key. Every save gets a fresh provider IV.
 * Bind the purpose and version as authenticated data. No automatic fallback
 * to plaintext, credential export or recovery with a different key. */
internal class ProfileVault(root: File, private val purpose: String) {
    private val alias = "org.lightninggoats.shield.$purpose.v1"
    private val file = AtomicFile(File(root, "$purpose.sealed"))
    val exists get() = file.baseFile.exists()

    init {
        require(purpose == "camera" || purpose == "relay" || purpose == "wireguard")
    }

    private fun keys() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun key(create: Boolean): SecretKey {
        val stored = keys().getKey(alias, null) as? SecretKey
        if (stored != null) return stored
        check(create && !exists)
        val spec = KeyGenParameterSpec.Builder(alias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).setRandomizedEncryptionRequired(true).build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
            init(spec)
            generateKey()
        }
    }

    fun write(plain: ByteArray) {
        require(plain.size in 1..4096)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key(true))
        cipher.updateAAD(alias.toByteArray())
        check(cipher.iv.size == 12)
        val sealed = byteArrayOf(1) + cipher.iv + cipher.doFinal(plain)
        val stream = file.startWrite()
        try {
            stream.write(sealed)
            file.finishWrite(stream)
        } catch (e: Exception) {
            file.failWrite(stream)
            throw e
        }
    }

    fun read(): ByteArray {
        require(file.baseFile.length() in 30L..4125L)
        val sealed = file.readFully()
        require(sealed[0] == 1.toByte())
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(false), GCMParameterSpec(128, sealed, 1, 12))
        cipher.updateAAD(alias.toByteArray())
        return cipher.doFinal(sealed, 13, sealed.size - 13)
    }

    fun clear() {
        file.delete()
        keys().deleteEntry(alias)
        check(!exists)
    }
}
