package com.aibrain.data

import android.util.Base64
import org.bouncycastle.crypto.digests.SHA256Digest
import org.bouncycastle.crypto.generators.HKDFBytesGenerator
import org.bouncycastle.crypto.params.HKDFParameters
import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Versioned client-side encryption for the actual synchronized collection
 * payload. The epoch is encoded in the ciphertext envelope and authenticated
 * as GCM AAD; the server independently stores and checks the same epoch.
 */
object AutomationSyncPayloadCrypto {
    private const val FORMAT_VERSION = 1
    private const val KEY_BYTES = 32
    private const val NONCE_BYTES = 12
    private const val TAG_BITS = 128
    private const val HEADER_BYTES = 1 + 8 + NONCE_BYTES
    private const val HKDF_INFO = "aibrain.automation.sync.payload.v1"
    private const val AES_GCM = "AES/GCM/NoPadding"
    private val random = SecureRandom()

    data class EncryptedPayload(
        val request: AutomationEncryptedSyncRequest,
        val payloadFormatVersion: Int = FORMAT_VERSION,
    )

    fun encrypt(
        plaintext: ByteArray,
        collectionKey: ByteArray,
        ownerId: String,
        deviceId: String,
        collection: String,
        baseVersion: Long,
        encryptionEpoch: Long,
    ): EncryptedPayload {
        require(collectionKey.size == KEY_BYTES) { "Collection key must be 256 bits" }
        require(plaintext.size <= 240 * 1024) { "Sync plaintext exceeds the permitted size" }
        validateContext(ownerId, deviceId, collection, baseVersion, encryptionEpoch)
        val aad = associatedData(ownerId, deviceId, collection, encryptionEpoch)
        val key = deriveKey(collectionKey, aad)
        try {
            val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
            val cipher = Cipher.getInstance(AES_GCM)
            cipher.init(
                Cipher.ENCRYPT_MODE,
                SecretKeySpec(key, "AES"),
                GCMParameterSpec(TAG_BITS, nonce),
            )
            cipher.updateAAD(aad)
            val encrypted = cipher.doFinal(plaintext)
            val payload = ByteBuffer.allocate(HEADER_BYTES + encrypted.size)
                .put(FORMAT_VERSION.toByte())
                .putLong(encryptionEpoch)
                .put(nonce)
                .put(encrypted)
                .array()
            require(payload.size <= 262144) { "Encrypted sync payload exceeds server limit" }
            return EncryptedPayload(
                AutomationEncryptedSyncRequest(
                    device_id = deviceId,
                    collection = collection,
                    base_version = baseVersion,
                    encryption_epoch = encryptionEpoch,
                    ciphertext_b64 = encode(payload),
                    ciphertext_sha256 = sha256Hex(payload),
                ),
            )
        } finally {
            key.fill(0)
        }
    }

    fun decrypt(
        ciphertextBase64: String,
        expectedSha256: String,
        collectionKey: ByteArray,
        ownerId: String,
        deviceId: String,
        collection: String,
        expectedEpoch: Long,
    ): ByteArray {
        require(collectionKey.size == KEY_BYTES) { "Collection key must be 256 bits" }
        validateContext(ownerId, deviceId, collection, 0, expectedEpoch)
        require(expectedSha256.matches(Regex("[a-f0-9]{64}"))) {
            "Ciphertext digest is malformed"
        }
        val payload = decode(ciphertextBase64)
        require(payload.size in (HEADER_BYTES + 16)..262144) {
            "Encrypted sync payload has an invalid size"
        }
        require(sha256Hex(payload) == expectedSha256) {
            "Encrypted sync payload digest does not match"
        }
        val buffer = ByteBuffer.wrap(payload)
        require(buffer.get().toInt() == FORMAT_VERSION) {
            "Unsupported encrypted sync payload version"
        }
        val encodedEpoch = buffer.long
        require(encodedEpoch == expectedEpoch) {
            "Encrypted sync payload epoch does not match the requested key epoch"
        }
        val nonce = ByteArray(NONCE_BYTES).also(buffer::get)
        val encrypted = ByteArray(buffer.remaining()).also(buffer::get)
        val aad = associatedData(ownerId, deviceId, collection, encodedEpoch)
        val key = deriveKey(collectionKey, aad)
        try {
            val cipher = Cipher.getInstance(AES_GCM)
            cipher.init(
                Cipher.DECRYPT_MODE,
                SecretKeySpec(key, "AES"),
                GCMParameterSpec(TAG_BITS, nonce),
            )
            cipher.updateAAD(aad)
            return cipher.doFinal(encrypted)
        } finally {
            key.fill(0)
        }
    }

    private fun deriveKey(collectionKey: ByteArray, aad: ByteArray): ByteArray {
        val salt = MessageDigest.getInstance("SHA-256").digest(aad)
        val hkdf = HKDFBytesGenerator(SHA256Digest())
        hkdf.init(HKDFParameters(collectionKey, salt, HKDF_INFO.toByteArray(StandardCharsets.UTF_8)))
        return ByteArray(KEY_BYTES).also { hkdf.generateBytes(it, 0, it.size) }
    }

    private fun associatedData(
        ownerId: String,
        deviceId: String,
        collection: String,
        epoch: Long,
    ): ByteArray {
        val canonical = "{\"collection\":\"${escape(collection)}\","
            + "\"device_id\":\"${escape(deviceId)}\","
            + "\"encryption_epoch\":$epoch,"
            + "\"owner_id\":\"${escape(ownerId)}\","
            + "\"version\":$FORMAT_VERSION}"
        return canonical.toByteArray(StandardCharsets.UTF_8)
    }

    private fun validateContext(
        ownerId: String,
        deviceId: String,
        collection: String,
        baseVersion: Long,
        epoch: Long,
    ) {
        require(ownerId.isNotBlank() && deviceId.isNotBlank())
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        require(baseVersion >= 0 && epoch > 0)
    }

    private fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }

    private fun encode(bytes: ByteArray): String = Base64.encodeToString(bytes, Base64.NO_WRAP)
    private fun decode(value: String): ByteArray = Base64.decode(value, Base64.NO_WRAP)

    private fun escape(value: String): String = buildString {
        value.forEach { char ->
            when (char) {
                '\\' -> append("\\\\")
                '"' -> append("\\\"")
                '\b' -> append("\\b")
                '\u000C' -> append("\\f")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (char.code < 0x20) {
                    append("\\u")
                    append(char.code.toString(16).padStart(4, '0'))
                } else append(char)
            }
        }
    }
}
