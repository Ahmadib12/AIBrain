package com.aibrain.desktop

import com.sun.net.httpserver.HttpServer
import java.net.InetSocketAddress
import java.nio.charset.StandardCharsets
import kotlin.test.Test
import kotlin.test.assertEquals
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

    @Test fun streamsAuthenticatedServerSentEvents() {
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/v1/providers/chat/stream") { exchange ->
            assertEquals("Bearer stream-token", exchange.requestHeaders.getFirst("Authorization"))
            val request = exchange.requestBody.readBytes().toString(StandardCharsets.UTF_8)
            assertTrue(request.contains("\\"role\\":\\"user\\""))
            val response = """data: {"content":"Hello ","provider_id":"mock","model_id":"mock-v1","done":false,"usage":{}}\\n\\ndata: {"content":"world","provider_id":"mock","model_id":"mock-v1","done":true,"usage":{}}\\n\\n"""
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
}
