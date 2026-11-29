package com.aibrain.desktop

import org.bouncycastle.crypto.agreement.X25519Agreement
import org.bouncycastle.crypto.digests.SHA256Digest
import org.bouncycastle.crypto.generators.Argon2BytesGenerator
import org.bouncycastle.crypto.generators.HKDFBytesGenerator
import org.bouncycastle.crypto.params.Argon2Parameters
import org.bouncycastle.crypto.params.HKDFParameters
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
import org.bouncycastle.crypto.params.X25519PublicKeyParameters
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.Json
import java.nio.ByteBuffer
import java.nio.CharBuffer
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/** Desktop cryptographic parity for opaque M26E collection sync and key recovery. */
object DesktopAutomationCrypto {
    private const val VERSION = 1
    private const val KEY_BYTES = 32
    private const val NONCE_BYTES = 12
    private const val TAG_BITS = 128
    private const val SALT_BYTES = 16
    private const val ARGON_MEMORY_KIB = 65_536
    private const val ARGON_ITERATIONS = 3
    private const val HKDF_INFO = "aibrain.automation.key-envelope.v1"
    private val random = SecureRandom()
    private val json = Json { encodeDefaults = true; ignoreUnknownKeys = false }

    @Serializable
    data class CollectionKeyRecord(val collection: String, val epoch: Long, val key_b64: String)

    @Serializable
    private data class RecoveryArchive(val version: Int = VERSION, val collections: List<CollectionKeyRecord>)

    data class EncryptedPayload(val ciphertextBase64: String, val sha256: String)

