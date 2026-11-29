package com.aibrain.desktop

import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.Json
import java.nio.ByteBuffer
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption
import java.nio.file.attribute.PosixFilePermission
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/** Passphrase-encrypted local persistence for desktop collection keys. */
class DesktopAutomationCollectionKeyStore(private val file: Path) {
    @Serializable
    private data class Record(val collection: String, val epoch: Long, val key_b64: String)
    @Serializable
    private data class Archive(val version: Int = 1, val owner_id: String, val records: List<Record>)

    private val json = Json { encodeDefaults = true; ignoreUnknownKeys = false }

    @Synchronized
    fun put(ownerId: String, collection: String, epoch: Long, key: ByteArray, passphrase: CharArray) {
        validate(ownerId, collection, epoch)
        require(key.size == 32 && passphrase.size >= 16)
        val records = if (Files.exists(file)) load(ownerId, passphrase).toMutableMap() else mutableMapOf()
        val recordId = "$collection:$epoch"
        val existing = records[recordId]
        if (existing != null) {
            try {
                check(java.security.MessageDigest.isEqual(existing, key)) {
                    "A different key is already stored for this immutable collection epoch"
                }
                return
            } finally { records.values.forEach { it.fill(0) } }
        }
        records[recordId] = key.copyOf()
        try { persist(ownerId, records, passphrase) }
        finally { records.values.forEach { it.fill(0) } }
    }

    @Synchronized
    fun get(ownerId: String, collection: String, epoch: Long, passphrase: CharArray): ByteArray? {
        validate(ownerId, collection, epoch)
        require(passphrase.size >= 16)
        val records = if (Files.exists(file)) load(ownerId, passphrase) else return null
        return try { records["$collection:$epoch"]?.copyOf() }
        finally { records.values.forEach { it.fill(0) } }
    }

    private fun load(ownerId: String, passphrase: CharArray): MutableMap<String, ByteArray> {
        val bytes = Files.readAllBytes(file)
        try {
            require(bytes.size >= MAGIC.size + SALT_BYTES + NONCE_BYTES + 16)
            val input = ByteBuffer.wrap(bytes)
            val magic = ByteArray(MAGIC.size).also(input::get)
            require(magic.contentEquals(MAGIC)) { "Unsupported desktop collection-key vault" }
            val salt = ByteArray(SALT_BYTES).also(input::get)
            val nonce = ByteArray(NONCE_BYTES).also(input::get)
            val ciphertext = ByteArray(input.remaining()).also(input::get)
            val wrapping = DesktopAutomationCrypto.deriveVaultKey(passphrase, salt)
            try {
                val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(wrapping, "AES"), GCMParameterSpec(TAG_BITS, nonce))
                cipher.updateAAD(aad(ownerId))
                val plaintext = cipher.doFinal(ciphertext)
                try {
                    val archive = json.decodeFromString<Archive>(plaintext.toString(Charsets.UTF_8))
                    require(archive.version == 1 && archive.owner_id == ownerId)
                    val result = mutableMapOf<String, ByteArray>()
                    archive.records.forEach { record ->
                        validate(ownerId, record.collection, record.epoch)
                        val key = Base64.getDecoder().decode(record.key_b64)
                        require(key.size == 32)
                        require(result.put("${record.collection}:${record.epoch}", key) == null)
                    }
                    return result
                } finally { plaintext.fill(0) }
            } finally {
                wrapping.fill(0); salt.fill(0); nonce.fill(0); ciphertext.fill(0)
            }
        } finally { bytes.fill(0) }
    }

    private fun persist(ownerId: String, records: Map<String, ByteArray>, passphrase: CharArray) {
        val archive = Archive(
            owner_id = ownerId,
            records = records.toSortedMap().map { (id, key) ->
                val split = id.lastIndexOf(':')
                Record(id.substring(0, split), id.substring(split + 1).toLong(),
                    Base64.getEncoder().encodeToString(key))
            },
        )
        val plaintext = json.encodeToString(archive).toByteArray(Charsets.UTF_8)
        val salt = ByteArray(SALT_BYTES).also(random::nextBytes)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val wrapping = DesktopAutomationCrypto.deriveVaultKey(passphrase, salt)
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(wrapping, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            cipher.updateAAD(aad(ownerId))
            val ciphertext = cipher.doFinal(plaintext)
            val output = ByteBuffer.allocate(MAGIC.size + salt.size + nonce.size + ciphertext.size)
                .put(MAGIC).put(salt).put(nonce).put(ciphertext).array()
            val directory = file.toAbsolutePath().parent
            Files.createDirectories(directory)
            restrict(directory, true)
            val temporary = Files.createTempFile(directory, ".aibrain-collection-", ".tmp")
            try {
                Files.write(temporary, output)
                restrict(temporary, false)
                try { Files.move(temporary, file, StandardCopyOption.ATOMIC_MOVE) }
                catch (_: java.nio.file.AtomicMoveNotSupportedException) { Files.move(temporary, file) }
                restrict(file, false)
            } finally {
                Files.deleteIfExists(temporary)
                output.fill(0); ciphertext.fill(0)
            }
        } finally {
            plaintext.fill(0); wrapping.fill(0); salt.fill(0); nonce.fill(0)
        }
    }

    private fun validate(ownerId: String, collection: String, epoch: Long) {
        require(ownerId.isNotBlank() && ownerId.length <= 128)
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && epoch >= 1)
    }

    private fun aad(ownerId: String) =
        "aibrain.desktop.automation.collection-keys.v1:$ownerId".toByteArray(Charsets.UTF_8)

    private fun restrict(path: Path, directory: Boolean) {
        try {
            Files.setPosixFilePermissions(path, if (directory) setOf(
                PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE, PosixFilePermission.OWNER_EXECUTE,
            ) else setOf(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE))
        } catch (_: UnsupportedOperationException) {
            // Windows inherits the current user's profile ACL.
        }
    }

    companion object {
        fun forOwner(ownerId: String): DesktopAutomationCollectionKeyStore {
            require(ownerId.isNotBlank() && ownerId.length <= 128)
            val digest = java.security.MessageDigest.getInstance("SHA-256")
                .digest(ownerId.toByteArray(Charsets.UTF_8))
                .joinToString("") { "%02x".format(it) }
            return DesktopAutomationCollectionKeyStore(
                Path.of(System.getProperty("user.home"), ".aibrain", "collection-keys-$digest.enc"),
            )
        }

        private val random = SecureRandom()
        private val MAGIC = "AIBCKV01".toByteArray(Charsets.US_ASCII)
        private const val SALT_BYTES = 16
        private const val NONCE_BYTES = 12
        private const val TAG_BITS = 128
    }
}
