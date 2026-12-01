package com.aibrain.desktop

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.*
import java.io.IOException
import java.io.InputStream
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration
import java.util.concurrent.CancellationException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

class AIBrainApiClient(baseUrl: String) {
    private val base = validateBaseUrl(baseUrl)
    private val http = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(15))
        .followRedirects(HttpClient.Redirect.NEVER)
        .build()
    private val json = Json { ignoreUnknownKeys = true; isLenient = false }

    fun register(email: String, password: String, displayName: String?) {
        val body = buildJsonObject {
            put("email", email); put("password", password)
            if (!displayName.isNullOrBlank()) put("display_name", displayName)
        }
        request("POST", "/api/v1/auth/register", body)
    }

    fun login(email: String, password: String): String {
        val body = buildJsonObject { put("email", email); put("password", password) }
        val response = request("POST", "/api/v1/auth/login", body)
        return response["access_token"]?.jsonPrimitive?.content
            ?.takeIf { it.isNotBlank() } ?: error("Login response did not contain a session token")
    }

    fun providers(token: String): List<String> {
        val response = request("GET", "/api/v1/providers/catalog", token = token)
        return response["providers"]?.jsonArray?.mapNotNull { item ->
            val provider = item.jsonObject
            val enabled = provider["enabled"]?.jsonPrimitive?.booleanOrNull == true
            if (enabled) provider["id"]?.jsonPrimitive?.content else null
        } ?: emptyList()
    }

    fun chat(token: String, messages: List<Pair<String, String>>, provider: String?): String {
        require(messages.isNotEmpty() && messages.size <= 100) { "Conversation must contain 1–100 messages" }
        val body = chatBody(messages, provider)
        val response = request("POST", "/api/v1/providers/chat", body, token)
        return response["content"]?.jsonPrimitive?.content
            ?: error("Chat response did not contain content")
    }

    /** Reads backend SSE chunks; only content is surfaced to the UI. */
    fun streamChat(
        token: String,
        messages: List<Pair<String, String>>,
        provider: String?,
        cancellation: ChatCancellation = ChatCancellation(),
        onChunk: (String) -> Unit,
    ) {
        require(messages.isNotEmpty() && messages.size <= 100) { "Conversation must contain 1–100 messages" }
        cancellation.throwIfCancelled()
        val request = HttpRequest.newBuilder(base.resolve("/api/v1/providers/chat/stream"))
            .timeout(Duration.ofMinutes(3))
            .header("Accept", "text/event-stream")
            .header("Content-Type", "application/json")
            .header("Authorization", "Bearer $token")
            .POST(HttpRequest.BodyPublishers.ofString(json.encodeToString(chatBody(messages, provider))))
            .build()
        val response = http.send(request, HttpResponse.BodyHandlers.ofInputStream())
        response.body().use { body ->
            if (response.statusCode() !in 200..299) {
                if (response.statusCode() == 401) throw SessionExpiredException()
                throw ApiException("Streaming request failed (HTTP ${response.statusCode()})")
            }
            cancellation.attach(body)
            try {
                body.bufferedReader().useLines { lines ->
                    lines.forEach { line ->
                        cancellation.throwIfCancelled()
                        if (!line.startsWith("data:")) return@forEach
                        val payload = line.removePrefix("data:").trim()
                        if (payload.isEmpty()) return@forEach
                        val event = runCatching { json.parseToJsonElement(payload).jsonObject }
                            .getOrElse { throw ApiException("The server sent an invalid streaming event") }
                        val error = event["error"]?.jsonObject
                        if (error != null) {
                            val code = error["code"]?.jsonPrimitive?.content ?: "STREAM_FAILED"
                            throw ApiException("AI response stream ended: $code")
                        }
                        event["content"]?.jsonPrimitive?.contentOrNull?.let(onChunk)
                    }
                }
                cancellation.throwIfCancelled()
            } catch (error: IOException) {
                cancellation.throwIfCancelled()
                throw error
            } finally {
                cancellation.detach(body)
            }
        }
    }

    private fun chatBody(messages: List<Pair<String, String>>, provider: String?): JsonObject =
        buildJsonObject {
            put("messages", buildJsonArray {
                messages.forEach { (role, content) ->
                    require(role == "user" || role == "assistant") { "Unsupported conversation role" }
                    require(content.isNotBlank() && content.length <= 4_000) { "Message must contain 1–4000 characters" }
                    add(buildJsonObject { put("role", role); put("content", content) })
                }
            })
            put("task_type", "general")
            put("allow_fallback", false)
            if (!provider.isNullOrBlank()) put("provider", provider)
        }

    fun multiAgentRoles(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/multi-agent/roles", token).map { it.jsonObject }

    fun createMultiAgentPlan(
        token: String,
        requestText: String,
        subtasks: List<Triple<String, String, String>>,
    ): JsonObject {
        require(requestText.isNotBlank() && requestText.length <= 4_000)
        require(subtasks.size in 2..32) { "A multi-agent plan needs at least two subtasks" }
        val body = buildJsonObject {
            put("request", requestText)
            put("max_concurrency", minOf(4, subtasks.size))
            put("subtasks", buildJsonArray {
                subtasks.forEach { (roleId, title, goal) ->
                    add(buildJsonObject {
                        put("role_id", roleId)
                        put("title", title)
                        put("goal", goal)
                        put("dependencies", buildJsonArray { })
                    })
                }
            })
        }
        return request("POST", "/api/v1/multi-agent/plans", body, token)
    }

    fun listMultiAgentPlans(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/multi-agent/plans?limit=50", token).map { it.jsonObject }

    fun getMultiAgentPlan(token: String, planId: String): JsonObject {
        require(planId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("GET", "/api/v1/multi-agent/plans/$planId", token = token)
    }

    fun executeMultiAgentPlan(token: String, planId: String): JsonObject {
        require(planId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("POST", "/api/v1/multi-agent/plans/$planId/execute", token = token)
    }

    fun cancelMultiAgentPlan(token: String, planId: String): JsonObject {
        require(planId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("POST", "/api/v1/multi-agent/plans/$planId/cancel", token = token)
    }

    fun memoryConsent(token: String): JsonObject =
        request("GET", "/api/v1/personal/memory/consent", token = token)

    fun grantMemoryConsent(token: String, retentionDays: Int = 365): JsonObject {
        require(retentionDays in 1..3650)
        val body = buildJsonObject { put("retention_days", retentionDays) }
        return request("POST", "/api/v1/personal/memory/consent", body, token)
    }

    fun updateMemoryRetention(token: String, retentionDays: Int): JsonObject {
        require(retentionDays in 1..3650)
        val body = buildJsonObject { put("retention_days", retentionDays) }
        return request("PATCH", "/api/v1/personal/memory/consent/retention", body, token)
    }

    fun revokeMemoryConsent(token: String, purgeExisting: Boolean): JsonObject =
        request("DELETE", "/api/v1/personal/memory/consent?purge_existing=$purgeExisting", token = token)

    fun listMemories(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/personal/memory", token).map { it.jsonObject }

    fun exportMemories(token: String): JsonObject =
        request("POST", "/api/v1/personal/memory/export", token = token)

    fun deleteAllMemories(token: String): JsonObject =
        request("DELETE", "/api/v1/personal/memory", token = token)

    fun deleteMemory(token: String, memoryId: String) {
        require(memoryId.matches(Regex("[0-9a-fA-F-]{36}")))
        request("DELETE", "/api/v1/personal/memory/$memoryId", token = token)
    }

    fun updateMemory(token: String, memoryId: String, value: JsonElement, confidence: Double, key: String? = null, memoryType: String? = null): JsonObject {
        require(memoryId.matches(Regex("[0-9a-fA-F-]{36}")))
        require(confidence in 0.0..1.0)
        val body = buildJsonObject {
            put("value", value)
            put("confidence", confidence)
            if (!key.isNullOrBlank()) put("key", key.take(200))
            if (memoryType != null) put("memory_type", memoryType)
        }
        return request("PATCH", "/api/v1/personal/memory/$memoryId", body, token)
    }

    fun memoryHistory(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/personal/memory/history?limit=100", token).map { it.jsonObject }

    fun memoryCandidates(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/personal/memory/candidates", token).map { it.jsonObject }

    fun resolveMemoryCandidate(token: String, candidateId: String, approved: Boolean): JsonObject {
        require(candidateId.matches(Regex("[0-9a-fA-F-]{36}")))
        val body = buildJsonObject { put("approved", approved) }
        return request("POST", "/api/v1/personal/memory/candidates/$candidateId/resolve", body, token)
    }

    fun accountProfile(token: String): JsonObject =
        request("GET", "/api/v1/auth/me", token = token)["user"]?.jsonObject
            ?: error("Account profile response was incomplete")

    fun activeSessions(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/auth/sessions", token).map { it.jsonObject }

    fun revokeSession(token: String, sessionRef: String) {
        require(sessionRef.matches(Regex("[0-9a-fA-F-]{36}"))) { "Invalid session reference" }
        request("DELETE", "/api/v1/auth/sessions/$sessionRef", token = token)
    }

    fun passkeyRegistrationOptions(token: String, password: CharArray): JsonObject {
        require(password.isNotEmpty()) { "Account password is required for passkey registration" }
        val body = buildJsonObject { put("password", String(password)) }
        return request("POST", "/api/v1/auth/passkeys/registration/options", body, token)
    }

    fun verifyPasskeyRegistration(
        token: String,
        challengeRecordId: String,
        credential: JsonObject,
        name: String? = null,
    ): JsonObject {
        require(challengeRecordId.isNotBlank() && challengeRecordId.length <= 128)
        val body = buildJsonObject {
            put("challenge_record_id", challengeRecordId)
            put("credential", credential)
            if (!name.isNullOrBlank()) put("name", name.take(128))
        }
        return request("POST", "/api/v1/auth/passkeys/registration/verify", body, token)
    }

    fun passkeyAuthenticationOptions(email: String): JsonObject {
        require(email.isNotBlank() && email.length <= 320)
        val body = buildJsonObject { put("email", email.trim()) }
        return request("POST", "/api/v1/auth/passkeys/authentication/options", body)
    }

    fun verifyPasskeyAuthentication(
        email: String,
        challengeRecordId: String,
        assertion: JsonObject,
    ): String {
        require(email.isNotBlank() && email.length <= 320)
        require(challengeRecordId.isNotBlank() && challengeRecordId.length <= 128)
        val body = buildJsonObject {
            put("email", email.trim())
            put("challenge_record_id", challengeRecordId)
            put("assertion", assertion)
        }
        val response = request("POST", "/api/v1/auth/passkeys/authentication/verify", body)
        return response["access_token"]?.jsonPrimitive?.content
            ?.takeIf { it.isNotBlank() } ?: error("Passkey sign-in response did not contain a session token")
    }

    fun passkeys(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/auth/passkeys", token).map { it.jsonObject }

    fun passkeyRecoveryStatus(token: String): JsonObject =
        request("GET", "/api/v1/auth/passkeys/recovery-codes/status", token = token)

    fun securityEvents(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/auth/security-events?limit=25", token).map { it.jsonObject }

    fun revokePasskey(token: String, credentialRecordId: String, password: CharArray) {
        require(credentialRecordId.matches(Regex("[0-9a-fA-F-]{36}")))
        val body = buildJsonObject { put("password", String(password)) }
        request("DELETE", "/api/v1/auth/passkeys/$credentialRecordId", body, token)
    }

    fun logout(token: String) {
        request("POST", "/api/v1/auth/logout", token = token)
    }

    fun deleteAccount(token: String) {
        request("DELETE", "/api/v1/auth/me", token = token)
    }

    private fun requestArray(method: String, path: String, token: String): JsonArray {
        require(method == "GET")
        val builder = HttpRequest.newBuilder(base.resolve(path))
            .timeout(Duration.ofSeconds(60))
            .header("Accept", "application/json")
            .header("Authorization", "Bearer $token")
            .GET()
        val response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString())
        if (response.statusCode() == 401) throw SessionExpiredException()
        if (response.statusCode() !in 200..299) throw ApiException("Request failed (HTTP ${response.statusCode()})")
        return json.parseToJsonElement(response.body()).jsonArray
    }

    private fun request(
        method: String,
        path: String,
        body: JsonObject? = null,
        token: String? = null,
    ): JsonObject {
        val builder = HttpRequest.newBuilder(base.resolve(path))
            .timeout(Duration.ofSeconds(60))
            .header("Accept", "application/json")
        if (token != null) builder.header("Authorization", "Bearer $token")
        if (body != null) builder.header("Content-Type", "application/json")
        when (method) {
            "GET" -> builder.GET()
            "POST" -> builder.POST(HttpRequest.BodyPublishers.ofString(body?.let { json.encodeToString(it) } ?: "{}"))
            "PATCH" -> builder.method("PATCH", HttpRequest.BodyPublishers.ofString(body?.let { json.encodeToString(it) } ?: "{}"))
            "DELETE" -> if (body == null) builder.DELETE()
                else builder.method("DELETE", HttpRequest.BodyPublishers.ofString(json.encodeToString(body)))
            else -> error("Unsupported HTTP method")
        }
        val response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString())
        if (response.statusCode() !in 200..299) {
            if (response.statusCode() == 401) throw SessionExpiredException()
            throw ApiException("Request failed (HTTP ${response.statusCode()})")
        }
        if (response.body().isBlank()) return buildJsonObject { }
        return json.parseToJsonElement(response.body()).jsonObject
    }

    companion object {
        fun validateBaseUrl(value: String): URI {
            val uri = URI(value.trim())
            require(uri.scheme == "https" || (uri.scheme == "http" && (uri.host == "localhost" || uri.host == "127.0.0.1"))) {
                "API URL must use HTTPS (HTTP is allowed only for localhost development)"
            }
            require(uri.host != null && uri.userInfo == null && uri.query == null && uri.fragment == null &&
                (uri.rawPath.isNullOrEmpty() || uri.rawPath == "/")) {
                "API URL must be an origin only, without credentials, path, query, or fragment"
            }
            return URI("${uri.scheme}://${uri.rawAuthority}/")
        }
    }
}

class ChatCancellation {
    private val cancelled = AtomicBoolean(false)
    private val body = AtomicReference<InputStream?>()

    fun cancel() {
        cancelled.set(true)
        body.getAndSet(null)?.close()
    }

    internal fun attach(stream: InputStream) {
        body.set(stream)
        if (cancelled.get() && body.compareAndSet(stream, null)) stream.close()
    }

    internal fun detach(stream: InputStream) {
        body.compareAndSet(stream, null)
    }

    internal fun throwIfCancelled() {
        if (cancelled.get()) throw CancellationException("Chat response cancelled")
    }
}

class SessionExpiredException : IllegalStateException("Session expired. Sign in again.")
class ApiException(message: String) : IllegalStateException(message)
