package com.aibrain.data

import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.MediaType.Companion.toMediaType
import org.junit.Assert.assertEquals
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

class AIBrainApiContractTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun login_contract() = runTest {
        val server = MockWebServer()
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""{"access_token":"test-token","user":{"id":"u1","email":"owner@example.com","display_name":null}}""")
        )
        server.start()
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(AIBrainApi::class.java)
        try {
            val response = api.login(LoginRequest("owner@example.com", "safe-password"))
            assertEquals("test-token", response.access_token)
        } finally {
            server.close()
        }
    }

    @Test
    fun chat_contract_exposes_provider_and_model() = runTest {
        val server = MockWebServer()
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""{"content":"Hello","provider_id":"mock","model_id":"mock-chat-v1","latency_ms":1.0,"metadata":{}}""")
        )
        server.start()
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(AIBrainApi::class.java)
        try {
            val response = api.chat(
                "Bearer test-token",
                ChatRequest(messages = listOf(ChatMessage("user", "Hello"))),
            )
            assertEquals("mock", response.provider_id)
            assertEquals("mock-chat-v1", response.model_id)
        } finally {
            server.close()
        }
    }
}
