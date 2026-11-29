package com.aibrain.data

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

@Serializable
data class LoginRequest(val email: String, val password: String)

@Serializable
data class RegisterRequest(
    val email: String,
    val password: String,
    val display_name: String? = null,
)

@Serializable
data class AuthResponse(val access_token: String, val user: Map<String, JsonElement>)

@Serializable
data class PasskeyAuthenticationOptionsRequest(val email: String)

@Serializable
data class PasskeyAuthenticationOptionsResponse(
    val challenge_record_id: String,
    val options: JsonObject,
)

@Serializable
data class PasskeyAuthenticationVerifyRequest(
    val email: String,
    val challenge_record_id: String,
    val assertion: JsonObject,
)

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
data class AgentRole(
    val role_id: String,
    val name: String,
    val description: String,
    val required_capabilities: List<String> = emptyList(),
    val preferred_capabilities: List<String> = emptyList(),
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
    val provenance: Map<String, JsonElement> = emptyMap(),
)

@Serializable
data class MemoryRecord(
    val id: String,
    val memory_type: String,
    val key: String,
    val value: JsonElement,
    val source: String,
    val confidence: Double,
    val status: String,
    val expires_at: String? = null,
    val created_at: String? = null,
    val updated_at: String? = null,
)

@Serializable
data class DigitalTwinRecord(
    val memory_id: String,
    val key: String,
    val value: JsonElement,
    val source: String,
    val confidence: Double,
    val record_kind: String,
    val fact_status: String,
)

@Serializable
data class DigitalTwinSnapshot(
    val schema_version: Int,
    val generated_at: String,
    val consent_policy_version: Int,
    val preferences: List<DigitalTwinRecord> = emptyList(),
    val goals: List<DigitalTwinRecord> = emptyList(),
    val projects: List<DigitalTwinRecord> = emptyList(),
    val excluded_record_count: Int = 0,
    val inferred_record_count: Int = 0,
)

@Serializable
data class MemoryHistoryEntry(
    val id: String,
    val memory_id: String? = null,
    val stable_identity: String? = null,
    val device_id: String? = null,
    val operation: String,
    val version: Int,
    val details: Map<String, JsonElement> = emptyMap(),
    val created_at: String,
)

@Serializable
data class MemorySyncChange(
    val id: String,
    val device_id: String,
    val stable_identity: String,
    val base_version: Int,
    val version: Int,
    val operation: String,
    val payload: Map<String, JsonElement> = emptyMap(),
    val created_at: String,
    val reconciled_at: String? = null,
)

@Serializable
data class StreamErrorApi(
    val code: String? = null,
    val message: String? = null,
)

@Serializable
data class StreamChunkApi(
    val content: String = "",
    val done: Boolean = false,
    val error: StreamErrorApi? = null,
    val provider_id: String? = null,
    val model_id: String? = null,
)


@Serializable
data class ConversationTurn(
    val id: String,
    val role: String,
    val content: String,
    val created_at: Long,
)

@Serializable
data class PasskeyRegistrationOptionsRequest(val password: String)

@Serializable
data class PasskeyRegistrationVerifyRequest(
    val challenge_record_id: String,
    val credential: JsonObject,
    val name: String? = null,
)

@Serializable
data class ProviderCatalog(
    val providers: List<ProviderCatalogEntry>,
)

@Serializable
data class ProviderCatalogEntry(
    val id: String,
    val name: String,
    val models: List<String>,
    val capabilities: List<String> = emptyList(),
)


@Serializable
data class PasskeyRevokeRequest(val password: String)


@Serializable
data class VoiceProviderCapability(
    val provider_id: String,
    val speech_to_text: Boolean = false,
    val text_to_speech: Boolean = false,
    val streaming_input: Boolean = false,
    val streaming_output: Boolean = false,
    val local_processing: Boolean = false,
    val supported_languages: List<String> = emptyList(),
    val supported_audio_formats: List<String> = emptyList(),
    val supported_output_audio_formats: List<String> = emptyList(),
)

@Serializable
data class VoiceSessionCreateRequest(
    val mode: String = "push_to_talk",
    val language_code: String = "en",
    val explicit_audio_consent: Boolean,
    val use_memory: Boolean = false,
)

