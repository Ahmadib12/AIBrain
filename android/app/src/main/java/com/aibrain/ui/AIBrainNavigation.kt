package com.aibrain.ui

import android.Manifest
import android.os.Handler
import android.os.Looper
import android.app.Activity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import android.content.pm.PackageManager
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import com.aibrain.data.AIBrainRepository
import com.aibrain.data.AgentRole
import com.aibrain.data.CoordinationPlan
import com.aibrain.data.DigitalTwinRecord
import com.aibrain.data.MemoryCandidate
import com.aibrain.data.MemoryHistoryEntry
import com.aibrain.data.MemoryRecord
import com.aibrain.data.MemorySyncChange
import com.aibrain.data.PasskeyAuthenticator
import com.aibrain.data.ProviderCatalogEntry
import com.aibrain.data.VoiceProviderCapability
import com.aibrain.data.VoiceTransport
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

@Composable
fun AIBrainNavigation(
    repository: AIBrainRepository,
    passkeyAuthenticator: PasskeyAuthenticator? = null,
) {
    val nav = rememberNavController()
    val scope = rememberCoroutineScope()
    val backStackEntry by nav.currentBackStackEntryAsState()
    val currentRoute = backStackEntry?.destination?.route
    var loggedIn by remember { mutableStateOf(repository.sessionStore.token() != null) }
    var loginNotice by remember { mutableStateOf<String?>(null) }
    var logoutNotice by remember { mutableStateOf<String?>(null) }
    val passkeySignIn: (suspend (String, Activity) -> Unit)? =
        passkeyAuthenticator?.let { authenticator ->
            { email, activity ->
                authenticator.authenticate(activity, email)
                loggedIn = true
                nav.navigate("conversation") {
                    popUpTo("login") { inclusive = true }
                }
            }
        }

    fun navigateToLogin() {
        loggedIn = false
        nav.navigate("login") {
            popUpTo(0) { inclusive = true }
            launchSingleTop = true
        }
    }

    LaunchedEffect(loggedIn, currentRoute) {
        if (loggedIn && currentRoute == "login") {
            nav.navigate("conversation") {
                popUpTo("login") { inclusive = true }
                launchSingleTop = true
            }
        } else if (!loggedIn && currentRoute != null && currentRoute != "login") {
            nav.navigate("login") {
                popUpTo(0) { inclusive = true }
                launchSingleTop = true
            }
        }
    }

    Column(modifier = Modifier.fillMaxSize()) {
        NavHost(
            navController = nav,
            startDestination = if (loggedIn) "conversation" else "login",
            modifier = Modifier.weight(1f),
        ) {
            composable("login") {
                LoginScreen(
                    notice = loginNotice,
                    onPasskey = passkeySignIn,
                    onLogin = { email, password ->
                        repository.login(email, password)
                        loginNotice = null
                        loggedIn = true
                        nav.navigate("conversation") {
                            popUpTo("login") { inclusive = true }
                        }
                    },
                    onRegister = { email, password, displayName ->
                        repository.registerAndLogin(email, password, displayName)
                        loginNotice = null
                        loggedIn = true
                        nav.navigate("conversation") {
                            popUpTo("login") { inclusive = true }
                        }
                    },
                )
            }
            composable("conversation") {
                ConversationScreen(
                    repository = repository,
                    notice = logoutNotice,
                    onUnauthorized = ::navigateToLogin,
                    onLogout = {
                        scope.launch {
                            var remoteFailure = false
                            try {
                                repository.logout()
                            } catch (error: Exception) {
                                if (error is CancellationException) throw error
                                if (repository.sessionStore.token() == null) {
                                    remoteFailure = true
                                } else {
                                    logoutNotice =
                                        "Local session could not be cleared; you are still signed in."
                                }
                            } finally {
                                if (repository.sessionStore.token() == null) {
                                    loginNotice = if (remoteFailure) {
                                        "Local data was cleared, but the server could not confirm logout"
                                    } else {
                                        null
                                    }
                                    logoutNotice = null
                                    navigateToLogin()
                                }
                            }
                        }
                    },
                )
            }
            composable("automation") {
                AutomationScreen(repository, ::navigateToLogin)
            }
            composable("agents") {
                AgentsScreen(repository, ::navigateToLogin)
            }
            composable("memory") {
                MemoryScreen(repository, ::navigateToLogin)
            }
            composable("account") {
                AccountScreen(repository, passkeyAuthenticator, ::navigateToLogin)
            }
            composable("translate") {
                LiveTranslationScreen(repository, ::navigateToLogin)
            }
        }
        if (loggedIn) {
            NavigationBar {
                listOf("conversation", "translate", "automation", "agents", "memory", "account").forEach { route ->
                    NavigationBarItem(
                        selected = currentRoute == route,
                        onClick = {
                            if (currentRoute != route) nav.navigate(route) {
                                launchSingleTop = true
                            }
                        },
                        label = { Text(route.replaceFirstChar { it.uppercase() }) },
                        icon = {},
                    )
                }
            }
        }
    }
}

