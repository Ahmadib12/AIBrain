package com.aibrain.desktop

import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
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

/**
 * Portable desktop X25519 identity vault. Private bytes are encrypted at rest
 * under a user-held passphrase; the server receives only the public key.
 * The Ed25519 enrollment signer remains the existing device identity and must
 * be supplied separately by the device-proof subsystem.
 */
class DesktopEncryptionKeyVault(private val file: Path) {
    data class Identity(val publicKeyBase64: String, val privateKey: ByteArray)

    fun create(passphrase: CharArray): Identity {
        require(passphrase.size >= 16)
        require(!Files.exists(file)) { "An encryption identity already exists; explicit recovery/rotation is required" }
        val privateKey = X25519PrivateKeyParameters(random)
        val privateBytes = privateKey.encoded
        val publicBytes = privateKey.generatePublicKey().encoded
        persist(privateBytes, passphrase)
        return Identity(Base64.getEncoder().encodeToString(publicBytes), privateBytes.copyOf())
            .also { privateBytes.fill(0) }
    }

    fun load(passphrase: CharArray): Identity {
        val bytes = Files.readAllBytes(file)
        require(bytes.size >= MAGIC.size + SALT_BYTES + NONCE_BYTES + 16) { "Encryption identity vault is corrupt" }
        val input = ByteBuffer.wrap(bytes)
        val magic = ByteArray(MAGIC.size).also(input::get)
        require(magic.contentEquals(MAGIC)) { "Unsupported encryption identity vault" }
        val salt = ByteArray(SALT_BYTES).also(input::get)
        val nonce = ByteArray(NONCE_BYTES).also(input::get)
        val encrypted = ByteArray(input.remaining()).also(input::get)
        val key = DesktopAutomationCrypto.run {
            deriveVaultKey(passphrase, salt)
        }
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            val privateBytes = cipher.doFinal(encrypted)
            require(privateBytes.size == KEY_BYTES)
            val publicBytes = X25519PrivateKeyParameters(privateBytes, 0).generatePublicKey().encoded
            return Identity(Base64.getEncoder().encodeToString(publicBytes), privateBytes)
        } finally {
            key.fill(0); bytes.fill(0); salt.fill(0); nonce.fill(0); encrypted.fill(0)
        }
    }

    fun clear() { Files.deleteIfExists(file) }

    private fun persist(privateBytes: ByteArray, passphrase: CharArray) {
        val salt = ByteArray(SALT_BYTES).also(random::nextBytes)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val key = DesktopAutomationCrypto.run { deriveVaultKey(passphrase, salt) }
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            val encrypted = cipher.doFinal(privateBytes)
            val payload = ByteBuffer.allocate(MAGIC.size + salt.size + nonce.size + encrypted.size)
                .put(MAGIC).put(salt).put(nonce).put(encrypted).array()
            Files.createDirectories(file.parent)
            restrict(file.parent, directory = true)
            val temp = Files.createTempFile(file.parent, ".aibrain-x25519-", ".tmp")
            try {
                Files.write(temp, payload)
                restrict(temp, directory = false)
                try { Files.move(temp, file, StandardCopyOption.ATOMIC_MOVE) }
                catch (_: java.nio.file.AtomicMoveNotSupportedException) { Files.move(temp, file) }
                restrict(file, directory = false)
            } finally { Files.deleteIfExists(temp); payload.fill(0); encrypted.fill(0) }
        } finally { key.fill(0); salt.fill(0); nonce.fill(0) }
    }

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
        private val random = SecureRandom()
        private val MAGIC = "AIBX2551".toByteArray(Charsets.US_ASCII)
        private const val KEY_BYTES = 32
        private const val SALT_BYTES = 16
        private const val NONCE_BYTES = 12
        private const val TAG_BITS = 128
    }
}
