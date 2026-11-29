package com.aibrain.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Per-account, per-collection epoch key vault.
 *
 * Collection keys are encrypted by a non-exportable Android Keystore AES key.
 * A missing or invalidated wrapping key never causes silent key regeneration.
 */
class AutomationCollectionKeyStore(context: Context) {
    private val preferences = context.applicationContext
        .getSharedPreferences("aibrain_automation_collection_keys_v1", Context.MODE_PRIVATE)
    private val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    @Synchronized
    fun put(ownerId: String, collection: String, epoch: Long, key: ByteArray) {
        validate(ownerId, collection, epoch)
        require(key.size == 32) { "Collection key must be 256 bits" }
        val existing = get(ownerId, collection, epoch)
        if (existing != null) {
            try {
                check(java.security.MessageDigest.isEqual(existing, key)) {
                    "A different key is already stored for this immutable collection epoch"
                }
                return
            } finally { existing.fill(0) }
        }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, wrappingKey(create = true))
        cipher.updateAAD(aad(ownerId, collection, epoch))
        val encrypted = cipher.doFinal(key)
        val prefix = storageKey(ownerId, collection, epoch)
        check(preferences.edit()
            .putString("$prefix.nonce", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("$prefix.ciphertext", Base64.encodeToString(encrypted, Base64.NO_WRAP))
            .commit()) { "Collection key could not be persisted" }
        encrypted.fill(0)
    }

    @Synchronized
    fun get(ownerId: String, collection: String, epoch: Long): ByteArray? {
        validate(ownerId, collection, epoch)
        val prefix = storageKey(ownerId, collection, epoch)
        val nonceText = preferences.getString("$prefix.nonce", null)
        val ciphertextText = preferences.getString("$prefix.ciphertext", null)
        if (nonceText == null && ciphertextText == null) return null
        check(nonceText != null && ciphertextText != null) { "Stored collection key record is incomplete" }
        check(keyStore.containsAlias(KEY_ALIAS)) { "Collection-key wrapping key is unavailable; restore from encrypted recovery" }
        val nonce = Base64.decode(nonceText, Base64.NO_WRAP)
        val ciphertext = Base64.decode(ciphertextText, Base64.NO_WRAP)
        try {
            require(nonce.size == 12 && ciphertext.size == 48)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, wrappingKey(create = false), GCMParameterSpec(128, nonce))
            cipher.updateAAD(aad(ownerId, collection, epoch))
            return cipher.doFinal(ciphertext).also {
                check(it.size == 32) { "Stored collection key has an invalid size" }
            }
        } finally {
            nonce.fill(0)
            ciphertext.fill(0)
        }
    }

    @Synchronized
    fun remove(ownerId: String, collection: String, epoch: Long) {
        validate(ownerId, collection, epoch)
        val prefix = storageKey(ownerId, collection, epoch)
        check(preferences.edit().remove("$prefix.nonce").remove("$prefix.ciphertext").commit())
    }

    private fun wrappingKey(create: Boolean): SecretKey {
        if (keyStore.containsAlias(KEY_ALIAS)) return keyStore.getKey(KEY_ALIAS, null) as SecretKey
        check(create) { "Collection-key wrapping key is unavailable" }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(
            KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        ).setKeySize(256).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setRandomizedEncryptionRequired(true).setUserAuthenticationRequired(false).build())
        return generator.generateKey()
    }

    private fun validate(ownerId: String, collection: String, epoch: Long) {
        require(ownerId.isNotBlank() && ownerId.length <= 128)
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        require(epoch >= 1)
    }

    private fun storageKey(ownerId: String, collection: String, epoch: Long): String {
        val digest = MessageDigest.getInstance("SHA-256")
            .digest(ownerId.toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
        return "key:$digest:$collection:$epoch"
    }

    private fun aad(ownerId: String, collection: String, epoch: Long) =
        "aibrain.automation.collection-key.v1:$ownerId:$collection:$epoch".toByteArray(Charsets.UTF_8)

    companion object {
        private const val KEY_ALIAS = "aibrain.automation.collection.wrap.v1"
    }
}
