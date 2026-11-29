package com.aibrain.data

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import retrofit2.HttpException

sealed interface AppUiState<out T> {
    data object Loading : AppUiState<Nothing>
    data class Ready<T>(val value: T) : AppUiState<T>
    data class Error(val message: String, val unauthorized: Boolean = false) : AppUiState<Nothing>
}

class AIBrainRepository(
    private val api: AIBrainApi,
    private val sessionStore: SessionStore,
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
