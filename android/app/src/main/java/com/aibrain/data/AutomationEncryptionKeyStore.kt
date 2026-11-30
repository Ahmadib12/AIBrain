package com.aibrain.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Device-local X25519 identity storage for M26E.
 *
 * Raw X25519 private bytes are encrypted with an AES-GCM key held by Android
 * Keystore. Only the 32-byte public key leaves this class. No cloud backup,
 * plaintext export, silent key replacement, or software fallback is provided.
 */
class AutomationEncryptionKeyStore(context: Context) {
    private val preferences = context.applicationContext.getSharedPreferences(
        PREFS_NAME, Context.MODE_PRIVATE,
    )
    private val keyStore: KeyStore = KeyStore.getInstance(ANDROID_KEY_STORE).apply { load(null) }

    data class PublicIdentity(
        val publicKeyBytes: ByteArray,
        val publicKeyBase64: String,
    )

    @Synchronized
    fun getOrCreatePublicIdentity(): PublicIdentity {
        val storedPublic = preferences.getString(PUBLIC_KEY, null)
        val storedCiphertext = preferences.getString(PRIVATE_CIPHERTEXT, null)
        val storedNonce = preferences.getString(PRIVATE_NONCE, null)

        if (storedPublic != null || storedCiphertext != null || storedNonce != null) {
            check(storedPublic != null && storedCiphertext != null && storedNonce != null) {
                "Encryption key storage is incomplete; refusing to replace device identity"
            }
            check(keyStore.containsAlias(WRAPPING_KEY_ALIAS)) {
                "Android Keystore wrapping key is unavailable; recovery is required"
            }
            val publicBytes = decode(storedPublic)
            require(publicBytes.size == X25519_KEY_BYTES) { "Stored public key is malformed" }
            // Decrypt and validate private material on every load; corrupted or
            // invalidated Keystore entries fail closed rather than regenerating.
            val privateBytes = decryptPrivate(decode(storedNonce), decode(storedCiphertext))
            try {
                val derived = X25519PrivateKeyParameters(privateBytes, 0)
                    .generatePublicKey().encoded
                check(derived.contentEquals(publicBytes)) {
                    "Stored X25519 key pair does not match"
                }
            } finally {
                privateBytes.fill(0)
            }
            return PublicIdentity(publicBytes, storedPublic)
        }

        check(!keyStore.containsAlias(WRAPPING_KEY_ALIAS)) {
            "Keystore identity exists without its encrypted record; refusing silent key rotation"
        }
        val privateBytes = ByteArray(X25519_KEY_BYTES).also(random::nextBytes)
        try {
            val publicBytes = X25519PrivateKeyParameters(privateBytes, 0)
                .generatePublicKey().encoded
            val (nonce, ciphertext) = encryptPrivate(privateBytes)
            val publicB64 = encode(publicBytes)
            val committed = preferences.edit()
                .putString(PUBLIC_KEY, publicB64)
                .putString(PRIVATE_NONCE, encode(nonce))
                .putString(PRIVATE_CIPHERTEXT, encode(ciphertext))
                .commit()
            check(committed) { "Could not persist encrypted X25519 identity" }
            return PublicIdentity(publicBytes, publicB64)
        } finally {
            privateBytes.fill(0)
        }
    }

    /**
     * Derives a one-use X25519 shared secret with a peer public key. The local
     * private scalar is decrypted only for the duration of this operation.
     */
    @Synchronized
    fun deriveSharedSecret(peerPublicKey: ByteArray): ByteArray {
        require(peerPublicKey.size == X25519_KEY_BYTES) { "Peer X25519 public key must be 32 bytes" }
        val storedPublic = preferences.getString(PUBLIC_KEY, null)
            ?: error("X25519 identity is not registered locally")
        val nonce = preferences.getString(PRIVATE_NONCE, null)
            ?: error("X25519 private-key nonce is missing")
        val ciphertext = preferences.getString(PRIVATE_CIPHERTEXT, null)
            ?: error("X25519 private-key ciphertext is missing")
        check(keyStore.containsAlias(WRAPPING_KEY_ALIAS)) {
            "Android Keystore wrapping key is unavailable; recovery is required"
        }
        val privateBytes = decryptPrivate(decode(nonce), decode(ciphertext))
        try {
            val expectedPublic = decode(storedPublic)
            val actualPublic = X25519PrivateKeyParameters(privateBytes, 0)
                .generatePublicKey().encoded
            check(actualPublic.contentEquals(expectedPublic)) {
                "Stored X25519 key pair does not match"
            }
            val agreement = org.bouncycastle.crypto.agreement.X25519Agreement()
            agreement.init(X25519PrivateKeyParameters(privateBytes, 0))
            val shared = ByteArray(X25519_KEY_BYTES)
            agreement.calculateAgreement(
                org.bouncycastle.crypto.params.X25519PublicKeyParameters(peerPublicKey, 0),
                shared, 0,
            )
            check(shared.any { it != 0.toByte() }) { "Invalid all-zero X25519 shared secret" }
            return shared
        } finally {
            privateBytes.fill(0)
        }
    }