@Serializable
data class VoiceSessionResponse(
    val session_id: String,
    val status: String,
    val mode: String,
    val language_code: String,
    val use_memory: Boolean = false,
)


@Serializable
data class AGLIEngineProfile(
    val engine_id: String,
    val engine_version: String,
    val capability: String,
    val state: String,
    val execution_location: String,
    val supported_languages: List<String> = emptyList(),
)

@Serializable
data class LiveTranslationCreateRequest(
    val source_language: String,
    val target_language: String,
    val translation_engine_id: String,
    val source_speech_provider_id: String,
    val target_speech_provider_id: String,
    val source_synthesis_provider_id: String,
    val target_synthesis_provider_id: String,
    val explicit_audio_consent: Boolean,
    val max_duration_seconds: Int = 300,
    val data_classification: String = "confidential",
    val processing_preference: String = "local_only",
    val explicit_cloud_processing_consent: Boolean = false,
)

@Serializable
data class LiveTranslationJoinRequest(
    val invitation_token: String,
    val explicit_audio_consent: Boolean,
    val explicit_cloud_processing_consent: Boolean = false,
)

@Serializable
data class LiveTranslationSession(
    val session_id: String,
    val status: String,
    val source_language: String,
    val target_language: String,
    val source_participant_connected: Boolean,
    val target_participant_connected: Boolean,
    val created_at: String,
    val expires_at: String,
)

@Serializable
data class LiveTranslationCreateResponse(
    val session: LiveTranslationSession,
    val invitation_token: String,
)


@Serializable
data class AutomationActivationRequest(val confirmed: Boolean)

@Serializable
data class AutomationReviewRequest(
    val decision: String,
    val reason: String = "",
)

@Serializable
data class AutomationGraphWorkflowRequest(
    val name: String,
    val description: String = "",
    val trigger_type: String,
    val trigger: JsonObject,
    val graph: JsonObject,
)

@Serializable
data class AutomationEncryptedSyncRequest(
    val device_id: String,
    val collection: String,
    val base_version: Long,
    val encryption_epoch: Long,
    val ciphertext_b64: String,
    val ciphertext_sha256: String,
)

@Serializable
data class AutomationTriggerConsentRequest(
    val source_type: String,
    val source_id: String,
    val scopes: List<String>,
    val consent_version: String,
    val workflow_id: String? = null,
)

@Serializable
data class AutomationTriggerEventRequest(
    val consent_id: String,
    val scope: String,
    val source_event_id: String,
    val provenance: JsonObject,
    val signed_event: JsonObject,
)


@Serializable
data class AutomationEncryptionKeyRequest(
    val public_key_b64: String,
    val signature_b64: String,
)

@Serializable
data class AutomationKeyEnvelopeRequest(
    val sender_device_id: String,
    val recipient_device_id: String,
    val collection: String,
    val epoch: Long,
    val envelope_b64: String,
    val envelope_sha256: String,
)

@Serializable
data class AutomationKeyRecoveryBackupRequest(
    val device_id: String,
    val kdf_id: String = "argon2id-v1",
    val salt_b64: String,
    val nonce_b64: String,
    val ciphertext_b64: String,
    val ciphertext_sha256: String,
)

@Serializable
data class AutomationKeyRotationIntentRequest(
    val device_id: String,
    val from_epoch: Long,
)

@Serializable
data class AutomationDeviceRegistrationRequest(
    val platform: String,
    val app_version: String,
    val display_name: String? = null,
    val public_key_fingerprint: String,
)

@Serializable
data class AutomationDevicePublicKeyRequest(val public_key_b64: String)

@Serializable
data class AutomationDeviceProofRequest(val nonce: String, val signature_b64: String)


@kotlinx.serialization.Serializable
data class AutomationCoordinatorProposalRequest(
    val plan_id: String,
    val name: String,
    val description: String = "",
    val trigger_type: String,
    val trigger: kotlinx.serialization.json.JsonObject,
    val graph: kotlinx.serialization.json.JsonObject,
)

@kotlinx.serialization.Serializable
data class AutomationAgentProposalReviewRequest(
    val decision: String,
    val confirmed: Boolean,
)
