package com.aibrain.data

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.HTTP
import retrofit2.http.Header
import retrofit2.http.POST
import retrofit2.http.PATCH
import retrofit2.http.DELETE
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.PUT
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonElement

interface AIBrainApi {
    @POST("/api/v1/auth/register")
    suspend fun register(@Body request: RegisterRequest): Map<String, JsonElement>

    @POST("/api/v1/auth/login")
    suspend fun login(@Body request: LoginRequest): AuthResponse

    @POST("/api/v1/auth/passkeys/registration/options")
    suspend fun passkeyRegistrationOptions(
        @Header("Authorization") authorization: String,
        @Body request: PasskeyRegistrationOptionsRequest,
    ): PasskeyAuthenticationOptionsResponse

    @POST("/api/v1/auth/passkeys/registration/verify")
    suspend fun verifyPasskeyRegistration(
        @Header("Authorization") authorization: String,
        @Body request: PasskeyRegistrationVerifyRequest,
    ): Map<String, JsonElement>

    @POST("/api/v1/auth/passkeys/authentication/options")
    suspend fun passkeyAuthenticationOptions(
        @Body request: PasskeyAuthenticationOptionsRequest,
    ): PasskeyAuthenticationOptionsResponse

    @POST("/api/v1/auth/passkeys/authentication/verify")
    suspend fun verifyPasskeyAuthentication(
        @Body request: PasskeyAuthenticationVerifyRequest,
    ): AuthResponse

    @GET("/api/v1/auth/me")
    suspend fun me(@Header("Authorization") authorization: String): Map<String, JsonElement>

    @GET("/api/v1/auth/passkeys")
    suspend fun passkeys(
        @Header("Authorization") authorization: String,
    ): List<Map<String, JsonElement>>

    @HTTP(method = "DELETE", path = "/api/v1/auth/passkeys/{credentialRecordId}", hasBody = true)
    suspend fun revokePasskey(
        @Header("Authorization") authorization: String,
        @Path("credentialRecordId") credentialRecordId: String,
        @Body request: PasskeyRevokeRequest,
    ): Map<String, JsonElement>

    @POST("/api/v1/auth/logout")
    suspend fun logout(@Header("Authorization") authorization: String)

    @GET("/api/v1/auth/sessions")
    suspend fun sessions(
        @Header("Authorization") authorization: String,
    ): List<Map<String, JsonElement>>

    @DELETE("/api/v1/auth/sessions/{sessionRef}")
    suspend fun revokeSession(
        @Header("Authorization") authorization: String,
        @Path("sessionRef") sessionRef: String,
    ): Map<String, JsonElement>

    @GET("/api/v1/auth/security-events")
    suspend fun sessionSecurityEvents(
        @Header("Authorization") authorization: String,
        @Query("limit") limit: Int = 50,
    ): List<Map<String, JsonElement>>

    @GET("/api/v1/agli/call-bridges")
    suspend fun agliCallBridges(
        @Header("Authorization") authorization: String,
    ): List<JsonObject>

    @GET("/api/v1/agli/engines")
    suspend fun agliEngines(
        @Header("Authorization") authorization: String,
    ): List<AGLIEngineProfile>

    @POST("/api/v1/agli/live-sessions")
    suspend fun createLiveTranslation(
        @Header("Authorization") authorization: String,
        @Body request: LiveTranslationCreateRequest,
    ): LiveTranslationCreateResponse

    @POST("/api/v1/agli/live-sessions/{sessionId}/join")
    suspend fun joinLiveTranslation(
        @Header("Authorization") authorization: String,
        @Path("sessionId") sessionId: String,
        @Body request: LiveTranslationJoinRequest,
    ): LiveTranslationSession

    @GET("/api/v1/agli/live-sessions/{sessionId}")
    suspend fun liveTranslationSession(
        @Header("Authorization") authorization: String,
        @Path("sessionId") sessionId: String,
    ): LiveTranslationSession

    @DELETE("/api/v1/agli/live-sessions/{sessionId}/leave")
    suspend fun leaveLiveTranslation(
        @Header("Authorization") authorization: String,
        @Path("sessionId") sessionId: String,
    ): LiveTranslationSession

    @DELETE("/api/v1/agli/live-sessions/{sessionId}")
    suspend fun closeLiveTranslation(
        @Header("Authorization") authorization: String,
        @Path("sessionId") sessionId: String,
    ): LiveTranslationSession

    @GET("/api/v1/voice/providers")
    suspend fun voiceProviders(
        @Header("Authorization") authorization: String,
    ): List<VoiceProviderCapability>

