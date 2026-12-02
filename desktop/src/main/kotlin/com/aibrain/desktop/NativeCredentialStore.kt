package com.aibrain.desktop

import java.nio.charset.StandardCharsets

sealed class CredentialStoreException(message: String, cause: Throwable? = null) : Exception(message, cause) {
    class Unavailable(message: String, cause: Throwable? = null) : CredentialStoreException(message, cause)
    class Inaccessible(message: String, cause: Throwable? = null) : CredentialStoreException(message, cause)
}

interface CredentialStore {
    fun save(account: String, secret: String)
    fun load(account: String): String?
    fun clear(account: String)
}

fun interface CredentialStoreCommandRunner {
    fun run(command: List<String>, input: String?): ProcessResult
}

data class ProcessResult(val exitCode: Int, val stdout: String = "", val stderr: String = "")

object SystemCredentialStoreCommandRunner : CredentialStoreCommandRunner {
    override fun run(command: List<String>, input: String?): ProcessResult {
        val process = ProcessBuilder(command)
            .redirectErrorStream(false)
            .start()
        if (input != null) {
            process.outputStream.bufferedWriter(StandardCharsets.UTF_8).use { writer ->
                writer.write(input)
                writer.flush()
            }
        } else {
            process.outputStream.close()
        }
        val stdout = process.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
        val stderr = process.errorStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
        val exitCode = process.waitFor()
        return ProcessResult(exitCode, stdout, stderr)
    }
}

