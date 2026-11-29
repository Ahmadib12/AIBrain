package com.aibrain.data

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable
data class LoginRequest(val email: String, val password: String)

@Serializable
data class AuthResponse(val access_token: String, val user: Map<String, JsonElement>)

@Serializable
data class ChatMessage(val role: String, val content: String)

@Serializable
data class ChatRequest(
    val messages: List<ChatMessage>,
    val task_type: String = "general",
    val model: String? = null,
    val provider: String? = null,
    val allow_fallback: Boolean = false,
    val metadata: Map<String, String> = emptyMap(),
)

@Serializable
data class ChatResponse(
    val content: String,
    val provider_id: String,
    val model_id: String,
    val latency_ms: Double,
    val metadata: Map<String, JsonElement> = emptyMap(),
)

@Serializable
data class CoordinationSubtask(
    val subtask_id: String? = null,
    val role_id: String,
    val title: String,
    val goal: String,
    val dependencies: List<String> = emptyList(),
    val agent_id: String? = null,
)

@Serializable
data class CoordinationPlanRequest(
    val request: String,
    val subtasks: List<CoordinationSubtask>? = null,
    val max_concurrency: Int = 4,
)

@Serializable
data class CoordinationSubtaskResult(
    val id: String,
    val role_id: String,
    val title: String,
    val goal: String,
    val ordinal: Int,
    val status: String,
    val result: Map<String, JsonElement>? = null,
)

@Serializable
data class CoordinationPlan(
    val id: String,
    val status: String,
    val subtasks: List<CoordinationSubtaskResult> = emptyList(),
    val result_json: String? = null,
)

@Serializable
data class MemoryConsent(val status: String, val enabled: Boolean)

@Serializable
data class MemoryCandidate(
    val id: String,
    val candidate_type: String,
    val key: String,
    val value: JsonElement,
    val source: String,
    val confidence: Double,
    val importance: Double,
    val status: String,
)

@Serializable
data class StreamChunkApi(val content: String = "", val done: Boolean = false)
