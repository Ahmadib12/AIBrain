package com.aibrain.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Android Keystore-wrapped Ed25519 device proof identity for the device registry. */
class AutomationDeviceSigningKeyStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("aibrain_device_signing_v1", Context.MODE_PRIVATE)
    private val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    data class Identity(val publicKeyBase64: String, val fingerprint: String)

    @Synchronized
    fun getOrCreateIdentity(): Identity {
        val publicB64 = prefs.getString(PUBLIC_KEY, null)
        val nonceB64 = prefs.getString(NONCE, null)
        val ciphertextB64 = prefs.getString(CIPHERTEXT, null)
        if (publicB64 != null || nonceB64 != null || ciphertextB64 != null) {
            check(publicB64 != null && nonceB64 != null && ciphertextB64 != null)
            check(keyStore.containsAlias(KEY_ALIAS)) { "Device signing Keystore key is unavailable; recovery is required" }
            val seed = decrypt(decode(nonceB64), decode(ciphertextB64))
            try {
                val derived = Ed25519PrivateKeyParameters(seed, 0).generatePublicKey().encoded
                val expected = decode(publicB64)
                check(derived.contentEquals(expected)) { "Stored Ed25519 identity does not match" }
                return Identity(publicB64, sha256(expected))
            } finally { seed.fill(0) }
        }
        check(!keyStore.containsAlias(KEY_ALIAS)) { "Keystore signing identity exists without its record" }
        val seed = ByteArray(32).also(random::nextBytes)
        try {
            val public = Ed25519PrivateKeyParameters(seed, 0).generatePublicKey().encoded
            val (nonce, ciphertext) = encrypt(seed)
            val encodedPublic = encode(public)
            check(prefs.edit().putString(PUBLIC_KEY, encodedPublic)
                .putString(NONCE, encode(nonce)).putString(CIPHERTEXT, encode(ciphertext)).commit())
            return Identity(encodedPublic, sha256(public))
        } finally { seed.fill(0) }
    }

    @Synchronized
    fun sign(message: ByteArray): ByteArray {
        val identity = getOrCreateIdentity()
        val nonce = prefs.getString(NONCE, null) ?: error("Device signing nonce missing")
        val ciphertext = prefs.getString(CIPHERTEXT, null) ?: error("Device signing key missing")
        val seed = decrypt(decode(nonce), decode(ciphertext))
        try {
            val signer = Ed25519Signer()
            signer.init(true, Ed25519PrivateKeyParameters(seed, 0))
            signer.update(message, 0, message.size)
            return signer.generateSignature()
        } finally { seed.fill(0) }
    }

    fun deviceId(): String? = prefs.getString(DEVICE_ID, null)

    fun saveDeviceId(deviceId: String) {
        require(deviceId.matches(Regex("[0-9a-fA-F-]{36}")))
        check(prefs.edit().putString(DEVICE_ID, deviceId).commit())
    }

    private fun encrypt(plaintext: ByteArray): Pair<ByteArray, ByteArray> {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, wrappingKey())
        return cipher.iv to cipher.doFinal(plaintext)
    }

    private fun decrypt(nonce: ByteArray, ciphertext: ByteArray): ByteArray {
        require(nonce.size == 12)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, wrappingKey(), GCMParameterSpec(128, nonce))
        return cipher.doFinal(ciphertext)
    }

    private fun wrappingKey(): SecretKey {
        if (keyStore.containsAlias(KEY_ALIAS)) return keyStore.getKey(KEY_ALIAS, null) as SecretKey
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(
            KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        ).setKeySize(256).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setRandomizedEncryptionRequired(true).setUserAuthenticationRequired(false).build())
        return generator.generateKey()
    }

    private fun encode(value: ByteArray) = Base64.encodeToString(value, Base64.NO_WRAP)
    private fun decode(value: String) = Base64.decode(value, Base64.NO_WRAP)
    private fun sha256(value: ByteArray) = MessageDigest.getInstance("SHA-256")
        .digest(value).joinToString("") { "%02x".format(it) }

    companion object {
        private val random = SecureRandom()
        private const val KEY_ALIAS = "aibrain.device.ed25519.wrap.v1"
        private const val PUBLIC_KEY = "ed25519_public_key"
        private const val NONCE = "ed25519_private_nonce"
        private const val CIPHERTEXT = "ed25519_private_ciphertext"
        private const val DEVICE_ID = "enrolled_device_id"
    }
}