    @POST("/api/v1/voice/sessions")
    suspend fun createVoiceSession(
        @Header("Authorization") authorization: String,
        @Body request: VoiceSessionCreateRequest,
    ): VoiceSessionResponse

    @GET("/api/v1/providers/catalog")
    suspend fun providerCatalog(
        @Header("Authorization") authorization: String,
    ): ProviderCatalog

    @POST("/api/v1/providers/chat")
    suspend fun chat(
        @Header("Authorization") authorization: String,
        @Body request: ChatRequest,
    ): ChatResponse

    @GET("/api/v1/multi-agent/roles")
    suspend fun roles(@Header("Authorization") authorization: String): List<AgentRole>

    @GET("/api/v1/multi-agent/plans")
    suspend fun plans(
        @Header("Authorization") authorization: String,
        @Query("limit") limit: Int = 100,
    ): List<CoordinationPlan>

    @GET("/api/v1/multi-agent/plans/{planId}")
    suspend fun plan(
        @Header("Authorization") authorization: String,
        @Path("planId") planId: String,
    ): CoordinationPlan

    @POST("/api/v1/multi-agent/plans")
    suspend fun createPlan(
        @Header("Authorization") authorization: String,
        @Body request: CoordinationPlanRequest,
    ): CoordinationPlan

    @POST("/api/v1/multi-agent/plans/{planId}/execute")
    suspend fun executePlan(
        @Header("Authorization") authorization: String,
        @Path("planId") planId: String,
    ): CoordinationPlan

    @POST("/api/v1/multi-agent/plans/{planId}/cancel")
    suspend fun cancelPlan(
        @Header("Authorization") authorization: String,
        @Path("planId") planId: String,
    ): CoordinationPlan

    @GET("/api/v1/personal/memory/consent")
    suspend fun memoryConsent(
        @Header("Authorization") authorization: String,
    ): Map<String, JsonElement>

    @DELETE("/api/v1/personal/memory/consent")
    suspend fun revokeMemoryConsent(
        @Header("Authorization") authorization: String,
        @Query("purge_existing") purgeExisting: Boolean = false,
    ): Map<String, JsonElement>

    @PATCH("/api/v1/personal/memory/consent/retention")
    suspend fun updateMemoryRetention(
        @Header("Authorization") authorization: String,
        @Body request: MemoryRetentionRequest,
    ): Map<String, JsonElement>

    @GET("/api/v1/personal/digital-twin")
    suspend fun digitalTwin(
        @Header("Authorization") authorization: String,
    ): DigitalTwinSnapshot

    @GET("/api/v1/personal/memory")
    suspend fun memories(
        @Header("Authorization") authorization: String,
    ): List<MemoryRecord>

    @GET("/api/v1/personal/memory/history")
    suspend fun memoryHistory(
        @Header("Authorization") authorization: String,
        @Query("limit") limit: Int = 100,
    ): List<MemoryHistoryEntry>

    @GET("/api/v1/personal/memory/sync")
    suspend fun memorySyncChanges(
        @Header("Authorization") authorization: String,
        @Query("limit") limit: Int = 100,
    ): List<MemorySyncChange>

    @GET("/api/v1/personal/memory/candidates")
    suspend fun memoryCandidates(
        @Header("Authorization") authorization: String,
    ): List<MemoryCandidate>

    @POST("/api/v1/personal/memory/candidates/{candidateId}/resolve")
    suspend fun resolveCandidate(
        @Header("Authorization") authorization: String,
        @Path("candidateId") candidateId: String,
        @Body request: CandidateResolutionRequest,
    ): MemoryCandidate

    @PATCH("/api/v1/personal/memory/{memoryId}")
    suspend fun updateMemory(
        @Header("Authorization") authorization: String,
        @Path("memoryId") memoryId: String,
        @Body request: MemoryUpdateRequest,
    ): MemoryRecord

    @DELETE("/api/v1/personal/memory/{memoryId}")
    suspend fun deleteMemory(
        @Header("Authorization") authorization: String,
        @Path("memoryId") memoryId: String,
    ): Map<String, JsonElement>
    @GET("/api/v1/automation/workflows")
    suspend fun listAutomationWorkflows(
        @Header("Authorization") authorization: String,
    ): JsonObject

    @GET("/api/v1/automation/runs")
    suspend fun listAutomationRuns(
        @Header("Authorization") authorization: String,
        @Query("status") status: String? = null,
    ): JsonObject

