package com.aibrain.data

import android.util.Base64
import org.bouncycastle.crypto.digests.SHA256Digest
import org.bouncycastle.crypto.generators.Argon2BytesGenerator
import org.bouncycastle.crypto.params.Argon2Parameters
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.Json
import java.nio.ByteBuffer
import java.nio.CharBuffer
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * User-held recovery phrase encrypts a portable archive of collection keys.
 * The backend stores only opaque ciphertext. Never send the passphrase to it.
 */
object AutomationKeyRecoveryCrypto {
    private const val VERSION = 1
    private const val SALT_BYTES = 16
    private const val NONCE_BYTES = 12
    private const val KEY_BYTES = 32
    private const val MEMORY_KIB = 65_536
    private const val ITERATIONS = 3
    private const val PARALLELISM = 1
    private const val TAG_BITS = 128
    private val random = SecureRandom()
    private val json = Json { encodeDefaults = true; ignoreUnknownKeys = false }

    @Serializable
    data class CollectionKeyRecord(
        val collection: String,
        val epoch: Long,
        val key_b64: String,
    )

    @Serializable
    private data class RecoveryArchive(
        val version: Int = VERSION,
        val collections: List<CollectionKeyRecord>,
    )

    data class EncryptedBackup(
        val request: AutomationKeyRecoveryBackupRequest,
    )

    fun encryptArchive(
        ownerId: String,
        deviceId: String,
        recoveryPassphrase: CharArray,
        records: List<CollectionKeyRecord>,
    ): EncryptedBackup {
        require(ownerId.isNotBlank() && deviceId.isNotBlank())
        require(recoveryPassphrase.size >= 16) { "Use a recovery passphrase of at least 16 characters" }
        require(records.isNotEmpty() && records.size <= 100)
        records.forEach {
            require(it.collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && it.epoch > 0)
            require(decode(it.key_b64).size == KEY_BYTES)
        }
        require(records.map { it.collection }.distinct().size == records.size) {
            "Only one current key per collection may be backed up"
        }
        val salt = ByteArray(SALT_BYTES).also(random::nextBytes)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val archive = json.encodeToString(RecoveryArchive(collections = records)).toByteArray(StandardCharsets.UTF_8)
        val passwordBytes = encodeChars(recoveryPassphrase)
        val key = derive(passwordBytes, salt)
        passwordBytes.fill(0)
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad(ownerId))
            val ciphertext = cipher.doFinal(archive)
            return EncryptedBackup(
                AutomationKeyRecoveryBackupRequest(
                    device_id = deviceId,
                    salt_b64 = encode(salt),
                    nonce_b64 = encode(nonce),
                    ciphertext_b64 = encode(ciphertext),
                    ciphertext_sha256 = sha256(ciphertext),
                ),
            )
        } finally {
            key.fill(0)
            archive.fill(0)
        }
    }

    fun decryptArchive(
        ownerId: String,
        recoveryPassphrase: CharArray,
        saltBase64: String,
        nonceBase64: String,
        ciphertextBase64: String,
        expectedSha256: String,
    ): List<CollectionKeyRecord> {
        require(ownerId.isNotBlank() && recoveryPassphrase.size >= 16)
        val salt = decode(saltBase64)
        val nonce = decode(nonceBase64)
        val ciphertext = decode(ciphertextBase64)
        require(salt.size == SALT_BYTES && nonce.size == NONCE_BYTES)
        require(ciphertext.size in 17..262_144 && sha256(ciphertext) == expectedSha256) {
            "Recovery backup integrity check failed"
        }
        val passwordBytes = encodeChars(recoveryPassphrase)
        val key = derive(passwordBytes, salt)
        passwordBytes.fill(0)
        val plaintext = try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad(ownerId))
            cipher.doFinal(ciphertext)
        } finally {
            key.fill(0)
        }
        try {
            val archive = json.decodeFromString<RecoveryArchive>(plaintext.toString(StandardCharsets.UTF_8))
            require(archive.version == VERSION && archive.collections.size in 1..100)
            archive.collections.forEach {
                require(it.collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && it.epoch > 0)
                require(decode(it.key_b64).size == KEY_BYTES)
            }
            return archive.collections
        } finally {
            plaintext.fill(0)
        }
    }

    private fun derive(password: ByteArray, salt: ByteArray): ByteArray {
        val parameters = Argon2Parameters.Builder(Argon2Parameters.ARGON2_id)
            .withVersion(Argon2Parameters.ARGON2_VERSION_13)
            .withIterations(ITERATIONS)
            .withMemoryAsKB(MEMORY_KIB)
            .withParallelism(PARALLELISM)
            .withSalt(salt)
            .build()
        return ByteArray(KEY_BYTES).also {
            Argon2BytesGenerator().apply { init(parameters) }.generateBytes(password, it)
        }
    }

    private fun encodeChars(chars: CharArray): ByteArray {
        val encoded = StandardCharsets.UTF_8.encode(CharBuffer.wrap(chars))
        return ByteArray(encoded.remaining()).also {
            encoded.get(it)
            if (encoded.hasArray()) encoded.array().fill(0)
        }
    }

    private fun aad(ownerId: String) =
        "aibrain.automation.key-recovery.v1:$ownerId".toByteArray(StandardCharsets.UTF_8)

    private fun sha256(bytes: ByteArray) =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    private fun encode(bytes: ByteArray) = Base64.encodeToString(bytes, Base64.NO_WRAP)
    private fun decode(value: String) = Base64.decode(value, Base64.NO_WRAP)
}
