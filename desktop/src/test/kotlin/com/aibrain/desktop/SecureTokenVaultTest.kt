package com.aibrain.desktop

import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull

class SecureTokenVaultTest {
    @Test fun encryptedSessionRoundTripsAndCanBeCleared() {
        val directory = Files.createTempDirectory("aibrain-vault-test")
        val vault = SecureTokenVault(directory.resolve("session.enc"))
        val passphrase = "a-strong-test-passphrase".toCharArray()
        vault.save("opaque-session-token", passphrase)
        assertEquals("opaque-session-token", vault.load(passphrase))
        vault.clear()
        assertNull(vault.load(passphrase))
    }

    @Test fun wrongPassphraseCannotDecryptSession() {
        val directory = Files.createTempDirectory("aibrain-vault-test")
        val vault = SecureTokenVault(directory.resolve("session.enc"))
        vault.save("opaque-session-token", "correct-test-passphrase".toCharArray())
        assertFailsWith<IllegalArgumentException> {
            vault.load("incorrect-test-passphrase".toCharArray())
        }
    }

    @Test fun tamperedCiphertextIsRejected() {
        val directory = Files.createTempDirectory("aibrain-vault-test")
        val file = directory.resolve("session.enc")
        val vault = SecureTokenVault(file)
        val passphrase = "correct-test-passphrase".toCharArray()
        vault.save("opaque-session-token", passphrase)
        val bytes = Files.readAllBytes(file)
        bytes[bytes.lastIndex] = (bytes.last().toInt() xor 1).toByte()
        Files.write(file, bytes)
        assertFailsWith<IllegalArgumentException> { vault.load(passphrase) }
    }
}
