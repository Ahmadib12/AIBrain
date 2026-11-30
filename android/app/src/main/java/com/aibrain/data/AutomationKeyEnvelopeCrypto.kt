package com.aibrain.data

import android.util.Base64
import org.bouncycastle.crypto.agreement.X25519Agreement
import org.bouncycastle.crypto.digests.SHA256Digest
import org.bouncycastle.crypto.generators.HKDFBytesGenerator
import org.bouncycastle.crypto.params.HKDFParameters
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
import org.bouncycastle.crypto.params.X25519PublicKeyParameters
import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Client-side envelope encryption for random 256-bit collection keys.
 *
 * Each envelope uses a fresh ephemeral X25519 key pair, HKDF-SHA256 and
 * AES-256-GCM. The server receives only the opaque envelope and its digest.
 * The caller is responsible for fetching the recipient's currently active
 * registered public key and obtaining the current device-bound session.
 */
object AutomationKeyEnvelopeCrypto {
    private const val FORMAT_VERSION = 1
    private const val KEY_BYTES = 32
    private const val NONCE_BYTES = 12
    private const val TAG_BITS = 128
    private const val ENVELOPE_HEADER_BYTES = 1 + KEY_BYTES + NONCE_BYTES
    private const val HKDF_INFO = "aibrain.automation.key-envelope.v1"
    private const val AES_GCM = "AES/GCM/NoPadding"
    private val random = SecureRandom()

    data class EncryptedEnvelope(
        val request: AutomationKeyEnvelopeRequest,
        val ephemeralPublicKeyBase64: String,
    )

    /**
     * Creates an envelope for a random or existing 32-byte collection key.
     * Metadata is authenticated as GCM AAD and also used as HKDF context.
     */
    fun encryptForDevice(
        collectionKey: ByteArray,
        ownerId: String,
        senderDeviceId: String,
        recipientDeviceId: String,
        collection: String,
        epoch: Long,
        recipientPublicKeyBase64: String,
    ): EncryptedEnvelope {
        require(collectionKey.size == KEY_BYTES) { "Collection key must be 256 bits" }
        validateContext(ownerId, senderDeviceId, recipientDeviceId, collection, epoch)
        val recipientPublicBytes = decode(recipientPublicKeyBase64)
        require(recipientPublicBytes.size == KEY_BYTES) {
            "Recipient X25519 public key must be 32 bytes"
        }

        val ephemeralPrivate = X25519PrivateKeyParameters(random)
        val ephemeralPublic = ephemeralPrivate.generatePublicKey().encoded
        val sharedSecret = agree(ephemeralPrivate, recipientPublicBytes)
        val aad = associatedData(
            ownerId, senderDeviceId, recipientDeviceId, collection, epoch,
        )
        val encryptionKey = deriveAesKey(sharedSecret, aad)
        sharedSecret.fill(0)
        try {
            val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
            val cipher = Cipher.getInstance(AES_GCM)
            cipher.init(
                Cipher.ENCRYPT_MODE,
                SecretKeySpec(encryptionKey, "AES"),
                GCMParameterSpec(TAG_BITS, nonce),
            )
            cipher.updateAAD(aad)
            val ciphertext = cipher.doFinal(collectionKey)
            val envelope = ByteBuffer.allocate(ENVELOPE_HEADER_BYTES + ciphertext.size)
                .put(FORMAT_VERSION.toByte())
                .put(ephemeralPublic)
                .put(nonce)
                .put(ciphertext)
                .array()
            val digest = sha256Hex(envelope)
            return EncryptedEnvelope(
                request = AutomationKeyEnvelopeRequest(
                    sender_device_id = senderDeviceId,
                    recipient_device_id = recipientDeviceId,
                    collection = collection,
                    epoch = epoch,
                    envelope_b64 = encode(envelope),
                    envelope_sha256 = digest,
                ),
                ephemeralPublicKeyBase64 = encode(ephemeralPublic),
            )
        } finally {
            encryptionKey.fill(0)
        }
    }

