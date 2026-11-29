package com.aibrain.desktop

import java.nio.ByteBuffer
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption
import java.nio.file.attribute.PosixFilePermission
import java.security.SecureRandom
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * A local, opt-in session vault. The token is never persisted in plaintext.
 * The user supplies a separate vault passphrase each time the vault is opened.
 */
class SecureTokenVault(private val file: Path) {
    fun save(token: String, passphrase: CharArray) {
        require(token.isNotBlank()) { "Session token is empty" }
        require(passphrase.size >= 12) { "Vault passphrase must contain at least 12 characters" }
        val salt = ByteArray(SALT_BYTES).also(random::nextBytes)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val key = derive(passphrase, salt)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key, GCMParameterSpec(TAG_BITS, nonce))
        val plaintext = token.toByteArray(Charsets.UTF_8)
        val encrypted = try { cipher.doFinal(plaintext) } finally { plaintext.fill(0) }
        val bytes = ByteBuffer.allocate(MAGIC.size + salt.size + nonce.size + encrypted.size)
            .put(MAGIC).put(salt).put(nonce).put(encrypted).array()
        var temporary: Path? = null
        try {
            Files.createDirectories(file.parent)
            restrictDirectoryPermissions(file.parent)
            val tempFile = Files.createTempFile(file.parent, ".session-", ".tmp")
            temporary = tempFile
            Files.write(tempFile, bytes)
            restrictPermissions(tempFile)
            try {
                Files.move(tempFile, file, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
            } catch (_: java.nio.file.AtomicMoveNotSupportedException) {
                Files.move(tempFile, file, StandardCopyOption.REPLACE_EXISTING)
            }
            restrictPermissions(file)
        } finally {
            temporary?.let { Files.deleteIfExists(it) }
            plaintext.fill(0)
            encrypted.fill(0)
            bytes.fill(0)
            salt.fill(0)
            nonce.fill(0)
        }
    }

    fun load(passphrase: CharArray): String? {
        if (!Files.exists(file)) return null
        val bytes = Files.readAllBytes(file)
        require(bytes.size >= MAGIC.size + SALT_BYTES + NONCE_BYTES + 16) { "Session vault is corrupt" }
        val input = ByteBuffer.wrap(bytes)
        val magic = ByteArray(MAGIC.size).also(input::get)
        require(magic.contentEquals(MAGIC)) { "Unsupported session vault format" }
        val salt = ByteArray(SALT_BYTES).also(input::get)
        val nonce = ByteArray(NONCE_BYTES).also(input::get)
        val encrypted = ByteArray(input.remaining()).also(input::get)
        val key = derive(passphrase, salt)
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(TAG_BITS, nonce))
            cipher.doFinal(encrypted).toString(Charsets.UTF_8).also {
                require(it.isNotBlank()) { "Session vault contains an empty token" }
            }
        } catch (error: AEADBadTagException) {
            throw IllegalArgumentException("Incorrect vault passphrase or modified session file", error)
        } finally {
            encrypted.fill(0)
            bytes.fill(0)
            salt.fill(0)
            nonce.fill(0)
        }
    }

    fun clear() {
        Files.deleteIfExists(file)
    }

    private fun derive(passphrase: CharArray, salt: ByteArray): SecretKeySpec {
        val spec = PBEKeySpec(passphrase, salt, ITERATIONS, KEY_BITS)
        return try {
            val bytes = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec).encoded
            try { SecretKeySpec(bytes, "AES") } finally { bytes.fill(0) }
        } finally {
            spec.clearPassword()
        }
    }

    private fun restrictDirectoryPermissions(path: Path) {
        try {
            Files.setPosixFilePermissions(path, setOf(
                PosixFilePermission.OWNER_READ,
                PosixFilePermission.OWNER_WRITE,
                PosixFilePermission.OWNER_EXECUTE,
            ))
        } catch (_: UnsupportedOperationException) {
            // Windows ACLs are inherited from the user's profile directory.
        }
    }

    private fun restrictPermissions(path: Path) {
        try {
            Files.setPosixFilePermissions(path, setOf(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE))
        } catch (_: UnsupportedOperationException) {
            // Windows ACLs are inherited from the user's profile directory.
        }
    }

    companion object {
        private val random = SecureRandom()
        private val MAGIC = "AIBRAIN1".toByteArray(Charsets.US_ASCII)
        private const val SALT_BYTES = 16
        private const val NONCE_BYTES = 12
        private const val ITERATIONS = 310_000
        private const val KEY_BITS = 256
        private const val TAG_BITS = 128
    }
}
