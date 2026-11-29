package com.aibrain.data

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import retrofit2.HttpException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.IOException

sealed interface AppUiState<out T> {
    data object Loading : AppUiState<Nothing>
    data class Ready<T>(val value: T) : AppUiState<T>
    data class Error(val message: String, val unauthorized: Boolean = false) : AppUiState<Nothing>
}

class AIBrainRepository(
    private val api: AIBrainApi,
    val sessionStore: SessionStore,
    private val httpClient: OkHttpClient? = null,
    private val baseUrl: String = "",
) {
    private val mutex = Mutex()

    val online = MutableStateFlow(true)

    suspend fun login(email: String, password: String): String {
        return mutex.withLock {
            val response = api.login(LoginRequest(email, password))
            sessionStore.saveToken(response.access_token)
            response.access_token
        }
    }

    fun authorization(token: String): String = "Bearer $token"

    suspend fun chat(message: String, model: String?, provider: String?): ChatResponse {
        val token = sessionStore.token()
            ?: throw UnauthorizedException()
        return api.chat(
            authorization(token),
            ChatRequest(
                messages = listOf(ChatMessage("user", message)),
                model = model,
                provider = provider,
                allow_fallback = true,
            ),
        )
    }

    fun chatStream(message: String, model: String?, provider: String?): Flow<String> = channelFlow {
        val token = sessionStore.token()
        if (token == null) {
            close(UnauthorizedException())
            return@channelFlow
        }
        if (httpClient == null || baseUrl.isBlank()) {
            close(IllegalStateException("Streaming transport is not configured"))
            return@channelFlow
        }
        val payload = ChatRequest(
            messages = listOf(ChatMessage("user", message)),
            model = model,
            provider = provider,
            allow_fallback = true,
        )
        val body = Json.encodeToString(payload)
            .toRequestBody("application/json".toMediaType())
        val request = Request.Builder()
            .url(baseUrl.trimEnd('/') + "/api/v1/providers/chat/stream")
            .header("Authorization", authorization(token))
            .header("Accept", "text/event-stream")
            .post(body)
            .build()
        withContext(Dispatchers.IO) {
            httpClient.newCall(request).execute().use { response ->
                if (!response.isSuccessful) {
                    close(IOException("Streaming request failed with HTTP ${response.code}"))
                    return@use
                }
                val source = response.body?.source() ?: return@use
                while (!source.exhausted()) {
                    val line = source.readUtf8Line() ?: break
                    if (!line.startsWith("data:")) continue
                    val data = line.removePrefix("data:").trim()
                    if (data.isBlank()) continue
                    if (data.contains("\"done\":true")) continue
                    try {
                        val chunk = Json { ignoreUnknownKeys = true }
                            .decodeFromString<StreamChunkApi>(data)
                        if (chunk.content.isNotBlank()) send(chunk.content)
                    } catch (_: Exception) {
                    }
                }
            }
        }
    }

    suspend fun plans(): List<CoordinationPlan> {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return api.plans(authorization(token))
    }

    suspend fun createPlan(request: String): CoordinationPlan {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return api.createPlan(
            authorization(token),
            CoordinationPlanRequest(request = request),
        )
    }

    suspend fun executePlan(planId: String): CoordinationPlan {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return api.executePlan(authorization(token), planId)
    }

    suspend fun cancelPlan(planId: String): CoordinationPlan {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return api.cancelPlan(authorization(token), planId)
    }

    suspend fun memoryCandidates(): List<MemoryCandidate> {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return api.memoryCandidates(authorization(token))
    }

    suspend fun resolveCandidate(candidateId: String, approved: Boolean): MemoryCandidate {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return api.resolveCandidate(
            authorization(token),
            candidateId,
            CandidateResolutionRequest(approved),
        )
    }

    suspend fun logout() {
        val token = sessionStore.token()
        if (token != null) {
            try {
                api.logout(authorization(token))
            } catch (_: HttpException) {
            }
        }
        sessionStore.clear()
    }

    fun clearLocalSession() = sessionStore.clear()

    suspend fun handleUnauthorizedIfNeeded(error: Throwable): Boolean {
        if (error is HttpException && error.code() == 401) {
            sessionStore.clear()
            return true
        }
        return error is UnauthorizedException
    }

    class UnauthorizedException : IllegalStateException("Session unavailable")
}