    fun encryptSyncPayload(
        plaintext: ByteArray, collectionKey: ByteArray, ownerId: String,
        collection: String, epoch: Long,
    ): EncryptedPayload {
        require(collectionKey.size == KEY_BYTES && plaintext.size <= 245_760)
        require(ownerId.isNotBlank() && collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && epoch > 0)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val aad = "{\\"collection\\":\\"$collection\\",\\"encryption_epoch\\":$epoch,\\"owner_id\\":\\"$ownerId\\",\\"version\\":$VERSION}".toByteArray(StandardCharsets.UTF_8)
        val key = hkdf(collectionKey, MessageDigest.getInstance("SHA-256").digest(aad), "aibrain.automation.sync.payload.v1")
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad)
            val encrypted = cipher.doFinal(plaintext)
            val payload = ByteBuffer.allocate(1 + 8 + NONCE_BYTES + encrypted.size)
                .put(VERSION.toByte()).putLong(epoch).put(nonce).put(encrypted).array()
            return EncryptedPayload(b64(payload), sha256(payload))
        } finally { key.fill(0); nonce.fill(0) }
    }

    fun decryptSyncPayload(
        ciphertextBase64: String, expectedSha256: String, collectionKey: ByteArray,
        ownerId: String, collection: String, expectedEpoch: Long,
    ): ByteArray {
        require(collectionKey.size == KEY_BYTES && ownerId.isNotBlank() &&
            collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && expectedEpoch > 0)
        val payload = un64(ciphertextBase64)
        require(sha256(payload) == expectedSha256 && payload.size >= 1 + 8 + NONCE_BYTES + 16)
        val input = ByteBuffer.wrap(payload)
        require(input.get().toInt() == VERSION && input.long == expectedEpoch)
        val nonce = ByteArray(NONCE_BYTES).also(input::get)
        val encrypted = ByteArray(input.remaining()).also(input::get)
        val aad = "{\\"collection\\":\\"$collection\\",\\"encryption_epoch\\":$expectedEpoch,\\"owner_id\\":\\"$ownerId\\",\\"version\\":$VERSION}".toByteArray(StandardCharsets.UTF_8)
        val key = hkdf(collectionKey, MessageDigest.getInstance("SHA-256").digest(aad), "aibrain.automation.sync.payload.v1")
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad)
            cipher.doFinal(encrypted)
        } finally { key.fill(0); nonce.fill(0); encrypted.fill(0); payload.fill(0) }
    }

    fun encryptKeyEnvelope(
        collectionKey: ByteArray, ownerId: String, senderDeviceId: String,
        recipientDeviceId: String, collection: String, epoch: Long,
        recipientPublicKeyBase64: String,
    ): String {
        require(collectionKey.size == KEY_BYTES && epoch > 0 && ownerId.isNotBlank() &&
            senderDeviceId.isNotBlank() && recipientDeviceId.isNotBlank() &&
            collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        val recipientPublic = un64(recipientPublicKeyBase64)
        require(recipientPublic.size == KEY_BYTES)
        val ephemeral = X25519PrivateKeyParameters(random)
        val ephemeralPublic = ephemeral.generatePublicKey().encoded
        val agreement = X25519Agreement().apply { init(ephemeral) }
        val shared = ByteArray(KEY_BYTES)
        agreement.calculateAgreement(X25519PublicKeyParameters(recipientPublic, 0), shared, 0)
        require(shared.any { it != 0.toByte() })
        val aad = envelopeAad(ownerId, senderDeviceId, recipientDeviceId, collection, epoch)
        val key = hkdf(shared, MessageDigest.getInstance("SHA-256").digest(aad), HKDF_INFO)
        shared.fill(0)
        try {
            val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad)
            val encrypted = cipher.doFinal(collectionKey)
            return b64(ByteBuffer.allocate(1 + KEY_BYTES + NONCE_BYTES + encrypted.size)
                .put(VERSION.toByte()).put(ephemeralPublic).put(nonce).put(encrypted).array())
        } finally { key.fill(0) }
    }

    fun decryptKeyEnvelope(
        envelopeBase64: String, ownerId: String, senderDeviceId: String,
        recipientDeviceId: String, collection: String, epoch: Long,
        recipientPrivateKey: ByteArray,
    ): ByteArray {
        require(recipientPrivateKey.size == KEY_BYTES && epoch > 0 && ownerId.isNotBlank() &&
            senderDeviceId.isNotBlank() && recipientDeviceId.isNotBlank() &&
            collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        val envelope = un64(envelopeBase64)
        require(envelope.size in 61..4096)
        val input = ByteBuffer.wrap(envelope)
        require(input.get().toInt() == VERSION)
        val ephemeralPublic = ByteArray(KEY_BYTES).also(input::get)
        val nonce = ByteArray(NONCE_BYTES).also(input::get)
        val encrypted = ByteArray(input.remaining()).also(input::get)
        val privateKey = X25519PrivateKeyParameters(recipientPrivateKey, 0)
        val agreement = X25519Agreement().apply { init(privateKey) }
        val shared = ByteArray(KEY_BYTES)
        agreement.calculateAgreement(X25519PublicKeyParameters(ephemeralPublic, 0), shared, 0)
        val aad = envelopeAad(ownerId, senderDeviceId, recipientDeviceId, collection, epoch)
        val key = hkdf(shared, MessageDigest.getInstance("SHA-256").digest(aad), HKDF_INFO)
        shared.fill(0)
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad)
            return cipher.doFinal(encrypted).also { require(it.size == KEY_BYTES) }
        } finally { key.fill(0); nonce.fill(0); encrypted.fill(0); envelope.fill(0) }
    }

    fun encryptRecoveryArchive(ownerId: String, records: List<CollectionKeyRecord>, passphrase: CharArray): RecoveryBackup {
        require(ownerId.isNotBlank() && passphrase.size >= 16 && records.isNotEmpty() && records.size <= 100)
        records.forEach { require(it.epoch > 0 && it.collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && un64(it.key_b64).size == KEY_BYTES) }
        require(records.map { it.collection }.distinct().size == records.size)
        val salt = ByteArray(SALT_BYTES).also(random::nextBytes)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val plaintext = json.encodeToString(RecoveryArchive(collections = records)).toByteArray(StandardCharsets.UTF_8)
        val password = utf8(passphrase)
        val key = argon2(password, salt)
        password.fill(0)
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD("aibrain.automation.key-recovery.v1:$ownerId".toByteArray())
            val encrypted = cipher.doFinal(plaintext)
            return RecoveryBackup(b64(salt), b64(nonce), b64(encrypted), sha256(encrypted))
        } finally { key.fill(0); plaintext.fill(0) }
    }

    fun decryptRecoveryArchive(
        ownerId: String, passphrase: CharArray, saltBase64: String, nonceBase64: String,
        ciphertextBase64: String, expectedSha256: String,
    ): List<CollectionKeyRecord> {
        val salt = un64(saltBase64); val nonce = un64(nonceBase64); val encrypted = un64(ciphertextBase64)
        require(salt.size == SALT_BYTES && nonce.size == NONCE_BYTES && sha256(encrypted) == expectedSha256)
        val password = utf8(passphrase); val key = argon2(password, salt); password.fill(0)
        val plaintext = try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD("aibrain.automation.key-recovery.v1:$ownerId".toByteArray())
            cipher.doFinal(encrypted)
        } finally { key.fill(0); encrypted.fill(0) }
        return try {
            val archive = json.decodeFromString<RecoveryArchive>(plaintext.toString(StandardCharsets.UTF_8))
            require(archive.version == VERSION && archive.collections.size in 1..100)
            require(archive.collections.map { it.collection }.distinct().size == archive.collections.size)
            archive.collections.forEach {
                require(it.epoch > 0 && it.collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) &&
                    un64(it.key_b64).size == KEY_BYTES)
            }
            archive.collections
        } finally { plaintext.fill(0); salt.fill(0); nonce.fill(0) }
    }

    data class RecoveryBackup(val saltBase64: String, val nonceBase64: String, val ciphertextBase64: String, val sha256: String)

    internal fun deriveVaultKey(passphrase: CharArray, salt: ByteArray): ByteArray {
        require(passphrase.size >= 16 && salt.size == SALT_BYTES)
        val encoded = utf8(passphrase)
        return try { argon2(encoded, salt) } finally { encoded.fill(0) }
    }

    private fun argon2(password: ByteArray, salt: ByteArray): ByteArray {
        val params = Argon2Parameters.Builder(Argon2Parameters.ARGON2_id)
            .withVersion(Argon2Parameters.ARGON2_VERSION_13).withIterations(ARGON_ITERATIONS)
            .withMemoryAsKB(ARGON_MEMORY_KIB).withParallelism(1).withSalt(salt).build()
        return ByteArray(KEY_BYTES).also { Argon2BytesGenerator().apply { init(params) }.generateBytes(password, it) }
    }

    private fun hkdf(input: ByteArray, salt: ByteArray, info: String): ByteArray {
        val generator = HKDFBytesGenerator(SHA256Digest())
        generator.init(HKDFParameters(input, salt, info.toByteArray(StandardCharsets.UTF_8)))
        return ByteArray(KEY_BYTES).also { generator.generateBytes(it, 0, it.size) }
    }

    private fun envelopeAad(owner: String, sender: String, recipient: String, collection: String, epoch: Long) =
        "{\\"collection\\":\\"$collection\\",\\"epoch\\":$epoch,\\"owner_id\\":\\"$owner\\",\\"recipient_device_id\\":\\"$recipient\\",\\"sender_device_id\\":\\"$sender\\",\\"version\\":$VERSION}".toByteArray(StandardCharsets.UTF_8)
    private fun utf8(chars: CharArray): ByteArray {
        val buffer = StandardCharsets.UTF_8.encode(CharBuffer.wrap(chars))
        return ByteArray(buffer.remaining()).also {
            buffer.get(it)
            if (buffer.hasArray()) buffer.array().fill(0)
        }
    }
    private fun sha256(value: ByteArray) = MessageDigest.getInstance("SHA-256").digest(value).joinToString("") { "%02x".format(it) }
    private fun b64(value: ByteArray) = Base64.getEncoder().encodeToString(value)
    private fun un64(value: String) = Base64.getDecoder().decode(value)
}
