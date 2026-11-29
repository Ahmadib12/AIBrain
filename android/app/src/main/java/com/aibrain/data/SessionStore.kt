package com.aibrain.data

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

class SessionStore(context: Context) {
    private val masterKey = MasterKey.Builder(context)
        .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
        .build()

    private val preferences = EncryptedSharedPreferences.create(
        context,
        "aibrain_secure_session",
        masterKey,
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )

    fun saveToken(token: String) {
        preferences.edit().putString(KEY_TOKEN, token).apply()
    }

    fun token(): String? = preferences.getString(KEY_TOKEN, null)

    fun clear() {
        preferences.edit().remove(KEY_TOKEN).clear().apply()
    }

    fun saveDraft(draft: String) {
        preferences.edit().putString(KEY_DRAFT, draft).apply()
    }

    fun draft(): String = preferences.getString(KEY_DRAFT, "") ?: ""

    fun clearDraft() {
        preferences.edit().remove(KEY_DRAFT).apply()
    }

    companion object {
        private const val KEY_TOKEN = "access_token"
        private const val KEY_DRAFT = "conversation_draft"
    }
}
