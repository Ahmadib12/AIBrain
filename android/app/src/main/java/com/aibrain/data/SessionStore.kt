package com.aibrain.data

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

interface SessionStorage {
    fun saveToken(token: String)
    fun token(): String?
    fun clear()
    fun saveDraft(draft: String)
    fun draft(): String
    fun clearDraft()
    fun saveConversationHistory(history: String) {}
    fun conversationHistory(): String = "[]"
}

class SessionStore(context: Context) : SessionStorage {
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

    override fun saveToken(token: String) {
        check(preferences.edit().putString(KEY_TOKEN, token).commit()) {
            "Could not persist the authenticated session"
        }
    }

    override fun token(): String? = preferences.getString(KEY_TOKEN, null)

    override fun clear() {
        check(preferences.edit().clear().commit()) {
            "Could not clear local session data"
        }
    }

    override fun saveDraft(draft: String) {
        preferences.edit().putString(KEY_DRAFT, draft).apply()
    }

    override fun draft(): String = preferences.getString(KEY_DRAFT, "") ?: ""

    override fun clearDraft() {
        preferences.edit().remove(KEY_DRAFT).apply()
    }

    override fun saveConversationHistory(history: String) {
        check(preferences.edit().putString(KEY_CONVERSATION_HISTORY, history).commit()) {
            "Could not persist conversation history"
        }
    }

    override fun conversationHistory(): String =
        preferences.getString(KEY_CONVERSATION_HISTORY, "[]") ?: "[]"

    companion object {
        private const val KEY_TOKEN = "access_token"
        private const val KEY_DRAFT = "conversation_draft"
        private const val KEY_CONVERSATION_HISTORY = "conversation_history"
    }
}
