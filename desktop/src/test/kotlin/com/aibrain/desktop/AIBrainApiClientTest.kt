package com.aibrain.desktop

import com.sun.net.httpserver.HttpServer
import java.io.IOException
import java.net.InetSocketAddress
import java.nio.charset.StandardCharsets
import java.util.concurrent.CancellationException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import kotlinx.serialization.json.*
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

class AIBrainApiClientTest {
    @Test fun rejectsInsecureNonLocalApiUrls() {
        assertFailsWith<IllegalArgumentException> { AIBrainApiClient.validateBaseUrl("http://example.com") }
        assertFailsWith<IllegalArgumentException> { AIBrainApiClient.validateBaseUrl("https://user:pass@example.com") }
        assertFailsWith<IllegalArgumentException> { AIBrainApiClient.validateBaseUrl("https://example.com/prefix") }
        assertEquals("https", AIBrainApiClient.validateBaseUrl("https://example.com").scheme)
        assertEquals("http", AIBrainApiClient.validateBaseUrl("http://localhost:8000").scheme)
    }

    @Test fun loginAndChatUseAuthenticatedBackendContract() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val seen = mutableListOf<String>()
        server.createContext("/api/v1/auth/login") { exchange ->
            seen += "login:${exchange.requestMethod}"
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"email\":\"test@example.com\""))
            val response = """{"access_token":"test-session-token","user":{}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/providers/chat") { exchange ->
            seen += "chat:${exchange.requestHeaders.getFirst("Authorization")}"
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"task_type\":\"general\""))
            val response = """{"content":"Hello from AIBrain","provider_id":"mock","model_id":"mock-v1","latency_ms":1.0,"metadata":{}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:${server.address.port}/")
            val token = client.login("test@example.com", "not-a-real-password")
            assertEquals("test-session-token", token)
            assertEquals("Hello from AIBrain", client.chat(token, listOf("user" to "Hello"), null))
            assertEquals(listOf("login:POST", "chat:Bearer test-session-token"), seen)
        } finally {
            server.stop(0)
        }
    }

    @Test fun providerPickerIncludesOnlyEnabledProviders() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/v1/providers/catalog") { exchange ->
            assertEquals("Bearer providers-token", exchange.requestHeaders.getFirst("Authorization"))
            val response = """{"providers":[{"id":"openai","enabled":true},{"id":"gemini","enabled":false},{"id":"local","enabled":true}]}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:" + server.address.port)
            assertEquals(listOf("openai", "local"), client.providers("providers-token"))
        } finally {
            server.stop(0)
        }
    }

    @Test fun streamsAuthenticatedServerSentEvents() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/v1/providers/chat/stream") { exchange ->
            assertEquals("Bearer stream-token", exchange.requestHeaders.getFirst("Authorization"))
            val request = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(request.contains("\"role\":\"user\""))
            val response = """data: {"content":"Hello ","provider_id":"mock","model_id":"mock-v1","done":false,"usage":{}}

data: {"content":"world","provider_id":"mock","model_id":"mock-v1","done":true,"usage":{}}

