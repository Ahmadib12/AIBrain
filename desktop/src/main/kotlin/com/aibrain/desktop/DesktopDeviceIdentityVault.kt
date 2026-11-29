package com.aibrain.desktop

import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
import java.nio.ByteBuffer
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption
import java.nio.file.attribute.PosixFilePermission
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.SecureRandom
import java.security.Signature
import java.security.spec.PKCS8EncodedKeySpec
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Encrypted-at-rest desktop device identity containing the Ed25519 enrollment
 * signer and X25519 collection-key recipient identity. The server receives
 * only public keys. The vault passphrase is required to unlock both keys.
 */
class DesktopDeviceIdentityVault(private val file: Path) {
    data class Identity(
        val signingPrivateKey: PrivateKey,
        val signingPublicKeyBase64: String,
        val encryptionPrivateKey: ByteArray,
        val encryptionPublicKeyBase64: String,
        val signingFingerprint: String,
    ) {
        fun sign(message: ByteArray): ByteArray {
            val signature = Signature.getInstance("Ed25519")
            signature.initSign(signingPrivateKey)
            signature.update(message)
            return signature.sign()
        }
        fun destroy() {
            encryptionPrivateKey.fill(0)
            (signingPrivateKey as? javax.security.auth.Destroyable)?.let { key ->
                runCatching { key.destroy() }
            }
        }
    }

    fun create(passphrase: CharArray): Identity {
        require(passphrase.size >= 16)
        require(!Files.exists(file)) { "A desktop device identity already exists" }
        val signing = KeyPairGenerator.getInstance("Ed25519").generateKeyPair()
        val signingPublicRaw = signing.public.encoded.takeLast(32).toByteArray()
        val encryption = X25519PrivateKeyParameters(random)
        val encryptionPrivate = encryption.encoded
        val encryptionPublic = encryption.generatePublicKey().encoded
        val signingPrivateEncoded = signing.private.encoded
        try {
            persist(signingPrivateEncoded, signingPublicRaw, encryptionPrivate, passphrase)
        } finally {
            signingPrivateEncoded.fill(0)
        }
        val identity = Identity(
            signing.private, b64(signingPublicRaw), encryptionPrivate.copyOf(),
            b64(encryptionPublic), sha256(signingPublicRaw),
        )
        signingPublicRaw.fill(0)
        encryptionPrivate.fill(0)
        return identity
    }

    fun load(passphrase: CharArray): Identity {
        val fileBytes = Files.readAllBytes(file)
        require(fileBytes.size >= MAGIC.size + SALT_BYTES + NONCE_BYTES + 16)
        val input = ByteBuffer.wrap(fileBytes)
        val magic = ByteArray(MAGIC.size).also(input::get)
        require(magic.contentEquals(MAGIC)) { "Unsupported desktop device identity vault" }
        val salt = ByteArray(SALT_BYTES).also(input::get)
        val nonce = ByteArray(NONCE_BYTES).also(input::get)
        val encrypted = ByteArray(input.remaining()).also(input::get)
        val key = DesktopAutomationCrypto.deriveVaultKey(passphrase, salt)
        try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            val payload = cipher.doFinal(encrypted)
            try {
                val data = ByteBuffer.wrap(payload)
                val signingLength = data.int
                require(signingLength in 32..256 && data.remaining() >= signingLength + 64)
                val signingPrivateBytes = ByteArray(signingLength).also(data::get)
                val signingPublic = ByteArray(32).also(data::get)
                val encryptionPrivate = ByteArray(32).also(data::get)
                require(!data.hasRemaining())
                try {
                    val signingPrivate = KeyFactory.getInstance("Ed25519")
                        .generatePrivate(PKCS8EncodedKeySpec(signingPrivateBytes))
                    val challenge = ByteArray(32).also(random::nextBytes)
                    val verifier = Signature.getInstance("Ed25519")
                    val signer = Signature.getInstance("Ed25519")
                    signer.initSign(signingPrivate); signer.update(challenge)
                    verifier.initVerify(KeyFactory.getInstance("Ed25519")
                        .generatePublic(java.security.spec.X509EncodedKeySpec(
                            byteArrayOf(0x30,0x2a,0x30,0x05,0x06,0x03,0x2b,0x65,0x70,0x03,0x21,0x00) + signingPublic,
                        )))
                    verifier.update(challenge)
                    check(verifier.verify(signer.sign())) { "Device signing identity is inconsistent" }
                    challenge.fill(0)
                    val encryptionPublic = X25519PrivateKeyParameters(encryptionPrivate, 0)
                        .generatePublicKey().encoded
                    return Identity(
                        signingPrivate, b64(signingPublic), encryptionPrivate.copyOf(),
                        b64(encryptionPublic), sha256(signingPublic),
                    )
                } finally { signingPrivateBytes.fill(0); signingPublic.fill(0); encryptionPrivate.fill(0) }
            } finally { payload.fill(0) }
        } finally {
            key.fill(0); fileBytes.fill(0); salt.fill(0); nonce.fill(0); encrypted.fill(0)
        }
    }

    fun clear() { Files.deleteIfExists(file) }

    private fun persist(signingPrivate: ByteArray, signingPublic: ByteArray, encryptionPrivate: ByteArray, passphrase: CharArray) {
        val salt = ByteArray(SALT_BYTES).also(random::nextBytes)
        val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
        val key = DesktopAutomationCrypto.deriveVaultKey(passphrase, salt)
        try {
            val payload = ByteBuffer.allocate(4 + signingPrivate.size + signingPublic.size + encryptionPrivate.size)
                .putInt(signingPrivate.size).put(signingPrivate).put(signingPublic).put(encryptionPrivate).array()
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
            val encrypted = cipher.doFinal(payload)
            val fileBytes = ByteBuffer.allocate(MAGIC.size + salt.size + nonce.size + encrypted.size)
                .put(MAGIC).put(salt).put(nonce).put(encrypted).array()
            val directory = file.toAbsolutePath().parent
            Files.createDirectories(directory)
            restrict(directory, true)
            val temporary = Files.createTempFile(directory, ".aibrain-device-", ".tmp")
            try {
                Files.write(temporary, fileBytes)
                restrict(temporary, false)
                try { Files.move(temporary, file, StandardCopyOption.ATOMIC_MOVE) }
                catch (_: java.nio.file.AtomicMoveNotSupportedException) { Files.move(temporary, file) }
                restrict(file, false)
            } finally {
                Files.deleteIfExists(temporary); payload.fill(0); encrypted.fill(0); fileBytes.fill(0)
            }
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
        private val MAGIC = "AIBDEV02".toByteArray(Charsets.US_ASCII)
        private const val SALT_BYTES = 16
        private const val NONCE_BYTES = 12
        private const val TAG_BITS = 128
        private fun b64(value: ByteArray) = Base64.getEncoder().encodeToString(value)
        private fun sha256(value: ByteArray) = MessageDigest.getInstance("SHA-256").digest(value)
            .joinToString("") { "%02x".format(it) }
    }
}