class NativeCredentialStore(
    private val platform: String = System.getProperty("os.name", "unknown").lowercase(),
    private val runner: CredentialStoreCommandRunner = SystemCredentialStoreCommandRunner,
) : CredentialStore {
    override fun save(account: String, secret: String) {
        require(account.isNotBlank()) { "Credential account is empty" }
        require(secret.isNotBlank()) { "Credential secret is empty" }
        val result = when {
            platform.contains("win") -> saveWindows(account, secret)
            platform.contains("mac") -> saveMac(account, secret)
            platform.contains("linux") || platform.contains("unix") -> saveLinux(account, secret)
            else -> throw CredentialStoreException.Unavailable("Native credential storage is unsupported on this platform")
        }
        if (result.exitCode != 0) unavailable("save", result)
    }

    override fun load(account: String): String? {
        require(account.isNotBlank()) { "Credential account is empty" }
        val result = when {
            platform.contains("win") -> loadWindows(account)
            platform.contains("mac") -> loadMac(account)
            platform.contains("linux") || platform.contains("unix") -> loadLinux(account)
            else -> throw CredentialStoreException.Unavailable("Native credential storage is unsupported on this platform")
        }
        if (result.exitCode == 44 || result.stderr.contains("lock", ignoreCase = true)) {
            throw CredentialStoreException.Inaccessible("The native credential store is locked or inaccessible")
        }
        if (result.exitCode != 0) {
            if (result.stderr.contains("not found", ignoreCase = true) ||
                result.stderr.contains("could not be found", ignoreCase = true) ||
                result.stdout.isBlank()) return null
            unavailable("load", result)
        }
        val secret = result.stdout.trimEnd('\r', '\n')
        return secret.takeIf { it.isNotBlank() }
    }

    override fun clear(account: String) {
        require(account.isNotBlank()) { "Credential account is empty" }
        val result = when {
            platform.contains("win") -> clearWindows(account)
            platform.contains("mac") -> clearMac(account)
            platform.contains("linux") || platform.contains("unix") -> clearLinux(account)
            else -> throw CredentialStoreException.Unavailable("Native credential storage is unsupported on this platform")
        }
        if (result.exitCode != 0 && result.exitCode != 44) unavailable("clear", result)
    }

    private fun saveWindows(account: String, secret: String): ProcessResult {
        val script = $$"""
            $source = @'
            using System;
            using System.Runtime.InteropServices;
            public class AIBrainCredential {
                [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
                public struct CREDENTIAL {
                    public uint Flags; public uint Type; public string TargetName; public string Comment;
                    public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
                    public uint CredentialBlobSize; public IntPtr CredentialBlob; public uint Persist;
                    public uint AttributeCount; public IntPtr Attributes; public string TargetAlias; public string UserName;
                }
                [DllImport("Advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
                public static extern bool CredWrite(ref CREDENTIAL credential, uint flags);
                [DllImport("Advapi32.dll", SetLastError=true)]
                public static extern bool CredFree(IntPtr buffer);
            }
            '@
            Add-Type -TypeDefinition $source
            $account = [Environment]::GetEnvironmentVariable('AIBRAIN_CREDENTIAL_ACCOUNT')
            $secret = [Console]::In.ReadToEnd().TrimEnd("`r", "`n")
            $bytes = [Text.Encoding]::Unicode.GetBytes($secret)
            $blob = Marshal.AllocHGlobal($bytes.Length)
            try {
                Marshal.Copy($bytes, 0, $blob, $bytes.Length)
                $cred = New-Object AIBrainCredential+CREDENTIAL
                $cred.Type = 1; $cred.TargetName = 'AIBrain:' + $account
                $cred.CredentialBlobSize = $bytes.Length; $cred.CredentialBlob = $blob
                $cred.Persist = 2; $cred.UserName = $account
                if (-not [AIBrainCredential]::CredWrite([ref]$cred, 0)) { exit 1 }
            } finally { [GC]::Collect(); Marshal.FreeHGlobal($blob) }
        """.trimIndent()
        val encoded = java.util.Base64.getEncoder().encodeToString(script.toByteArray(StandardCharsets.UTF_16LE))
        return runner.run(
            listOf("cmd.exe", "/d", "/c", "set \"AIBRAIN_CREDENTIAL_ACCOUNT=${account.replace("\"", "")}\"&& powershell.exe -NoProfile -NonInteractive -EncodedCommand $encoded"),
            secret,
        )
    }

    private fun loadWindows(account: String): ProcessResult {
        val script = $$"""
            $source = @'
            using System;
            using System.Runtime.InteropServices;
            public class AIBrainCredential {
                [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
                public struct CREDENTIAL {
                    public uint Flags; public uint Type; public string TargetName; public string Comment;
                    public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
                    public uint CredentialBlobSize; public IntPtr CredentialBlob; public uint Persist;
                    public uint AttributeCount; public IntPtr Attributes; public string TargetAlias; public string UserName;
                }
                [DllImport("Advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
                public static extern bool CredRead(string target, uint type, out IntPtr credential);
                [DllImport("Advapi32.dll", SetLastError=true)]
                public static extern bool CredFree(IntPtr buffer);
            }
            '@
            Add-Type -TypeDefinition $source
            $account = [Environment]::GetEnvironmentVariable('AIBRAIN_CREDENTIAL_ACCOUNT')
            $ptr = [IntPtr]::Zero
            if ([AIBrainCredential]::CredRead('AIBrain:' + $account, 1, [ref]$ptr)) {
                $cred = [Marshal]::PtrToStructure($ptr, [type]AIBrainCredential+CREDENTIAL)
                $bytes = New-Object byte[] $cred.CredentialBlobSize
                [Marshal]::Copy($cred.CredentialBlob, $bytes, 0, $cred.CredentialBlobSize)
                [Console]::Write([Text.Encoding]::Unicode.GetString($bytes))
                [AIBrainCredential]::CredFree($ptr)
            } else { exit 2 }
        """.trimIndent()
        return runner.run(
            listOf("cmd.exe", "/d", "/c", "set \"AIBRAIN_CREDENTIAL_ACCOUNT=${account.replace("\"", "")}\"&& powershell.exe -NoProfile -NonInteractive -EncodedCommand " + java.util.Base64.getEncoder().encodeToString(script.toByteArray(StandardCharsets.UTF_16LE))),
            null,
        )
    }

    private fun clearWindows(account: String): ProcessResult {
        val script = $$"""
            $source = @'
            using System;
            using System.Runtime.InteropServices;
            public class AIBrainCredential {
                [DllImport("Advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
                public static extern bool CredDelete(string target, uint type, uint flags);
            }
            '@
            Add-Type -TypeDefinition $source
            $account = [Environment]::GetEnvironmentVariable('AIBRAIN_CREDENTIAL_ACCOUNT')
            if (-not [AIBrainCredential]::CredDelete('AIBrain:' + $account, 1, 0)) { exit 2 }
        """.trimIndent()
        val encoded = java.util.Base64.getEncoder().encodeToString(script.toByteArray(StandardCharsets.UTF_16LE))
        return runner.run(
            listOf("cmd.exe", "/d", "/c", "set \"AIBRAIN_CREDENTIAL_ACCOUNT=${account.replace("\"", "")}\"&& powershell.exe -NoProfile -NonInteractive -EncodedCommand $encoded"),
            null,
        )
    }

    private fun saveMac(account: String, secret: String): ProcessResult =
        runner.run(listOf("/usr/bin/security", "add-generic-password", "-U", "-a", account, "-s", SERVICE, "-w"), secret)

    private fun loadMac(account: String): ProcessResult =
        runner.run(listOf("/usr/bin/security", "find-generic-password", "-w", "-a", account, "-s", SERVICE), null)

    private fun clearMac(account: String): ProcessResult =
        runner.run(listOf("/usr/bin/security", "delete-generic-password", "-a", account, "-s", SERVICE), null)

    private fun saveLinux(account: String, secret: String): ProcessResult =
        runner.run(listOf("secret-tool", "store", "--label=AIBrain desktop session", "service", SERVICE, "account", account), secret)

    private fun loadLinux(account: String): ProcessResult =
        runner.run(listOf("secret-tool", "lookup", "service", SERVICE, "account", account), null)

    private fun clearLinux(account: String): ProcessResult =
        runner.run(listOf("secret-tool", "clear", "service", SERVICE, "account", account), null)

    private fun unavailable(operation: String, result: ProcessResult): Nothing {
        val detail = result.stderr.lineSequence().firstOrNull()?.trim()?.take(160)
        throw CredentialStoreException.Unavailable(
            "Native credential storage could not $operation the session",
            detail?.let { IllegalStateException(detail) },
        )
    }

    companion object {
        private const val SERVICE = "com.aibrain.desktop"
    }
}

