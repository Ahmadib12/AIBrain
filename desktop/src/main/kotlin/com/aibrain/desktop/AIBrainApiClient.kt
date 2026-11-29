package com.aibrain.desktop

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.*
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration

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

    fun agliCallBridges(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/agli/call-bridges", token).map { it.jsonObject }

    fun agliEngines(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/agli/engines", token).map { it.jsonObject }

    fun createLiveTranslation(
        token: String,
        sourceLanguage: String,
        targetLanguage: String,
        engineId: String,
        speechProviderId: String,
        dataClassification: String = "confidential",
        processingPreference: String = "local_only",
        explicitCloudProcessingConsent: Boolean = false,
    ): JsonObject {
        require(sourceLanguage.isNotBlank() && targetLanguage.isNotBlank())
        require(engineId.matches(Regex("[a-z0-9_.-]{1,100}")))
        require(speechProviderId.matches(Regex("[a-z0-9_-]{1,100}")))
        val body = buildJsonObject {
            put("source_language", sourceLanguage)
            put("target_language", targetLanguage)
            put("translation_engine_id", engineId)
            put("source_speech_provider_id", speechProviderId)
            put("target_speech_provider_id", speechProviderId)
            put("source_synthesis_provider_id", speechProviderId)
            put("target_synthesis_provider_id", speechProviderId)
            put("explicit_audio_consent", true)
            put("max_duration_seconds", 300)
            put("data_classification", dataClassification)
            put("processing_preference", processingPreference)
            put("explicit_cloud_processing_consent", explicitCloudProcessingConsent)
        }
        return request("POST", "/api/v1/agli/live-sessions", body, token)
    }

    fun joinLiveTranslation(
        token: String,
        sessionId: String,
        invitationToken: String,
        explicitCloudProcessingConsent: Boolean = false,
    ): JsonObject {
        require(sessionId.matches(Regex("[0-9a-fA-F-]{36}")))
        require(invitationToken.length in 32..128)
        val body = buildJsonObject {
            put("invitation_token", invitationToken)
            put("explicit_audio_consent", true)
            put("explicit_cloud_processing_consent", explicitCloudProcessingConsent)
        }
        return request("POST", "/api/v1/agli/live-sessions/$sessionId/join", body, token)
    }

    fun liveTranslationSession(token: String, sessionId: String): JsonObject {
        require(sessionId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("GET", "/api/v1/agli/live-sessions/$sessionId", token = token)
    }

    fun leaveLiveTranslation(token: String, sessionId: String): JsonObject {
        require(sessionId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("DELETE", "/api/v1/agli/live-sessions/$sessionId/leave", token = token)
    }

    fun closeLiveTranslation(token: String, sessionId: String): JsonObject {
        require(sessionId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("DELETE", "/api/v1/agli/live-sessions/$sessionId", token = token)
    }

    fun voiceOutputProviders(token: String): Set<String> {
        return requestArray("GET", "/api/v1/voice/providers", token).mapNotNull { item ->
            val capability = item.jsonObject
            val enabled = capability["text_to_speech"]?.jsonPrimitive?.booleanOrNull == true
            val formats = capability["supported_output_audio_formats"]?.jsonArray
                ?.mapNotNull { it.jsonPrimitive.contentOrNull }.orEmpty()
            if (enabled && "pcm_s16le_24000_mono" in formats) {
                capability["provider_id"]?.jsonPrimitive?.content
            } else null
        }.toSet()
    }
    fun voiceProviderProfiles(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/voice/providers", token).map { it.jsonObject }

    fun voiceProviders(token: String): List<String> {
        val response = requestArray("GET", "/api/v1/voice/providers", token)
        return response.mapNotNull { item ->
            val capability = item.jsonObject
            val enabled = capability["speech_to_text"]?.jsonPrimitive?.booleanOrNull == true
            val formats = capability["supported_audio_formats"]?.jsonArray
                ?.mapNotNull { it.jsonPrimitive.contentOrNull }.orEmpty()
            if (enabled && "pcm_s16le_16000_mono" in formats) {
                capability["provider_id"]?.jsonPrimitive?.content
            } else null
        }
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
        onChunk: (String) -> Unit,
    ) {
        require(messages.isNotEmpty() && messages.size <= 100) { "Conversation must contain 1–100 messages" }
        val request = HttpRequest.newBuilder(base.resolve("/api/v1/providers/chat/stream"))
            .timeout(Duration.ofMinutes(3))
            .header("Accept", "text/event-stream")
            .header("Content-Type", "application/json")
            .header("Authorization", "Bearer $token")
            .POST(HttpRequest.BodyPublishers.ofString(json.encodeToString(chatBody(messages, provider))))
            .build()
        val response = http.send(request, HttpResponse.BodyHandlers.ofLines())
        if (response.statusCode() !in 200..299) {
            val body = response.body().use { it.limit(20).toList().joinToString("\\n") }
            if (response.statusCode() == 401) throw SessionExpiredException()
            throw ApiException("Streaming request failed (HTTP ${response.statusCode()})")
        }
        response.body().use { lines ->
            lines.filter { it.startsWith("data:") }.forEach { line ->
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

    fun executeMultiAgentPlan(token: String, planId: String): JsonObject {
        require(planId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("POST", "/api/v1/multi-agent/plans/$planId/execute", token = token)
    }

    fun cancelMultiAgentPlan(token: String, planId: String): JsonObject {
        require(planId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("POST", "/api/v1/multi-agent/plans/$planId/cancel", token = token)
    }

    data class DesktopDeviceSession(val deviceId: String, val accessToken: String)

    /**
     * Enrolls a desktop Ed25519 identity, proves possession, and returns a
     * device-bound session. Account token is used only for enrollment; the
     * returned token is required for encrypted collection key operations.
     */
    fun enrollDesktopDevice(
        accountToken: String,
        platform: String,
        appVersion: String,
        displayName: String?,
        identity: DesktopDeviceIdentityVault.Identity,
        onDeviceIdCreated: (String) -> Unit = {},
    ): DesktopDeviceSession {
        require(platform in setOf("windows", "macos", "linux"))
        require(appVersion.isNotBlank() && appVersion.length <= 50)
        val enrollment = buildJsonObject {
            put("platform", platform); put("app_version", appVersion)
            if (!displayName.isNullOrBlank()) put("display_name", displayName.take(80))
            put("public_key_fingerprint", identity.signingFingerprint)
        }
        val created = request("POST", "/api/v1/devices", enrollment, accountToken)
        val deviceId = created["device_id"]?.jsonPrimitive?.content
            ?: error("Device enrollment response did not contain an ID")
        onDeviceIdCreated(deviceId)
        val publicKeyBody = buildJsonObject {
            put("public_key_b64", identity.signingPublicKeyBase64)
        }
        request("PUT", "/api/v1/devices/$deviceId/key", publicKeyBody, accountToken)

        fun prove(challengePath: String, verifyPath: String): JsonObject {
            val challenge = request("POST", challengePath, token = accountToken)
            val challengeId = challenge["challenge_id"]?.jsonPrimitive?.content
                ?: error("Device proof challenge is incomplete")
            val nonce = challenge["nonce"]?.jsonPrimitive?.content
                ?: error("Device proof nonce is missing")
            val message = challenge["message_b64"]?.jsonPrimitive?.content
                ?: error("Device proof message is missing")
            val signature = Base64.getEncoder().encodeToString(
                identity.sign(Base64.getDecoder().decode(message)),
            )
            val body = buildJsonObject { put("nonce", nonce); put("signature_b64", signature) }
            return request("POST", "$verifyPath?challenge_id=$challengeId", body, accountToken)
        }

        prove("/api/v1/devices/$deviceId/challenge", "/api/v1/devices/$deviceId/verify")
        val sessionChallenge = request("POST", "/api/v1/devices/$deviceId/session/challenge", token = accountToken)
        val challengeId = sessionChallenge["challenge_id"]?.jsonPrimitive?.content
            ?: error("Device session challenge is incomplete")
        val nonce = sessionChallenge["nonce"]?.jsonPrimitive?.content
            ?: error("Device session nonce is missing")
        val message = sessionChallenge["message_b64"]?.jsonPrimitive?.content
            ?: error("Device session message is missing")
        val signature = Base64.getEncoder().encodeToString(identity.sign(Base64.getDecoder().decode(message)))
        val proof = buildJsonObject { put("nonce", nonce); put("signature_b64", signature) }
        val session = request(
            "POST", "/api/v1/devices/$deviceId/session/verify?challenge_id=$challengeId",
            proof, accountToken,
        )
        val deviceToken = session["access_token"]?.jsonPrimitive?.content
            ?.takeIf { it.isNotBlank() } ?: error("Device-bound session was not issued")
        return DesktopDeviceSession(deviceId, deviceToken)
    }

    fun registerAutomationEncryptionKey(
        token: String, ownerId: String, deviceId: String,
        x25519PublicKeyBase64: String, enrolledEd25519PrivateKey: PrivateKey,
    ): JsonObject {
        require(ownerId.isNotBlank() && deviceId.isNotBlank() && x25519PublicKeyBase64.isNotBlank())
        // Match backend canonical JSON ordering exactly. This signer is the
        // existing enrolled device identity, not a newly-created identity.
        val payload = "{\\"device_id\\":\\"$deviceId\\",\\"owner_id\\":\\"$ownerId\\","
            + "\\"purpose\\":\\"aibrain.automation.sync.encryption-key\\","
            + "\\"version\\":1,\\"x25519_public_key_b64\\":\\"$x25519PublicKeyBase64\\"}"
        val signer = Signature.getInstance("Ed25519")
        signer.initSign(enrolledEd25519PrivateKey)
        signer.update(payload.toByteArray(Charsets.UTF_8))
        val signature = java.util.Base64.getEncoder().encodeToString(signer.sign())
        val body = buildJsonObject {
            put("public_key_b64", x25519PublicKeyBase64)
            put("signature_b64", signature)
        }
        return request("POST", "/api/v1/automation/sync/encryption-key", body, token)
    }

    fun resumeDesktopDeviceEnrollment(
        accountToken: String,
        deviceId: String,
        identity: DesktopDeviceIdentityVault.Identity,
    ): DesktopDeviceSession {
        require(deviceId.matches(Regex("[0-9a-fA-F-]{36}")))
        request(
            "PUT", "/api/v1/devices/$deviceId/key",
            buildJsonObject { put("public_key_b64", identity.signingPublicKeyBase64) },
            accountToken,
        )
        val challenge = request("POST", "/api/v1/devices/$deviceId/challenge", token = accountToken)
        val challengeId = challenge["challenge_id"]?.jsonPrimitive?.content
            ?: error("Device enrollment challenge is incomplete")
        val nonce = challenge["nonce"]?.jsonPrimitive?.content
            ?: error("Device enrollment nonce is missing")
        val message = challenge["message_b64"]?.jsonPrimitive?.content
            ?: error("Device enrollment message is missing")
        val signature = Base64.getEncoder().encodeToString(identity.sign(Base64.getDecoder().decode(message)))
        val proof = buildJsonObject { put("nonce", nonce); put("signature_b64", signature) }
        request("POST", "/api/v1/devices/$deviceId/verify?challenge_id=$challengeId", proof, accountToken)
        return createDesktopDeviceSession(accountToken, deviceId, identity)
    }

    fun createDesktopDeviceSession(
        accountToken: String,
        deviceId: String,
        identity: DesktopDeviceIdentityVault.Identity,
    ): DesktopDeviceSession {
        require(deviceId.matches(Regex("[0-9a-fA-F-]{36}")))
        val challenge = request("POST", "/api/v1/devices/$deviceId/session/challenge", token = accountToken)
        val challengeId = challenge["challenge_id"]?.jsonPrimitive?.content
            ?: error("Device session challenge is incomplete")
        val nonce = challenge["nonce"]?.jsonPrimitive?.content
            ?: error("Device session nonce is missing")
        val message = challenge["message_b64"]?.jsonPrimitive?.content
            ?: error("Device session message is missing")
        val signature = Base64.getEncoder().encodeToString(identity.sign(Base64.getDecoder().decode(message)))
        val proof = buildJsonObject { put("nonce", nonce); put("signature_b64", signature) }
        val session = request(
            "POST", "/api/v1/devices/$deviceId/session/verify?challenge_id=$challengeId",
            proof, accountToken,
        )
        val deviceToken = session["access_token"]?.jsonPrimitive?.content
            ?.takeIf { it.isNotBlank() } ?: error("Device-bound session was not issued")
        return DesktopDeviceSession(deviceId, deviceToken)
    }

    fun registerDesktopAutomationEncryptionKey(
        session: DesktopDeviceSession,
        ownerId: String,
        identity: DesktopDeviceIdentityVault.Identity,
    ): JsonObject = registerAutomationEncryptionKey(
        token = session.accessToken,
        ownerId = ownerId,
        deviceId = session.deviceId,
        x25519PublicKeyBase64 = identity.encryptionPublicKeyBase64,
        enrolledEd25519PrivateKey = identity.signingPrivateKey,
    )

    // M26E encrypted collection continuity and recovery APIs.
    fun automationEncryptionKeys(token: String): JsonObject =
        request("GET", "/api/v1/automation/sync/encryption-keys", token = token)

    fun provisionAutomationCollectionEpoch(
        token: String, ownerId: String, senderDeviceId: String,
        collection: String, epoch: Long, collectionKey: ByteArray,
    ): JsonObject {
        val response = automationEncryptionKeys(token)
        val devices = response["items"]?.jsonArray
            ?: error("Encryption-key registry response is incomplete")
        require(devices.isNotEmpty())
        val initialStatus = automationKeyRotationStatus(token, collection, epoch)
        val missing = initialStatus["missing_device_ids"]?.jsonArray
            ?.map { it.jsonPrimitive.content }?.toSet()
            ?: error("Rotation readiness response is incomplete")
        devices.forEach { value ->
            val item = value.jsonObject
            val recipient = item["device_id"]?.jsonPrimitive?.content
                ?: error("Device registry entry is incomplete")
            if (recipient !in missing) return@forEach
            val publicKey = item["public_key_b64"]?.jsonPrimitive?.content
                ?: error("Device public key is unavailable")
            val envelope = DesktopAutomationCrypto.encryptKeyEnvelope(
                collectionKey, ownerId, senderDeviceId, recipient,
                collection, epoch, publicKey,
            )
            val digest = java.security.MessageDigest.getInstance("SHA-256")
                .digest(java.util.Base64.getDecoder().decode(envelope))
                .joinToString("") { "%02x".format(it) }
            storeAutomationKeyEnvelope(token, senderDeviceId, recipient, collection, epoch, envelope, digest)
        }
        val status = automationKeyRotationStatus(token, collection, epoch)
        require(status["ready"]?.jsonPrimitive?.booleanOrNull == true) {
            "Not every active registered device has the new key epoch"
        }
        return status
    }

    fun initializeEncryptedAutomationCollection(
        token: String, ownerId: String, deviceId: String, collection: String,
        plaintext: ByteArray, collectionKey: ByteArray, recoveryPassphrase: CharArray,
    ): JsonObject {
        require(collectionKey.size == 32 && recoveryPassphrase.size >= 16)
        try {
            backupMergedAutomationCollectionKey(
                token, ownerId, deviceId, collection, 1, collectionKey, recoveryPassphrase,
            )
            DesktopAutomationCollectionKeyStore.forOwner(ownerId).put(ownerId, collection, 1, collectionKey, recoveryPassphrase)
        } finally { recoveryPassphrase.fill(0.toChar()) }
        return try {
            provisionAutomationCollectionEpoch(token, ownerId, deviceId, collection, 1, collectionKey)
            syncEncryptedAutomationCollection(token, deviceId, ownerId, collection, 0, 1, collectionKey, plaintext)
        } finally { plaintext.fill(0) }
    }

    fun migrateLegacyAutomationCollection(
        token: String, ownerId: String, deviceId: String, collection: String,
        legacyVersion: Long, recoveredPlaintext: ByteArray, newKey: ByteArray,
        recoveryPassphrase: CharArray,
    ): JsonObject {
        require(legacyVersion >= 1 && newKey.size == 32 && recoveryPassphrase.size >= 16)
        try {
            backupMergedAutomationCollectionKey(
                token, ownerId, deviceId, collection, 1, newKey, recoveryPassphrase,
            )
            DesktopAutomationCollectionKeyStore.forOwner(ownerId).put(ownerId, collection, 1, newKey, recoveryPassphrase)
        } finally { recoveryPassphrase.fill(0.toChar()) }
        createAutomationKeyRotationIntent(token, deviceId, collection, 0)
        provisionAutomationCollectionEpoch(token, ownerId, deviceId, collection, 1, newKey)
        return try {
            syncEncryptedAutomationCollection(
                token, deviceId, ownerId, collection, legacyVersion, 1, newKey, recoveredPlaintext,
            )
        } finally { recoveredPlaintext.fill(0) }
    }

    fun rotateAutomationCollectionKey(
        token: String, ownerId: String, senderDeviceId: String, collection: String,
        baseVersion: Long, currentEpoch: Long, oldKey: ByteArray, newKey: ByteArray,
        oldCiphertextBase64: String, oldCiphertextSha256: String,
        recoveryPassphrase: CharArray,
    ): JsonObject {
        require(currentEpoch > 0 && currentEpoch < Long.MAX_VALUE && recoveryPassphrase.size >= 16)
        val nextEpoch = currentEpoch + 1
        try {
            backupMergedAutomationCollectionKey(
                token, ownerId, senderDeviceId, collection, nextEpoch, newKey, recoveryPassphrase,
            )
            DesktopAutomationCollectionKeyStore.forOwner(ownerId).put(ownerId, collection, nextEpoch, newKey, recoveryPassphrase)
        } finally { recoveryPassphrase.fill(0.toChar()) }
        val existing = runCatching { automationKeyRotationIntent(token, collection) }.getOrNull()
        val prepared = existing?.get("state")?.jsonPrimitive?.content == "prepared" &&
            existing["from_epoch"]?.jsonPrimitive?.longOrNull == currentEpoch
        if (!prepared) createAutomationKeyRotationIntent(token, senderDeviceId, collection, currentEpoch)
        val plaintext = DesktopAutomationCrypto.decryptSyncPayload(
            oldCiphertextBase64, oldCiphertextSha256, oldKey, ownerId, collection, currentEpoch,
        )
        try {
            provisionAutomationCollectionEpoch(token, ownerId, senderDeviceId, collection, nextEpoch, newKey)
            return syncEncryptedAutomationCollection(
                token, senderDeviceId, ownerId, collection, baseVersion, nextEpoch, newKey, plaintext,
            )
        } finally { plaintext.fill(0) }
    }

    fun storeAutomationKeyEnvelope(
        token: String, senderDeviceId: String, recipientDeviceId: String,
        collection: String, epoch: Long, envelopeBase64: String, digest: String,
    ): JsonObject {
        require(epoch > 0 && digest.matches(Regex("[a-f0-9]{64}")))
        val body = buildJsonObject {
            put("sender_device_id", senderDeviceId); put("recipient_device_id", recipientDeviceId)
            put("collection", collection); put("epoch", epoch)
            put("envelope_b64", envelopeBase64); put("envelope_sha256", digest)
        }
        return request("PUT", "/api/v1/automation/sync/key-envelope", body, token)
    }

    fun automationKeyEnvelopes(token: String, deviceId: String, collection: String, afterEpoch: Long = 0): JsonObject {
        require(deviceId.isNotBlank() && collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) && afterEpoch >= 0)
        return request("GET", "/api/v1/automation/sync/key-envelopes/$deviceId/$collection?after_epoch=$afterEpoch", token = token)
    }

    fun restoreAutomationCollectionKeyFromEnvelope(
        token: String, ownerId: String, deviceId: String, collection: String,
        epoch: Long, identity: DesktopDeviceIdentityVault.Identity,
    ): ByteArray {
        require(epoch > 0)
        val response = automationKeyEnvelopes(token, deviceId, collection, epoch - 1)
        val item = response["items"]?.jsonArray?.firstOrNull { value ->
            value.jsonObject["epoch"]?.jsonPrimitive?.longOrNull == epoch
        }?.jsonObject ?: error("Collection key envelope is unavailable for this device")
        val sender = item["created_by_device_id"]?.jsonPrimitive?.content
            ?: error("Key envelope sender is missing")
        val envelope = item["envelope_b64"]?.jsonPrimitive?.content
            ?: error("Key envelope ciphertext is missing")
        return DesktopAutomationCrypto.decryptKeyEnvelope(
            envelope, ownerId, sender, deviceId, collection, epoch,
            identity.encryptionPrivateKey,
        )
    }

    fun createAutomationKeyRotationIntent(token: String, deviceId: String, collection: String, fromEpoch: Long): JsonObject {
        require(deviceId.isNotBlank() && fromEpoch >= 0)
        val body = buildJsonObject { put("device_id", deviceId); put("from_epoch", fromEpoch) }
        return request("POST", "/api/v1/automation/sync/key-rotation/$collection", body, token)
    }

    fun automationKeyRotationIntent(token: String, collection: String): JsonObject =
        request("GET", "/api/v1/automation/sync/key-rotation/$collection", token = token)

    fun automationKeyRotationStatus(token: String, collection: String, epoch: Long): JsonObject {
        require(epoch > 0)
        return request("GET", "/api/v1/automation/sync/key-rotation/$collection/$epoch", token = token)
    }

    fun createRecoveryBackupForLocalCollection(
        token: String, ownerId: String, deviceId: String, collection: String,
        epoch: Long, recoveryPassphrase: CharArray,
    ): JsonObject {
        require(ownerId.isNotBlank() && deviceId.isNotBlank() && epoch > 0)
        require(collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")))
        require(recoveryPassphrase.size >= 16)
        val keyStore = DesktopAutomationCollectionKeyStore.forOwner(ownerId)
        val vaultPassphrase = recoveryPassphrase.copyOf()
        var key: ByteArray? = null
        try {
            val loadedKey = keyStore.get(ownerId, collection, epoch, vaultPassphrase)
                ?: error("No local key exists for this collection and epoch")
            key = loadedKey
            return backupMergedAutomationCollectionKey(
                token, ownerId, deviceId, collection, epoch, loadedKey, recoveryPassphrase,
            )
        } finally {
            vaultPassphrase.fill(0.toChar())
            key?.fill(0)
            recoveryPassphrase.fill(0.toChar())
        }
    }

    private fun backupMergedAutomationCollectionKey(
        token: String, ownerId: String, deviceId: String, collection: String,
        epoch: Long, collectionKey: ByteArray, recoveryPassphrase: CharArray,
    ): JsonObject {
        val items = automationKeyRecoveryBackups(token)["items"]?.jsonArray
            ?: error("Recovery backup listing is incomplete")
        val latestVersion = items.firstOrNull()?.jsonObject?.get("backup_version")
            ?.jsonPrimitive?.longOrNull
        val previous = if (latestVersion != null) {
            restoreAutomationKeyRecoveryBackup(token, ownerId, latestVersion, recoveryPassphrase.copyOf())
        } else emptyList()
        val record = DesktopAutomationCrypto.CollectionKeyRecord(
            collection, epoch, java.util.Base64.getEncoder().encodeToString(collectionKey),
        )
        val merged = (previous.filterNot { it.collection == collection } + record).sortedBy { it.collection }
        val backup = DesktopAutomationCrypto.encryptRecoveryArchive(ownerId, merged, recoveryPassphrase)
        return storeAutomationKeyRecoveryBackup(token, deviceId, backup)
    }

    fun storeAutomationKeyRecoveryBackup(
        token: String, deviceId: String, backup: DesktopAutomationCrypto.RecoveryBackup,
    ): JsonObject {
        val body = buildJsonObject {
            put("device_id", deviceId); put("kdf_id", "argon2id-v1")
            put("salt_b64", backup.saltBase64); put("nonce_b64", backup.nonceBase64)
            put("ciphertext_b64", backup.ciphertextBase64); put("ciphertext_sha256", backup.sha256)
        }
        return request("PUT", "/api/v1/automation/sync/recovery-backup", body, token)
    }

    fun automationKeyRecoveryBackups(token: String): JsonObject =
        request("GET", "/api/v1/automation/sync/recovery-backups", token = token)

    fun automationKeyRecoveryBackup(token: String, version: Long): JsonObject {
        require(version > 0)
        return request("GET", "/api/v1/automation/sync/recovery-backups/$version", token = token)
    }

    fun restoreAutomationKeyRecoveryBackup(
        token: String, ownerId: String, backupVersion: Long, recoveryPassphrase: CharArray,
    ): List<DesktopAutomationCrypto.CollectionKeyRecord> {
        val backup = automationKeyRecoveryBackup(token, backupVersion)
        fun field(name: String) = backup[name]?.jsonPrimitive?.content
            ?: error("Recovery backup response is incomplete")
        return try {
            DesktopAutomationCrypto.decryptRecoveryArchive(
                ownerId, recoveryPassphrase,
                field("salt_b64"), field("nonce_b64"),
                field("ciphertext_b64"), field("ciphertext_sha256"),
            )
        } finally { recoveryPassphrase.fill(0.toChar()) }
    }

    fun syncEncryptedAutomationCollection(
        token: String, deviceId: String, ownerId: String, collection: String,
        baseVersion: Long, epoch: Long, collectionKey: ByteArray, plaintext: ByteArray,
    ): JsonObject {
        val encrypted = DesktopAutomationCrypto.encryptSyncPayload(
            plaintext, collectionKey, ownerId, collection, epoch,
        )
        val body = buildJsonObject {
            put("device_id", deviceId); put("collection", collection)
            put("base_version", baseVersion); put("encryption_epoch", epoch)
            put("ciphertext_b64", encrypted.ciphertextBase64); put("ciphertext_sha256", encrypted.sha256)
        }
        return request("PUT", "/api/v1/automation/sync", body, token)
    }

    fun syncAutomationCollectionFromLocalVault(
        token: String, ownerId: String, deviceId: String, collection: String,
        baseVersion: Long, epoch: Long, plaintext: ByteArray,
        keyStore: DesktopAutomationCollectionKeyStore, recoveryPassphrase: CharArray,
    ): JsonObject {
        var key: ByteArray? = null
        try {
            val loadedKey = keyStore.get(ownerId, collection, epoch, recoveryPassphrase)
                ?: error("No local key exists for this collection epoch")
            key = loadedKey
            return syncEncryptedAutomationCollection(
                token, deviceId, ownerId, collection, baseVersion, epoch, loadedKey, plaintext,
            )
        } finally {
            key?.fill(0); plaintext.fill(0); recoveryPassphrase.fill(0.toChar())
        }
    }

    fun decryptAutomationCollectionFromLocalVault(
        token: String, ownerId: String, deviceId: String, collection: String,
        keyStore: DesktopAutomationCollectionKeyStore, recoveryPassphrase: CharArray,
    ): AutomationSyncConflictSnapshot {
        var key: ByteArray? = null
        try {
            val remote = readEncryptedAutomationCollection(token, deviceId, collection)
            val version = remote["version"]?.jsonPrimitive?.longOrNull
                ?: error("Remote sync version is missing")
            val epoch = remote["encryption_epoch"]?.jsonPrimitive?.longOrNull
                ?: error("Remote sync epoch is missing")
            val ciphertext = remote["ciphertext_b64"]?.jsonPrimitive?.content
                ?: error("Remote encrypted collection is unavailable")
            val digest = remote["ciphertext_sha256"]?.jsonPrimitive?.content
                ?: error("Remote ciphertext digest is missing")
            val loadedKey = keyStore.get(ownerId, collection, epoch, recoveryPassphrase)
                ?: error("No local key exists for the remote collection epoch")
            key = loadedKey
            val plaintext = DesktopAutomationCrypto.decryptSyncPayload(
                ciphertext, digest, loadedKey, ownerId, collection, epoch,
            )
            return AutomationSyncConflictSnapshot(version, epoch, plaintext)
        } finally {
            key?.fill(0); recoveryPassphrase.fill(0.toChar())
        }
    }

    data class AutomationSyncConflictSnapshot(
        val version: Long, val encryptionEpoch: Long, val plaintext: ByteArray,
    )

    fun loadAutomationSyncConflictForReview(
        token: String, ownerId: String, deviceId: String, collection: String,
        collectionKey: ByteArray,
    ): AutomationSyncConflictSnapshot {
        val remote = readEncryptedAutomationCollection(token, deviceId, collection)
        val version = remote["version"]?.jsonPrimitive?.longOrNull
            ?: error("Remote sync version is missing")
        val epoch = remote["encryption_epoch"]?.jsonPrimitive?.longOrNull
            ?: error("Remote sync epoch is missing")
        val ciphertext = remote["ciphertext_b64"]?.jsonPrimitive?.content
            ?: error("Remote encrypted collection is unavailable")
        val digest = remote["ciphertext_sha256"]?.jsonPrimitive?.content
            ?: error("Remote ciphertext digest is missing")
        val plaintext = DesktopAutomationCrypto.decryptSyncPayload(
            ciphertext, digest, collectionKey, ownerId, collection, epoch,
        )
        return AutomationSyncConflictSnapshot(version, epoch, plaintext)
    }

    fun readEncryptedAutomationCollection(token: String, deviceId: String, collection: String): JsonObject =
        request("GET", "/api/v1/automation/sync/$deviceId/$collection", token = token)

    fun ownedDevices(token: String): List<JsonObject> =
        requestArray("GET", "/api/v1/devices", token).map { it.jsonObject }

    fun revokeOwnedDevice(token: String, deviceId: String): JsonObject {
        require(deviceId.matches(Regex("[0-9a-fA-F-]{36}")))
        return request("DELETE", "/api/v1/devices/$deviceId", token = token)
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

    fun automationWorkflows(token: String): List<JsonObject> =
        request("GET", "/api/v1/automation/workflows", token = token)["items"]
            ?.jsonArray?.map { it.jsonObject }.orEmpty()

    fun automationRuns(token: String, status: String? = null): List<JsonObject> {
        require(status == null || status in setOf("pending_review", "accepted", "rejected", "cancelled"))
        val suffix = status?.let { "?status=$it" } ?: ""
        return request("GET", "/api/v1/automation/runs$suffix", token = token)["items"]
            ?.jsonArray?.map { it.jsonObject }.orEmpty()
    }

    fun createAutomationGraphWorkflow(
        token: String, name: String, description: String, intervalSeconds: Long,
        toolId: String, arguments: JsonObject,
    ): JsonObject {
        require(name.isNotBlank() && name.length <= 120)
        require(description.length <= 1000)
        require(intervalSeconds in 60L..2_592_000L)
        require(toolId.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")))
        val graph = buildJsonObject {
            put("version", 1)
            put("nodes", buildJsonArray {
                add(buildJsonObject {
                    put("id", "step1")
                    put("tool_id", toolId)
                    put("arguments", arguments)
                    put("depends_on", buildJsonArray { })
                })
            })
        }
        val body = buildJsonObject {
            put("name", name.trim())
            put("description", description)
            put("trigger_type", "interval")
            put("trigger", buildJsonObject { put("interval_seconds", intervalSeconds) })
            put("graph", graph)
        }
        return request("POST", "/api/v1/automation/graphs/workflows", body, token)
    }

    fun activateAutomationWorkflow(token: String, workflowId: String): JsonObject =
        request("POST", "/api/v1/automation/workflows/$workflowId/activate",
            buildJsonObject { put("confirmed", true) }, token)

    fun pauseAutomationWorkflow(token: String, workflowId: String): JsonObject =
        request("POST", "/api/v1/automation/workflows/$workflowId/pause", token = token)

    fun archiveAutomationWorkflow(token: String, workflowId: String): JsonObject =
        request("POST", "/api/v1/automation/workflows/$workflowId/archive", token = token)

    fun reviewAutomationRun(token: String, runId: String, decision: String): JsonObject {
        require(decision in setOf("accept", "reject"))
        return request("POST", "/api/v1/automation/runs/$runId/review",
            buildJsonObject { put("decision", decision); put("reason", "") }, token)
    }

    fun executeAutomationStep(token: String, runId: String, nodeId: String): JsonObject =
        request("POST", "/api/v1/automation/runs/$runId/steps/$nodeId/execute", token = token)

    fun refreshAutomationRun(token: String, runId: String): JsonObject =
        request("POST", "/api/v1/automation/runs/$runId/refresh", token = token)

    fun prepareAutomationRun(token: String, runId: String): JsonObject =
        request("POST", "/api/v1/automation/runs/$runId/prepare", token = token)

    fun automationRunSteps(token: String, runId: String): JsonObject =
        request("GET", "/api/v1/automation/runs/$runId/steps", token = token)

    fun requestAutomationStepAuthorization(token: String, runId: String, nodeId: String): JsonObject =
        request("POST", "/api/v1/automation/runs/$runId/steps/$nodeId/authorization-request", token = token)

    fun automationAgentProposals(token: String, status: String? = "pending_owner_review"): List<JsonObject> {
        require(status == null || status in setOf("pending_owner_review", "approved", "rejected"))
        val suffix = status?.let { "?status=$it" } ?: ""
        return request("GET", "/api/v1/automation/agent-proposals$suffix", token = token)["items"]
            ?.jsonArray?.map { it.jsonObject }.orEmpty()
    }

    fun createCoordinatorAutomationProposal(
        token: String, planId: String, name: String, description: String,
        intervalSeconds: Long, toolId: String, arguments: JsonObject,
    ): JsonObject {
        require(planId.isNotBlank() && name.isNotBlank() && name.length <= 120)
        require(description.length <= 1000 && intervalSeconds in 60L..2_592_000L)
        require(toolId.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")))
        val graph = buildJsonObject {
            put("version", 1)
            put("nodes", buildJsonArray {
                add(buildJsonObject {
                    put("id", "step1")
                    put("tool_id", toolId)
                    put("arguments", arguments)
                    put("depends_on", buildJsonArray { })
                })
            })
        }
        val body = buildJsonObject {
            put("plan_id", planId)
            put("name", name.trim())
            put("description", description)
            put("trigger_type", "interval")
            put("trigger", buildJsonObject { put("interval_seconds", intervalSeconds) })
            put("graph", graph)
        }
        return request("POST", "/api/v1/automation/agent-proposals/from-coordination/$planId", body, token)
    }

    fun reviewAutomationAgentProposal(
        token: String, proposalId: String, decision: String,
    ): JsonObject {
        require(proposalId.isNotBlank() && decision in setOf("approve", "reject"))
        return request(
            "POST", "/api/v1/automation/agent-proposals/$proposalId/review",
            buildJsonObject { put("decision", decision); put("confirmed", true) }, token,
        )
    }

    fun createDeviceAutomationTriggerConsent(
        token: String, deviceId: String, workflowId: String, scope: String,
    ): JsonObject {
        require(deviceId.matches(Regex("[0-9a-fA-F-]{36}")) && workflowId.isNotBlank())
        require(scope.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")))
        val body = buildJsonObject {
            put("source_type", "device")
            put("source_id", deviceId)
            put("scopes", buildJsonArray { add(JsonPrimitive(scope)) })
            put("consent_version", "1")
            put("workflow_id", workflowId)
        }
        return request("POST", "/api/v1/automation/trigger-consents", body, token)
    }

    fun submitSignedDeviceAutomationTriggerEvent(
        token: String, ownerId: String, deviceId: String, consentId: String,
        scope: String, identity: DesktopDeviceIdentityVault.Identity, provenance: JsonObject,
    ): JsonObject {
        val eventId = java.util.UUID.randomUUID().toString()
        val issuedAt = java.time.OffsetDateTime.now(java.time.ZoneOffset.UTC).format(
            java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSSxxx"),
        )
        val payload = buildJsonObject {
            put("version", 1)
            put("owner_id", ownerId)
            put("consent_id", consentId)
            put("device_id", deviceId)
            put("scope", scope)
            put("source_event_id", eventId)
            put("issued_at", issuedAt)
            put("provenance", provenance)
        }
        val signature = identity.sign(canonicalJson(payload).toByteArray(Charsets.UTF_8))
        val signatureB64 = java.util.Base64.getEncoder().encodeToString(signature)
        signature.fill(0)
        val body = buildJsonObject {
            put("consent_id", consentId)
            put("scope", scope)
            put("source_event_id", eventId)
            put("provenance", provenance)
            put("signed_event", buildJsonObject {
                put("device_id", deviceId)
                put("issued_at", issuedAt)
                put("nonce", eventId)
                put("signature_b64", signatureB64)
            })
        }
        return request("POST", "/api/v1/automation/trigger-events", body, token)
    }

    private fun canonicalJson(element: JsonElement): String = when (element) {
        is JsonObject -> element.keys.sorted().joinToString(prefix = "{", postfix = "}") { key ->
            "${json.encodeToString(JsonPrimitive.serializer(), JsonPrimitive(key))}:${canonicalJson(element.getValue(key))}"
        }
        is JsonArray -> element.joinToString(prefix = "[", postfix = "]") { canonicalJson(it) }
        is JsonPrimitive -> if (element.isString) json.encodeToString(JsonPrimitive.serializer(), element) else element.content
        else -> "null"
    }

    fun automationTriggerConsents(token: String, status: String? = "active"): List<JsonObject> {
        require(status == null || status in setOf("active", "revoked"))
        val suffix = status?.let { "?status=$it" } ?: ""
        return request("GET", "/api/v1/automation/trigger-consents$suffix", token = token)["items"]
            ?.jsonArray?.map { it.jsonObject }.orEmpty()
    }

    fun revokeAutomationTriggerConsent(token: String, consentId: String): JsonObject {
        require(consentId.isNotBlank())
        return request("POST", "/api/v1/automation/trigger-consents/$consentId/revoke", token = token)
    }

    fun logout(token: String) {
        request("POST", "/api/v1/auth/logout", token = token)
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
            "PUT" -> builder.PUT(HttpRequest.BodyPublishers.ofString(body?.let { json.encodeToString(it) } ?: "{}"))
            "DELETE" -> if (body == null) builder.DELETE()
                else builder.method("DELETE", HttpRequest.BodyPublishers.ofString(json.encodeToString(body)))
            else -> error("Unsupported HTTP method")
        }
        val response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString())
        if (response.statusCode() !in 200..299) {
            if (response.statusCode() == 401) throw SessionExpiredException()
            val safeMessage = runCatching {
                json.parseToJsonElement(response.body()).jsonObject["detail"]?.jsonPrimitive?.content
            }.getOrNull()?.take(300) ?: "Request failed (HTTP ${response.statusCode()})"
            throw ApiException(safeMessage)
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

class SessionExpiredException : IllegalStateException("Session expired. Sign in again.")
class ApiException(message: String) : IllegalStateException(message)