    /**
     * Builds the API registration request using the existing enrolled device
     * Ed25519 signer. The callback must sign these exact canonical bytes with
     * the private key corresponding to the public key already registered for
     * this device. No alternate signing identity is accepted by this helper.
     */
    fun createRegistrationRequest(
        ownerId: String,
        deviceId: String,
        signWithEnrolledDeviceKey: (ByteArray) -> ByteArray,
    ): AutomationEncryptionKeyRequest {
        val identity = getOrCreatePublicIdentity()
        val payload = attestationPayload(ownerId, deviceId, identity.publicKeyBase64)
        val signature = signWithEnrolledDeviceKey(payload)
        require(signature.size == 64) { "Ed25519 device signature must be 64 bytes" }
        return AutomationEncryptionKeyRequest(
            public_key_b64 = identity.publicKeyBase64,
            signature_b64 = encode(signature),
        )
    }

    /**
     * Canonical JSON bytes signed by the already-enrolled device Ed25519 key.
     * The signer must be supplied by the existing device identity subsystem;
     * this class intentionally does not invent or substitute a signing key.
     */
    fun attestationPayload(
        ownerId: String,
        deviceId: String,
        publicKeyBase64: String = getOrCreatePublicIdentity().publicKeyBase64,
    ): ByteArray {
        require(ownerId.isNotBlank() && deviceId.isNotBlank())
        require(decode(publicKeyBase64).size == X25519_KEY_BYTES)
        val canonical = buildString {
            append("{\"device_id\":\"${jsonEscape(deviceId)}\",")
            append("\"owner_id\":\"${jsonEscape(ownerId)}\",")
            append("\"purpose\":\"aibrain.automation.sync.encryption-key\",")
            append("\"version\":1,")
            append("\"x25519_public_key_b64\":\"${jsonEscape(publicKeyBase64)}\"}")
        }
        return canonical.toByteArray(StandardCharsets.UTF_8)
    }

    private fun encryptPrivate(plaintext: ByteArray): Pair<ByteArray, ByteArray> {
        val cipher = Cipher.getInstance(AES_GCM)
        cipher.init(Cipher.ENCRYPT_MODE, wrappingKey())
        val ciphertext = cipher.doFinal(plaintext)
        return cipher.iv to ciphertext
    }

    private fun decryptPrivate(nonce: ByteArray, ciphertext: ByteArray): ByteArray {
        require(nonce.size == GCM_NONCE_BYTES) { "Stored encryption nonce is malformed" }
        val cipher = Cipher.getInstance(AES_GCM)
        cipher.init(
            Cipher.DECRYPT_MODE, wrappingKey(),
            GCMParameterSpec(GCM_TAG_BITS, nonce),
        )
        return cipher.doFinal(ciphertext)
    }

    private fun wrappingKey(): SecretKey {
        if (keyStore.containsAlias(WRAPPING_KEY_ALIAS)) {
            return keyStore.getKey(WRAPPING_KEY_ALIAS, null) as? SecretKey
                ?: error("Android Keystore wrapping key has an unexpected type")
        }
        val generator = KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEY_STORE,
        )
        generator.init(
            KeyGenParameterSpec.Builder(
                WRAPPING_KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setKeySize(256)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setRandomizedEncryptionRequired(true)
                .setUserAuthenticationRequired(false)
                .build(),
        )
        return generator.generateKey()
    }

    private fun encode(bytes: ByteArray): String = Base64.encodeToString(bytes, Base64.NO_WRAP)

    private fun decode(value: String): ByteArray =
        Base64.decode(value, Base64.NO_WRAP)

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

    companion object {
        private const val PREFS_NAME = "aibrain_automation_encryption_identity"
        private const val PUBLIC_KEY = "x25519_public_key_b64"
        private const val PRIVATE_NONCE = "x25519_private_nonce_b64"
        private const val PRIVATE_CIPHERTEXT = "x25519_private_ciphertext_b64"
        private const val WRAPPING_KEY_ALIAS = "aibrain.automation.x25519.wrap.v1"
        private const val ANDROID_KEY_STORE = "AndroidKeyStore"
        private const val AES_GCM = "AES/GCM/NoPadding"
        private const val X25519_KEY_BYTES = 32
        private const val GCM_NONCE_BYTES = 12
        private const val GCM_TAG_BITS = 128
        private val random = SecureRandom()
    }
}
