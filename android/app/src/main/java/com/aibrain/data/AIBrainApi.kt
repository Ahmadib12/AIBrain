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
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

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

    @GET("/api/v1/auth/passkeys/recovery-codes/status")
    suspend fun passkeyRecoveryStatus(
        @Header("Authorization") authorization: String,
    ): PasskeyRecoveryStatus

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

    @POST("/api/v1/personal/memory/consent")
    suspend fun grantMemoryConsent(
        @Header("Authorization") authorization: String,
        @Body request: MemoryConsentGrantRequest,
    ): JsonObject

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

    @POST("/api/v1/personal/memory/export")
    suspend fun exportMemory(
        @Header("Authorization") authorization: String,
    ): JsonObject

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
