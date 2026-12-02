package com.aibrain.desktop

import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull

class SessionCredentialStoreTest {
    @Test fun nativeStorageIsPreferred() {
        var nativeSecret: String? = null
        val native = object : CredentialStore {
            override fun save(account: String, secret: String) { nativeSecret = secret }
            override fun load(account: String): String? = nativeSecret
            override fun clear(account: String) { nativeSecret = null }
        }
        val directory = Files.createTempDirectory("aibrain-session-store")
        val store = SessionCredentialStore(native, SecureTokenVault(directory.resolve("session.enc")))

        val mode = store.save("owner@example.com", "native-token", CharArray(0))

        assertEquals(SessionCredentialStorageMode.NATIVE, mode)
        assertEquals("native-token", store.load("owner@example.com", null))
    }

    @Test fun unavailableNativeStoreFallsBackToEncryptedVault() {
        val native = object : CredentialStore {
            override fun save(account: String, secret: String) {
                throw CredentialStoreException.Unavailable("No native secret service")
            }
            override fun load(account: String): String? = null
            override fun clear(account: String) = Unit
        }
        val directory = Files.createTempDirectory("aibrain-session-store-fallback")
        val vault = SecureTokenVault(directory.resolve("session.enc"))
        val store = SessionCredentialStore(native, vault)
        val passphrase = "fallback-test-passphrase".toCharArray()

        val mode = store.save("owner@example.com", "vault-token", passphrase)

        assertEquals(SessionCredentialStorageMode.ENCRYPTED_VAULT, mode)
        assertEquals("vault-token", store.load("owner@example.com", passphrase))
    }

    @Test fun fallbackPassphraseIsRequiredWhenNativeIsUnavailable() {
        val native = object : CredentialStore {
            override fun save(account: String, secret: String) {
                throw CredentialStoreException.Unavailable("No native secret service")
            }
            override fun load(account: String): String? = null
            override fun clear(account: String) = Unit
        }
        val directory = Files.createTempDirectory("aibrain-session-store-no-passphrase")
        val store = SessionCredentialStore(native, SecureTokenVault(directory.resolve("session.enc")))

        assertFailsWith<IllegalArgumentException> {
            store.save("owner@example.com", "vault-token", CharArray(0))
        }
    }

    @Test fun lockedNativeStoreCanUseVaultFallback() {
        val native = object : CredentialStore {
            override fun save(account: String, secret: String) {
                throw CredentialStoreException.Inaccessible("Locked")
            }
            override fun load(account: String): String? {
                throw CredentialStoreException.Inaccessible("Locked")
            }
            override fun clear(account: String) = Unit
        }
        val directory = Files.createTempDirectory("aibrain-session-store-locked")
        val passphrase = "locked-fallback-passphrase".toCharArray()
        val vault = SecureTokenVault(directory.resolve("session.enc"))
        val store = SessionCredentialStore(native, vault)

        assertEquals(SessionCredentialStorageMode.ENCRYPTED_VAULT,
            store.save("owner@example.com", "vault-token", passphrase))
        assertEquals("vault-token", store.load("owner@example.com", passphrase))
    }

    @Test fun clearInvalidatesBothNativeAndVaultState() {
        var nativeSecret: String? = "native-token"
        val native = object : CredentialStore {
            override fun save(account: String, secret: String) { nativeSecret = secret }
            override fun load(account: String): String? = nativeSecret
            override fun clear(account: String) { nativeSecret = null }
        }
        val directory = Files.createTempDirectory("aibrain-session-store-clear")
        val vault = SecureTokenVault(directory.resolve("session.enc"))
        val passphrase = "clear-test-passphrase".toCharArray()
        val store = SessionCredentialStore(native, vault)
        store.save("owner@example.com", "native-token", passphrase)

        store.clear("owner@example.com")

        assertNull(native.load("owner@example.com"))
        assertNull(store.load("owner@example.com", passphrase))
    }
}
