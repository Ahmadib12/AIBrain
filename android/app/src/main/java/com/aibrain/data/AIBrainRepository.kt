package com.aibrain.data

import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import retrofit2.HttpException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.InternalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.serialization.SerializationException
import kotlinx.serialization.encodeToString
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import java.io.IOException
import java.util.UUID

sealed interface AppUiState<out T> {
    data object Loading : AppUiState<Nothing>
    data class Ready<T>(val value: T) : AppUiState<T>
    data class Error(val message: String, val unauthorized: Boolean = false) : AppUiState<Nothing>
}

data class ChatStreamEvent(
    val content: String,
    val providerId: String?,
    val modelId: String?,
    val done: Boolean,
)

class AIBrainRepository(
    private val api: AIBrainApi,
    val sessionStore: SessionStorage,
    private val httpClient: OkHttpClient? = null,
    private val baseUrl: String = "",
    onlineState: StateFlow<Boolean> = MutableStateFlow(true),
) {
    private val mutex = Mutex()
    val voiceHttpClient: OkHttpClient? get() = httpClient
    val voiceBaseUrl: String get() = baseUrl


    val online: StateFlow<Boolean> = onlineState
    private val localConversationHistory = MutableStateFlow(conversationHistory())
    val conversationHistoryState: StateFlow<List<ConversationTurn>> = localConversationHistory

    suspend fun registerAndLogin(
        email: String,
        password: String,
        displayName: String?,
    ): String {
        return mutex.withLock {
            api.register(RegisterRequest(email, password, displayName))
            val response = api.login(LoginRequest(email, password))
            sessionStore.saveToken(response.access_token)
            response.access_token
        }
    }

    suspend fun login(email: String, password: String): String {
        return mutex.withLock {
            val response = api.login(LoginRequest(email, password))
            sessionStore.saveToken(response.access_token)
            response.access_token
        }
    }

    fun authorization(token: String): String = "Bearer $token"

    suspend fun chat(
        message: String,
        model: String?,
        provider: String?,
        history: List<ConversationTurn> = conversationHistory(),
    ): ChatResponse {
        return authenticated { token ->
            api.chat(
                authorization(token),
                ChatRequest(
                    messages = buildConversationMessages(history, message),
                    model = model,
                    provider = provider,
                    allow_fallback = true,
                ),
            )
        }
    }

    @OptIn(InternalCoroutinesApi::class)
    fun chatStream(
        message: String,
        model: String?,
        provider: String?,
        history: List<ConversationTurn> = conversationHistory(),
    ): Flow<ChatStreamEvent> = channelFlow {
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
            messages = buildConversationMessages(history, message),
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
        val call = httpClient.newCall(request)
        val cancellationHandler = currentCoroutineContext()[Job]
            ?.invokeOnCompletion(onCancelling = true) { cause ->
                if (cause is CancellationException) call.cancel()
            }
        try {
            withContext(Dispatchers.IO) {
                call.execute().use { response ->
                    if (!response.isSuccessful) {
                        if (response.code == 401) {
                            clearLocalSessionAndHistory()
                            throw UnauthorizedException()
                        }
                        throw StreamHttpException(response.code)
                    }
                    val source = response.body?.source()
                        ?: throw StreamProtocolException("Streaming response had no body")
                    var completed = false
                    while (true) {
                        val line = source.readUtf8Line() ?: break
                        if (!line.startsWith("data:")) continue
                        val data = line.removePrefix("data:").trim()
                        if (data.isBlank()) continue
                        if (data == "[DONE]") {
                            completed = true
                            break
                        }
                        val chunk = try {
                            Json { ignoreUnknownKeys = true }
                                .decodeFromString<StreamChunkApi>(data)
                        } catch (error: SerializationException) {
                            throw StreamProtocolException(
                                "Streaming response contained invalid event data",
                                error,
                            )
                        }
                        chunk.error?.let { streamError ->
                            throw ProviderStreamException(streamError.code ?: "STREAM_FAILED")
                        }
                        if (chunk.content.isNotBlank() || chunk.done) {
                            send(
                                ChatStreamEvent(
                                    content = chunk.content,
                                    providerId = chunk.provider_id,
                                    modelId = chunk.model_id,
                                    done = chunk.done,
                                ),
                            )
                        }
                        if (chunk.done) {
                            completed = true
                            break
                        }
                    }
                    if (!completed) {
                        throw StreamProtocolException("Streaming response ended before completion")
                    }
                }
            }
        } catch (error: IOException) {
            currentCoroutineContext().ensureActive()
            throw error
        } finally {
            cancellationHandler?.dispose()
        }
    }

    internal fun buildConversationMessages(
        history: List<ConversationTurn>,
        message: String,
    ): List<ChatMessage> {
        // The UI persists the submitted user turn before starting the network
        // request so it survives process death. Do not send that same turn twice.
        val priorHistory = if (
            history.lastOrNull()?.let { it.role == "user" && it.content == message } == true
        ) {
            history.dropLast(1)
        } else {
            history
        }
        val context = priorHistory.takeLast(MAX_CONTEXT_TURNS)
            .filter { it.role == "user" || it.role == "assistant" }
            .map { ChatMessage(it.role, it.content) }
        return context + ChatMessage("user", message)
    }

    fun conversationHistory(): List<ConversationTurn> {
        return try {
            Json.decodeFromString<List<ConversationTurn>>(
                sessionStore.conversationHistory(),
            ).takeLast(MAX_LOCAL_CONVERSATION_TURNS)
        } catch (_: SerializationException) {
            emptyList()
        }
    }

    fun appendConversationTurn(role: String, content: String): List<ConversationTurn> {
        require(role == "user" || role == "assistant") { "Unsupported conversation role" }
        require(content.isNotBlank()) { "Conversation message is empty" }
        val boundedContent = content.take(MAX_LOCAL_TURN_CHARS)
        val updated = (conversationHistory() + ConversationTurn(
            id = UUID.randomUUID().toString(),
            role = role,
            content = boundedContent,
            created_at = System.currentTimeMillis(),
        )).takeLast(MAX_LOCAL_CONVERSATION_TURNS)
        sessionStore.saveConversationHistory(Json.encodeToString(updated))
        localConversationHistory.value = updated
        return updated
    }

    fun clearConversationHistory() {
        sessionStore.saveConversationHistory("[]")
        localConversationHistory.value = emptyList()
    }

    suspend fun plans(): List<CoordinationPlan> {
        return authenticated { token -> api.plans(authorization(token)) }
    }

    suspend fun roles(): List<AgentRole> {
        return authenticated { token -> api.roles(authorization(token)) }
    }

    suspend fun plan(planId: String): CoordinationPlan {
        return authenticated { token -> api.plan(authorization(token), planId) }
    }

    suspend fun createPlan(request: String): CoordinationPlan {
        return authenticated { token ->
            api.createPlan(authorization(token), CoordinationPlanRequest(request = request))
        }
    }

    suspend fun executePlan(planId: String): CoordinationPlan {
        return authenticated { token -> api.executePlan(authorization(token), planId) }
    }

    suspend fun cancelPlan(planId: String): CoordinationPlan {
        return authenticated { token -> api.cancelPlan(authorization(token), planId) }
    }

    suspend fun memoryCandidates(): List<MemoryCandidate> {
        return authenticated { token -> api.memoryCandidates(authorization(token)) }
    }

    suspend fun memories(): List<MemoryRecord> {
        return authenticated { token -> api.memories(authorization(token)) }
    }

    suspend fun memoryConsent(): Map<String, kotlinx.serialization.json.JsonElement> {
        return authenticated { token -> api.memoryConsent(authorization(token)) }
    }

    suspend fun revokeMemoryConsent(
        purgeExisting: Boolean,
    ): Map<String, kotlinx.serialization.json.JsonElement> {
        return authenticated { token ->
            api.revokeMemoryConsent(authorization(token), purgeExisting)
        }
    }

    suspend fun updateMemoryRetention(retentionDays: Int): Map<String, kotlinx.serialization.json.JsonElement> {
        return authenticated { token ->
            api.updateMemoryRetention(
                authorization(token),
                MemoryRetentionRequest(retentionDays),
            )
        }
    }

    suspend fun digitalTwin(): DigitalTwinSnapshot {
        return authenticated { token -> api.digitalTwin(authorization(token)) }
    }

    suspend fun memoryHistory(): List<MemoryHistoryEntry> {
        return authenticated { token -> api.memoryHistory(authorization(token)) }
    }

    suspend fun memorySyncChanges(): List<MemorySyncChange> {
        return authenticated { token -> api.memorySyncChanges(authorization(token)) }
    }

    suspend fun resolveCandidate(candidateId: String, approved: Boolean): MemoryCandidate {
        return authenticated { token ->
            api.resolveCandidate(
                authorization(token),
                candidateId,
                CandidateResolutionRequest(approved),
            )
        }
    }

    suspend fun updateMemory(
        memoryId: String,
        value: kotlinx.serialization.json.JsonElement,
        confidence: Double,
        key: String? = null,
        memoryType: String? = null,
    ): MemoryRecord {
        return authenticated { token ->
            api.updateMemory(
                authorization(token),
                memoryId,
                MemoryUpdateRequest(value, confidence, key, memoryType),
            )
        }
    }

    suspend fun deleteMemory(memoryId: String): Map<String, kotlinx.serialization.json.JsonElement> {
        return authenticated { token -> api.deleteMemory(authorization(token), memoryId) }
    }

    suspend fun passkeys(): List<Map<String, kotlinx.serialization.json.JsonElement>> {
        return authenticated { token -> api.passkeys(authorization(token)) }
    }

    suspend fun revokePasskey(
        credentialRecordId: String,
        password: String,
    ): Map<String, kotlinx.serialization.json.JsonElement> {
        require(credentialRecordId.isNotBlank()) { "Passkey reference is required" }
        require(password.isNotBlank()) { "Password confirmation is required" }
        return authenticated { token ->
            api.revokePasskey(
                authorization(token),
                credentialRecordId,
                PasskeyRevokeRequest(password),
            )
        }
    }

    suspend fun agliCallBridges(): List<kotlinx.serialization.json.JsonObject> {
        return authenticated { token -> api.agliCallBridges(authorization(token)) }
    }

    suspend fun agliEngines(): List<AGLIEngineProfile> {
        return authenticated { token -> api.agliEngines(authorization(token)) }
    }

    suspend fun createLiveTranslation(
        request: LiveTranslationCreateRequest,
    ): LiveTranslationCreateResponse {
        require(request.explicit_audio_consent) { "Explicit microphone consent is required" }
        return authenticated { token ->
            api.createLiveTranslation(authorization(token), request)
        }
    }

    suspend fun joinLiveTranslation(
        sessionId: String,
        invitationToken: String,
        explicitAudioConsent: Boolean,
        explicitCloudProcessingConsent: Boolean = false,
    ): LiveTranslationSession {
        require(sessionId.isNotBlank() && invitationToken.length >= 32)
        require(explicitAudioConsent) { "Explicit microphone consent is required" }
        return authenticated { token ->
            api.joinLiveTranslation(
                authorization(token),
                sessionId,
                LiveTranslationJoinRequest(
                    invitationToken,
                    explicitAudioConsent,
                    explicitCloudProcessingConsent,
                ),
            )
        }
    }

    suspend fun liveTranslationSession(sessionId: String): LiveTranslationSession {
        require(sessionId.isNotBlank())
        return authenticated { token ->
            api.liveTranslationSession(authorization(token), sessionId)
        }
    }

    suspend fun leaveLiveTranslation(sessionId: String): LiveTranslationSession {
        require(sessionId.isNotBlank())
        return authenticated { token ->
            api.leaveLiveTranslation(authorization(token), sessionId)
        }
    }

    suspend fun closeLiveTranslation(sessionId: String): LiveTranslationSession {
        require(sessionId.isNotBlank())
        return authenticated { token ->
            api.closeLiveTranslation(authorization(token), sessionId)
        }
    }

    suspend fun voiceProviders(): List<VoiceProviderCapability> {
        return authenticated { token -> api.voiceProviders(authorization(token)) }
    }

    suspend fun createVoiceSession(useMemory: Boolean = false): VoiceSessionResponse {
        return authenticated { token ->
            api.createVoiceSession(
                authorization(token),
                VoiceSessionCreateRequest(
                    explicit_audio_consent = true,
                    use_memory = useMemory,
                ),
            )
        }
    }

    suspend fun providerCatalog(): ProviderCatalog {
        return authenticated { token -> api.providerCatalog(authorization(token)) }
    }

    suspend fun listAutomationWorkflows(): kotlinx.serialization.json.JsonObject =
        authenticated { token -> api.listAutomationWorkflows(authorization(token)) }

    suspend fun listAutomationRuns(status: String? = null): kotlinx.serialization.json.JsonObject {
        require(status == null || status in setOf("pending_review", "accepted", "rejected", "cancelled"))
        return authenticated { token -> api.listAutomationRuns(authorization(token), status) }
    }

    suspend fun activateAutomationWorkflow(workflowId: String): kotlinx.serialization.json.JsonObject {
        require(workflowId.isNotBlank())
        return authenticated { token ->
            api.activateAutomationWorkflow(authorization(token), workflowId, AutomationActivationRequest(confirmed = true))
        }
    }

    suspend fun pauseAutomationWorkflow(workflowId: String): kotlinx.serialization.json.JsonObject {
        require(workflowId.isNotBlank())
        return authenticated { token -> api.pauseAutomationWorkflow(authorization(token), workflowId) }
    }

    suspend fun archiveAutomationWorkflow(workflowId: String): kotlinx.serialization.json.JsonObject {
        require(workflowId.isNotBlank())
        return authenticated { token -> api.archiveAutomationWorkflow(authorization(token), workflowId) }
    }

    suspend fun reviewAutomationRun(runId: String, decision: String, reason: String = ""): kotlinx.serialization.json.JsonObject {
        require(runId.isNotBlank() && decision in setOf("accept", "reject") && reason.length <= 500)
        return authenticated { token ->
            api.reviewAutomationRun(authorization(token), runId, AutomationReviewRequest(decision, reason))
        }
    }

    suspend fun createAutomationGraphWorkflow(
        request: AutomationGraphWorkflowRequest,
    ): kotlinx.serialization.json.JsonObject {
        return authenticated { token ->
            api.createAutomationGraphWorkflow(authorization(token), request)
        }
    }

    suspend fun automationGraphWorkflow(
        workflowId: String,
    ): kotlinx.serialization.json.JsonObject {
        require(workflowId.isNotBlank()) { "Workflow ID is required" }
        return authenticated { token ->
            api.automationGraphWorkflow(authorization(token), workflowId)
        }
    }

    suspend fun refreshAutomationRun(runId: String): kotlinx.serialization.json.JsonObject {
        require(runId.isNotBlank()) { "Run ID is required" }
        return authenticated { token -> api.refreshAutomationRun(authorization(token), runId) }
    }

    suspend fun prepareAutomationRun(runId: String): kotlinx.serialization.json.JsonObject {
        require(runId.isNotBlank()) { "Run ID is required" }
        return authenticated { token -> api.prepareAutomationRun(authorization(token), runId) }
    }

    suspend fun automationRunSteps(runId: String): kotlinx.serialization.json.JsonObject {
        require(runId.isNotBlank()) { "Run ID is required" }
        return authenticated { token -> api.automationRunSteps(authorization(token), runId) }
    }

    suspend fun requestAutomationStepAuthorization(
        runId: String, nodeId: String,
    ): kotlinx.serialization.json.JsonObject {
        require(runId.isNotBlank() && nodeId.isNotBlank()) { "Run and step IDs are required" }
        return authenticated { token ->
            api.requestAutomationStepAuthorization(authorization(token), runId, nodeId)
        }
    }

    suspend fun listAutomationAgentProposals(status: String? = "pending_owner_review"): kotlinx.serialization.json.JsonObject {
        require(status == null || status in setOf("pending_owner_review", "approved", "rejected"))
        return authenticated { token -> api.listAutomationAgentProposals(authorization(token), status) }
    }

    suspend fun createCoordinatorAutomationProposal(
        planId: String,
        request: AutomationCoordinatorProposalRequest,
    ): kotlinx.serialization.json.JsonObject {
        require(planId.isNotBlank())
        return authenticated { token ->
            api.createCoordinatorAutomationProposal(authorization(token), planId, request)
        }
    }

    suspend fun reviewAutomationAgentProposal(
        proposalId: String,
        decision: String,
        confirmed: Boolean,
    ): kotlinx.serialization.json.JsonObject {
        require(proposalId.isNotBlank() && decision in setOf("approve", "reject"))
        return authenticated { token ->
            api.reviewAutomationAgentProposal(
                authorization(token), proposalId,
                AutomationAgentProposalReviewRequest(decision, confirmed),
            )
        }
    }

    suspend fun listAutomationTriggerConsents(status: String? = "active"): kotlinx.serialization.json.JsonObject {
        require(status == null || status in setOf("active", "revoked"))
        return authenticated { token -> api.listAutomationTriggerConsents(authorization(token), status) }
    }

    suspend fun revokeAutomationTriggerConsent(consentId: String): kotlinx.serialization.json.JsonObject {
        require(consentId.isNotBlank())
        return authenticated { token ->
            api.revokeAutomationTriggerConsent(authorization(token), consentId)
        }
    }

    suspend fun enrollAndroidDevice(
        signingKeyStore: AutomationDeviceSigningKeyStore,
        platform: String,
        appVersion: String,
        displayName: String? = null,
    ): String {
        require(platform == "android" && appVersion.isNotBlank() && appVersion.length <= 50)
        val accountToken = sessionStore.token() ?: throw UnauthorizedException()
        val identity = signingKeyStore.getOrCreateIdentity()
        val existingId = signingKeyStore.deviceId()
        val deviceId = if (existingId != null) {
            val existing = api.ownedDevices(authorization(accountToken))
                .firstOrNull { it["device_id"]?.toString()?.trim('"') == existingId }
                ?: throw IllegalStateException("Stored device identity is not present in this account")
            when (existing["status"]?.toString()?.trim('"')) {
                "active" -> {
                    val token = issueAndroidDeviceSession(accountToken, existingId, signingKeyStore)
                    sessionStore.saveToken(token)
                    return existingId
                }
                "pending" -> existingId
                else -> throw IllegalStateException("This device identity was revoked; use a fresh installation identity")
            }
        } else {
            val created = api.enrollDevice(
                authorization(accountToken),
                AutomationDeviceRegistrationRequest(
                    platform = platform, app_version = appVersion,
                    display_name = displayName, public_key_fingerprint = identity.fingerprint,
                ),
            )
            val newId = created["device_id"]?.toString()?.trim('"')
                ?: throw IllegalStateException("Device enrollment response is incomplete")
            signingKeyStore.saveDeviceId(newId)
            newId
        }
        api.registerDevicePublicKey(
            authorization(accountToken), deviceId,
            AutomationDevicePublicKeyRequest(identity.publicKeyBase64),
        )
        val challenge = api.deviceEnrollmentChallenge(authorization(accountToken), deviceId)
        val challengeId = challenge["challenge_id"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Device challenge is incomplete")
        api.verifyDeviceEnrollment(
            authorization(accountToken), deviceId, challengeId,
            deviceProof(challenge, signingKeyStore),
        )
        val deviceToken = issueAndroidDeviceSession(accountToken, deviceId, signingKeyStore)
        sessionStore.saveToken(deviceToken)
        return deviceId
    }

    suspend fun renewAndroidDeviceSession(
        signingKeyStore: AutomationDeviceSigningKeyStore,
    ): String {
        val accountToken = sessionStore.token() ?: throw UnauthorizedException()
        val deviceId = signingKeyStore.deviceId()
            ?: throw IllegalStateException("This installation has no enrolled device identity")
        val token = issueAndroidDeviceSession(accountToken, deviceId, signingKeyStore)
        sessionStore.saveToken(token)
        return token
    }

    private suspend fun issueAndroidDeviceSession(
        accountToken: String,
        deviceId: String,
        signingKeyStore: AutomationDeviceSigningKeyStore,
    ): String {
        val challenge = api.deviceSessionChallenge(authorization(accountToken), deviceId)
        val challengeId = challenge["challenge_id"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Device session challenge is incomplete")
        val response = api.verifyDeviceSession(
            authorization(accountToken), deviceId, challengeId,
            deviceProof(challenge, signingKeyStore),
        )
        return response["access_token"]?.toString()?.trim('"')
            ?.takeIf { it.isNotBlank() }
            ?: throw IllegalStateException("Device-bound session was not issued")
    }

    private fun deviceProof(
        challenge: kotlinx.serialization.json.JsonObject,
        signingKeyStore: AutomationDeviceSigningKeyStore,
    ): AutomationDeviceProofRequest {
        val nonce = challenge["nonce"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Device proof nonce is missing")
        val message = challenge["message_b64"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Device proof message is missing")
        val bytes = android.util.Base64.decode(message, android.util.Base64.NO_WRAP)
        val signature = try { signingKeyStore.sign(bytes) } finally { bytes.fill(0) }
        return AutomationDeviceProofRequest(
            nonce = nonce,
            signature_b64 = android.util.Base64.encodeToString(signature, android.util.Base64.NO_WRAP),
        ).also { signature.fill(0) }
    }

    suspend fun ownedDevices(): List<kotlinx.serialization.json.JsonObject> =
        authenticated { token -> api.ownedDevices(authorization(token)) }

    suspend fun revokeOwnedDevice(deviceId: String): kotlinx.serialization.json.JsonObject {
        require(deviceId.matches(Regex("[0-9a-fA-F-]{36}")))
        return authenticated { token -> api.revokeOwnedDevice(authorization(token), deviceId) }
    }

    suspend fun registerLocalAutomationEncryptionKey(
        ownerId: String,
        deviceId: String,
        keyStore: AutomationEncryptionKeyStore,
        signWithEnrolledDeviceKey: (ByteArray) -> ByteArray,
    ): kotlinx.serialization.json.JsonObject {
        require(ownerId.isNotBlank() && deviceId.isNotBlank())
        val request = keyStore.createRegistrationRequest(
            ownerId, deviceId, signWithEnrolledDeviceKey,
        )
        return registerAutomationEncryptionKey(request)
    }

    suspend fun registerAutomationEncryptionKey(
        request: AutomationEncryptionKeyRequest,
    ): kotlinx.serialization.json.JsonObject {
        require(request.public_key_b64.isNotBlank() && request.signature_b64.isNotBlank()) {
            "Encryption public key and device attestation are required"
        }
        return authenticated { token ->
            api.registerAutomationEncryptionKey(authorization(token), request)
        }
    }

    suspend fun automationEncryptionKeys(): kotlinx.serialization.json.JsonObject {
        return authenticated { token -> api.automationEncryptionKeys(authorization(token)) }
    }

    suspend fun activeAutomationEncryptionPublicKeys(): Map<String, String> {
        val response = automationEncryptionKeys()
        val items = response["items"] as? kotlinx.serialization.json.JsonArray
            ?: throw IllegalStateException("Encryption-key registry response is incomplete")
        return items.associate { element ->
            val item = element as? kotlinx.serialization.json.JsonObject
                ?: throw IllegalStateException("Encryption-key registry entry is invalid")
            val deviceId = item["device_id"]?.toString()?.trim('"')
                ?: throw IllegalStateException("Encryption-key registry device ID is missing")
            val publicKey = item["public_key_b64"]?.toString()?.trim('"')
                ?: throw IllegalStateException("Encryption-key registry public key is missing")
            deviceId to publicKey
        }
    }

    suspend fun encryptAndStoreAutomationKeyEnvelope(
        ownerId: String,
        senderDeviceId: String,
        recipientDeviceId: String,
        collection: String,
        epoch: Long,
        collectionKey: ByteArray,
        recipientPublicKeyBase64: String,
    ): kotlinx.serialization.json.JsonObject {
        val encrypted = AutomationKeyEnvelopeCrypto.encryptForDevice(
            collectionKey = collectionKey,
            ownerId = ownerId,
            senderDeviceId = senderDeviceId,
            recipientDeviceId = recipientDeviceId,
            collection = collection,
            epoch = epoch,
            recipientPublicKeyBase64 = recipientPublicKeyBase64,
        )
        return storeAutomationKeyEnvelope(encrypted.request)
    }

    suspend fun storeAutomationKeyEnvelope(
        request: AutomationKeyEnvelopeRequest,
    ): kotlinx.serialization.json.JsonObject {
        require(
            request.sender_device_id.isNotBlank() &&
                request.recipient_device_id.isNotBlank() &&
                request.collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) &&
                request.epoch > 0 &&
                request.envelope_b64.isNotBlank() &&
                request.envelope_sha256.matches(Regex("[a-f0-9]{64}"))
        ) { "Key envelope metadata is invalid" }
        return authenticated { token ->
            api.storeAutomationKeyEnvelope(authorization(token), request)
        }
    }

    suspend fun automationKeyEnvelopes(
        deviceId: String,
        collection: String,
        afterEpoch: Long = 0,
    ): kotlinx.serialization.json.JsonObject {
        require(deviceId.isNotBlank() && collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        require(afterEpoch >= 0)
        return authenticated { token ->
            api.automationKeyEnvelopes(
                authorization(token), deviceId, collection, afterEpoch,
            )
        }
    }

    /**
     * Provisions the same new collection key to every supplied active device
     * using recipient-specific ephemeral X25519 envelopes, then asks the
     * server to confirm complete epoch coverage. Include the sender's own
     * registered public key so its key is also wrapped and version-bound.
     */
    suspend fun restoreAutomationCollectionKeyFromEnvelope(
        ownerId: String,
        deviceId: String,
        collection: String,
        epoch: Long,
        keyStore: AutomationEncryptionKeyStore,
    ): ByteArray {
        require(epoch > 0)
        val response = automationKeyEnvelopes(deviceId, collection, afterEpoch = epoch - 1)
        val items = response["items"] as? kotlinx.serialization.json.JsonArray
            ?: throw IllegalStateException("Key envelope response is incomplete")
        val item = items.firstOrNull { value ->
            (value as? kotlinx.serialization.json.JsonObject)?.get("epoch")?.toString() == epoch.toString()
        } as? kotlinx.serialization.json.JsonObject
            ?: throw IllegalStateException("Collection key envelope is unavailable for this device")
        val sender = item["created_by_device_id"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Key envelope sender is missing")
        val envelope = item["envelope_b64"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Key envelope ciphertext is missing")
        return AutomationKeyEnvelopeCrypto.decryptForDevice(
            envelope, ownerId, sender, deviceId, collection, epoch, keyStore,
        )
    }

    suspend fun provisionAutomationCollectionEpoch(
        ownerId: String,
        senderDeviceId: String,
        collection: String,
        epoch: Long,
        collectionKey: ByteArray,
        activeDevicePublicKeys: Map<String, String>,
    ): kotlinx.serialization.json.JsonObject {
        require(ownerId.isNotBlank() && senderDeviceId.isNotBlank())
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && epoch > 0)
        require(collectionKey.size == 32 && activeDevicePublicKeys.isNotEmpty())
        require(senderDeviceId in activeDevicePublicKeys) {
            "The sender's own registered public key must be included"
        }
        val initialStatus = automationKeyRotationStatus(collection, epoch)
        val missing = (initialStatus["missing_device_ids"] as? kotlinx.serialization.json.JsonArray)
            ?.map { it.toString().trim('"') }?.toSet()
            ?: throw IllegalStateException("Rotation readiness response is incomplete")
        activeDevicePublicKeys.toSortedMap().forEach { (recipientId, publicKey) ->
            if (recipientId in missing) {
                encryptAndStoreAutomationKeyEnvelope(
                    ownerId = ownerId,
                    senderDeviceId = senderDeviceId,
                    recipientDeviceId = recipientId,
                    collection = collection,
                    epoch = epoch,
                    collectionKey = collectionKey,
                    recipientPublicKeyBase64 = publicKey,
                )
            }
        }
        val readiness = automationKeyRotationStatus(collection, epoch)
        require(readiness["ready"]?.toString() == "true") {
            "Not all active registered devices have a current-version envelope"
        }
        return readiness
    }

    suspend fun createAutomationKeyRotationIntent(
        collection: String,
        deviceId: String,
        fromEpoch: Long,
    ): kotlinx.serialization.json.JsonObject {
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && deviceId.isNotBlank() && fromEpoch >= 0)
        return authenticated { token ->
            api.createAutomationKeyRotationIntent(
                authorization(token), collection,
                AutomationKeyRotationIntentRequest(device_id = deviceId, from_epoch = fromEpoch),
            )
        }
    }

    suspend fun automationKeyRotationIntent(
        collection: String,
    ): kotlinx.serialization.json.JsonObject {
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        return authenticated { token ->
            api.automationKeyRotationIntent(authorization(token), collection)
        }
    }

    private suspend fun backupMergedAutomationCollectionKey(
        ownerId: String,
        deviceId: String,
        collection: String,
        epoch: Long,
        collectionKey: ByteArray,
        recoveryPassphrase: CharArray,
    ): kotlinx.serialization.json.JsonObject {
        val listing = automationKeyRecoveryBackups()
        val items = listing["items"] as? kotlinx.serialization.json.JsonArray
            ?: throw IllegalStateException("Recovery backup listing is incomplete")
        val latestVersion = items.firstOrNull()?.let { item ->
            (item as? kotlinx.serialization.json.JsonObject)?.get("backup_version")
                ?.toString()?.toLongOrNull()
        }
        val previousRecords = if (latestVersion != null) {
            restoreAutomationKeyRecoveryBackup(ownerId, latestVersion, recoveryPassphrase.copyOf())
        } else emptyList()
        val keyBase64 = android.util.Base64.encodeToString(collectionKey, android.util.Base64.NO_WRAP)
        val merged = (previousRecords.filterNot { it.collection == collection } +
            AutomationKeyRecoveryCrypto.CollectionKeyRecord(collection, epoch, keyBase64))
            .sortedBy { it.collection }
        return createAndStoreAutomationKeyRecoveryBackup(
            ownerId, deviceId, recoveryPassphrase, merged,
        )
    }

    suspend fun createAndStoreAutomationKeyRecoveryBackup(
        ownerId: String,
        deviceId: String,
        recoveryPassphrase: CharArray,
        collectionKeys: List<AutomationKeyRecoveryCrypto.CollectionKeyRecord>,
    ): kotlinx.serialization.json.JsonObject {
        require(ownerId.isNotBlank() && deviceId.isNotBlank())
        val encrypted = try {
            AutomationKeyRecoveryCrypto.encryptArchive(
                ownerId, deviceId, recoveryPassphrase, collectionKeys,
            )
        } finally {
            recoveryPassphrase.fill(0.toChar())
        }
        return authenticated { token ->
            api.storeAutomationKeyRecoveryBackup(authorization(token), encrypted.request)
        }
    }

    suspend fun automationKeyRecoveryBackups(): kotlinx.serialization.json.JsonObject =
        authenticated { token -> api.automationKeyRecoveryBackups(authorization(token)) }

    suspend fun restoreAutomationKeyRecoveryBackup(
        ownerId: String,
        backupVersion: Long,
        recoveryPassphrase: CharArray,
    ): List<AutomationKeyRecoveryCrypto.CollectionKeyRecord> {
        require(ownerId.isNotBlank() && backupVersion > 0)
        val backup = authenticated { token ->
            api.automationKeyRecoveryBackup(authorization(token), backupVersion)
        }
        fun field(name: String) = backup[name]?.toString()?.trim('"')
            ?: throw IllegalStateException("Recovery backup response is incomplete")
        return try {
            AutomationKeyRecoveryCrypto.decryptArchive(
                ownerId = ownerId,
                recoveryPassphrase = recoveryPassphrase,
                saltBase64 = field("salt_b64"),
                nonceBase64 = field("nonce_b64"),
                ciphertextBase64 = field("ciphertext_b64"),
                expectedSha256 = field("ciphertext_sha256"),
            )
        } finally {
            recoveryPassphrase.fill(0.toChar())
        }
    }

    suspend fun automationKeyRotationStatus(
        collection: String,
        epoch: Long,
    ): kotlinx.serialization.json.JsonObject {
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && epoch > 0)
        return authenticated { token ->
            api.automationKeyRotationStatus(authorization(token), collection, epoch)
        }
    }

    /**
     * Re-encrypts an already-decrypted collection snapshot under a fresh
     * collection key and next epoch. Call only after distributing envelopes
     * for that epoch to all active registered devices and confirming readiness.
     */
    suspend fun initializeEncryptedAutomationCollection(
        ownerId: String,
        deviceId: String,
        collection: String,
        plaintext: ByteArray,
        collectionKey: ByteArray,
        activeDevicePublicKeys: Map<String, String>,
        recoveryPassphrase: CharArray,
    ): kotlinx.serialization.json.JsonObject {
        require(collectionKey.size == 32 && recoveryPassphrase.size >= 16)
        try {
            backupMergedAutomationCollectionKey(
                ownerId, deviceId, collection, 1, collectionKey, recoveryPassphrase,
            )
        } finally { recoveryPassphrase.fill(0.toChar()) }
        return try {
            provisionAutomationCollectionEpoch(
                ownerId, deviceId, collection, 1, collectionKey, activeDevicePublicKeys,
            )
            encryptAndSyncAutomationState(
                ownerId, deviceId, collection, 0, 1, collectionKey, plaintext,
            )
        } finally { plaintext.fill(0) }
    }

    suspend fun initializeEncryptedAutomationCollectionWithVault(
        ownerId: String,
        deviceId: String,
        collection: String,
        plaintext: ByteArray,
        collectionKey: ByteArray,
        activeDevicePublicKeys: Map<String, String>,
        recoveryPassphrase: CharArray,
        localKeyStore: AutomationCollectionKeyStore,
    ): kotlinx.serialization.json.JsonObject {
        require(collectionKey.size == 32 && recoveryPassphrase.size >= 16)
        try {
            backupMergedAutomationCollectionKey(
                ownerId, deviceId, collection, 1, collectionKey, recoveryPassphrase.copyOf(),
            )
            localKeyStore.put(ownerId, collection, 1, collectionKey)
            provisionAutomationCollectionEpoch(
                ownerId, deviceId, collection, 1, collectionKey, activeDevicePublicKeys,
            )
            return encryptAndSyncAutomationState(
                ownerId, deviceId, collection, 0, 1, collectionKey, plaintext,
            )
        } finally {
            recoveryPassphrase.fill(0.toChar())
            collectionKey.fill(0)
            plaintext.fill(0)
        }
    }

    /**
     * Explicitly migrates a legacy epoch-0 record after the owner has
     * independently recovered/decrypted its plaintext. Never guesses that
     * an epoch-0 server payload is already encrypted with the new format.
     */
    suspend fun migrateLegacyAutomationCollection(
        ownerId: String,
        deviceId: String,
        collection: String,
        legacyBaseVersion: Long,
        plaintext: ByteArray,
        newCollectionKey: ByteArray,
        activeDevicePublicKeys: Map<String, String>,
        recoveryPassphrase: CharArray,
        localKeyStore: AutomationCollectionKeyStore,
    ): kotlinx.serialization.json.JsonObject {
        require(legacyBaseVersion >= 1 && newCollectionKey.size == 32)
        require(recoveryPassphrase.size >= 16)
        try {
            backupMergedAutomationCollectionKey(
                ownerId, deviceId, collection, 1, newCollectionKey, recoveryPassphrase,
            )
        } finally { recoveryPassphrase.fill(0.toChar()) }
        localKeyStore.put(ownerId, collection, 1, newCollectionKey)
        createAutomationKeyRotationIntent(collection, deviceId, fromEpoch = 0)
        provisionAutomationCollectionEpoch(
            ownerId, deviceId, collection, 1, newCollectionKey, activeDevicePublicKeys,
        )
        return try {
            encryptAndSyncAutomationState(
                ownerId, deviceId, collection, legacyBaseVersion, 1,
                newCollectionKey, plaintext,
            )
        } finally {
            plaintext.fill(0)
        }
    }

    suspend fun rotateAutomationCollectionKey(
        ownerId: String,
        deviceId: String,
        collection: String,
        baseVersion: Long,
        currentEpoch: Long,
        oldCollectionKey: ByteArray,
        newCollectionKey: ByteArray,
        currentCiphertextBase64: String,
        currentCiphertextSha256: String,
        activeDevicePublicKeys: Map<String, String>,
        recoveryPassphrase: CharArray,
        localKeyStore: AutomationCollectionKeyStore,
    ): kotlinx.serialization.json.JsonObject {
        require(currentEpoch > 0 && currentEpoch < Long.MAX_VALUE)
        require(recoveryPassphrase.size >= 16) { "A recovery passphrase is required before key rotation" }
        val plaintext = AutomationSyncPayloadCrypto.decrypt(
            ciphertextBase64 = currentCiphertextBase64,
            expectedSha256 = currentCiphertextSha256,
            collectionKey = oldCollectionKey,
            ownerId = ownerId,
            deviceId = deviceId,
            collection = collection,
            expectedEpoch = currentEpoch,
        )
        try {
            val nextEpoch = currentEpoch + 1
            try {
                backupMergedAutomationCollectionKey(
                    ownerId, deviceId, collection, nextEpoch,
                    newCollectionKey, recoveryPassphrase,
                )
                localKeyStore.put(ownerId, collection, nextEpoch, newCollectionKey)
            } finally {
                recoveryPassphrase.fill(0.toChar())
            }
            val existingIntent = runCatching { automationKeyRotationIntent(collection) }.getOrNull()
            val intentMatches = existingIntent?.get("state")?.toString()?.trim('"') == "prepared" &&
                existingIntent["from_epoch"]?.toString() == currentEpoch.toString()
            if (!intentMatches) {
                createAutomationKeyRotationIntent(collection, deviceId, currentEpoch)
            }
            provisionAutomationCollectionEpoch(
                ownerId = ownerId,
                senderDeviceId = deviceId,
                collection = collection,
                epoch = nextEpoch,
                collectionKey = newCollectionKey,
                activeDevicePublicKeys = activeDevicePublicKeys,
            )
            return encryptAndSyncAutomationState(
                ownerId = ownerId,
                deviceId = deviceId,
                collection = collection,
                baseVersion = baseVersion,
                encryptionEpoch = nextEpoch,
                collectionKey = newCollectionKey,
                plaintext = plaintext,
            )
        } finally {
            plaintext.fill(0)
        }
    }

    suspend fun encryptAndSyncAutomationState(
        ownerId: String,
        deviceId: String,
        collection: String,
        baseVersion: Long,
        encryptionEpoch: Long,
        collectionKey: ByteArray,
        plaintext: ByteArray,
    ): kotlinx.serialization.json.JsonObject {
        val encrypted = AutomationSyncPayloadCrypto.encrypt(
            plaintext = plaintext,
            collectionKey = collectionKey,
            ownerId = ownerId,
            deviceId = deviceId,
            collection = collection,
            baseVersion = baseVersion,
            encryptionEpoch = encryptionEpoch,
        )
        return syncAutomationState(encrypted.request)
    }

    fun decryptAutomationSyncState(
        ciphertextBase64: String,
        ciphertextSha256: String,
        ownerId: String,
        deviceId: String,
        collection: String,
        encryptionEpoch: Long,
        collectionKey: ByteArray,
    ): ByteArray = AutomationSyncPayloadCrypto.decrypt(
        ciphertextBase64 = ciphertextBase64,
        expectedSha256 = ciphertextSha256,
        collectionKey = collectionKey,
        ownerId = ownerId,
        deviceId = deviceId,
        collection = collection,
        expectedEpoch = encryptionEpoch,
    )

    suspend fun syncAutomationState(
        request: AutomationEncryptedSyncRequest,
    ): kotlinx.serialization.json.JsonObject {
        require(request.device_id.isNotBlank() && request.collection.isNotBlank()) {
            "Device and collection are required"
        }
        return authenticated { token -> api.syncAutomationState(authorization(token), request) }
    }

    data class AutomationSyncConflictSnapshot(
        val version: Long,
        val encryptionEpoch: Long,
        val plaintext: ByteArray,
    )

    /**
     * Fetches and decrypts the remote side of a version conflict for explicit
     * owner review. This method never merges or overwrites either side.
     */
    suspend fun loadAutomationSyncConflictForReview(
        ownerId: String,
        deviceId: String,
        collection: String,
        collectionKey: ByteArray,
    ): AutomationSyncConflictSnapshot {
        val remote = readAutomationState(deviceId, collection)
        val version = remote["version"]?.toString()?.toLongOrNull()
            ?: throw IllegalStateException("Remote sync version is missing")
        val epoch = remote["encryption_epoch"]?.toString()?.toLongOrNull()
            ?: throw IllegalStateException("Remote sync epoch is missing")
        val ciphertext = remote["ciphertext_b64"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Remote encrypted collection is unavailable")
        val digest = remote["ciphertext_sha256"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Remote ciphertext digest is missing")
        val plaintext = decryptAutomationSyncState(
            ciphertext, digest, ownerId, deviceId, collection, epoch, collectionKey,
        )
        return AutomationSyncConflictSnapshot(version, epoch, plaintext)
    }

    suspend fun syncAutomationCollectionFromLocalVault(
        ownerId: String,
        deviceId: String,
        collection: String,
        baseVersion: Long,
        encryptionEpoch: Long,
        plaintext: ByteArray,
        keyStore: AutomationCollectionKeyStore,
    ): kotlinx.serialization.json.JsonObject {
        var collectionKey: ByteArray? = null
        try {
            val loadedKey = keyStore.get(ownerId, collection, encryptionEpoch)
                ?: throw IllegalStateException("No local key exists for this collection epoch")
            collectionKey = loadedKey
            return encryptAndSyncAutomationState(
                ownerId, deviceId, collection, baseVersion,
                encryptionEpoch, loadedKey, plaintext,
            )
        } finally {
            collectionKey?.fill(0)
            plaintext.fill(0)
        }
    }

    suspend fun decryptAutomationCollectionFromLocalVault(
        ownerId: String,
        deviceId: String,
        collection: String,
        keyStore: AutomationCollectionKeyStore,
    ): AutomationSyncConflictSnapshot {
        val remote = readAutomationState(deviceId, collection)
        val epoch = remote["encryption_epoch"]?.toString()?.toLongOrNull()
            ?: throw IllegalStateException("Remote encryption epoch is missing")
        val version = remote["version"]?.toString()?.toLongOrNull()
            ?: throw IllegalStateException("Remote sync version is missing")
        val ciphertext = remote["ciphertext_b64"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Remote encrypted collection is missing")
        val digest = remote["ciphertext_sha256"]?.toString()?.trim('"')
            ?: throw IllegalStateException("Remote ciphertext digest is missing")
        var key: ByteArray? = null
        try {
            val loadedKey = keyStore.get(ownerId, collection, epoch)
                ?: throw IllegalStateException("No local key exists for the remote collection epoch")
            key = loadedKey
            val plaintext = decryptAutomationSyncState(
                ciphertext, digest, ownerId, deviceId, collection, epoch, loadedKey,
            )
            AutomationSyncConflictSnapshot(version, epoch, plaintext)
        } finally { key?.fill(0) }
    }

    suspend fun readAutomationState(
        deviceId: String, collection: String,
    ): kotlinx.serialization.json.JsonObject {
        require(deviceId.isNotBlank() && collection.isNotBlank()) {
            "Device and collection are required"
        }
        return authenticated { token ->
            api.readAutomationState(authorization(token), deviceId, collection)
        }
    }

    suspend fun createAutomationTriggerConsent(
        request: AutomationTriggerConsentRequest,
    ): kotlinx.serialization.json.JsonObject {
        return authenticated { token ->
            api.createAutomationTriggerConsent(authorization(token), request)
        }
    }

    suspend fun submitAutomationTriggerEvent(
        request: AutomationTriggerEventRequest,
    ): kotlinx.serialization.json.JsonObject {
        return authenticated { token ->
            api.submitAutomationTriggerEvent(authorization(token), request)
        }
    }

    suspend fun createDeviceAutomationTriggerConsent(
        signingKeyStore: AutomationDeviceSigningKeyStore,
        workflowId: String,
        scope: String,
        consentVersion: String = "1",
    ): kotlinx.serialization.json.JsonObject {
        require(workflowId.isNotBlank() && scope.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")))
        val deviceId = signingKeyStore.deviceId()
            ?: throw IllegalStateException("Enroll this device before creating a device trigger consent")
        return createAutomationTriggerConsent(
            AutomationTriggerConsentRequest(
                source_type = "device",
                source_id = deviceId,
                scopes = listOf(scope),
                consent_version = consentVersion,
                workflow_id = workflowId,
            ),
        )
    }

    suspend fun submitSignedAutomationDeviceTriggerEvent(
        signingKeyStore: AutomationDeviceSigningKeyStore,
        consentId: String,
        scope: String,
        provenance: kotlinx.serialization.json.JsonObject,
    ): kotlinx.serialization.json.JsonObject {
        require(consentId.isNotBlank() && scope.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")))
        val deviceId = signingKeyStore.deviceId()
            ?: throw IllegalStateException("This device is not enrolled")
        val owner = accountProfile()["user"]?.jsonObject?.get("id")?.jsonPrimitive?.contentOrNull
            ?: throw IllegalStateException("Account owner identity is unavailable")
        val eventId = UUID.randomUUID().toString()
        val issuedAt = java.time.OffsetDateTime.now(java.time.ZoneOffset.UTC).format(
            java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSSxxx"),
        )
        val payload = kotlinx.serialization.json.buildJsonObject {
            put("version", kotlinx.serialization.json.JsonPrimitive(1))
            put("owner_id", kotlinx.serialization.json.JsonPrimitive(owner))
            put("consent_id", kotlinx.serialization.json.JsonPrimitive(consentId))
            put("device_id", kotlinx.serialization.json.JsonPrimitive(deviceId))
            put("scope", kotlinx.serialization.json.JsonPrimitive(scope))
            put("source_event_id", kotlinx.serialization.json.JsonPrimitive(eventId))
            put("issued_at", kotlinx.serialization.json.JsonPrimitive(issuedAt))
            put("provenance", provenance)
        }
        fun canonical(element: kotlinx.serialization.json.JsonElement): String =
            when (element) {
                is kotlinx.serialization.json.JsonObject -> element.keys.sorted().joinToString(
                    prefix = "{", postfix = "}",
                ) { key ->
                    "${Json.encodeToString(kotlinx.serialization.json.JsonPrimitive.serializer(),
                        kotlinx.serialization.json.JsonPrimitive(key))}:${canonical(element.getValue(key))}"
                }
                is kotlinx.serialization.json.JsonArray -> element.joinToString(
                    prefix = "[", postfix = "]",
                ) { canonical(it) }
                is kotlinx.serialization.json.JsonPrimitive ->
                    if (element.isString) Json.encodeToString(
                        kotlinx.serialization.json.JsonPrimitive.serializer(), element,
                    ) else element.content
                else -> "null"
            }
        val signature = signingKeyStore.sign(canonical(payload).toByteArray(Charsets.UTF_8))
        val signatureB64 = android.util.Base64.encodeToString(signature, android.util.Base64.NO_WRAP)
        signature.fill(0)
        return submitAutomationTriggerEvent(
            AutomationTriggerEventRequest(
                consent_id = consentId,
                scope = scope,
                source_event_id = eventId,
                provenance = provenance,
                signed_event = kotlinx.serialization.json.buildJsonObject {
                    put("device_id", kotlinx.serialization.json.JsonPrimitive(deviceId))
                    put("issued_at", kotlinx.serialization.json.JsonPrimitive(issuedAt))
                    put("nonce", kotlinx.serialization.json.JsonPrimitive(eventId))
                    put("signature_b64", kotlinx.serialization.json.JsonPrimitive(signatureB64))
                },
            ),
        )
    }

    suspend fun accountProfile(): Map<String, kotlinx.serialization.json.JsonElement> {
        return authenticated { token -> api.me(authorization(token)) }
    }

    suspend fun sessions(): List<Map<String, kotlinx.serialization.json.JsonElement>> {
        return authenticated { token -> api.sessions(authorization(token)) }
    }

    suspend fun revokeSession(
        sessionRef: String,
    ): Map<String, kotlinx.serialization.json.JsonElement> {
        require(sessionRef.isNotBlank()) { "Session reference is required" }
        return authenticated { token ->
            api.revokeSession(authorization(token), sessionRef)
        }
    }

    suspend fun sessionSecurityEvents(): List<Map<String, kotlinx.serialization.json.JsonElement>> {
        return authenticated { token -> api.sessionSecurityEvents(authorization(token)) }
    }

    suspend fun logout() {
        val token = sessionStore.token()
        try {
            if (token != null) {
                try {
                    api.logout(authorization(token))
                } catch (error: HttpException) {
                    if (error.code() != 401) throw error
                }
            }
        } finally {
            clearLocalSessionAndHistory()
        }
    }

    private fun clearLocalSessionAndHistory() {
        try {
            sessionStore.clear()
        } finally {
            localConversationHistory.value = emptyList()
        }
    }

    fun clearLocalSession() = clearLocalSessionAndHistory()

    suspend fun handleUnauthorizedIfNeeded(error: Throwable): Boolean {
        if (error is HttpException && error.code() == 401) {
            clearLocalSessionAndHistory()
            return true
        }
        if (error is UnauthorizedException) {
            clearLocalSessionAndHistory()
            return true
        }
        return false
    }

    private suspend fun <T> authenticated(block: suspend (String) -> T): T {
        val token = sessionStore.token() ?: throw UnauthorizedException()
        return try {
            block(token)
        } catch (error: HttpException) {
            if (error.code() == 401) {
                clearLocalSessionAndHistory()
                throw UnauthorizedException()
            }
            throw error
        }
    }

    class UnauthorizedException : IllegalStateException("Session unavailable")

    companion object {
        private const val MAX_LOCAL_CONVERSATION_TURNS = 40
        private const val MAX_CONTEXT_TURNS = 12
        private const val MAX_LOCAL_TURN_CHARS = 4_000
    }
    class StreamHttpException(val statusCode: Int) :
        IOException("Streaming request failed with HTTP $statusCode")
    class StreamProtocolException(message: String, cause: Throwable? = null) :
        IOException(message, cause)
    class ProviderStreamException(val errorCode: String) :
        IOException("Provider stream failed: $errorCode")
}