    /**
     * Decrypts an envelope addressed to this device. The caller supplies the
     * locally protected key store; no private key is exported from it.
     */
    fun decryptForDevice(
        envelopeBase64: String,
        ownerId: String,
        senderDeviceId: String,
        recipientDeviceId: String,
        collection: String,
        epoch: Long,
        keyStore: AutomationEncryptionKeyStore,
    ): ByteArray {
        validateContext(ownerId, senderDeviceId, recipientDeviceId, collection, epoch)
        val envelope = decode(envelopeBase64)
        require(envelope.size in (ENVELOPE_HEADER_BYTES + 16)..(ENVELOPE_HEADER_BYTES + 4096)) {
            "Encrypted key envelope has an invalid size"
        }
        val buffer = ByteBuffer.wrap(envelope)
        require(buffer.get().toInt() == FORMAT_VERSION) {
            "Unsupported key-envelope format version"
        }
        val ephemeralPublic = ByteArray(KEY_BYTES).also(buffer::get)
        val nonce = ByteArray(NONCE_BYTES).also(buffer::get)
        val ciphertext = ByteArray(buffer.remaining()).also(buffer::get)
        val sharedSecret = keyStore.deriveSharedSecret(ephemeralPublic)
        val aad = associatedData(
            ownerId, senderDeviceId, recipientDeviceId, collection, epoch,
        )
        val encryptionKey = deriveAesKey(sharedSecret, aad)
        sharedSecret.fill(0)
        try {
            val cipher = Cipher.getInstance(AES_GCM)
            cipher.init(
                Cipher.DECRYPT_MODE,
                SecretKeySpec(encryptionKey, "AES"),
                GCMParameterSpec(TAG_BITS, nonce),
            )
            cipher.updateAAD(aad)
            val collectionKey = cipher.doFinal(ciphertext)
            check(collectionKey.size == KEY_BYTES) {
                "Decrypted collection key has an invalid length"
            }
            return collectionKey
        } finally {
            encryptionKey.fill(0)
        }
    }

    fun createRandomCollectionKey(): ByteArray =
        ByteArray(KEY_BYTES).also(random::nextBytes)

    private fun agree(
        privateKey: X25519PrivateKeyParameters,
        peerPublic: ByteArray,
    ): ByteArray {
        val agreement = X25519Agreement()
        agreement.init(privateKey)
        return ByteArray(KEY_BYTES).also {
            agreement.calculateAgreement(X25519PublicKeyParameters(peerPublic, 0), it, 0)
            check(it.any { byte -> byte != 0.toByte() }) {
                "Invalid all-zero X25519 shared secret"
            }
        }
    }

    private fun deriveAesKey(sharedSecret: ByteArray, aad: ByteArray): ByteArray {
        val salt = MessageDigest.getInstance("SHA-256").digest(aad)
        val hkdf = HKDFBytesGenerator(SHA256Digest())
        hkdf.init(
            HKDFParameters(
                sharedSecret, salt,
                HKDF_INFO.toByteArray(StandardCharsets.UTF_8),
            ),
        )
        return ByteArray(KEY_BYTES).also { hkdf.generateBytes(it, 0, it.size) }
    }

    private fun associatedData(
        ownerId: String,
        senderDeviceId: String,
        recipientDeviceId: String,
        collection: String,
        epoch: Long,
    ): ByteArray {
        val canonical = buildString {
            append("{\"collection\":\"${jsonEscape(collection)}\",")
            append("\"epoch\":${epoch},")
            append("\"owner_id\":\"${jsonEscape(ownerId)}\",")
            append("\"recipient_device_id\":\"${jsonEscape(recipientDeviceId)}\",")
            append("\"sender_device_id\":\"${jsonEscape(senderDeviceId)}\",")
            append("\"version\":${FORMAT_VERSION}")
            append("}")
        }
        return canonical.toByteArray(StandardCharsets.UTF_8)
    }

    private fun validateContext(
        ownerId: String,
        senderDeviceId: String,
        recipientDeviceId: String,
        collection: String,
        epoch: Long,
    ) {
        require(ownerId.isNotBlank() && senderDeviceId.isNotBlank() &&
            recipientDeviceId.isNotBlank())
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        require(epoch > 0)
        // Self-envelopes are required so the server can prove that every
        // active registered device, including the rotating device, has the epoch.
    }

    private fun sha256Hex(value: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(value)
            .joinToString("") { "%02x".format(it) }

    private fun encode(bytes: ByteArray): String =
        Base64.encodeToString(bytes, Base64.NO_WRAP)

    private fun decode(value: String): ByteArray = Base64.decode(value, Base64.NO_WRAP)

    private fun jsonEscape(value: String): String = buildString {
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
