package com.aibrain.desktop

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull

class NativeCredentialStoreTest {
    @Test fun linuxUsesSecretServiceAndSecretIsNotAnArgument() {
        var savedCommand: List<String>? = null
        var savedInput: String? = null
        val runner = CredentialStoreCommandRunner { command, input ->
            savedCommand = command
            savedInput = input
            ProcessResult(0, "test-token\n")
        }
        val store = NativeCredentialStore("linux", runner)

        store.save("owner@example.com", "test-token")
        assertEquals("secret-tool", savedCommand!!.first())
        assertEquals("test-token", savedInput)
        assertEquals(null, savedCommand!!.find { it == "test-token" })

        assertEquals("test-token", store.load("owner@example.com"))
    }

    @Test fun macKeychainUsesSecurityService() {
        val commands = mutableListOf<List<String>>()
        val runner = CredentialStoreCommandRunner { command, _ ->
            commands += command
            if (command.contains("find-generic-password")) ProcessResult(0, "test-token\n")
            else ProcessResult(0)
        }
        val store = NativeCredentialStore("mac os x", runner)

        store.save("owner@example.com", "test-token")
        assertEquals("test-token", store.load("owner@example.com"))
        store.clear("owner@example.com")

        assertEquals("/usr/bin/security", commands.first().first())
        assertEquals(true, commands.any { it.contains("add-generic-password") })
        assertEquals(true, commands.any { it.contains("find-generic-password") })
        assertEquals(true, commands.none { it.contains("test-token") })
    }

    @Test fun windowsUsesCredentialManagerAndDoesNotPutSecretInArguments() {
        val commands = mutableListOf<List<String>>()
        val runner = CredentialStoreCommandRunner { command, input ->
            commands += command
            ProcessResult(0, if (input == null) "test-token" else "")
        }
        val store = NativeCredentialStore("windows 11", runner)

        store.save("owner@example.com", "test-token")
        assertEquals(true, commands.first().none { it.contains("test-token") })
        store.clear("owner@example.com")
        assertEquals(true, commands.any { command -> command.any { it.contains("powershell.exe") } })
    }

    @Test fun missingCredentialReturnsNull() {
        val runner = CredentialStoreCommandRunner { _, _ -> ProcessResult(1, "", "No matching credential was found") }
        val store = NativeCredentialStore("linux", runner)
        assertNull(store.load("missing@example.com"))
    }

    @Test fun lockedCredentialStoreFailsClosed() {
        val runner = CredentialStoreCommandRunner { _, _ -> ProcessResult(44, "", "Credential store is locked") }
        val store = NativeCredentialStore("linux", runner)
        assertFailsWith<CredentialStoreException.Inaccessible> { store.load("owner@example.com") }
    }

    @Test fun inaccessibleOrUnsupportedStoreIsUnavailable() {
        val unavailableRunner = CredentialStoreCommandRunner { _, _ -> ProcessResult(127, "", "secret-tool: command not found") }
        assertFailsWith<CredentialStoreException.Unavailable> {
            NativeCredentialStore("linux", unavailableRunner).save("owner@example.com", "test-token")
        }

        assertFailsWith<CredentialStoreException.Unavailable> {
            NativeCredentialStore("freebsd", CredentialStoreCommandRunner { _, _ -> ProcessResult(0) })
                .load("owner@example.com")
        }
    }
}
