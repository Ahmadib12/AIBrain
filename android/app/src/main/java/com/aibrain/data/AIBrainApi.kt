package com.aibrain.data

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.POST
import retrofit2.http.PATCH
import retrofit2.http.DELETE
import retrofit2.http.Path
import retrofit2.http.Query

interface AIBrainApi {
    @POST("/api/v1/auth/login")
    suspend fun login(@Body request: LoginRequest): AuthResponse

    @POST("/api/v1/auth/logout")
    suspend fun logout(@Header("Authorization") authorization: String)

    @POST("/api/v1/providers/chat")
    suspend fun chat(
        @Header("Authorization") authorization: String,
        @Body request: ChatRequest,
    ): ChatResponse

    @GET("/api/v1/multi-agent/roles")
    suspend fun roles(@Header("Authorization") authorization: String): List<Map<String, kotlinx.serialization.json.JsonElement>>

    @GET("/api/v1/multi-agent/plans")
    suspend fun plans(
        @Header("Authorization") authorization: String,
        @Query("limit") limit: Int = 100,
    ): List<CoordinationPlan>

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
    ): Map<String, Any>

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

    @DELETE("/api/v1/personal/memory/{memoryId}")
    suspend fun deleteMemory(
        @Header("Authorization") authorization: String,
        @Path("memoryId") memoryId: String,
    ): Map<String, Any>
}

@kotlinx.serialization.Serializable
data class CandidateResolutionRequest(val approved: Boolean)