@Composable
private fun LoginScreen(
    notice: String?,
    onPasskey: (suspend (String, Activity) -> Unit)?,
    onLogin: suspend (String, String) -> Unit,
    onRegister: suspend (String, String, String?) -> Unit,
) {
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var displayName by remember { mutableStateOf("") }
    var creatingAccount by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var submitting by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    Column(modifier = Modifier.fillMaxSize().padding(24.dp)) {
        Text("Sign in to AIBrain")
        notice?.let { Text(it) }
        OutlinedTextField(
            value = email,
            onValueChange = { email = it },
            label = { Text("Email") },
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = password,
            onValueChange = { password = it.take(128) },
            label = { Text("Password") },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier.fillMaxWidth(),
        )
        if (creatingAccount) {
            OutlinedTextField(
                value = displayName,
                onValueChange = { displayName = it.take(150) },
                label = { Text("Display name (optional)") },
                modifier = Modifier.fillMaxWidth(),
            )
        }
        Button(
            enabled = !submitting && email.isNotBlank() && (if (creatingAccount) password.length >= 8 else password.isNotEmpty()),
            onClick = {
                submitting = true
                scope.launch {
                    try {
                        if (creatingAccount) {
                            onRegister(email, password, displayName.takeIf { it.isNotBlank() })
                        } else {
                            onLogin(email, password)
                        }
                        error = null
                    } catch (failure: Exception) {
                        if (failure is CancellationException) throw failure
                        error = if (creatingAccount) {
                            "Account creation failed. Check your details and connection."
                        } else {
                            "Sign-in failed. Check your credentials and connection."
                        }
                    } finally {
                        submitting = false
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                when {
                    submitting && creatingAccount -> "Creating account..."
                    submitting -> "Signing in..."
                    creatingAccount -> "Create account"
                    else -> "Sign in"
                },
            )
        }
        TextButton(
            enabled = !submitting,
            onClick = {
                creatingAccount = !creatingAccount
                error = null
            },
        ) {
            Text(if (creatingAccount) "Already have an account? Sign in" else "New to AIBrain? Create account")
        }
        if (!creatingAccount) onPasskey?.let { authenticate ->
            Button(
                enabled = !submitting && email.isNotBlank(),
                onClick = {
                    val activity = context as? Activity
                    if (activity == null) {
                        error = "Passkey sign-in is unavailable in this context"
                    } else {
                        submitting = true
                        scope.launch {
                            try {
                                authenticate(email, activity)
                                error = null
                            } catch (failure: Exception) {
                                if (failure is CancellationException) throw failure
                                error = "Passkey sign-in failed or was cancelled"
                            } finally {
                                submitting = false
                            }
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(if (submitting) "Waiting for passkey..." else "Sign in with passkey")
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun ConversationScreen(
    repository: AIBrainRepository,
    notice: String?,
    onUnauthorized: () -> Unit,
    onLogout: () -> Unit,
) {
    var message by remember { mutableStateOf(repository.sessionStore.draft()) }
    var responseText by remember { mutableStateOf("") }
    var lastResponseText by remember { mutableStateOf("") }
    val history by repository.conversationHistoryState.collectAsState()
    var providerCatalog by remember { mutableStateOf(listOf<ProviderCatalogEntry>()) }
    var selectedProviderId by remember { mutableStateOf<String?>(null) }
    var selectedModelId by remember { mutableStateOf<String?>(null) }
    var providerMenuExpanded by remember { mutableStateOf(false) }
    var modelMenuExpanded by remember { mutableStateOf(false) }
    var responseProvider by remember { mutableStateOf<String?>(null) }
    var responseModel by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var sending by remember { mutableStateOf(false) }
    var streamJob by remember { mutableStateOf<Job?>(null) }
    val online by repository.online.collectAsState()
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    val lifecycleOwner = LocalLifecycleOwner.current
    val voice = remember(context) { VoiceController(context) }
    var listening by remember { mutableStateOf(false) }
    var voiceStatus by remember { mutableStateOf("Voice not started") }
    var voiceProviders by remember { mutableStateOf(emptyList<VoiceProviderCapability>()) }
    var selectedVoiceProviderId by remember { mutableStateOf<String?>(null) }
    var voiceProviderMenuExpanded by remember { mutableStateOf(false) }
    var showVoiceConsent by remember { mutableStateOf(false) }
    var voiceTransport by remember { mutableStateOf<VoiceTransport?>(null) }
    val currentVoiceTransport by rememberUpdatedState(voiceTransport)
    val currentStreamJob by rememberUpdatedState(streamJob)

    fun startVoiceTransport() {
        val providerId = selectedVoiceProviderId
        if (providerId == null) {
            error = "Select an available speech provider before using voice"
            return
        }
        val httpClient = repository.voiceHttpClient
        if (httpClient == null || repository.voiceBaseUrl.isBlank()) {
            error = "Authenticated voice transport is not configured"
            return
        }
        val token = repository.sessionStore.token()
        if (token.isNullOrBlank()) {
            onUnauthorized()
            return
        }
        val transport = VoiceTransport(
            client = httpClient,
            baseUrl = repository.voiceBaseUrl,
            token = token,
            speechProviderId = providerId,
            speechOutputProviderId = voiceProviders.firstOrNull {
                it.provider_id == providerId &&
                    it.text_to_speech &&
                    "pcm_s16le_24000_mono" in it.supported_output_audio_formats
            }?.provider_id,
            onStatus = { status ->
                mainHandler.post {
                    voiceStatus = status
                    listening = status.startsWith("Listening")
                }
            },
            onTranscript = { transcript ->
                mainHandler.post {
                    repository.appendConversationTurn("user", transcript)
                    message = ""
                }
            },
            onResponse = { response ->
                mainHandler.post {
                    if (response.isNotBlank()) {
                        repository.appendConversationTurn("assistant", response)
                        lastResponseText = response
                    }
                }
            },
            onError = { message ->
                mainHandler.post {
                    error = message
                    listening = false
                    voiceTransport = null
                }
            },
            onComplete = {
                mainHandler.post {
                    listening = false
                    voiceTransport = null
                }
            },
        )
        voiceTransport = transport
        scope.launch(Dispatchers.IO) { transport.start() }
    }

    val microphonePermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) startVoiceTransport()
        else error = "Microphone permission was denied"
    }

    LaunchedEffect(repository) {
        try {
            providerCatalog = repository.providerCatalog().providers
            voiceProviders = repository.voiceProviders().filter {
                it.speech_to_text &&
                    it.streaming_input &&
                    "pcm_s16le_16000_mono" in it.supported_audio_formats
            }
            selectedVoiceProviderId = voiceProviders.singleOrNull()?.provider_id
        } catch (failure: Exception) {
            if (failure is CancellationException) throw failure
            if (repository.handleUnauthorizedIfNeeded(failure)) {
                onUnauthorized()
            } else {
                error = "Provider discovery unavailable"
            }
        }
    }

    voice.onError = { error = it }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) {
                currentVoiceTransport?.cancel()
                voice.stopSpeaking()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            currentStreamJob?.cancel()
            currentVoiceTransport?.cancel()
            voice.release()
        }
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Text(if (online) "Online" else "Offline")
        Text("Chat")
        notice?.let { Text(it) }
        Row(modifier = Modifier.fillMaxWidth()) {
            Button(onClick = onLogout) { Text("Logout") }
            Button(
                enabled = !sending && (listening || (voiceTransport == null && selectedVoiceProviderId != null)),
                onClick = {
                    if (voiceTransport != null) {
                        voiceTransport?.stop()
                    } else {
                        showVoiceConsent = true
                    }
                },
            ) {
                Text(if (listening || voiceTransport != null) "Stop voice" else "Push to talk")
            }
        }
        Text(voiceStatus)
        if (voiceProviders.size > 1) {
            Box {
                TextButton(onClick = { voiceProviderMenuExpanded = true }) {
                    Text("Speech: ${selectedVoiceProviderId ?: "Choose provider"}")
                }
                DropdownMenu(
                    expanded = voiceProviderMenuExpanded,
                    onDismissRequest = { voiceProviderMenuExpanded = false },
                ) {
                    voiceProviders.forEach { capability ->
                        DropdownMenuItem(
                            text = { Text(capability.provider_id) },
                            onClick = {
                                selectedVoiceProviderId = capability.provider_id
                                voiceProviderMenuExpanded = false
                            },
                        )
                    }
                }
            }
        } else if (voiceProviders.isEmpty()) {
            Text("No server speech provider is configured")
        }
        if (showVoiceConsent) {
            AlertDialog(
                onDismissRequest = { showVoiceConsent = false },
                title = { Text("Microphone and audio consent") },
                text = {
                    Text("Allow AIBrain to capture microphone audio for this turn and stream it to the selected speech provider? Audio is processed ephemerally and is not stored by the voice session. Personal memory is not used.")
                },
                confirmButton = {
                    TextButton(onClick = {
                        showVoiceConsent = false
                        val permissionGranted = ContextCompat.checkSelfPermission(
                            context,
                            Manifest.permission.RECORD_AUDIO,
                        ) == PackageManager.PERMISSION_GRANTED
                        if (permissionGranted) startVoiceTransport()
                        else microphonePermission.launch(Manifest.permission.RECORD_AUDIO)
                    }) { Text("Allow this turn") }
                },
                dismissButton = {
                    TextButton(onClick = { showVoiceConsent = false }) { Text("Cancel") }
                },
            )
        }
        Row(modifier = Modifier.fillMaxWidth()) {
            Box {
                TextButton(onClick = { providerMenuExpanded = true }) {
                    val providerName = providerCatalog.firstOrNull { it.id == selectedProviderId }?.name
                    Text("Provider: ${providerName ?: "Automatic"}")
                }
                DropdownMenu(
                    expanded = providerMenuExpanded,
                    onDismissRequest = { providerMenuExpanded = false },
                ) {
                    DropdownMenuItem(
                        text = { Text("Automatic routing") },
                        onClick = {
                            selectedProviderId = null
                            selectedModelId = null
                            providerMenuExpanded = false
                        },
                    )
                    providerCatalog.forEach { provider ->
                        DropdownMenuItem(
                            text = { Text(provider.name) },
                            onClick = {
                                selectedProviderId = provider.id
                                selectedModelId = null
                                providerMenuExpanded = false
                            },
                        )
                    }
                }
            }
            val selectedProvider = providerCatalog.firstOrNull { it.id == selectedProviderId }
            if (selectedProvider != null) {
                Box {
                    TextButton(onClick = { modelMenuExpanded = true }) {
                        Text("Model: ${selectedModelId ?: "Automatic"}")
                    }
                    DropdownMenu(
                        expanded = modelMenuExpanded,
                        onDismissRequest = { modelMenuExpanded = false },
                    ) {
                        DropdownMenuItem(
                            text = { Text("Automatic model") },
                            onClick = {
                                selectedModelId = null
                                modelMenuExpanded = false
                            },
                        )
                        selectedProvider.models.forEach { model ->
                            DropdownMenuItem(
                                text = { Text(model) },
                                onClick = {
                                    selectedModelId = model
                                    modelMenuExpanded = false
                                },
                            )
                        }
                    }
                }
            }
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            items(history, key = { it.id }) { turn ->
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text(if (turn.role == "user") "You" else "AIBrain")
                        Text(turn.content)
                    }
                }
            }
            item {
                if (sending && responseText.isNotBlank()) {
                    Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                        Column(modifier = Modifier.padding(12.dp)) {
                            Text("AIBrain • responding")
                            Text(responseText)
                        }
                    }
                }
            }
            item {
                if (lastResponseText.isNotBlank()) {
                    Row {
                        Button(onClick = { voice.speak(lastResponseText) }) {
                            Text("Speak response")
                        }
                        Button(onClick = { voice.stopSpeaking() }) {
                            Text("Stop speaking")
                        }
                    }
                }
            }
        }
        OutlinedTextField(
            value = message,
            onValueChange = {
                if (it.length <= 16_000) {
                    message = it
                    repository.sessionStore.saveDraft(it)
                }
            },
            label = { Text("Message") },
            modifier = Modifier.fillMaxWidth(),
        )
        Row(modifier = Modifier.fillMaxWidth()) {
            Button(
                enabled = !sending && message.isNotBlank(),
                onClick = {
                    val submitted = message
                    responseText = ""
                    responseProvider = null
                    responseModel = null
                    error = null
                    sending = true
                    lastResponseText = ""
                    streamJob = scope.launch {
                        var streamCompleted = false
                        try {
                            val priorHistory = repository.conversationHistory()
                            repository.appendConversationTurn("user", submitted)
                            message = ""
                            repository.sessionStore.clearDraft()
                            repository.chatStream(
                                submitted,
                                selectedModelId,
                                selectedProviderId,
                                priorHistory,
                            )
                                .catch { failure ->
                                    if (failure is CancellationException) throw failure
                                    if (repository.handleUnauthorizedIfNeeded(failure)) {
                                        onUnauthorized()
                                    } else {
                                        error = "The response stream failed. Your message was not retried."
                                    }
                                }
                                .collect { event ->
                                    responseText += event.content
                                    if (event.providerId != null) responseProvider = event.providerId
                                    if (event.modelId != null) responseModel = event.modelId
                                    if (event.done) streamCompleted = true
                                }
                            if (streamCompleted && responseText.isNotBlank()) {
                                lastResponseText = responseText
                                repository.appendConversationTurn("assistant", responseText)
                                responseText = ""
                            }
                        } catch (failure: Exception) {
                            if (failure is CancellationException) throw failure
                            if (repository.handleUnauthorizedIfNeeded(failure)) {
                                onUnauthorized()
                            } else {
                                error = "Could not send message. Your message was not retried."
                            }
                        } finally {
                            sending = false
                        }
                    }
                },
            ) {
                Text(if (sending) "Streaming..." else "Send")
            }
            if (sending) {
                Button(
                    onClick = { streamJob?.cancel() },
                    modifier = Modifier,
                ) {
                    Text("Cancel response")
                }
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun AgentsScreen(repository: AIBrainRepository, onUnauthorized: () -> Unit) {
    var request by remember { mutableStateOf("") }
    var plans by remember { mutableStateOf(listOf<CoordinationPlan>()) }
    var roles by remember { mutableStateOf(listOf<AgentRole>()) }
    var error by remember { mutableStateOf<String?>(null) }
    var submitting by remember { mutableStateOf(false) }
    var activePlanActions by remember { mutableStateOf(emptySet<String>()) }
    var plansRequiringRefresh by remember { mutableStateOf(emptySet<String>()) }
    var createRequiresRefresh by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    fun updatePlanAction(planId: String, action: suspend () -> CoordinationPlan) {
        if (planId in activePlanActions) return
        activePlanActions = activePlanActions + planId
        scope.launch {
            try {
                val updated = action()
                plans = plans.map { if (it.id == planId) updated else it }
                error = null
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                plansRequiringRefresh = plansRequiringRefresh + planId
                if (repository.handleUnauthorizedIfNeeded(failure)) {
                    onUnauthorized()
                } else {
                    error = "Task action failed; refresh status before trying again"
                }
            } finally {
                activePlanActions = activePlanActions - planId
            }
        }
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Text("Multi-agent tasks")
        OutlinedTextField(
            value = request,
            onValueChange = { request = it },
            label = { Text("Agent task") },
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            enabled = !submitting && !createRequiresRefresh && request.isNotBlank(),
            onClick = {
                val submitted = request
                request = ""
                submitting = true
                scope.launch {
                    try {
                        val plan = repository.createPlan(submitted)
                        plans = plans + plan
                        error = null
                    } catch (failure: Exception) {
                        if (failure is CancellationException) throw failure
                        createRequiresRefresh = true
                        if (repository.handleUnauthorizedIfNeeded(failure)) {
                            onUnauthorized()
                        } else {
                            error = "Could not create task plan"
                        }
                    } finally {
                        submitting = false
                    }
                }
            },
        ) {
            Text(if (submitting) "Creating..." else "Create plan")
        }
        Button(
            onClick = {
                scope.launch {
                    try {
                        plans = repository.plans()
                        roles = repository.roles()
                        plansRequiringRefresh = emptySet()
                        createRequiresRefresh = false
                        error = null
                    } catch (failure: Exception) {
                        if (failure is CancellationException) throw failure
                        if (repository.handleUnauthorizedIfNeeded(failure)) {
                            onUnauthorized()
                        } else {
                            error = "Could not refresh task progress"
                        }
                    }
                }
            },
        ) {
            Text("Refresh roles and tasks")
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            item { Text("Available agent roles") }
            items(roles, key = { it.role_id }) { role ->
                Text("${role.name}: ${role.description}")
            }
            item { Text("Task plans") }
            items(plans, key = { it.id }) { plan ->
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text("Plan ${plan.id}")
                        Text("Status: ${plan.status}")
                        plan.subtasks.forEach { subtask ->
                            Text("${subtask.role_id} • ${subtask.title}: ${subtask.status}")
                        }
                        Row {
                            Button(
                                enabled = plan.id !in activePlanActions &&
                                    plan.id !in plansRequiringRefresh,
                                onClick = {
                                    updatePlanAction(plan.id) {
                                        repository.executePlan(plan.id)
                                    }
                                },
                            ) { Text("Execute plan") }
                            Button(
                                enabled = plan.id !in activePlanActions &&
                                    plan.id !in plansRequiringRefresh,
                                onClick = {
                                    updatePlanAction(plan.id) {
                                        repository.cancelPlan(plan.id)
                                    }
                                },
                            ) { Text("Cancel plan") }
                        }
                    }
                }
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun AccountScreen(
    repository: AIBrainRepository,
    passkeyAuthenticator: PasskeyAuthenticator?,
    onUnauthorized: () -> Unit,
) {
    var profile by remember { mutableStateOf<Map<String, kotlinx.serialization.json.JsonElement>>(emptyMap()) }
    var sessions by remember { mutableStateOf(listOf<Map<String, kotlinx.serialization.json.JsonElement>>()) }
    var events by remember { mutableStateOf(listOf<Map<String, kotlinx.serialization.json.JsonElement>>()) }
    var pendingRevoke by remember { mutableStateOf<String?>(null) }
    var showClearHistoryDialog by remember { mutableStateOf(false) }
    var passkeyPassword by remember { mutableStateOf("") }
    var passkeys by remember { mutableStateOf(listOf<Map<String, kotlinx.serialization.json.JsonElement>>()) }
    var devices by remember { mutableStateOf(listOf<kotlinx.serialization.json.JsonObject>()) }
    var deviceSetupBusy by remember { mutableStateOf(false) }
    var deviceNotice by remember { mutableStateOf<String?>(null) }
    var recoveryPassphrase by remember { mutableStateOf("") }
    var recoveryBusy by remember { mutableStateOf(false) }
    var recoveryNotice by remember { mutableStateOf<String?>(null) }
    var pendingDeviceRevoke by remember { mutableStateOf<String?>(null) }
    var pendingPasskeyRevoke by remember { mutableStateOf<String?>(null) }
    var registeringPasskey by remember { mutableStateOf(false) }
    var passkeyNotice by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val deviceSigningKeyStore = remember(context) { com.aibrain.data.AutomationDeviceSigningKeyStore(context) }
    val encryptionKeyStore = remember(context) { com.aibrain.data.AutomationEncryptionKeyStore(context) }
    val collectionKeyStore = remember(context) {
        com.aibrain.data.AutomationCollectionKeyStore(context)
    }

    fun displayValue(
        item: Map<String, kotlinx.serialization.json.JsonElement>,
        key: String,
    ): String = item[key]?.toString()?.trim('"') ?: "Not available"

    fun refresh() {
        if (loading) return
        loading = true
        scope.launch {
            try {
                profile = repository.accountProfile()
                sessions = repository.sessions()
                events = repository.sessionSecurityEvents()
                passkeys = repository.passkeys()
                devices = repository.ownedDevices()
                error = null
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) {
                    onUnauthorized()
                } else {
                    error = "Could not load account security information"
                }
            } finally {
                loading = false
            }
        }
    }

    fun revoke(sessionRef: String) {
        scope.launch {
            try {
                repository.revokeSession(sessionRef)
                sessions = repository.sessions()
                events = repository.sessionSecurityEvents()
                passkeys = repository.passkeys()
                error = null
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) {
                    onUnauthorized()
                } else {
                    error = "Could not revoke that session"
                }
            } finally {
                pendingRevoke = null
            }
        }
    }

    fun setupSecureDeviceSync() {
        if (deviceSetupBusy) return
        deviceSetupBusy = true
        scope.launch {
            try {
                val deviceId = repository.enrollAndroidDevice(
                    deviceSigningKeyStore, "android", com.aibrain.BuildConfig.VERSION_NAME,
                    "AIBrain Android",
                )
                val account = repository.accountProfile()
                val ownerId = account["user"]?.jsonObject?.get("id")?.toString()?.trim('"')
                    ?: error("Account identity is unavailable")
                repository.registerLocalAutomationEncryptionKey(
                    ownerId, deviceId, encryptionKeyStore, deviceSigningKeyStore::sign,
                )
                devices = repository.ownedDevices()
                deviceNotice = "This Android device is enrolled and its encryption key is registered."
                error = null
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) onUnauthorized()
                else error = "Secure device setup failed. Check the connection and retry."
            } finally {
                deviceSetupBusy = false
            }
        }
    }

    fun restoreEncryptedCollections() {
        if (recoveryBusy) return
        val deviceId = deviceSigningKeyStore.deviceId()
        if (deviceId == null) {
            recoveryNotice = "Set up this device before restoring encrypted collections."
            return
        }
        if (recoveryPassphrase.length < 16) {
            recoveryNotice = "Enter your recovery passphrase (at least 16 characters)."
            return
        }
        val phrase = recoveryPassphrase.toCharArray()
        recoveryPassphrase = ""
        recoveryBusy = true
        scope.launch {
            try {
                val account = repository.accountProfile()
                val ownerId = account["user"]?.jsonObject?.get("id")?.toString()?.trim('"')
                    ?: error("Account identity is unavailable")
                val backups = repository.automationKeyRecoveryBackups()
                val items = backups["items"] as? kotlinx.serialization.json.JsonArray
                    ?: error("Recovery backup list is unavailable")
                val latest = items.firstOrNull() as? kotlinx.serialization.json.JsonObject
                    ?: error("No encrypted recovery backup exists for this account")
                val version = latest["backup_version"]?.toString()?.toLongOrNull()
                    ?: error("Recovery backup version is invalid")
                val records = repository.restoreAutomationKeyRecoveryBackup(ownerId, version, phrase)
                val activeKeys = repository.activeAutomationEncryptionPublicKeys()
                records.forEach { record ->
                    val collectionKey = android.util.Base64.decode(
                        record.key_b64, android.util.Base64.NO_WRAP,
                    )
                    try {
                        collectionKeyStore.put(ownerId, record.collection, record.epoch, collectionKey)
                        repository.provisionAutomationCollectionEpoch(
                            ownerId, deviceId, record.collection, record.epoch,
                            collectionKey, activeKeys,
                        )
                    } finally { collectionKey.fill(0) }
                }
                recoveryNotice = "Recovery complete. This device has current key envelopes for the backed-up collections."
                error = null
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) onUnauthorized()
                else recoveryNotice = "Recovery failed. Check the passphrase and device registration."
            } finally {
                phrase.fill(0.toChar())
                recoveryBusy = false
            }
        }
    }

    fun revokeDevice(deviceId: String) {
        scope.launch {
            try {
                repository.revokeOwnedDevice(deviceId)
                devices = repository.ownedDevices()
                deviceNotice = "Device access revoked. Its server access is now blocked."
                if (deviceSigningKeyStore.deviceId() == deviceId) onUnauthorized()
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) onUnauthorized()
                else error = "Could not revoke this device"
            } finally { pendingDeviceRevoke = null }
        }
    }

    fun revokePasskey(credentialRecordId: String) {
        scope.launch {
            try {
                repository.revokePasskey(credentialRecordId, passkeyPassword)
                passkeyPassword = ""
                passkeys = repository.passkeys()
                passkeyNotice = "Passkey revoked"
                error = null
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) {
                    onUnauthorized()
                } else {
                    error = "Could not revoke that passkey"
                }
            } finally {
                passkeyPassword = ""
                pendingPasskeyRevoke = null
            }
        }
    }

    LaunchedEffect(Unit) { refresh() }

    if (pendingPasskeyRevoke != null) {
        AlertDialog(
            onDismissRequest = {
                pendingPasskeyRevoke = null
                passkeyPassword = ""
            },
            title = { Text("Revoke this passkey?") },
            text = {
                Column {
                    Text("This passkey will no longer be accepted for sign-in. Make sure you have another sign-in method.")
                    OutlinedTextField(
                        value = passkeyPassword,
                        onValueChange = { passkeyPassword = it.take(128) },
                        label = { Text("Confirm your password") },
                        visualTransformation = PasswordVisualTransformation(),
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = passkeyPassword.isNotEmpty(),
                    onClick = { pendingPasskeyRevoke?.let(::revokePasskey) },
                ) {
                    Text("Revoke passkey")
                }
            },
            dismissButton = {
                TextButton(onClick = {
                    pendingPasskeyRevoke = null
                    passkeyPassword = ""
                }) {
                    Text("Cancel")
                }
            },
        )
    }

    if (pendingDeviceRevoke != null) {
        AlertDialog(
            onDismissRequest = { pendingDeviceRevoke = null },
            title = { Text("Revoke this device?") },
            text = { Text("The device will lose access to encrypted sync and its device-bound sessions. Keys or plaintext already copied to it cannot be remotely erased.") },
            confirmButton = {
                TextButton(onClick = { pendingDeviceRevoke?.let(::revokeDevice) }) {
                    Text("Revoke device")
                }
            },
            dismissButton = { TextButton(onClick = { pendingDeviceRevoke = null }) { Text("Cancel") } },
        )
    }

    if (showClearHistoryDialog) {
        AlertDialog(
            onDismissRequest = { showClearHistoryDialog = false },
            title = { Text("Clear local conversation history?") },
            text = { Text("This permanently removes the encrypted chat transcript stored on this device. It does not delete server-side data.") },
            confirmButton = {
                TextButton(onClick = {
                    repository.clearConversationHistory()
                    showClearHistoryDialog = false
                }) { Text("Clear history") }
            },
            dismissButton = {
                TextButton(onClick = { showClearHistoryDialog = false }) {
                    Text("Cancel")
                }
            },
        )
    }

    if (pendingRevoke != null) {
        AlertDialog(
            onDismissRequest = { pendingRevoke = null },
            title = { Text("Revoke this session?") },
            text = { Text("That device will need to sign in again. This device's current session cannot be revoked here.") },
            confirmButton = {
                TextButton(onClick = { pendingRevoke?.let(::revoke) }) {
                    Text("Revoke session")
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingRevoke = null }) {
                    Text("Cancel")
                }
            },
        )
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Text("Account")
        val userProfile = profile["user"]?.jsonObject
        Text("Email: ${userProfile?.get("email")?.toString()?.trim('"') ?: "Not loaded"}")
        Text("Display name: ${userProfile?.get("display_name")?.toString()?.trim('"') ?: "Not set"}")
        Text("Account security")
        if (passkeyAuthenticator != null) {
            Text("Register a passkey")
            OutlinedTextField(
                value = passkeyPassword,
                onValueChange = { passkeyPassword = it },
                label = { Text("Confirm password") },
                visualTransformation = PasswordVisualTransformation(),
                enabled = !registeringPasskey,
                modifier = Modifier.fillMaxWidth(),
            )
            Button(
                enabled = !registeringPasskey && passkeyPassword.isNotEmpty(),
                onClick = {
                    val activity = context as? Activity
                    if (activity == null) {
                        passkeyNotice = "Passkey registration is unavailable in this context"
                    } else {
                        registeringPasskey = true
                        scope.launch {
                            try {
                                passkeyAuthenticator.register(activity, passkeyPassword, null)
                                passkeyPassword = ""
                                passkeyNotice = "Passkey registered successfully"
                                passkeys = repository.passkeys()
                            } catch (failure: Exception) {
                                if (failure is CancellationException) throw failure
                                if (repository.handleUnauthorizedIfNeeded(failure)) {
                                    onUnauthorized()
                                } else {
                                    passkeyNotice = "Passkey registration failed or was cancelled"
                                }
                            } finally {
                                registeringPasskey = false
                            }
                        }
                    }
                },
            ) {
                Text(if (registeringPasskey) "Waiting for passkey..." else "Register passkey")
            }
            passkeyNotice?.let { Text(it) }
            Text("Registered passkeys")
            passkeys.forEach { passkey ->
                val revokedAt = displayValue(passkey, "revoked_at")
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                    Column(modifier = Modifier.padding(8.dp)) {
                        Text(displayValue(passkey, "name"))
                        Text("Device: ${displayValue(passkey, "device_type")}")
                        Text("Created: ${displayValue(passkey, "created_at")}")
                        Text(if (revokedAt == "null" || revokedAt == "Not available") "Status: Active" else "Status: Revoked")
                        if (revokedAt == "null" || revokedAt == "Not available") {
                            TextButton(onClick = {
                                pendingPasskeyRevoke = displayValue(passkey, "id")
                            }) {
                                Text("Revoke passkey")
                            }
                        }
                    }
                }
            }
        }
        Button(enabled = !loading, onClick = ::refresh) {
            Text(if (loading) "Refreshing..." else "Refresh sessions and security events")
        }
        TextButton(onClick = { showClearHistoryDialog = true }) {
            Text("Clear local conversation history")
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            item {
                Text("Secure cross-device access")
                Text("Enroll this installation with a device-bound Ed25519 identity and register its X25519 encryption key.")
                Button(enabled = !deviceSetupBusy, onClick = ::setupSecureDeviceSync) {
                    Text(if (deviceSetupBusy) "Setting up secure device..." else "Set up this device")
                }
                deviceNotice?.let { Text(it) }
            }
            item {
                Text("Recover encrypted collections")
                OutlinedTextField(
                    value = recoveryPassphrase,
                    onValueChange = { recoveryPassphrase = it.take(256) },
                    label = { Text("Recovery passphrase") },
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    enabled = !recoveryBusy && recoveryPassphrase.length >= 16,
                    onClick = ::restoreEncryptedCollections,
                ) {
                    Text(if (recoveryBusy) "Restoring..." else "Restore from encrypted backup")
                }
                recoveryNotice?.let { Text(it) }
            }
            item { Text("Enrolled devices") }
            items(devices, key = { it["device_id"]?.toString() ?: it.hashCode().toString() }) { device ->
                val deviceId = device["device_id"]?.toString()?.trim('"') ?: ""
                val status = device["status"]?.toString()?.trim('"') ?: "unknown"
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text(device["display_name"]?.toString()?.trim('"') ?: "Device")
                        Text("Platform: ${device["platform"]?.toString()?.trim('"') ?: "unknown"}")
                        Text("Status: $status")
                        if (status == "active" && deviceId.isNotBlank()) {
                            TextButton(onClick = { pendingDeviceRevoke = deviceId }) {
                                Text("Revoke device")
                            }
                        }
                    }
                }
            }
            item { Text("Passkeys") }
            items(passkeys, key = { displayValue(it, "id") }) { passkey ->
                val recordId = displayValue(passkey, "id")
                val revokedAt = displayValue(passkey, "revoked_at")
                val revoked = revokedAt != "null" && revokedAt != "Not available"
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text(displayValue(passkey, "name"))
                        Text("Device type: ${displayValue(passkey, "device_type")}")
                        Text("Created: ${displayValue(passkey, "created_at")}")
                        Text("Last used: ${displayValue(passkey, "last_used_at")}")
                        Text(if (revoked) "Revoked" else "Active")
                        if (!revoked && recordId != "Not available") {
                            TextButton(onClick = { pendingPasskeyRevoke = recordId }) {
                                Text("Revoke passkey")
                            }
                        }
                    }
                }
            }
            item { Text("Active sessions") }
            items(sessions) { session ->
                val current = displayValue(session, "is_current").equals("true", ignoreCase = true)
                val ref = displayValue(session, "session_ref")
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text(if (current) "This device • current session" else "Signed-in device")
                        Text("Created: ${displayValue(session, "created_at")}")
                        Text("Authentication: ${displayValue(session, "auth_method")}")
                        Text("Device reference: ${displayValue(session, "device_id")}")
                        Text("Expires: ${displayValue(session, "expires_at")}")
                        if (!current && ref != "Not available") {
                            TextButton(onClick = { pendingRevoke = ref }) {
                                Text("Revoke session")
                            }
                        }
                    }
                }
            }
            item { Text("Recent security events") }
            items(events) { event ->
                Text(
                    "${displayValue(event, "event_type")} • " +
                        "${displayValue(event, "occurred_at")}",
                    modifier = Modifier.padding(8.dp),
                )
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun MemoryScreen(repository: AIBrainRepository, onUnauthorized: () -> Unit) {
    var memories by remember { mutableStateOf(listOf<MemoryRecord>()) }
    var candidates by remember { mutableStateOf(listOf<MemoryCandidate>()) }
    var history by remember { mutableStateOf(listOf<MemoryHistoryEntry>()) }
    var syncChanges by remember { mutableStateOf(listOf<MemorySyncChange>()) }
    var twinRecords by remember { mutableStateOf(listOf<DigitalTwinRecord>()) }
    var consentStatus by remember { mutableStateOf("Not loaded") }
    var retentionDays by remember { mutableStateOf("") }
    var showConsentDialog by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var candidateActions by remember { mutableStateOf(emptySet<String>()) }
    val scope = rememberCoroutineScope()

    fun handleFailure(failure: Exception, message: String) {
        if (failure is CancellationException) throw failure
        scope.launch {
            if (repository.handleUnauthorizedIfNeeded(failure)) {
                onUnauthorized()
            } else {
                error = message
            }
        }
    }

    fun resolveCandidate(candidate: MemoryCandidate, approved: Boolean) {
        if (candidate.id in candidateActions) return
        candidateActions = candidateActions + candidate.id
        scope.launch {
            try {
                repository.resolveCandidate(candidate.id, approved)
                candidates = candidates.filterNot { it.id == candidate.id }
                if (approved) {
                    memories = repository.memories()
                    val twin = repository.digitalTwin()
                    twinRecords = twin.preferences + twin.goals + twin.projects
                }
                error = null
            } catch (failure: Exception) {
                handleFailure(failure, "Could not resolve memory proposal")
            } finally {
                candidateActions = candidateActions - candidate.id
            }
        }
    }

    fun revokeConsent(purgeExisting: Boolean) {
        scope.launch {
            try {
                repository.revokeMemoryConsent(purgeExisting)
                consentStatus = "revoked"
                twinRecords = emptyList()
                if (purgeExisting) {
                    memories = emptyList()
                    candidates = emptyList()
                    history = emptyList()
                    syncChanges = emptyList()
                }
                error = null
            } catch (failure: Exception) {
                handleFailure(failure, "Could not revoke memory consent")
            } finally {
                showConsentDialog = false
            }
        }
    }

    if (showConsentDialog) {
        AlertDialog(
            onDismissRequest = { showConsentDialog = false },
            title = { Text("Revoke personal memory consent?") },
            text = {
                Text("Assistant retrieval stops immediately. You can also erase saved memories.")
            },
            confirmButton = {
                TextButton(onClick = { revokeConsent(purgeExisting = false) }) {
                    Text("Revoke, keep records")
                }
            },
            dismissButton = {
                Row {
                    TextButton(onClick = { showConsentDialog = false }) {
                        Text("Keep consent")
                    }
                    TextButton(onClick = { revokeConsent(purgeExisting = true) }) {
                        Text("Revoke and erase")
                    }
                }
            },
        )
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Text("Personal memory")
        Text("Consent: $consentStatus")
        if (consentStatus == "active") {
            TextButton(onClick = { showConsentDialog = true }) {
                Text("Revoke memory consent")
            }
            Row {
                OutlinedTextField(
                    value = retentionDays,
                    onValueChange = { retentionDays = it.filter { character -> character.isDigit() }.take(4) },
                    label = { Text("Retention days") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                )
                Button(
                    enabled = retentionDays.toIntOrNull()?.let { it in 1..3650 } == true,
                    onClick = {
                        scope.launch {
                            try {
                                val days = retentionDays.toInt()
                                repository.updateMemoryRetention(days)
                                error = null
                            } catch (failure: Exception) {
                                handleFailure(failure, "Could not update memory retention")
                            }
                        }
                    },
                ) { Text("Save retention") }
            }
        }
        Row {
            Button(
                enabled = !loading,
                onClick = {
                    loading = true
                    scope.launch {
                        try {
                            val consent = repository.memoryConsent()
                            consentStatus = consent["status"]?.toString()?.trim('"') ?: "Unknown"
                            retentionDays = consent["retention_days"]?.toString()?.trim('"') ?: ""
                            memories = repository.memories()
                            val twin = repository.digitalTwin()
                            twinRecords = twin.preferences + twin.goals + twin.projects
                            error = null
                        } catch (failure: Exception) {
                            handleFailure(failure, "Could not load approved memory")
                        } finally {
                            loading = false
                        }
                    }
                },
            ) {
                Text(if (loading) "Loading..." else "Refresh approved memories")
            }
            Button(
                onClick = {
                    scope.launch {
                        try {
                            candidates = repository.memoryCandidates()
                            error = null
                        } catch (failure: Exception) {
                            handleFailure(failure, "Could not load memory proposals")
                        }
                    }
                },
            ) { Text("Refresh candidates") }
        }
        Row {
            Button(
                onClick = {
                    scope.launch {
                        try {
                            history = repository.memoryHistory()
                            syncChanges = repository.memorySyncChanges()
                            error = null
                        } catch (failure: Exception) {
                            handleFailure(failure, "Could not load memory history or sync status")
                        }
                    }
                },
            ) { Text("Refresh history and sync") }
        }
        LazyColumn(modifier = Modifier.weight(1f).testTag("memory-list")) {
            item { Text("Confirmed Digital Twin") }
            items(twinRecords, key = { it.memory_id }) { record ->
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text("${record.record_kind}: ${record.key}")
                        Text(record.value.toString())
                        Text("Confirmed • source: ${record.source} • confidence: ${record.confidence}")
                    }
                }
            }
            item { Text("Saved memory") }
            items(memories, key = { it.id }) { record ->
                MemoryRecordCard(
                    record = record,
                    enabled = record.id !in candidateActions,
                    onSave = { valueText ->
                        scope.launch {
                            candidateActions = candidateActions + record.id
                            try {
                                val value = Json.parseToJsonElement(valueText)
                                val updated = repository.updateMemory(
                                    memoryId = record.id,
                                    value = value,
                                    confidence = record.confidence,
                                )
                                memories = memories.map { if (it.id == record.id) updated else it }
                                error = null
                            } catch (failure: Exception) {
                                handleFailure(failure, "Could not update memory; enter a valid JSON value")
                            } finally {
                                candidateActions = candidateActions - record.id
                            }
                        }
                    },
                    onDelete = {
                        scope.launch {
                            candidateActions = candidateActions + record.id
                            try {
                                repository.deleteMemory(record.id)
                                memories = memories.filterNot { it.id == record.id }
                                twinRecords = twinRecords.filterNot { it.memory_id == record.id }
                                error = null
                            } catch (failure: Exception) {
                                handleFailure(failure, "Could not delete memory")
                            } finally {
                                candidateActions = candidateActions - record.id
                            }
                        }
                    },
                )
            }
            item { Text("Proposed memories — not approved or confirmed") }
            items(candidates, key = { it.id }) { candidate ->
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text("Proposed (unapproved): ${candidate.key}")
                        Text(candidate.value.toString())
                        Text("Source: ${candidate.source} • confidence: ${candidate.confidence}")
                        Text("Provenance: ${candidate.provenance}")
                        Text("Status: ${candidate.status}")
                        if (candidate.status == "pending") {
                            Row {
                                Button(
                                    enabled = candidate.id !in candidateActions,
                                    onClick = { resolveCandidate(candidate, approved = true) },
                                ) { Text("Approve memory") }
                                Button(
                                    enabled = candidate.id !in candidateActions,
                                    onClick = { resolveCandidate(candidate, approved = false) },
                                ) { Text("Reject memory") }
                            }
                        }
                    }
                }
            }
            item { Text("Memory change history") }
            items(history, key = { it.id }) { entry ->
                Text("${entry.operation} v${entry.version} • ${entry.created_at}")
            }
            item { Text("Server sync changes") }
            items(syncChanges, key = { it.id }) { change ->
                Text(
                    "${change.operation} v${change.version} " +
                        if (change.reconciled_at == null) "• pending reconciliation" else "• reconciled",
                )
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun MemoryRecordCard(
    record: MemoryRecord,
    enabled: Boolean,
    onSave: (String) -> Unit,
    onDelete: () -> Unit,
) {
    var valueText by remember(record.id) { mutableStateOf(record.value.toString()) }
    Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text("${record.memory_type}: ${record.key}")
            Text("Source: ${record.source} • confidence: ${record.confidence}")
            OutlinedTextField(
                value = valueText,
                onValueChange = { valueText = it },
                label = { Text("Memory value (JSON)") },
                enabled = enabled,
                modifier = Modifier.fillMaxWidth(),
            )
            Row {
                Button(enabled = enabled, onClick = { onSave(valueText) }) {
                    Text("Save correction")
                }
                Button(enabled = enabled, onClick = onDelete) { Text("Delete memory") }
            }
        }
    }
}


@Composable
private fun AutomationScreen(
    repository: AIBrainRepository,
    onUnauthorized: () -> Unit,
) {
    val context = LocalContext.current
    val triggerSigningStore = remember(context) {
        com.aibrain.data.AutomationDeviceSigningKeyStore(context)
    }
    val collectionKeyStore = remember(context) {
        com.aibrain.data.AutomationCollectionKeyStore(context)
    }
    var workflows by remember { mutableStateOf(emptyList<JsonObject>()) }
    var runs by remember { mutableStateOf(emptyList<JsonObject>()) }
    var proposals by remember { mutableStateOf(emptyList<JsonObject>()) }
    var triggerConsents by remember { mutableStateOf(emptyList<JsonObject>()) }
    var coordinatorPlanId by remember { mutableStateOf("") }
    var coordinatorWorkflowName by remember { mutableStateOf("") }
    var triggerWorkflowId by remember { mutableStateOf("") }
    var triggerScope by remember { mutableStateOf("device.event") }
    var runSteps by remember { mutableStateOf<Map<String, List<JsonObject>>>(emptyMap()) }
    var name by remember { mutableStateOf("") }
    var toolId by remember { mutableStateOf("") }
    var argumentsText by remember { mutableStateOf("{}") }
    var intervalSeconds by remember { mutableStateOf("3600") }
    var recoveryCollection by remember { mutableStateOf("") }
    var recoveryEpoch by remember { mutableStateOf("1") }
    var recoveryPhrase by remember { mutableStateOf("") }
    var recoveryPhraseConfirm by remember { mutableStateOf("") }
    var description by remember { mutableStateOf("") }
    var notice by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    suspend fun reload() {
        val workflowResponse = repository.listAutomationWorkflows()
        val runResponse = repository.listAutomationRuns()
        val proposalResponse = repository.listAutomationAgentProposals()
        val consentResponse = repository.listAutomationTriggerConsents()
        workflows = workflowResponse["items"]?.jsonArray?.mapNotNull { it.jsonObject }.orEmpty()
        runs = runResponse["items"]?.jsonArray?.mapNotNull { it.jsonObject }.orEmpty()
        proposals = proposalResponse["items"]?.jsonArray?.mapNotNull { it.jsonObject }.orEmpty()
        triggerConsents = consentResponse["items"]?.jsonArray?.mapNotNull { it.jsonObject }.orEmpty()
    }

    LaunchedEffect(repository) {
        try {
            reload()
        } catch (failure: Exception) {
            if (failure is CancellationException) throw failure
            if (repository.handleUnauthorizedIfNeeded(failure)) onUnauthorized()
            else error = "Could not load automation data"
        }
    }

    fun perform(action: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                action()
                reload()
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                if (repository.handleUnauthorizedIfNeeded(failure)) onUnauthorized()
                else error = failure.message?.take(240) ?: "Automation action failed"
            } finally {
                busy = false
            }
        }
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Text("Personal automation")
        Text("Schedules create review proposals. Accepting a run does not authorize or execute its tools.")
        error?.let { Text(it) }
        notice?.let { Text(it) }
        Card(modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
            Column(modifier = Modifier.padding(12.dp)) {
                Text("Create a draft workflow")
                OutlinedTextField(value = name, onValueChange = { name = it.take(120) },
                    label = { Text("Workflow name") }, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = description, onValueChange = { description = it.take(1000) },
                    label = { Text("Description") }, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = toolId, onValueChange = { toolId = it.take(96) },
                    label = { Text("Registered tool ID") }, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = argumentsText, onValueChange = { argumentsText = it.take(16000) },
                    label = { Text("Tool arguments (JSON object)") }, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = intervalSeconds, onValueChange = { intervalSeconds = it.filter(Char::isDigit).take(7) },
                    label = { Text("Repeat interval in seconds (60–2592000)") }, modifier = Modifier.fillMaxWidth())
                Button(
                    enabled = !busy && name.isNotBlank() && toolId.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")),
                    onClick = {
                        perform {
                            val args = Json.parseToJsonElement(argumentsText).jsonObject
                            val interval = intervalSeconds.toLongOrNull()
                                ?: throw IllegalArgumentException("Enter a valid interval")
                            require(interval in 60L..2_592_000L) { "Interval must be 60 seconds to 30 days" }
                            val graph = buildJsonObject {
                                put("version", JsonPrimitive(1))
                                put("nodes", JsonArray(listOf(buildJsonObject {
                                    put("id", JsonPrimitive("step1"))
                                    put("tool_id", JsonPrimitive(toolId))
                                    put("arguments", args)
                                    put("depends_on", JsonArray(emptyList()))
                                })))
                            }
                            repository.createAutomationGraphWorkflow(
                                com.aibrain.data.AutomationGraphWorkflowRequest(
                                    name = name.trim(),
                                    description = description,
                                    trigger_type = "interval",
                                    trigger = buildJsonObject { put("interval_seconds", JsonPrimitive(interval)) },
                                    graph = graph,
                                ),
                            )
                            notice = "Draft created. Activate it separately after reviewing its tool and schedule."
                            name = ""
                        }
                    },
                ) { Text(if (busy) "Working…" else "Create draft") }
            }
        }

        Card(modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
            Column(modifier = Modifier.padding(12.dp)) {
                Text("Create encrypted recovery backup")
                Text("Back up a locally stored collection key with a passphrase you control. The passphrase never leaves this device.")
                OutlinedTextField(
                    value = recoveryCollection,
                    onValueChange = { recoveryCollection = it.take(64) },
                    label = { Text("Collection ID (for example, memory)") },
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = recoveryEpoch,
                    onValueChange = { recoveryEpoch = it.filter(Char::isDigit).take(12) },
                    label = { Text("Current encryption epoch") },
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = recoveryPhrase,
                    onValueChange = { recoveryPhrase = it.take(256) },
                    label = { Text("New or existing recovery passphrase (16+ characters)") },
                    modifier = Modifier.fillMaxWidth(),
                    visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                )
                OutlinedTextField(
                    value = recoveryPhraseConfirm,
                    onValueChange = { recoveryPhraseConfirm = it.take(256) },
                    label = { Text("Confirm recovery passphrase") },
                    modifier = Modifier.fillMaxWidth(),
                    visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                )
                Button(
                    enabled = !busy && recoveryCollection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) &&
                        recoveryEpoch.toLongOrNull()?.let { it > 0 } == true && recoveryPhrase.length >= 16 &&
                        recoveryPhrase == recoveryPhraseConfirm,
                    onClick = {
                        val phrase = recoveryPhrase.toCharArray()
                        recoveryPhrase = ""
                        recoveryPhraseConfirm = ""
                        perform {
                            val deviceId = triggerSigningStore.deviceId()
                                ?: error("Enroll this device before creating a recovery backup")
                            val account = repository.accountProfile()
                            val ownerId = account["user"]?.jsonObject?.get("id")?.toString()?.trim('"')
                                ?: error("Account identity is unavailable")
                            val epoch = recoveryEpoch.toLong()
                            val localKey = collectionKeyStore.get(ownerId, recoveryCollection, epoch)
                                ?: error("No local key exists for this collection and epoch on this device")
                            try {
                                val existing = repository.automationKeyRecoveryBackups()["items"]?.jsonArray
                                    ?.firstOrNull()?.jsonObject
                                val previous = if (existing == null) emptyList() else {
                                    val version = existing["backup_version"]?.jsonPrimitive?.longOrNull
                                        ?: error("Existing recovery backup version is invalid")
                                    repository.restoreAutomationKeyRecoveryBackup(
                                        ownerId, version, phrase.copyOf(),
                                    )
                                }
                                val records = previous.filterNot { it.collection == recoveryCollection } +
                                    com.aibrain.data.AutomationKeyRecoveryCrypto.CollectionKeyRecord(
                                        recoveryCollection, epoch,
                                        android.util.Base64.encodeToString(localKey, android.util.Base64.NO_WRAP),
                                    )
                                repository.createAndStoreAutomationKeyRecoveryBackup(
                                    ownerId, deviceId, phrase.copyOf(), records,
                                )
                                notice = "Encrypted recovery backup created. Keep the passphrase somewhere safe; it cannot be recovered by AIBrain."
                                recoveryCollection = ""
                            } finally {
                                localKey.fill(0)
                                phrase.fill(0.toChar())
                            }
                        }
                    },
                ) { Text(if (busy) "Creating backup…" else "Create encrypted backup") }
            }
        }

        Row(modifier = Modifier.fillMaxWidth()) {
            Text("Workflows", modifier = Modifier.weight(1f))
            TextButton(enabled = !busy, onClick = { perform { } }) { Text("Refresh") }
        }
        LazyColumn(modifier = Modifier.weight(1f, fill = true)) {
            items(workflows, key = { it["id"]?.jsonPrimitive?.contentOrNull ?: it.hashCode().toString() }) { workflow ->
                val id = workflow["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                val state = workflow["status"]?.jsonPrimitive?.contentOrNull.orEmpty()
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                    Column(modifier = Modifier.padding(10.dp)) {
                        Text(workflow["name"]?.jsonPrimitive?.contentOrNull ?: "Workflow")
                        Text("Status: $state")
                        Text(workflow["description"]?.jsonPrimitive?.contentOrNull.orEmpty())
                        Row {
                            if (state == "draft" || state == "paused") {
                                TextButton(enabled = !busy, onClick = {
                                    perform {
                                        repository.activateAutomationWorkflow(id)
                                        notice = "Workflow activated. Due times will create review proposals only."
                                    }
                                }) { Text("Activate") }
                            }
                            if (state == "active") {
                                TextButton(enabled = !busy, onClick = {
                                    perform { repository.pauseAutomationWorkflow(id) }
                                }) { Text("Pause") }
                            }
                            if (state != "archived") {
                                TextButton(enabled = !busy, onClick = {
                                    perform { repository.archiveAutomationWorkflow(id) }
                                }) { Text("Archive") }
                            }
                        }
                    }
                }
            }
            item {
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                    Column(modifier = Modifier.padding(10.dp)) {
                        Text("Multi-agent plan review")
                        Text("Map an existing owner-owned coordinator plan to a typed tool graph. The plan text is not executed.")
                        OutlinedTextField(
                            value = coordinatorWorkflowName,
                            onValueChange = { coordinatorWorkflowName = it.take(120) },
                            label = { Text("Workflow name for mapped plan") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = coordinatorPlanId,
                            onValueChange = { coordinatorPlanId = it.take(128) },
                            label = { Text("Coordinator plan ID") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Button(enabled = !busy && coordinatorPlanId.isNotBlank() && coordinatorWorkflowName.isNotBlank() &&
                            toolId.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")),
                            onClick = {
                                perform {
                                    val args = Json.parseToJsonElement(argumentsText).jsonObject
                                    val interval = intervalSeconds.toLongOrNull()
                                        ?: throw IllegalArgumentException("Enter a valid interval")
                                    require(interval in 60L..2_592_000L)
                                    val graph = buildJsonObject {
                                        put("version", JsonPrimitive(1))
                                        put("nodes", JsonArray(listOf(buildJsonObject {
                                            put("id", JsonPrimitive("step1"))
                                            put("tool_id", JsonPrimitive(toolId))
                                            put("arguments", args)
                                            put("depends_on", JsonArray(emptyList()))
                                        })))
                                    }
                                    repository.createCoordinatorAutomationProposal(
                                        coordinatorPlanId.trim(),
                                        com.aibrain.data.AutomationCoordinatorProposalRequest(
                                            plan_id = coordinatorPlanId.trim(),
                                            name = coordinatorWorkflowName.trim(),
                                            description = description,
                                            trigger_type = "interval",
                                            trigger = buildJsonObject {
                                                put("interval_seconds", JsonPrimitive(interval))
                                            },
                                            graph = graph,
                                        ),
                                    )
                                    coordinatorPlanId = ""
                                    coordinatorWorkflowName = ""
                                    notice = "Coordinator proposal created for owner review. Approval creates a draft only."
                                }
                            },
                        ) { Text("Submit mapped plan for review") }
                    }
                }
            }
            item {
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                    Column(modifier = Modifier.padding(10.dp)) {
                        Text("Grant device trigger permission")
                        Text("Bind this enrolled device to an already-active workflow. A signed event creates a review proposal, never an execution.")
                        OutlinedTextField(
                            value = triggerWorkflowId,
                            onValueChange = { triggerWorkflowId = it.take(128) },
                            label = { Text("Active workflow ID") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = triggerScope,
                            onValueChange = { triggerScope = it.take(96) },
                            label = { Text("Trigger scope") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Button(
                            enabled = !busy && triggerWorkflowId.isNotBlank() &&
                                triggerScope.matches(Regex("[a-z][a-z0-9_.:-]{1,95}")),
                            onClick = {
                                perform {
                                    repository.createDeviceAutomationTriggerConsent(
                                        triggerSigningStore, triggerWorkflowId.trim(), triggerScope.trim(),
                                    )
                                    notice = "Device trigger permission granted and bound to the selected active workflow."
                                }
                            },
                        ) { Text("Grant device trigger permission") }
                    }
                }
            }
            item {
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                    Column(modifier = Modifier.padding(10.dp)) {
                        Text("Active trigger permissions")
                        Text("Revoke a source permission at any time. Calendar/integration events remain unavailable until trusted provider verifiers are configured.")
                        if (triggerConsents.isEmpty()) {
                            Text("No active trigger permissions")
                        }
                    }
                }
            }
            items(triggerConsents, key = { it["id"]?.jsonPrimitive?.contentOrNull ?: it.hashCode().toString() }) { consent ->
                val consentId = consent["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                    Row(modifier = Modifier.padding(10.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("${consent["source_type"]?.jsonPrimitive?.contentOrNull} · ${consent["source_id"]?.jsonPrimitive?.contentOrNull}")
                            Text("Scopes: ${consent["scopes"]?.jsonArray?.joinToString { it.jsonPrimitive.contentOrNull.orEmpty() }.orEmpty()}")
                        }
                        val firstScope = consent["scopes"]?.jsonArray
                            ?.firstOrNull()?.jsonPrimitive?.contentOrNull
                        if (firstScope != null && consent["source_type"]?.jsonPrimitive?.contentOrNull == "device") {
                            TextButton(enabled = !busy, onClick = {
                                perform {
                                    val result = repository.submitSignedAutomationDeviceTriggerEvent(
                                        triggerSigningStore,
                                        consentId,
                                        firstScope,
                                        buildJsonObject {
                                            put("source", JsonPrimitive("owner_manual"))
                                        },
                                    )
                                    val proposalId = result["review_proposal_id"]?.jsonPrimitive?.contentOrNull
                                    notice = if (proposalId != null) {
                                        "Signed trigger accepted; run proposal $proposalId is waiting for review."
                                    } else {
                                        "Signed trigger accepted; no active workflow proposal was created."
                                    }
                                }
                            }) { Text("Send signed event") }
                        }
                        TextButton(enabled = !busy, onClick = {
                            perform {
                                repository.revokeAutomationTriggerConsent(consentId)
                                notice = "Trigger permission revoked"
                            }
                        }) { Text("Revoke") }
                    }
                }
            }
            item { Text("Agent proposals awaiting owner review") }
            items(proposals, key = { it["id"]?.jsonPrimitive?.contentOrNull ?: it.hashCode().toString() }) { proposal ->
                val proposalId = proposal["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                val proposalData = proposal["proposal"]?.jsonObject
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                    Column(modifier = Modifier.padding(10.dp)) {
                        Text(proposalData?.get("name")?.jsonPrimitive?.contentOrNull ?: "Agent proposal")
                        Text("Planner: ${proposalData?.get("planner_label")?.jsonPrimitive?.contentOrNull ?: "untrusted label"}")
                        Text("Status: ${proposal["status"]?.jsonPrimitive?.contentOrNull.orEmpty()}")
                        Row {
                            TextButton(enabled = !busy, onClick = {
                                perform {
                                    repository.reviewAutomationAgentProposal(proposalId, "approve", true)
                                    notice = "Proposal approved. A draft workflow was created; activation remains separate."
                                }
                            }) { Text("Approve into draft") }
                            TextButton(enabled = !busy, onClick = {
                                perform { repository.reviewAutomationAgentProposal(proposalId, "reject", true) }
                            }) { Text("Reject") }
                        }
                    }
                }
            }
            item { Text("Run proposals") }
            items(runs, key = { it["id"]?.jsonPrimitive?.contentOrNull ?: it.hashCode().toString() }) { run ->
                val id = run["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                val state = run["status"]?.jsonPrimitive?.contentOrNull.orEmpty()
                Card(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                    Column(modifier = Modifier.padding(10.dp)) {
                        Text("Run ${id.take(8)} · $state")
                        Text("Scheduled: ${run["scheduled_for"]?.jsonPrimitive?.contentOrNull.orEmpty()}")
                        if (state == "pending_review") {
                            Row {
                                TextButton(enabled = !busy, onClick = {
                                    perform {
                                        repository.reviewAutomationRun(id, "accept")
                                        notice = "Run accepted for preparation. No tool was authorized or executed."
                                    }
                                }) { Text("Accept for preparation") }
                                TextButton(enabled = !busy, onClick = {
                                    perform { repository.reviewAutomationRun(id, "reject") }
                                }) { Text("Reject") }
                            }
                        }
                        if (state == "accepted") {
                            TextButton(enabled = !busy, onClick = {
                                perform {
                                    repository.prepareAutomationRun(id)
                                    val steps = repository.automationRunSteps(id)["items"]?.jsonArray
                                        ?.mapNotNull { it.jsonObject }.orEmpty()
                                    runSteps = runSteps + (id to steps)
                                    notice = "Step intents prepared. Each step still needs its own gateway authorization."
                                }
                            }) { Text("Prepare step intents") }
                            TextButton(enabled = !busy, onClick = {
                                perform {
                                    repository.refreshAutomationRun(id)
                                    val steps = repository.automationRunSteps(id)["items"]?.jsonArray
                                        ?.mapNotNull { it.jsonObject }.orEmpty()
                                    runSteps = runSteps + (id to steps)
                                    notice = "Workflow state refreshed from the authoritative tool-request ledger."
                                }
                            }) { Text("Refresh execution status") }
                        }
                        runSteps[id].orEmpty().forEach { step ->
                            val nodeId = step["node_id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                            val stepStatus = step["status"]?.jsonPrimitive?.contentOrNull.orEmpty()
                            val dependencies = step["dependencies"]?.jsonArray.orEmpty()
                            val dependenciesComplete = dependencies.all { dependency ->
                                val dependencyId = dependency.jsonPrimitive.contentOrNull
                                runSteps[id].orEmpty().any { candidate ->
                                    candidate["node_id"]?.jsonPrimitive?.contentOrNull == dependencyId &&
                                        candidate["status"]?.jsonPrimitive?.contentOrNull == "completed"
                                }
                            }
                            Row {
                                Text("$nodeId · $stepStatus", modifier = Modifier.weight(1f))
                                if (dependenciesComplete && stepStatus == "awaiting_authorization") {
                                    TextButton(enabled = !busy, onClick = {
                                        perform {
                                            repository.requestAutomationStepAuthorization(id, nodeId)
                                            notice = "Gateway authorization request created. Complete its normal approval/passkey flow before execution."
                                        }
                                    }) { Text("Request approval") }
                                }
                                if (dependenciesComplete && stepStatus == "ready") {
                                    TextButton(enabled = !busy, onClick = {
                                        perform {
                                            repository.executeAutomationStep(id, nodeId)
                                            repository.refreshAutomationRun(id)
                                            val updated = repository.automationRunSteps(id)["items"]?.jsonArray
                                                ?.mapNotNull { it.jsonObject }.orEmpty()
                                            runSteps = runSteps + (id to updated)
                                            notice = "Read-only workflow step executed through the normal tool gateway."
                                        }
                                    }) { Text("Execute read-only step") }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
