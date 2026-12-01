package com.aibrain.desktop

import java.nio.file.Path

enum class SessionCredentialStorageMode {
    NATIVE,
    ENCRYPTED_VAULT,
}

class SessionCredentialStore(
    private val native: CredentialStore,
    private val vault: SecureTokenVault,
) {
    fun save(account: String, token: String, fallbackPassphrase: CharArray): SessionCredentialStorageMode {
        require(account.isNotBlank()) { "Account is empty" }
        require(token.isNotBlank()) { "Session token is empty" }
        try {
            native.save(account, token)
            return SessionCredentialStorageMode.NATIVE
        } catch (error: CredentialStoreException) {
            require(fallbackPassphrase.size >= 12) { "Enter a separate vault passphrase of at least 12 characters" }
            vault.save(token, fallbackPassphrase)
            return SessionCredentialStorageMode.ENCRYPTED_VAULT
        }
    }

    fun load(account: String, fallbackPassphrase: CharArray?): String? {
        require(account.isNotBlank()) { "Account is empty" }
        try {
            val nativeToken = native.load(account)
            if (nativeToken != null) return nativeToken
        } catch (error: CredentialStoreException.Inaccessible) {
            // The encrypted vault may still provide a local, user-unlocked fallback.
        } catch (error: CredentialStoreException.Unavailable) {
            // The encrypted vault may still provide a local, user-unlocked fallback.
        }

        if (fallbackPassphrase == null || fallbackPassphrase.size < 12) return null
        return vault.load(fallbackPassphrase)
    }

    fun clear(account: String) {
        runCatching { native.clear(account) }
        vault.clear()
    }

    companion object {
        fun forUserHome(): SessionCredentialStore {
            val home = Path.of(System.getProperty("user.home"), ".aibrain", "session.enc")
            return SessionCredentialStore(NativeCredentialStore(), SecureTokenVault(home))
        }
    }
}
