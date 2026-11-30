package com.aibrain.ui

import android.Manifest
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.aibrain.data.AGLIEngineProfile
import com.aibrain.data.AIBrainRepository
import com.aibrain.data.LiveTranslationCreateRequest
import com.aibrain.data.LiveTranslationTransport
import com.aibrain.data.VoiceProviderCapability
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
fun LiveTranslationScreen(
    repository: AIBrainRepository,
    onUnauthorized: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    var engines by remember { mutableStateOf(emptyList<AGLIEngineProfile>()) }
    var providers by remember { mutableStateOf(emptyList<VoiceProviderCapability>()) }
    var selectedEngine by remember { mutableStateOf("") }
    var selectedProvider by remember { mutableStateOf("") }
    var engineMenu by remember { mutableStateOf(false) }
    var providerMenu by remember { mutableStateOf(false) }
    var sourceLanguage by remember { mutableStateOf("en") }
    var targetLanguage by remember { mutableStateOf("fr") }
    var sessionId by remember { mutableStateOf("") }
    var invitationToken by remember { mutableStateOf("") }
    var joinedSession by remember { mutableStateOf(false) }
    var sessionOwner by remember { mutableStateOf(false) }
    var audioConsent by remember { mutableStateOf(false) }
    var cloudConsent by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("Loading AGLI capabilities…") }
    var callBridgeStatus by remember { mutableStateOf("Checking approved call-audio integrations…") }
    var translatedText by remember { mutableStateOf("") }
    var transport by remember { mutableStateOf<LiveTranslationTransport?>(null) }
    var connected by remember { mutableStateOf(false) }
    var speaking by remember { mutableStateOf(false) }

    val compatibleProviders = providers.filter {
        it.speech_to_text && it.text_to_speech &&
            "pcm_s16le_16000_mono" in it.supported_audio_formats &&
            "pcm_s16le_24000_mono" in it.supported_output_audio_formats
    }
    val selectedProfile = engines.firstOrNull { it.engine_id == selectedEngine }
    val cloudEngine = selectedProfile?.execution_location == "cloud"
    val selectedVoiceProfile = compatibleProviders.firstOrNull { it.provider_id == selectedProvider }
    val requiresCloudProcessing = cloudEngine || (selectedVoiceProfile != null && !selectedVoiceProfile.local_processing)

    LaunchedEffect(Unit) {
        try {
            engines = repository.agliEngines().filter {
                it.capability == "text_translation" && it.state in setOf("available", "verified")
            }
            val discoveredProviders = repository.voiceProviders()
            val callBridges = repository.agliCallBridges()
            callBridgeStatus = if (callBridges.isEmpty()) {
                "Phone-call audio: no approved SIM/PSTN or VoIP bridge is configured. This screen translates microphone-based conversations only."
            } else {
                "Approved call-audio bridges: " + callBridges.joinToString { it["bridge_id"]?.toString() ?: "registered" }
            }
            providers = discoveredProviders
            selectedEngine = engines.firstOrNull { it.execution_location == "local" }?.engine_id
                ?: engines.firstOrNull()?.engine_id.orEmpty()
            selectedProvider = discoveredProviders.firstOrNull {
                it.speech_to_text && it.text_to_speech &&
                    "pcm_s16le_16000_mono" in it.supported_audio_formats &&
                    "pcm_s16le_24000_mono" in it.supported_output_audio_formats
            }?.provider_id.orEmpty()
            status = if (engines.isEmpty() || compatibleProviders.isEmpty()) {
                "A trusted translation engine and a speech provider supporting input and output are required"
            } else {
                "Ready to create or join a two-person translation session"
            }
        } catch (error: Exception) {
            if (error is CancellationException) throw error
            if (repository.handleUnauthorizedIfNeeded(error)) onUnauthorized()
            status = "AGLI capabilities could not be loaded"
        }
    }

    DisposableEffect(transport) {
        onDispose {
            transport?.disconnect()
        }
    }

    fun connectTransport() {
        val token = repository.sessionStore.token()
        val client = repository.voiceHttpClient
        if (token.isNullOrBlank() || client == null || repository.voiceBaseUrl.isBlank()) {
            status = "Authenticated live transport is unavailable"
            return
        }
        val active = LiveTranslationTransport(
            client = client,
            baseUrl = repository.voiceBaseUrl,
            token = token,
            sessionId = sessionId,
            onStatus = { message ->
                mainHandler.post {
                    status = message
                    connected = message.startsWith("Connected")
                    if (!connected) speaking = false
                }
            },
            onTranslation = { message ->
                mainHandler.post { translatedText = message }
            },
            onError = { message ->
                mainHandler.post {
                    connected = false
                    speaking = false
                    transport = null
                    status = "Live translation unavailable"
                    translatedText = message
                }
            },
        )
        transport = active
        connected = false
        status = "Connecting to the other participant…"
        active.connect()
    }

    val microphonePermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            runCatching { transport?.startUtterance() }
                .onSuccess {
                    speaking = true
                    status = "Listening — press Stop speaking when finished"
                }
                .onFailure { status = it.message ?: "Microphone could not start" }
        } else {
            status = "Microphone permission was denied; no audio was captured"
        }
    }

    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("AGLI live communication translation")
        Text("Two participants can speak in their own language and receive translated speech. Each participant must consent separately. Audio and transcripts are not retained by the AGLI session by default.")
        Text(callBridgeStatus)

        OutlinedTextField(
            value = sourceLanguage,
            onValueChange = { sourceLanguage = it.take(35) },
            label = { Text("Your language (BCP 47)") },
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = targetLanguage,
            onValueChange = { targetLanguage = it.take(35) },
            label = { Text("Other participant's language (BCP 47)") },
            modifier = Modifier.fillMaxWidth(),
        )

        Row {
            TextButton(onClick = { engineMenu = true }) {
                Text(if (selectedEngine.isBlank()) "Choose translation engine" else selectedEngine)
            }
            DropdownMenu(expanded = engineMenu, onDismissRequest = { engineMenu = false }) {
                engines.forEach { engine ->
                    DropdownMenuItem(
                        text = { Text("${engine.engine_id} · ${engine.execution_location}") },
                        onClick = {
                            selectedEngine = engine.engine_id
                            engineMenu = false
                        },
                    )
                }
            }
        }
        Row {
            TextButton(onClick = { providerMenu = true }) {
                Text(if (selectedProvider.isBlank()) "Choose speech provider" else selectedProvider)
            }
            DropdownMenu(expanded = providerMenu, onDismissRequest = { providerMenu = false }) {
                compatibleProviders.forEach { provider ->
                    DropdownMenuItem(
                        text = { Text(provider.provider_id) },
                        onClick = {
                            selectedProvider = provider.provider_id
                            providerMenu = false
                        },
                    )
                }
            }
        }

        if (requiresCloudProcessing) {
            Text("Warning: at least one selected speech or translation stage uses a cloud provider. Only proceed with content you explicitly classify as public.")
        }
        Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Checkbox(checked = audioConsent, onCheckedChange = { audioConsent = it })
            Text("I explicitly consent to microphone audio processing for this session")
        }
        Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Checkbox(checked = cloudConsent, onCheckedChange = { cloudConsent = it })
            Text("I explicitly consent to cloud processing if this session requires it")
        }

        Button(
            enabled = sessionId.isBlank() && audioConsent &&
                selectedEngine.isNotBlank() && selectedProvider.isNotBlank() &&
                (!requiresCloudProcessing || cloudConsent) && sourceLanguage.isNotBlank() &&
                targetLanguage.isNotBlank() && sourceLanguage != targetLanguage,
            onClick = {
                scope.launch {
                    try {
                        status = "Creating secure translation session…"
                        val response = repository.createLiveTranslation(
                            LiveTranslationCreateRequest(
                                source_language = sourceLanguage,
                                target_language = targetLanguage,
                                translation_engine_id = selectedEngine,
                                source_speech_provider_id = selectedProvider,
                                target_speech_provider_id = selectedProvider,
                                source_synthesis_provider_id = selectedProvider,
                                target_synthesis_provider_id = selectedProvider,
                                explicit_audio_consent = true,
                                data_classification = if (requiresCloudProcessing) "public" else "confidential",
                                processing_preference = if (requiresCloudProcessing) "cloud_allowed" else "local_only",
                                explicit_cloud_processing_consent = cloudConsent && requiresCloudProcessing,
                            ),
                        )
                        sessionId = response.session.session_id
                        invitationToken = response.invitation_token
                        sessionOwner = true
                        joinedSession = true
                        status = "Session created. Share the session ID and one-time invitation token, then connect after the other participant joins."
                    } catch (error: Exception) {
                        if (error is CancellationException) throw error
                        if (repository.handleUnauthorizedIfNeeded(error)) onUnauthorized()
                        status = "Could not create live translation session"
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Create session") }

        OutlinedTextField(
            value = sessionId,
            onValueChange = { sessionId = it.take(64) },
            label = { Text("Session ID (for joining)") },
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = invitationToken,
            onValueChange = { invitationToken = it.take(128) },
            label = { Text("One-time invitation token") },
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            enabled = !joinedSession && sessionId.isNotBlank() &&
                invitationToken.length >= 32 && audioConsent,
            onClick = {
                scope.launch {
                    try {
                        status = "Joining live translation session…"
                        repository.joinLiveTranslation(
                            sessionId,
                            invitationToken,
                            explicitAudioConsent = true,
                            explicitCloudProcessingConsent = cloudConsent,
                        )
                        invitationToken = ""
                        sessionOwner = false
                        joinedSession = true
                        connectTransport()
                    } catch (error: Exception) {
                        if (error is CancellationException) throw error
                        if (repository.handleUnauthorizedIfNeeded(error)) onUnauthorized()
                        status = "Could not join live translation session"
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Join session") }

        if (invitationToken.isNotBlank() && sessionOwner) {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(12.dp)) {
                    Text("Share this one-time invitation securely")
                    Text("Session ID: $sessionId")
                    Text("Invitation: $invitationToken")
                }
            }
        }

        Button(
            enabled = sessionId.isNotBlank() && transport == null && joinedSession,
            onClick = { connectTransport() },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Connect to participant") }

        Button(
            enabled = connected && !speaking,
            onClick = {
                if (ContextCompat.checkSelfPermission(
                        context, Manifest.permission.RECORD_AUDIO,
                    ) == PackageManager.PERMISSION_GRANTED
                ) {
                    runCatching { transport?.startUtterance() }
                        .onSuccess {
                            speaking = true
                            status = "Listening — press Stop speaking when finished"
                        }
                        .onFailure { status = it.message ?: "Microphone could not start" }
                } else {
                    microphonePermission.launch(Manifest.permission.RECORD_AUDIO)
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Start speaking") }

        Button(
            enabled = speaking,
            onClick = {
                runCatching { transport?.stopUtterance() }
                    .onSuccess {
                        speaking = false
                        status = "Translating your utterance…"
                    }
                    .onFailure { status = it.message ?: "Could not finish utterance" }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Stop speaking") }

        Button(
            enabled = sessionId.isNotBlank(),
            onClick = {
                transport?.disconnect()
                transport = null
                connected = false
                speaking = false
                val id = sessionId
                sessionId = ""
                invitationToken = ""
                joinedSession = false
                scope.launch {
                    try {
                        repository.leaveLiveTranslation(id)
                        status = "Session ended and participant consent revoked"
                    } catch (error: Exception) {
                        if (error is CancellationException) throw error
                        status = "Disconnected locally; server-side consent revocation could not be confirmed"
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("End / disconnect") }

        Text("Status: $status")
        if (translatedText.isNotBlank()) {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(12.dp)) {
                    Text("Latest translated speech")
                    Text(translatedText)
                }
            }
        }
    }
}