"""
            exchange.responseHeaders.add("Content-Type", "text/event-stream")
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:${server.address.port}")
            val output = StringBuilder()
            client.streamChat("stream-token", listOf("user" to "Hi"), null) { output.append(it) }
            assertEquals("Hello world", output.toString())
        } finally {
            server.stop(0)
        }
    }

    @Test fun cancellationClosesAnActiveSseResponseBody() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val chunkReceived = CountDownLatch(1)
        server.createContext("/api/v1/providers/chat/stream") { exchange ->
            exchange.responseHeaders.add("Content-Type", "text/event-stream")
            exchange.sendResponseHeaders(200, 0)
            try {
                val output = exchange.responseBody
                output.write("data: {\"content\":\"partial\"}\n\n".toByteArray())
                output.flush()
                while (true) {
                    Thread.sleep(25)
                    output.write(": keepalive\n\n".toByteArray())
                    output.flush()
                }
            } catch (_: IOException) {
                // Closing the client response body ends this deliberately open stream.
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
            } finally {
                exchange.close()
            }
        }
        server.start()
        val cancellation = ChatCancellation()
        val failure = AtomicReference<Throwable?>()
        val client = AIBrainApiClient("http://127.0.0.1:${server.address.port}")
        val worker = Thread {
            try {
                client.streamChat("stream-token", listOf("user" to "Hi"), null, cancellation) {
                    if (it == "partial") chunkReceived.countDown()
                }
            } catch (error: Throwable) {
                failure.set(error)
            }
        }
        try {
            worker.start()
            assertTrue(chunkReceived.await(5, TimeUnit.SECONDS))
            cancellation.cancel()
            worker.join(5_000)
            assertFalse(worker.isAlive, "Cancelling the active response should unblock the stream reader")
            assertTrue(failure.get() is CancellationException)
        } finally {
            cancellation.cancel()
            server.stop(0)
        }
    }

    @Test fun readsProfileListsOwnedSessionsAndRevokesOnlySelectedOtherSession() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val calls = mutableListOf<String>()
        val sessionRef = "123e4567-e89b-12d3-a456-426614174000"
        server.createContext("/api/v1/auth/me") { exchange ->
            assertEquals("Bearer account-token", exchange.requestHeaders.getFirst("Authorization"))
            calls += "profile"
            val response = """{"user":{"id":"user-1","email":"test@example.com","display_name":"Tester"}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/auth/sessions") { exchange ->
            assertEquals("Bearer account-token", exchange.requestHeaders.getFirst("Authorization"))
            if (exchange.requestMethod == "GET") {
                calls += "sessions"
                val response = """[{"session_ref":"$sessionRef","is_current":false,"auth_method":"password","created_at":"2026-01-01T00:00:00Z","expires_at":"2026-01-02T00:00:00Z"}]"""
                exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                exchange.responseBody.use { it.write(response.toByteArray()) }
            } else {
                exchange.sendResponseHeaders(405, -1)
                exchange.close()
            }
        }
        server.createContext("/api/v1/auth/sessions/$sessionRef") { exchange ->
            assertEquals("DELETE", exchange.requestMethod)
            assertEquals("Bearer account-token", exchange.requestHeaders.getFirst("Authorization"))
            calls += "revoke"
            val response = """{"status":"revoked","session_ref":"$sessionRef"}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:${server.address.port}")
            assertEquals("test@example.com", client.accountProfile("account-token")["email"]?.jsonPrimitive?.content)
            assertEquals(sessionRef, client.activeSessions("account-token").single()["session_ref"]?.jsonPrimitive?.content)
            client.revokeSession("account-token", sessionRef)
            assertEquals(listOf("profile", "sessions", "revoke"), calls)
            assertFailsWith<IllegalArgumentException> { client.revokeSession("account-token", "not-a-uuid") }
        } finally {
            server.stop(0)
        }
    }

    @Test fun deletesAccountThroughAuthenticatedOwnerEndpoint() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/v1/auth/me") { exchange ->
            assertEquals("DELETE", exchange.requestMethod)
            assertEquals("Bearer delete-account-token", exchange.requestHeaders.getFirst("Authorization"))
            val response = """{"deleted":true}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:${server.address.port}")
            client.deleteAccount("delete-account-token")
        } finally {
            server.stop(0)
        }
    }

    @Test fun createsExecutesAndCancelsOwnerScopedMultiAgentPlans() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val planId = "123e4567-e89b-12d3-a456-426614174000"
        val calls = mutableListOf<String>()
        server.createContext("/api/v1/multi-agent/roles") { exchange ->
            assertEquals("Bearer multi-agent-token", exchange.requestHeaders.getFirst("Authorization"))
            val response = """[{"role_id":"researcher","name":"Researcher"}]"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/multi-agent/plans") { exchange ->
            assertEquals("Bearer multi-agent-token", exchange.requestHeaders.getFirst("Authorization"))
            if (exchange.requestMethod == "POST") {
                val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
                assertTrue(body.contains("\"request\":\"Research and summarize\""))
                assertTrue(body.contains("\"role_id\":\"researcher\""))
                calls += "create"
                val response = """{"id":"$planId","status":"proposed","subtasks":[{"title":"Research","role_id":"researcher","status":"pending"}]}"""
                exchange.sendResponseHeaders(201, response.toByteArray().size.toLong())
                exchange.responseBody.use { it.write(response.toByteArray()) }
            } else {
                calls += "list"
                val response = """[{"id":"$planId","status":"proposed","subtasks":[]}]"""
                exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                exchange.responseBody.use { it.write(response.toByteArray()) }
            }
        }
        server.createContext("/api/v1/multi-agent/plans/$planId/execute") { exchange ->
            assertEquals("POST", exchange.requestMethod)
            calls += "execute"
            val response = """{"id":"$planId","status":"completed","result":{"summary":"Done"}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/multi-agent/plans/$planId/cancel") { exchange ->
            assertEquals("POST", exchange.requestMethod)
            calls += "cancel"
            val response = """{"id":"$planId","status":"cancelled","subtasks":[]}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:" + server.address.port)
            assertEquals("researcher", client.multiAgentRoles("multi-agent-token").single()["role_id"]?.jsonPrimitive?.content)
            val subtasks = listOf(
                Triple("researcher", "Research", "Find reliable sources"),
                Triple("writer", "Summarize", "Write a concise summary"),
            )
            assertEquals("proposed", client.createMultiAgentPlan("multi-agent-token", "Research and summarize", subtasks)["status"]?.jsonPrimitive?.content)
            assertEquals(planId, client.listMultiAgentPlans("multi-agent-token").single()["id"]?.jsonPrimitive?.content)
            assertEquals("completed", client.executeMultiAgentPlan("multi-agent-token", planId)["status"]?.jsonPrimitive?.content)
            assertEquals("cancelled", client.cancelMultiAgentPlan("multi-agent-token", planId)["status"]?.jsonPrimitive?.content)
            assertEquals(listOf("create", "list", "execute", "cancel"), calls)
        } finally {
            server.stop(0)
        }
    }

    @Test fun managesPersonalMemoryOnlyThroughExplicitConsentAndOwnerApis() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val memoryId = "123e4567-e89b-12d3-a456-426614174000"
        val calls = mutableListOf<String>()
        server.createContext("/api/v1/personal/memory/consent/retention") { exchange ->
            assertEquals("PATCH", exchange.requestMethod)
            assertEquals("Bearer memory-token", exchange.requestHeaders.getFirst("Authorization"))
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"retention_days\":90"))
            calls += "retention"
            val response = """{"retention_days":90}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/personal/memory/consent") { exchange ->
            assertEquals("Bearer memory-token", exchange.requestHeaders.getFirst("Authorization"))
            when (exchange.requestMethod) {
                "GET" -> {
                    calls += "consent"
                    val response = """{"status":"active","enabled":true,"retention_days":365}"""
                    exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                    exchange.responseBody.use { it.write(response.toByteArray()) }
                }
                "POST" -> {
                    calls += "grant"
                    val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
                    assertTrue(body.contains("\"retention_days\":365"))
                    val response = """{"consent":{"status":"active"}}"""
                    exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                    exchange.responseBody.use { it.write(response.toByteArray()) }
                }
                "DELETE" -> {
                    assertEquals("purge_existing=true", exchange.requestURI.rawQuery)
                    calls += "revoke-purge"
                    val response = """{"status":"revoked","purged":true}"""
                    exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                    exchange.responseBody.use { it.write(response.toByteArray()) }
                }
                else -> { exchange.sendResponseHeaders(405, -1); exchange.close() }
            }
        }
        server.createContext("/api/v1/personal/memory/export") { exchange ->
            assertEquals("POST", exchange.requestMethod)
            calls += "export"
            val response = """{"records":[{"id":"$memoryId"}]}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/personal/memory/$memoryId") { exchange ->
            assertEquals("DELETE", exchange.requestMethod)
            calls += "delete-one"
            exchange.sendResponseHeaders(204, -1)
            exchange.close()
        }
        server.createContext("/api/v1/personal/memory") { exchange ->
            assertEquals("Bearer memory-token", exchange.requestHeaders.getFirst("Authorization"))
            when (exchange.requestMethod) {
                "GET" -> {
                    calls += "list"
                    val response = """[{"id":"$memoryId","memory_type":"preference","key":"language","value":"English"}]"""
                    exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                    exchange.responseBody.use { it.write(response.toByteArray()) }
                }
                "DELETE" -> {
                    calls += "delete-all"
                    val response = """{"deleted_count":1}"""
                    exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                    exchange.responseBody.use { it.write(response.toByteArray()) }
                }
                else -> { exchange.sendResponseHeaders(405, -1); exchange.close() }
            }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:" + server.address.port)
            assertEquals(true, client.memoryConsent("memory-token")["enabled"]?.jsonPrimitive?.boolean)
            client.grantMemoryConsent("memory-token")
            client.updateMemoryRetention("memory-token", 90)
            assertEquals(memoryId, client.listMemories("memory-token").single()["id"]?.jsonPrimitive?.content)
            assertTrue(client.exportMemories("memory-token")["records"] != null)
            client.deleteMemory("memory-token", memoryId)
            assertEquals(1, client.deleteAllMemories("memory-token")["deleted_count"]?.jsonPrimitive?.int)
            client.revokeMemoryConsent("memory-token", true)
            assertEquals(listOf("consent", "grant", "retention", "list", "export", "delete-one", "delete-all", "revoke-purge"), calls)
        } finally {
            server.stop(0)
        }
    }

    @Test fun listsSecurityPostureAndRevokesPasskeyWithPasswordReauthentication() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val credentialId = "123e4567-e89b-12d3-a456-426614174000"
        val calls = mutableListOf<String>()
        server.createContext("/api/v1/auth/passkeys") { exchange ->
            assertEquals("Bearer security-token", exchange.requestHeaders.getFirst("Authorization"))
            if (exchange.requestMethod == "GET") {
                calls += "passkeys"
                val response = """[{"id":"$credentialId","name":"Laptop","device_type":"single_device","revoked_at":null}]"""
                exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                exchange.responseBody.use { it.write(response.toByteArray()) }
            } else {
                assertEquals("DELETE", exchange.requestMethod)
                val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
                assertTrue(body.contains("\"password\":\"account-password\""))
                calls += "revoke"
                val response = """{"status":"revoked","name":"Laptop"}"""
                exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
                exchange.responseBody.use { it.write(response.toByteArray()) }
            }
        }
        server.createContext("/api/v1/auth/passkeys/recovery-codes/status") { exchange ->
            calls += "recovery"
            val response = """{"remaining":3}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/auth/security-events") { exchange ->
            calls += "events"
            val response = """[{"event_type":"session.created","auth_method":"password","occurred_at":"2026-01-01T00:00:00Z"}]"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:" + server.address.port)
            assertEquals(1, client.passkeys("security-token").size)
            assertEquals(3, client.passkeyRecoveryStatus("security-token")["remaining"]?.jsonPrimitive?.int)
            assertEquals(1, client.securityEvents("security-token").size)
            client.revokePasskey("security-token", credentialId, "account-password".toCharArray())
            assertEquals(listOf("passkeys", "recovery", "events", "revoke"), calls)
        } finally {
            server.stop(0)
        }
    }

    @Test fun submitsWebAuthnRegistrationAndAuthenticationCeremonyPayloadsToBackend() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val calls = mutableListOf<String>()
        server.createContext("/api/v1/auth/passkeys/registration/options") { exchange ->
            assertEquals("POST", exchange.requestMethod)
            assertEquals("Bearer ceremony-token", exchange.requestHeaders.getFirst("Authorization"))
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"password\":\"account-password\""))
            calls += "registration-options"
            val response = """{"challenge_record_id":"registration-challenge","options":{"challenge":"abc"}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/auth/passkeys/registration/verify") { exchange ->
            assertEquals("Bearer ceremony-token", exchange.requestHeaders.getFirst("Authorization"))
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"challenge_record_id\":\"registration-challenge\""))
            assertTrue(body.contains("\"credential\":{\"id\":\"credential-id\"}"))
            calls += "registration-verify"
            val response = """{"passkey":{"id":"record-1","name":"Desktop"}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/auth/passkeys/authentication/options") { exchange ->
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"email\":\"test@example.com\""))
            calls += "authentication-options"
            val response = """{"challenge_record_id":"authentication-challenge","options":{"challenge":"def"}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.createContext("/api/v1/auth/passkeys/authentication/verify") { exchange ->
            val body = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(body.contains("\"challenge_record_id\":\"authentication-challenge\""))
            assertTrue(body.contains("\"assertion\":{\"id\":\"credential-id\"}"))
            calls += "authentication-verify"
            val response = """{"access_token":"passkey-session-token","user":{}}"""
            exchange.sendResponseHeaders(200, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:" + server.address.port)
            val registration = client.passkeyRegistrationOptions("ceremony-token", "account-password".toCharArray())
            assertEquals("registration-challenge", registration["challenge_record_id"]?.jsonPrimitive?.content)
            val credential = buildJsonObject { put("id", "credential-id") }
            assertEquals("Desktop", client.verifyPasskeyRegistration(
                "ceremony-token", "registration-challenge", credential, "Desktop"
            )["passkey"]?.jsonObject?.get("name")?.jsonPrimitive?.content)
            val authentication = client.passkeyAuthenticationOptions("test@example.com")
            assertEquals("authentication-challenge", authentication["challenge_record_id"]?.jsonPrimitive?.content)
            assertEquals("passkey-session-token", client.verifyPasskeyAuthentication(
                "test@example.com", "authentication-challenge", credential
            ))
            assertEquals(listOf(
                "registration-options", "registration-verify",
                "authentication-options", "authentication-verify",
            ), calls)
        } finally {
            server.stop(0)
        }
    }

    @Test fun unauthorizedResponsesBecomeSessionExpired() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/v1/providers/catalog") { exchange ->
            val response = """{"detail":"Unauthorized"}"""
            exchange.sendResponseHeaders(401, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://localhost:${server.address.port}/")
            assertFailsWith<SessionExpiredException> { client.providers("expired-token") }
        } finally {
            server.stop(0)
        }
    }

    @Test fun serverErrorDetailsAreNotExposedToTheDesktopUi() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/v1/auth/me") { exchange ->
            val response = """{"detail":"Traceback with internal credential value"}"""
            exchange.sendResponseHeaders(500, response.toByteArray().size.toLong())
            exchange.responseBody.use { it.write(response.toByteArray()) }
        }
        server.start()
        try {
            val client = AIBrainApiClient("http://127.0.0.1:${server.address.port}")
            val error = assertFailsWith<ApiException> { client.accountProfile("safe-test-token") }
            assertEquals("Request failed (HTTP 500)", error.message)
            assertFalse(error.message.orEmpty().contains("credential"))
        } finally {
            server.stop(0)
        }
    }
}
