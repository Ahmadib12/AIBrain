package com.aibrain.ui

import androidx.compose.ui.test.assertExists
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.waitUntil
import com.aibrain.data.AIBrainApi
import com.aibrain.data.AIBrainRepository
import com.aibrain.data.SessionStorage
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import androidx.test.ext.junit.runners.AndroidJUnit4

@RunWith(AndroidJUnit4::class)
class AIBrainJourneyTest {
    @get:Rule
    val composeRule = createComposeRule()

    private lateinit var server: MockWebServer
    private lateinit var storage: JourneySessionStorage

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        storage = JourneySessionStorage()
        val client = OkHttpClient()
        val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(client)
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(AIBrainApi::class.java)
        val repository = AIBrainRepository(
            api = api,
            sessionStore = storage,
            httpClient = client,
            baseUrl = server.url("/").toString(),
        )
        composeRule.setContent { AIBrainNavigation(repository) }
    }

    @After
    fun tearDown() {
        server.close()
    }

    @Test
    fun login_stream_task_memory_decision_logout_journey() {
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"journey-token","user":{"id":"user-1","email":"owner@example.com"}}""",
            ),
        )
        server.enqueue(
            MockResponse()
                .setHeader("Content-Type", "text/event-stream")
                .setBody(
                    "data: {\"content\":\"Hello \",\"provider_id\":\"mock\",\"model_id\":\"mock-model\"}\n\n" +
                        "data: {\"content\":\"from server\",\"provider_id\":\"mock\",\"model_id\":\"mock-model\"}\n\n" +
                        "data: {\"provider_id\":\"mock\",\"model_id\":\"mock-model\",\"done\":true}\n\n",
                ),
        )
        server.enqueue(MockResponse().setResponseCode(201).setBody(plan("planned")))
        server.enqueue(MockResponse().setBody(plan("completed")))
        server.enqueue(
            MockResponse().setBody(
                """{"status":"active","enabled":true,"policy_version":1,"retention_days":365}""",
            ),
        )
        server.enqueue(MockResponse().setBody(memoryList()))
        server.enqueue(MockResponse().setBody(twin()))
        server.enqueue(MockResponse().setBody(candidateList()))
        server.enqueue(MockResponse().setBody(candidate("approved")))
        server.enqueue(MockResponse().setBody(memoryList()))
        server.enqueue(MockResponse().setBody(twin()))
        server.enqueue(MockResponse().setBody("""{"status":"logged_out"}"""))

        composeRule.onNodeWithText("Sign in to AIBrain").assertExists()
        composeRule.onNodeWithText("Email").performTextInput("owner@example.com")
        composeRule.onNodeWithText("Password").performTextInput("valid-password")
        composeRule.onNodeWithText("Sign in").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Conversation").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals("journey-token", storage.token())

        composeRule.onNodeWithText("Message").performTextInput("Say hello")
        composeRule.onNodeWithText("Send").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Hello from server").fetchSemanticsNodes().isNotEmpty()
        }

        composeRule.onNodeWithText("Agents").performClick()
        composeRule.onNodeWithText("Agent task").performTextInput("Research a topic")
        composeRule.onNodeWithText("Create plan").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Plan plan-1").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Execute plan").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Status: completed").fetchSemanticsNodes().isNotEmpty()
        }

        composeRule.onNodeWithText("Memory").performClick()
        composeRule.onNodeWithText("Refresh approved memories").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Confirmed • source: user • confidence: 1.0")
                .fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Refresh candidates").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Proposed (unapproved): communication_style")
                .fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithTag("memory-list")
            .performScrollToNode(hasText("Proposed (unapproved): communication_style"))
        composeRule.onNodeWithText("Approve memory").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Proposed (unapproved): communication_style")
                .fetchSemanticsNodes().isEmpty()
        }

        composeRule.onNodeWithText("Conversation").performClick()
        composeRule.onNodeWithText("Logout").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Sign in to AIBrain").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(null, storage.token())
        assertEquals(12, server.requestCount)
    }

    private fun plan(status: String) =
        """{"id":"plan-1","status":"$status","subtasks":[{"id":"sub-1","role_id":"research","title":"Research","goal":"Investigate","ordinal":0,"status":"$status","result":null}]}"""

    private fun memoryList() =
        """[{"id":"memory-1","memory_type":"preference","key":"communication_style","value":"concise","source":"user","confidence":1.0,"status":"active"}]"""

    private fun twin() =
        """{"schema_version":1,"generated_at":"2026-01-01T00:00:00Z","consent_policy_version":1,"preferences":[{"memory_id":"memory-1","key":"communication_style","value":"concise","source":"user","confidence":1.0,"created_at":"2026-01-01T00:00:00Z","updated_at":"2026-01-01T00:00:00Z","record_kind":"preference","fact_status":"confirmed"}],"goals":[],"projects":[],"excluded_record_count":0,"inferred_record_count":0}"""

    private fun candidate(status: String) =
        """{"id":"candidate-1","candidate_type":"preference","key":"communication_style","value":"concise","source":"conversation","confidence":0.9,"importance":0.8,"status":"$status","provenance":{}}"""

    private fun candidateList() = "[${candidate("pending")}]"
}

private class JourneySessionStorage : SessionStorage {
    private var accessToken: String? = null

    override fun saveToken(token: String) {
        accessToken = token
    }

    override fun token(): String? = accessToken

    override fun clear() {
        accessToken = null
    }

    override fun saveDraft(draft: String) = Unit
    override fun draft(): String = ""
    override fun clearDraft() = Unit
}