    @POST("/api/v1/automation/workflows/{workflowId}/activate")
    suspend fun activateAutomationWorkflow(
        @Header("Authorization") authorization: String,
        @Path("workflowId") workflowId: String,
        @Body request: AutomationActivationRequest,
    ): JsonObject

    @POST("/api/v1/automation/workflows/{workflowId}/pause")
    suspend fun pauseAutomationWorkflow(
        @Header("Authorization") authorization: String,
        @Path("workflowId") workflowId: String,
    ): JsonObject

    @POST("/api/v1/automation/workflows/{workflowId}/archive")
    suspend fun archiveAutomationWorkflow(
        @Header("Authorization") authorization: String,
        @Path("workflowId") workflowId: String,
    ): JsonObject

    @POST("/api/v1/automation/runs/{runId}/review")
    suspend fun reviewAutomationRun(
        @Header("Authorization") authorization: String,
        @Path("runId") runId: String,
        @Body request: AutomationReviewRequest,
    ): JsonObject

    @POST("/api/v1/automation/graphs/workflows")
    suspend fun createAutomationGraphWorkflow(
        @Header("Authorization") authorization: String,
        @Body request: AutomationGraphWorkflowRequest,
    ): JsonObject

    @GET("/api/v1/automation/graphs/workflows/{workflowId}")
    suspend fun automationGraphWorkflow(
        @Header("Authorization") authorization: String,
        @Path("workflowId") workflowId: String,
    ): JsonObject

    @POST("/api/v1/automation/runs/{runId}/steps/{nodeId}/execute")
    suspend fun executeAutomationStep(
        @Header("Authorization") authorization: String,
        @Path("runId") runId: String,
        @Path("nodeId") nodeId: String,
    ): JsonObject

    @POST("/api/v1/automation/runs/{runId}/refresh")
    suspend fun refreshAutomationRun(
        @Header("Authorization") authorization: String,
        @Path("runId") runId: String,
    ): JsonObject

    @POST("/api/v1/automation/runs/{runId}/prepare")
    suspend fun prepareAutomationRun(
        @Header("Authorization") authorization: String,
        @Path("runId") runId: String,
    ): JsonObject

    @GET("/api/v1/automation/runs/{runId}/steps")
    suspend fun automationRunSteps(
        @Header("Authorization") authorization: String,
        @Path("runId") runId: String,
    ): JsonObject

    @POST("/api/v1/automation/runs/{runId}/steps/{nodeId}/authorization-request")
    suspend fun requestAutomationStepAuthorization(
        @Header("Authorization") authorization: String,
        @Path("runId") runId: String,
        @Path("nodeId") nodeId: String,
    ): JsonObject

    @GET("/api/v1/automation/agent-proposals")
    suspend fun listAutomationAgentProposals(
        @Header("Authorization") authorization: String,
        @Query("status") status: String? = null,
    ): JsonObject

    @POST("/api/v1/automation/agent-proposals/from-coordination/{planId}")
    suspend fun createCoordinatorAutomationProposal(
        @Header("Authorization") authorization: String,
        @Path("planId") planId: String,
        @Body request: AutomationCoordinatorProposalRequest,
    ): JsonObject

    @POST("/api/v1/automation/agent-proposals/{proposalId}/review")
    suspend fun reviewAutomationAgentProposal(
        @Header("Authorization") authorization: String,
        @Path("proposalId") proposalId: String,
        @Body request: AutomationAgentProposalReviewRequest,
    ): JsonObject

    @GET("/api/v1/automation/trigger-consents")
    suspend fun listAutomationTriggerConsents(
        @Header("Authorization") authorization: String,
        @Query("status") status: String? = null,
    ): JsonObject

    @POST("/api/v1/automation/trigger-consents/{consentId}/revoke")
    suspend fun revokeAutomationTriggerConsent(
        @Header("Authorization") authorization: String,
        @Path("consentId") consentId: String,
    ): JsonObject

    @POST("/api/v1/automation/trigger-consents")
    suspend fun createAutomationTriggerConsent(
        @Header("Authorization") authorization: String,
        @Body request: AutomationTriggerConsentRequest,
    ): JsonObject

    @POST("/api/v1/automation/trigger-events")
    suspend fun submitAutomationTriggerEvent(
        @Header("Authorization") authorization: String,
        @Body request: AutomationTriggerEventRequest,
    ): JsonObject

    @POST("/api/v1/devices")
    suspend fun enrollDevice(
        @Header("Authorization") authorization: String,
        @Body request: AutomationDeviceRegistrationRequest,
    ): JsonObject

