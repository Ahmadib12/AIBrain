package com.aibrain.ui

import android.net.Uri
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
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
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import androidx.test.ext.junit.runners.AndroidJUnit4
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
class AIBrainJourneyTest {
    @get:Rule
    val composeRule = createComposeRule()

    private lateinit var server: MockWebServer
    private lateinit var storage: JourneySessionStorage
    private lateinit var repository: AIBrainRepository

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
        repository = AIBrainRepository(
            api = api,
            sessionStore = storage,
            httpClient = client,
            baseUrl = server.url("/").toString(),
        )
    }

    @After
    fun tearDown() {
        server.close()
    }

    @Test
    fun login_stream_task_memory_decision_logout_journey() {
        showNavigation()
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
        server.enqueue(MockResponse().setResponseCode(201).setBody(plan("proposed")))
        server.enqueue(
            MockResponse()
                .setBody(plan("completed"))
                .setBodyDelay(1, TimeUnit.SECONDS),
        )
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
        composeRule.onNodeWithText("Review plan").performClick()
        composeRule.onNodeWithText("Review plan before execution").assertExists()
        composeRule.onNodeWithText("Research a topic", substring = true).assertExists()
        composeRule.onNodeWithText("Role: research", substring = true).assertExists()
        composeRule.onNodeWithText("Goal: Investigate", substring = true).assertExists()
        assertEquals(3, server.requestCount)
        composeRule.onNodeWithText("Cancel").performClick()
        assertEquals(3, server.requestCount)
        composeRule.onNodeWithText("Review plan").performClick()
        composeRule.onNodeWithText("Execute plan").performClick()
        composeRule.onNodeWithText("Review plan").assertIsNotEnabled()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Status: completed").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(4, server.requestCount)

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
        """{"id":"plan-1","status":"$status","request":{"request":"Research a topic","max_concurrency":4},"subtasks":[{"id":"sub-1","role_id":"research","title":"Research","goal":"Investigate","ordinal":0,"status":"$status","dependencies":[],"result":null}]}"""

    private fun memoryList() =
        """[{"id":"memory-1","memory_type":"preference","key":"communication_style","value":"concise","source":"user","confidence":1.0,"status":"active"}]"""

    private fun twin() =
        """{"schema_version":1,"generated_at":"2026-01-01T00:00:00Z","consent_policy_version":1,"preferences":[{"memory_id":"memory-1","key":"communication_style","value":"concise","source":"user","confidence":1.0,"created_at":"2026-01-01T00:00:00Z","updated_at":"2026-01-01T00:00:00Z","record_kind":"preference","fact_status":"confirmed"}],"goals":[],"projects":[],"excluded_record_count":0,"inferred_record_count":0}"""

    private fun candidate(status: String) =
        """{"id":"candidate-1","candidate_type":"preference","key":"communication_style","value":"concise","source":"conversation","confidence":0.9,"importance":0.8,"status":"$status","provenance":{}}"""

    private fun candidateList() = "[${candidate("pending")}]"

    private fun showNavigation() {
        composeRule.setContent { AIBrainNavigation(repository) }
    }

    private fun signInAndOpenAgents() {
        showNavigation()
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"journey-token","user":{"id":"user-1","email":"owner@example.com"}}""",
            ),
        )
        composeRule.onNodeWithText("Email").performTextInput("owner@example.com")
        composeRule.onNodeWithText("Password").performTextInput("valid-password")
        composeRule.onNodeWithText("Sign in").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Conversation").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Agents").performClick()
    }

    @Test
    fun plan_review_can_be_dismissed_without_execution_and_confirmation_executes_once() {
        signInAndOpenAgents()
        server.enqueue(MockResponse().setResponseCode(201).setBody(plan("proposed")))
        server.enqueue(
            MockResponse()
                .setBody(plan("completed"))
                .setBodyDelay(1, TimeUnit.SECONDS),
        )

        composeRule.onNodeWithText("Agent task").performTextInput("Research a topic")
        composeRule.onNodeWithText("Create plan").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Plan plan-1").fetchSemanticsNodes().isNotEmpty()
        }

        composeRule.onNodeWithText("Review plan").performClick()
        composeRule.onNodeWithText("Research a topic", substring = true).assertExists()
        composeRule.onNodeWithText("Goal: Investigate", substring = true).assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        assertEquals(2, server.requestCount)

        composeRule.onNodeWithText("Review plan").performClick()
        composeRule.onNodeWithText("Execute plan").performClick()
        composeRule.onNodeWithText("Review plan").assertIsNotEnabled()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Status: completed").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(3, server.requestCount)
        val requests = (1..3).map { server.takeRequest() }
        assertEquals(
            listOf(
                "/api/v1/auth/login",
                "/api/v1/multi-agent/plans",
                "/api/v1/multi-agent/plans/plan-1/execute",
            ),
            requests.map { it.path },
        )
    }

    @Test
    fun memory_consent_is_only_granted_after_explicit_confirmation() {
        storage.saveToken("journey-token")
        composeRule.setContent { MemoryScreen(repository, {}) }
        server.enqueue(
            MockResponse().setBody(
                """{"consent":{"status":"active","enabled":true,"policy_version":1,"retention_days":180,"granted_at":"2026-01-01T00:00:00Z","revoked_at":null},"notice":"Consent notice"}""",
            ),
        )

        composeRule.onNodeWithText("Enable personal memory").performClick()
        composeRule.onNodeWithText("Personal memory lets AIBrain use saved information to personalize assistance. Saved data can include preferences, goals, context, projects, and related source and change-history details for this account.")
            .assertExists()
        composeRule.onNodeWithText("Not now").performClick()
        assertEquals(0, server.requestCount)

        composeRule.onNodeWithText("Enable personal memory").performClick()
        composeRule.onNodeWithText("Grant consent").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Consent: active").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Retention policy: 180 days").assertExists()
        assertEquals(1, server.requestCount)
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/v1/personal/memory/consent", request.path)
        assertEquals("Bearer journey-token", request.getHeader("Authorization"))
        assertTrue(request.body.readUtf8().contains("\"retention_days\":365"))
    }

    @Test
    fun memory_export_uses_chosen_destination_and_reports_cancel_empty_and_error() {
        storage.saveToken("journey-token")
        var pickerResult: ((Uri?) -> Unit)? = null
        var savedExport: String? = null
        val picker = MemoryExportPicker { result -> pickerResult = result }
        val writer = MemoryExportWriter { _, content ->
            savedExport = content.toString(Charsets.UTF_8)
        }
        composeRule.setContent { MemoryScreen(repository, {}, picker, writer) }

        composeRule.onNodeWithText("Export my memory data").performClick()
        composeRule.runOnIdle { pickerResult?.invoke(null) }
        composeRule.onNodeWithText("Export cancelled").assertExists()
        assertEquals(0, server.requestCount)

        server.enqueue(
            MockResponse().setBody(
                """{"schema_version":3,"user_id":"owner-1","exported_at":"2026-01-01T00:00:00Z","consent":{"status":"not_granted"},"memories":[],"change_history":[]}""",
            ),
        )
        composeRule.onNodeWithText("Export my memory data").performClick()
        composeRule.runOnIdle { pickerResult?.invoke(Uri.parse("content://chosen/export.json")) }
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Export saved; no memory records were present")
                .fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue(savedExport.orEmpty().contains("\"user_id\":\"owner-1\""))
        val emptyExportRequest = server.takeRequest()
        assertEquals("POST", emptyExportRequest.method)
        assertEquals("/api/v1/personal/memory/export", emptyExportRequest.path)
        assertEquals("Bearer journey-token", emptyExportRequest.getHeader("Authorization"))

        server.enqueue(
            MockResponse().setBody(
                """{"schema_version":3,"user_id":"owner-1","exported_at":"2026-01-01T00:00:00Z","consent":{"status":"active"},"memories":[{"id":"memory-1","value":"private test value"}],"change_history":[]}""",
            ),
        )
        composeRule.onNodeWithText("Export my memory data").performClick()
        composeRule.runOnIdle { pickerResult?.invoke(Uri.parse("content://chosen/export.json")) }
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Export saved with 1 memory records")
                .fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue(savedExport.orEmpty().contains("private test value"))
        assertEquals("/api/v1/personal/memory/export", server.takeRequest().path)

        server.enqueue(MockResponse().setResponseCode(503))
        composeRule.onNodeWithText("Export my memory data").performClick()
        composeRule.runOnIdle { pickerResult?.invoke(Uri.parse("content://chosen/export.json")) }
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Could not export personal memory")
                .fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(3, server.requestCount)
    }

    @Test
    fun account_shows_recovery_count_and_passkey_inventory_once() {
        showNavigation()
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"journey-token","user":{"id":"user-1","email":"owner@example.com"}}""",
            ),
        )
        composeRule.onNodeWithText("Email").performTextInput("owner@example.com")
        composeRule.onNodeWithText("Password").performTextInput("valid-password")
        composeRule.onNodeWithText("Sign in").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Conversation").fetchSemanticsNodes().isNotEmpty()
        }
        server.enqueue(MockResponse().setBody("""{"user":{"email":"owner@example.com","display_name":"Owner"}}"""))
        server.enqueue(MockResponse().setBody("[]"))
        server.enqueue(MockResponse().setBody("[]"))
        server.enqueue(
            MockResponse().setBody(
                """[{"id":"passkey-1","name":"Phone","device_type":"single_device","created_at":"2026-01-01T00:00:00Z","revoked_at":null}]""",
            ),
        )
        server.enqueue(MockResponse().setBody("""{"remaining":3}"""))
        composeRule.onNodeWithText("Account").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Unused recovery codes: 3").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(1, composeRule.onAllNodesWithText("Phone").fetchSemanticsNodes().size)
        composeRule.onNodeWithText("Unused recovery codes: 3").assertExists()

        server.enqueue(MockResponse().setBody("""{"user":{"email":"owner@example.com","display_name":"Owner"}}"""))
        server.enqueue(MockResponse().setBody("[]"))
        server.enqueue(MockResponse().setBody("[]"))
        server.enqueue(
            MockResponse().setBody(
                """[{"id":"passkey-1","name":"Phone","device_type":"single_device","created_at":"2026-01-01T00:00:00Z","revoked_at":null}]""",
            ),
        )
        server.enqueue(MockResponse().setResponseCode(503))
        composeRule.onNodeWithText("Refresh sessions and security events").performClick()
        composeRule.waitUntil(5_000) {
            composeRule.onAllNodesWithText("Recovery-code status unavailable")
                .fetchSemanticsNodes().isNotEmpty()
        }
    }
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
