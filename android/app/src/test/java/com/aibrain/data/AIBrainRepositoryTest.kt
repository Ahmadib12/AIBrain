package com.aibrain.data

import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import okhttp3.MediaType.Companion.toMediaType
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.JsonObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class AIBrainRepositoryTest {
    private lateinit var server: MockWebServer
    private lateinit var storage: InMemorySessionStorage
    private lateinit var repository: AIBrainRepository

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        storage = InMemorySessionStorage()
        storage.saveToken("session-token")
        val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(OkHttpClient())
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(AIBrainApi::class.java)
        repository = AIBrainRepository(
            api = api,
            sessionStore = storage,
            httpClient = OkHttpClient(),
            baseUrl = server.url("/").toString(),
        )
    }

    @After
    fun tearDown() {
        server.close()
    }

    @Test
    fun streaming_emits_fragments_and_waits_for_done_event() = runBlocking {
        server.enqueue(
            MockResponse()
                .setHeader("Content-Type", "text/event-stream")
                .setBody(
                    "data: {\"content\":\"Hello \",\"provider_id\":\"mock\",\"model_id\":\"m\"}\n\n" +
                        "data: {\"content\":\"world\",\"provider_id\":\"mock\",\"model_id\":\"m\"}\n\n" +
                        "data: {\"content\":\"\",\"provider_id\":\"mock\",\"model_id\":\"m\",\"done\":true}\n\n",
                ),
        )

        val events = repository.chatStream("Hi", null, null).toList()
        assertEquals(listOf("Hello ", "world", ""), events.map { it.content })
        assertEquals("mock", events.last().providerId)
        assertEquals("m", events.last().modelId)
        val request = server.takeRequest()
        assertEquals("/api/v1/providers/chat/stream", request.path)
        assertEquals("Bearer session-token", request.getHeader("Authorization"))
        assertEquals("POST", request.method)
    }

    @Test
    fun stream_error_event_is_not_silently_discarded() = runBlocking {
        server.enqueue(
            MockResponse()
                .setHeader("Content-Type", "text/event-stream")
                .setBody("data: {\"error\":{\"code\":\"PROVIDER_UNAVAILABLE\"}}\n\n"),
        )

        val error = assertThrows(
            AIBrainRepository.ProviderStreamException::class.java,
        ) {
            runBlocking { repository.chatStream("Hi", null, null).toList() }
        }
        assertEquals("PROVIDER_UNAVAILABLE", error.errorCode)
    }

    @Test
    fun stream_without_completion_is_a_protocol_failure() = runBlocking {
        server.enqueue(
            MockResponse()
                .setHeader("Content-Type", "text/event-stream")
                .setBody("data: {\"content\":\"partial\",\"provider_id\":\"mock\",\"model_id\":\"m\"}\n\n"),
        )

        assertThrows(AIBrainRepository.StreamProtocolException::class.java) {
            runBlocking { repository.chatStream("Hi", null, null).toList() }
        }
        Unit
    }

    @Test
    fun stream_cancellation_aborts_the_in_flight_http_call() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        val job = launch {
            repository.chatStream("Hi", null, null).toList()
        }

        val request = withContext(Dispatchers.IO) {
            server.takeRequest(5, TimeUnit.SECONDS)
        }
        assertTrue("Expected streaming request to reach server", request != null)
        job.cancelAndJoin()
        assertTrue(job.isCancelled)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun recovery_requires_a_new_user_request_and_does_not_retry_automatically() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(503))
        try {
            repository.chatStream("Hi", null, null).toList()
            throw AssertionError("Expected HTTP failure")
        } catch (_: AIBrainRepository.StreamHttpException) {
            // The caller can explicitly start a new request after checking the failure.
        }
        assertEquals(1, server.requestCount)

        server.enqueue(
            MockResponse()
                .setHeader("Content-Type", "text/event-stream")
                .setBody("data: {\"provider_id\":\"mock\",\"model_id\":\"m\",\"done\":true}\n\n"),
        )
        val recovered = repository.chatStream("Hi", null, null).toList()
        assertEquals(1, recovered.size)
        assertTrue(recovered.single().done)
        assertEquals(2, server.requestCount)
    }

    @Test
    fun unauthorized_authenticated_request_clears_session() = runBlocking {
        repository.appendConversationTurn("user", "private account data")
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"expired"}"""))

        assertThrows(AIBrainRepository.UnauthorizedException::class.java) {
            runBlocking { repository.plans() }
        }
        assertNull(storage.token())
        assertTrue(repository.conversationHistory().isEmpty())
        assertTrue(repository.conversationHistoryState.value.isEmpty())
    }

    @Test
    fun unauthorized_stream_clears_session() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(401))

        assertThrows(AIBrainRepository.UnauthorizedException::class.java) {
            runBlocking { repository.chatStream("Hi", null, null).toList() }
        }
        assertNull(storage.token())
    }

    @Test
    fun invalid_login_does_not_store_a_session_token() = runBlocking {
        storage.clear()
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"invalid"}"""))

        assertThrows(HttpException::class.java) {
            runBlocking { repository.login("owner@example.com", "wrong-password") }
        }
        assertNull(storage.token())
    }

    @Test
    fun passkey_challenge_and_verification_match_backend_contract() = runBlocking {
        server.enqueue(
            MockResponse().setBody(
                """{"challenge_record_id":"challenge-1","options":{"challenge":"base64-challenge","rpId":"example.com","allowCredentials":[],"userVerification":"required"}}""",
            ),
        )
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"passkey-token","user":{"id":"user-1","email":"owner@example.com"}}""",
            ),
        )
        val challenge = PasskeyAuthenticationOptionsRequest("owner@example.com")
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(
                Json { ignoreUnknownKeys = true }.asConverterFactory(
                    "application/json".toMediaType(),
                ),
            )
            .build()
            .create(AIBrainApi::class.java)
        val options = api.passkeyAuthenticationOptions(challenge)
        val assertion = JsonObject(
            mapOf(
                "id" to Json.parseToJsonElement("\"credential-id\""),
                "type" to Json.parseToJsonElement("\"public-key\""),
                "response" to Json.parseToJsonElement(
                    """{"clientDataJSON":"encoded","authenticatorData":"encoded","signature":"encoded"}""",
                ),
            ),
        )
        val verified = api.verifyPasskeyAuthentication(
            PasskeyAuthenticationVerifyRequest(
                email = "owner@example.com",
                challenge_record_id = options.challenge_record_id,
                assertion = assertion,
            ),
        )

        assertEquals("challenge-1", options.challenge_record_id)
        assertEquals("passkey-token", verified.access_token)
        assertEquals(
            "/api/v1/auth/passkeys/authentication/options",
            server.takeRequest().path,
        )
        val verification = server.takeRequest()
        assertEquals("/api/v1/auth/passkeys/authentication/verify", verification.path)
        assertTrue(verification.body.readUtf8().contains("\"challenge_record_id\":\"challenge-1\""))
    }

    @Test
    fun logout_clears_local_session_when_network_fails() = runBlocking {
        repository.appendConversationTurn("user", "private transcript")
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))

        assertThrows(IOException::class.java) {
            runBlocking { repository.logout() }
        }
        assertNull(storage.token())
        assertEquals("", storage.draft())
        assertTrue(repository.conversationHistory().isEmpty())
        assertTrue(repository.conversationHistoryState.value.isEmpty())
    }

    @Test
    fun logging_in_after_logout_does_not_restore_previous_account_history() = runBlocking {
        repository.appendConversationTurn("user", "private account data")
        server.enqueue(MockResponse().setBody("""{"status":"logged_out"}"""))
        repository.logout()
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"second-account-token","user":{"id":"user-2","email":"second@example.com"}}""",
            ),
        )

        repository.login("second@example.com", "password")

        assertEquals("second-account-token", storage.token())
        assertTrue(repository.conversationHistory().isEmpty())
        assertTrue(repository.conversationHistoryState.value.isEmpty())
        assertEquals("/api/v1/auth/logout", server.takeRequest().path)
        assertEquals("/api/v1/auth/login", server.takeRequest().path)
    }

    @Test
    fun plan_creation_and_memory_decision_use_backend_contract_paths() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(201).setBody(
                """{"id":"plan-1","status":"planned","subtasks":[{"id":"sub-1","role_id":"research","title":"Research","goal":"Investigate","ordinal":0,"status":"pending","result":null}]}""",
            ),
        )
        server.enqueue(
            MockResponse().setBody(
                """{"id":"candidate-1","candidate_type":"preference","key":"tone","value":"concise","source":"conversation","confidence":0.9,"importance":0.8,"status":"approved","provenance":{}}""",
            ),
        )

        val plan = repository.createPlan("Research the topic")
        val candidate = repository.resolveCandidate("candidate-1", approved = true)

        assertEquals("planned", plan.status)
        assertEquals("approved", candidate.status)
        val planHttpRequest = server.takeRequest()
        assertEquals("/api/v1/multi-agent/plans", planHttpRequest.path)
        val planRequest = Json.parseToJsonElement(
            planHttpRequest.body.readUtf8(),
        ).jsonObject
        assertEquals("Research the topic", planRequest["request"]?.jsonPrimitive?.content)
        val resolution = server.takeRequest()
        assertEquals(
            "/api/v1/personal/memory/candidates/candidate-1/resolve",
            resolution.path,
        )
        assertEquals("""{"approved":true}""", resolution.body.readUtf8())
    }

    @Test
    fun chat_context_includes_recent_history_without_duplicating_submitted_turn() {
        val history = listOf(
            ConversationTurn("1", "user", "Earlier question", 1),
            ConversationTurn("2", "assistant", "Earlier answer", 2),
            ConversationTurn("3", "user", "Current question", 3),
        )

        val messages = repository.buildConversationMessages(history, "Current question")

        assertEquals(
            listOf("Earlier question", "Earlier answer", "Current question"),
            messages.map { it.content },
        )
        assertEquals("user", messages.last().role)
    }

    @Test
    fun local_conversation_history_is_bounded_and_clearable() {
        repository.appendConversationTurn("user", "hello")
        repository.appendConversationTurn("assistant", "welcome")
        assertEquals(2, repository.conversationHistory().size)
        assertEquals("hello", repository.conversationHistory().first().content)
        repository.clearConversationHistory()
        assertTrue(repository.conversationHistory().isEmpty())
        assertTrue(repository.conversationHistoryState.value.isEmpty())
    }

    @Test
    fun passkey_inventory_and_revocation_use_owner_bearer_contract() = runBlocking {
        server.enqueue(
            MockResponse().setBody(
                """[{"id":"passkey-1","name":"Phone","device_type":"single_device","backed_up":false,"created_at":"2026-01-01T00:00:00+00:00","last_used_at":null,"revoked_at":null,"transports":["internal"]}]""",
            ),
        )
        server.enqueue(
            MockResponse().setBody(
                """{"status":"revoked","passkey":{"id":"passkey-1","name":"Phone","revoked_at":"2026-01-02T00:00:00+00:00"}}""",
            ),
        )

        val passkeys = repository.passkeys()
        val revoked = repository.revokePasskey("passkey-1", "strong-password")

        assertEquals(1, passkeys.size)
        assertEquals("passkey-1", passkeys.single()["id"]?.toString()?.trim('"'))
        assertEquals("revoked", revoked["status"]?.toString()?.trim('"'))
        val listRequest = server.takeRequest()
        assertEquals("/api/v1/auth/passkeys", listRequest.path)
        assertEquals("Bearer session-token", listRequest.getHeader("Authorization"))
        val revokeRequest = server.takeRequest()
        assertEquals("DELETE", revokeRequest.method)
        assertEquals("/api/v1/auth/passkeys/passkey-1", revokeRequest.path)
        assertEquals("Bearer session-token", revokeRequest.getHeader("Authorization"))
        assertTrue(revokeRequest.body.readUtf8().contains("\"password\":\"strong-password\""))
    }

    @Test
    fun account_session_endpoints_use_owner_bearer_contract() = runBlocking {
        server.enqueue(
            MockResponse().setBody(
                """[{"session_ref":"session-2","device_id":"device-2","auth_method":"account","created_at":"2026-01-01T00:00:00+00:00","expires_at":"2026-01-02T00:00:00+00:00","is_current":false}]""",
            ),
        )
        server.enqueue(MockResponse().setBody("""{"status":"revoked","session_ref":"session-2"}"""))
        server.enqueue(
            MockResponse().setBody(
                """[{"event_id":"event-1","event_type":"session_revoked","occurred_at":"2026-01-01T00:00:00+00:00"}]""",
            ),
        )

        val sessions = repository.sessions()
        val revoked = repository.revokeSession("session-2")
        val events = repository.sessionSecurityEvents()

        assertEquals(1, sessions.size)
        assertEquals("session-2", sessions.single()["session_ref"]?.toString()?.trim('"'))
        assertEquals("revoked", revoked["status"]?.toString()?.trim('"'))
        assertEquals(1, events.size)
        assertEquals("/api/v1/auth/sessions", server.takeRequest().path)
        val revokeRequest = server.takeRequest()
        assertEquals("DELETE", revokeRequest.method)
        assertEquals("/api/v1/auth/sessions/session-2", revokeRequest.path)
        assertEquals("Bearer session-token", revokeRequest.getHeader("Authorization"))
        val eventRequest = server.takeRequest()
        assertEquals("/api/v1/auth/security-events?limit=50", eventRequest.path)
    }

    @Test
    fun passkey_registration_endpoints_use_reauthenticated_owner_contract() = runBlocking {
        server.enqueue(
            MockResponse().setBody(
                """{"challenge_record_id":"registration-1","options":{"challenge":"challenge","rp":{"id":"example.com","name":"AIBrain"},"user":{"id":"user","name":"owner@example.com","displayName":"Owner"},"pubKeyCredParams":[]}}""",
            ),
        )
        server.enqueue(
            MockResponse().setBody(
                """{"passkey":{"id":"passkey-1","name":"Phone","device_type":"single_device","backed_up":false,"created_at":"2026-01-01T00:00:00+00:00","transports":["internal"]}}""",
            ),
        )

        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(
                Json { ignoreUnknownKeys = true }.asConverterFactory(
                    "application/json".toMediaType(),
                ),
            )
            .build()
            .create(AIBrainApi::class.java)
        val options = api.passkeyRegistrationOptions(
            "Bearer session-token",
            PasskeyRegistrationOptionsRequest("correct-horse-battery"),
        )
        val credential = Json.parseToJsonElement(
            """{"id":"credential-id","type":"public-key","response":{"clientDataJSON":"encoded","attestationObject":"encoded"}}""",
        ).jsonObject
        val verified = api.verifyPasskeyRegistration(
            "Bearer session-token",
            PasskeyRegistrationVerifyRequest(
                challenge_record_id = options.challenge_record_id,
                credential = credential,
                name = "Phone",
            ),
        )

        assertEquals("registration-1", options.challenge_record_id)
        assertEquals("passkey-1", verified["passkey"]?.jsonObject?.get("id")?.jsonPrimitive?.content)
        val optionsRequest = server.takeRequest()
        assertEquals("/api/v1/auth/passkeys/registration/options", optionsRequest.path)
        assertEquals("Bearer session-token", optionsRequest.getHeader("Authorization"))
        assertTrue(optionsRequest.body.readUtf8().contains("correct-horse-battery"))
        val verifyRequest = server.takeRequest()
        assertEquals("/api/v1/auth/passkeys/registration/verify", verifyRequest.path)
        assertTrue(verifyRequest.body.readUtf8().contains("\"challenge_record_id\":\"registration-1\""))
    }

    @Test
    fun account_registration_creates_account_then_stores_only_login_token() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(201).setBody("""{"user":{"id":"user-1","email":"owner@example.com"}}"""))
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"new-session","user":{"id":"user-1","email":"owner@example.com"}}""",
            ),
        )

        val token = repository.registerAndLogin(
            "owner@example.com",
            "strong-password",
            "Owner",
        )

        assertEquals("new-session", token)
        assertEquals("new-session", storage.token())
        val registration = server.takeRequest()
        assertEquals("/api/v1/auth/register", registration.path)
        val login = server.takeRequest()
        assertEquals("/api/v1/auth/login", login.path)
    }

    @Test
    fun memory_correction_deletion_and_consent_revocation_use_actual_routes() = runBlocking {
        server.enqueue(
            MockResponse().setBody(
                """{"id":"memory-1","memory_type":"preference","key":"tone","value":"updated","source":"owner","confidence":0.8,"status":"active"}""",
            ),
        )
        server.enqueue(MockResponse().setBody("""{"deleted":true}"""))
        server.enqueue(MockResponse().setBody("""{"status":"revoked","purged":true}"""))
        server.enqueue(MockResponse().setBody("""{"retention_days":180}"""))

        val updated = repository.updateMemory(
            "memory-1",
            Json.parseToJsonElement("\"updated\""),
            confidence = 0.8,
        )
        val deleted = repository.deleteMemory("memory-1")
        val revoked = repository.revokeMemoryConsent(purgeExisting = true)
        val retention = repository.updateMemoryRetention(180)

        assertEquals("updated", updated.value.jsonPrimitive.content)
        assertEquals("true", deleted["deleted"]?.jsonPrimitive?.content)
        assertEquals("revoked", revoked["status"]?.jsonPrimitive?.content)
        assertEquals("180", retention["retention_days"]?.jsonPrimitive?.content)
        val updateRequest = server.takeRequest()
        assertEquals("PATCH", updateRequest.method)
        assertEquals("/api/v1/personal/memory/memory-1", updateRequest.path)
        val deleteRequest = server.takeRequest()
        assertEquals("DELETE", deleteRequest.method)
        assertEquals("/api/v1/personal/memory/memory-1", deleteRequest.path)
        val consentRequest = server.takeRequest()
        assertEquals("DELETE", consentRequest.method)
        assertEquals(
            "/api/v1/personal/memory/consent?purge_existing=true",
            consentRequest.path,
        )
        val retentionRequest = server.takeRequest()
        assertEquals("PATCH", retentionRequest.method)
        assertEquals(
            "/api/v1/personal/memory/consent/retention",
            retentionRequest.path,
        )
        assertEquals("""{"retention_days":180}""", retentionRequest.body.readUtf8())
    }

    @Test
    fun memory_consent_grant_export_and_passkey_recovery_match_owner_contracts() = runBlocking {
        server.enqueue(
            MockResponse().setBody(
                """{"consent":{"status":"active","enabled":true,"policy_version":1,"retention_days":180,"granted_at":"2026-01-01T00:00:00Z","revoked_at":null},"notice":"Consent notice"}""",
            ),
        )
        server.enqueue(
            MockResponse().setBody(
                """{"schema_version":3,"user_id":"owner-1","exported_at":"2026-01-01T00:00:00Z","consent":{"status":"active"},"memories":[],"change_history":[]}""",
            ),
        )
        server.enqueue(MockResponse().setBody("""{"remaining":2}"""))

        val consent = repository.grantMemoryConsent(retentionDays = 180)
        val export = repository.exportMemory()
        val recoveryStatus = repository.passkeyRecoveryStatus()

        assertEquals("active", consent["consent"]?.jsonObject?.get("status")?.jsonPrimitive?.content)
        assertEquals("Consent notice", consent["notice"]?.jsonPrimitive?.content)
        assertEquals("owner-1", export["user_id"]?.jsonPrimitive?.content)
        assertEquals(0, export["memories"]?.jsonArray?.size)
        assertEquals(2, recoveryStatus.remaining)

        val grantRequest = server.takeRequest()
        assertEquals("POST", grantRequest.method)
        assertEquals("/api/v1/personal/memory/consent", grantRequest.path)
        assertEquals("Bearer session-token", grantRequest.getHeader("Authorization"))
        assertEquals("""{"retention_days":180}""", grantRequest.body.readUtf8())
        val exportRequest = server.takeRequest()
        assertEquals("POST", exportRequest.method)
        assertEquals("/api/v1/personal/memory/export", exportRequest.path)
        assertEquals("Bearer session-token", exportRequest.getHeader("Authorization"))
        val recoveryRequest = server.takeRequest()
        assertEquals("GET", recoveryRequest.method)
        assertEquals("/api/v1/auth/passkeys/recovery-codes/status", recoveryRequest.path)
        assertEquals("Bearer session-token", recoveryRequest.getHeader("Authorization"))
    }

    @Test
    fun unauthorized_consent_export_and_recovery_requests_clear_the_session() = runBlocking {
        repeat(3) {
            server.enqueue(
                MockResponse().setResponseCode(401).setBody("""{"detail":"expired"}"""),
            )
        }

        assertThrows(AIBrainRepository.UnauthorizedException::class.java) {
            runBlocking { repository.grantMemoryConsent() }
        }
        assertNull(storage.token())

        storage.saveToken("session-token")
        assertThrows(AIBrainRepository.UnauthorizedException::class.java) {
            runBlocking { repository.exportMemory() }
        }
        assertNull(storage.token())

        storage.saveToken("session-token")
        assertThrows(AIBrainRepository.UnauthorizedException::class.java) {
            runBlocking { repository.passkeyRecoveryStatus() }
        }
        assertNull(storage.token())
        assertEquals(3, server.requestCount)
        repeat(3) {
            assertEquals("Bearer session-token", server.takeRequest().getHeader("Authorization"))
        }
    }

    @Test
    fun failed_consent_grant_preserves_the_authenticated_session() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(503))

        assertThrows(HttpException::class.java) {
            runBlocking { repository.grantMemoryConsent(retentionDays = 180) }
        }

        assertEquals("session-token", storage.token())
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/v1/personal/memory/consent", request.path)
        assertEquals("Bearer session-token", request.getHeader("Authorization"))
        assertEquals("""{"retention_days":180}""", request.body.readUtf8())
    }

    @Test
    fun failed_consent_revoke_propagates_without_clearing_the_session() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(503))

        assertThrows(HttpException::class.java) {
            runBlocking { repository.revokeMemoryConsent(purgeExisting = false) }
        }

        assertEquals("session-token", storage.token())
        val request = server.takeRequest()
        assertEquals("DELETE", request.method)
        assertEquals("/api/v1/personal/memory/consent?purge_existing=false", request.path)
        assertEquals("Bearer session-token", request.getHeader("Authorization"))
    }

    @Test
    fun login_after_session_expiry_starts_without_expired_account_history() = runBlocking {
        repository.appendConversationTurn("user", "expired account data")
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"expired"}"""))
        assertThrows(AIBrainRepository.UnauthorizedException::class.java) {
            runBlocking { repository.plans() }
        }
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"replacement-token","user":{"id":"user-2","email":"second@example.com"}}""",
            ),
        )

        repository.login("second@example.com", "password")

        assertEquals("replacement-token", storage.token())
        assertTrue(repository.conversationHistory().isEmpty())
        assertTrue(repository.conversationHistoryState.value.isEmpty())
        assertEquals("/api/v1/multi-agent/plans?limit=100", server.takeRequest().path)
        assertEquals("/api/v1/auth/login", server.takeRequest().path)
    }
}

private class InMemorySessionStorage : SessionStorage {
    private var accessToken: String? = null
    private var localDraft: String = ""
    private var localHistory: String = "[]"

    override fun saveToken(token: String) {
        accessToken = token
    }

    override fun token(): String? = accessToken

    override fun clear() {
        accessToken = null
        localDraft = ""
        localHistory = "[]"
    }

    override fun saveDraft(draft: String) {
        localDraft = draft
    }

    override fun draft(): String = localDraft

    override fun clearDraft() {
        localDraft = ""
    }

    override fun saveConversationHistory(history: String) {
        localHistory = history
    }

    override fun conversationHistory(): String = localHistory
}