    @PUT("/api/v1/devices/{deviceId}/key")
    suspend fun registerDevicePublicKey(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
        @Body request: AutomationDevicePublicKeyRequest,
    )

    @POST("/api/v1/devices/{deviceId}/challenge")
    suspend fun deviceEnrollmentChallenge(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
    ): JsonObject

    @POST("/api/v1/devices/{deviceId}/verify")
    suspend fun verifyDeviceEnrollment(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
        @Query("challenge_id") challengeId: String,
        @Body request: AutomationDeviceProofRequest,
    )

    @POST("/api/v1/devices/{deviceId}/session/challenge")
    suspend fun deviceSessionChallenge(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
    ): JsonObject

    @POST("/api/v1/devices/{deviceId}/session/verify")
    suspend fun verifyDeviceSession(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
        @Query("challenge_id") challengeId: String,
        @Body request: AutomationDeviceProofRequest,
    ): JsonObject

    @GET("/api/v1/devices")
    suspend fun ownedDevices(
        @Header("Authorization") authorization: String,
    ): List<JsonObject>

    @DELETE("/api/v1/devices/{deviceId}")
    suspend fun revokeOwnedDevice(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
    ): JsonObject

    @POST("/api/v1/automation/sync/encryption-key")
    suspend fun registerAutomationEncryptionKey(
        @Header("Authorization") authorization: String,
        @Body request: AutomationEncryptionKeyRequest,
    ): JsonObject

    @GET("/api/v1/automation/sync/encryption-keys")
    suspend fun automationEncryptionKeys(
        @Header("Authorization") authorization: String,
    ): JsonObject

    @PUT("/api/v1/automation/sync/key-envelope")
    suspend fun storeAutomationKeyEnvelope(
        @Header("Authorization") authorization: String,
        @Body request: AutomationKeyEnvelopeRequest,
    ): JsonObject

    @GET("/api/v1/automation/sync/key-envelopes/{deviceId}/{collection}")
    suspend fun automationKeyEnvelopes(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
        @Path("collection") collection: String,
        @Query("after_epoch") afterEpoch: Long = 0,
    ): JsonObject

    @GET("/api/v1/automation/sync/key-rotation/{collection}/{epoch}")
    suspend fun automationKeyRotationStatus(
        @Header("Authorization") authorization: String,
        @Path("collection") collection: String,
        @Path("epoch") epoch: Long,
    ): JsonObject

    @POST("/api/v1/automation/sync/key-rotation/{collection}")
    suspend fun createAutomationKeyRotationIntent(
        @Header("Authorization") authorization: String,
        @Path("collection") collection: String,
        @Body request: AutomationKeyRotationIntentRequest,
    ): JsonObject

    @GET("/api/v1/automation/sync/key-rotation/{collection}")
    suspend fun automationKeyRotationIntent(
        @Header("Authorization") authorization: String,
        @Path("collection") collection: String,
    ): JsonObject

    @PUT("/api/v1/automation/sync/recovery-backup")
    suspend fun storeAutomationKeyRecoveryBackup(
        @Header("Authorization") authorization: String,
        @Body request: AutomationKeyRecoveryBackupRequest,
    ): JsonObject

    @GET("/api/v1/automation/sync/recovery-backups")
    suspend fun automationKeyRecoveryBackups(
        @Header("Authorization") authorization: String,
    ): JsonObject

    @GET("/api/v1/automation/sync/recovery-backups/{backupVersion}")
    suspend fun automationKeyRecoveryBackup(
        @Header("Authorization") authorization: String,
        @Path("backupVersion") backupVersion: Long,
    ): JsonObject

    @PUT("/api/v1/automation/sync")
    suspend fun syncAutomationState(
        @Header("Authorization") authorization: String,
        @Body request: AutomationEncryptedSyncRequest,
    ): JsonObject

    @GET("/api/v1/automation/sync/{deviceId}/{collection}")
    suspend fun readAutomationState(
        @Header("Authorization") authorization: String,
        @Path("deviceId") deviceId: String,
        @Path("collection") collection: String,
    ): JsonObject

}

@kotlinx.serialization.Serializable
data class CandidateResolutionRequest(val approved: Boolean)

@kotlinx.serialization.Serializable
data class MemoryUpdateRequest(
    val value: JsonElement,
    val confidence: Double,
    val key: String? = null,
    val memory_type: String? = null,
)

@kotlinx.serialization.Serializable
data class MemoryRetentionRequest(val retention_days: Int)
