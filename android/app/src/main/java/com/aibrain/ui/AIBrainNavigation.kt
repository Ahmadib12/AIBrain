package com.aibrain.ui

import android.Manifest
import android.app.Activity
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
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
import androidx.compose.runtime.setValue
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
import java.io.IOException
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
import com.aibrain.data.PasskeyRecoveryStatus
import com.aibrain.data.ProviderCatalogEntry
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

@Composable
fun AIBrainNavigation(
    repository: AIBrainRepository,
    passkeyAuthenticator: PasskeyAuthenticator? = null,
) {
    val nav = rememberNavController()
    val scope = rememberCoroutineScope()
    val backStackEntry by nav.currentBackStackEntryAsState()
    val currentRoute = backStackEntry?.destination?.route
    val initialStartDestination = remember {
        if (repository.sessionStore.token() != null) "conversation" else "login"
    }
    var loggedIn by remember {
        mutableStateOf(initialStartDestination == "conversation")
    }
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
            popUpTo("conversation") { inclusive = true }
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
                popUpTo("conversation") { inclusive = true }
                launchSingleTop = true
            }
        }
    }

    Column(modifier = Modifier.fillMaxSize()) {
        NavHost(
            navController = nav,
            startDestination = initialStartDestination,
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
            composable("agents") {
                AgentsScreen(repository, ::navigateToLogin)
            }
            composable("memory") {
                MemoryScreen(repository, ::navigateToLogin)
            }
            composable("account") {
                AccountScreen(repository, passkeyAuthenticator, ::navigateToLogin)
            }
        }
        if (loggedIn) {
            NavigationBar {
                listOf("conversation", "agents", "memory", "account").forEach { route ->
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
    val lifecycleOwner = LocalLifecycleOwner.current
    val voice = remember(context) { VoiceController(context) }
    var listening by remember { mutableStateOf(false) }
    val microphonePermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            voice.startListening()
        } else {
            error = "Microphone permission was denied"
        }
    }

    LaunchedEffect(repository) {
        try {
            providerCatalog = repository.providerCatalog().providers
        } catch (failure: Exception) {
            if (failure is CancellationException) throw failure
            if (repository.handleUnauthorizedIfNeeded(failure)) {
                onUnauthorized()
            } else {
                error = "Provider list unavailable; automatic routing remains available"
            }
        }
    }

    voice.onTranscript = { transcript -> message = transcript }
    voice.onError = { error = it }
    voice.onListeningChanged = { listening = it }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) {
                voice.stopListening()
                voice.stopSpeaking()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            streamJob?.cancel()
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
                enabled = !sending,
                onClick = {
                    val permissionGranted = ContextCompat.checkSelfPermission(
                        context,
                        Manifest.permission.RECORD_AUDIO,
                    ) == PackageManager.PERMISSION_GRANTED
                    if (listening) {
                        voice.stopListening()
                    } else if (permissionGranted) {
                        voice.startListening()
                    } else {
                        microphonePermission.launch(Manifest.permission.RECORD_AUDIO)
                    }
                },
            ) {
                Text(if (listening) "Stop listening" else "Push to talk")
            }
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
    var pendingExecutionPlan by remember { mutableStateOf<CoordinationPlan?>(null) }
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

    pendingExecutionPlan?.let { plan ->
        val requestText = plan.request?.get("request")?.jsonPrimitive?.contentOrNull
            ?: "Request details are unavailable."
        val details = buildString {
            append("Request:\n")
            append(requestText)
            append("\n\nSubtasks:\n")
            if (plan.subtasks.isEmpty()) {
                append("No subtask details are available.")
            } else {
                plan.subtasks.forEachIndexed { index, subtask ->
                    append("\n${index + 1}. ${subtask.title}\n")
                    append("Role: ${subtask.role_id}\n")
                    append("Goal: ${subtask.goal}\n")
                    append("Status: ${subtask.status}\n")
                    if (subtask.dependencies.isNotEmpty()) {
                        append("Dependencies: ${subtask.dependencies.joinToString()}\n")
                    }
                    subtask.result?.takeIf { it.isNotEmpty() }?.let {
                        append("Available result details: $it\n")
                    }
                }
            }
            append("\nExecution is handled by the backend and does not grant tool permissions.")
        }
        AlertDialog(
            onDismissRequest = { pendingExecutionPlan = null },
            title = { Text("Review plan before execution") },
            text = {
                Text(
                    details,
                    modifier = Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()),
                )
            },
            confirmButton = {
                TextButton(
                    enabled = plan.id !in activePlanActions &&
                        plan.id !in plansRequiringRefresh &&
                        plan.status == "proposed",
                    onClick = {
                        pendingExecutionPlan = null
                        updatePlanAction(plan.id) { repository.executePlan(plan.id) }
                    },
                ) {
                    Text("Execute plan")
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingExecutionPlan = null }) {
                    Text("Cancel")
                }
            },
        )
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
                        plan.request?.get("request")?.jsonPrimitive?.contentOrNull?.let {
                            Text("Request: $it")
                        }
                        plan.subtasks.forEach { subtask ->
                            Text("${subtask.role_id} • ${subtask.title}: ${subtask.status}")
                            Text("Goal: ${subtask.goal}")
                        }
                        Row {
                            Button(
                                enabled = plan.status == "proposed" &&
                                    plan.id !in activePlanActions &&
                                    plan.id !in plansRequiringRefresh,
                                onClick = {
                                    pendingExecutionPlan = plan
                                },
                            ) { Text("Review plan") }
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
    var recoveryStatus by remember { mutableStateOf<PasskeyRecoveryStatus?>(null) }
    var pendingPasskeyRevoke by remember { mutableStateOf<String?>(null) }
    var registeringPasskey by remember { mutableStateOf(false) }
    var passkeyNotice by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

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
                try {
                    recoveryStatus = repository.passkeyRecoveryStatus()
                } catch (failure: Exception) {
                    if (failure is CancellationException) throw failure
                    if (repository.handleUnauthorizedIfNeeded(failure)) {
                        onUnauthorized()
                    } else {
                        recoveryStatus = null
                    }
                }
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
        }
        Button(enabled = !loading, onClick = ::refresh) {
            Text(if (loading) "Refreshing..." else "Refresh sessions and security events")
        }
        TextButton(onClick = { showClearHistoryDialog = true }) {
            Text("Clear local conversation history")
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            item { Text("Registered passkeys") }
            item {
                val count = recoveryStatus?.remaining
                Text(
                    when {
                        count == null -> "Recovery-code status unavailable"
                        count == 0 -> "Unused recovery codes: 0"
                        else -> "Unused recovery codes: $count"
                    },
                )
            }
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

internal fun interface MemoryExportPicker {
    fun launch(onResult: (Uri?) -> Unit)
}

internal fun interface MemoryExportWriter {
    fun write(uri: Uri, content: ByteArray)
}

@Composable
internal fun MemoryScreen(
    repository: AIBrainRepository,
    onUnauthorized: () -> Unit,
    exportPickerOverride: MemoryExportPicker? = null,
    exportWriterOverride: MemoryExportWriter? = null,
) {
    var memories by remember { mutableStateOf(listOf<MemoryRecord>()) }
    var candidates by remember { mutableStateOf(listOf<MemoryCandidate>()) }
    var history by remember { mutableStateOf(listOf<MemoryHistoryEntry>()) }
    var syncChanges by remember { mutableStateOf(listOf<MemorySyncChange>()) }
    var twinRecords by remember { mutableStateOf(listOf<DigitalTwinRecord>()) }
    var consentStatus by remember { mutableStateOf("Not loaded") }
    var retentionDays by remember { mutableStateOf("") }
    var retentionPolicyDays by remember { mutableStateOf<Int?>(null) }
    var showGrantConsentDialog by remember { mutableStateOf(false) }
    var showRevokeConsentDialog by remember { mutableStateOf(false) }
    var grantingConsent by remember { mutableStateOf(false) }
    var exporting by remember { mutableStateOf(false) }
    var exportStatus by remember { mutableStateOf<String?>(null) }
    var pendingDocumentResult by remember { mutableStateOf<((Uri?) -> Unit)?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var candidateActions by remember { mutableStateOf(emptySet<String>()) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val documentLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.CreateDocument("application/json"),
    ) { uri ->
        val callback = pendingDocumentResult
        pendingDocumentResult = null
        callback?.invoke(uri)
    }
    val exportPicker = exportPickerOverride ?: MemoryExportPicker { callback ->
        pendingDocumentResult = callback
        documentLauncher.launch("aibrain-personal-memory-export.json")
    }
    val exportWriter = exportWriterOverride ?: MemoryExportWriter { uri, content ->
        val output = context.contentResolver.openOutputStream(uri, "wt")
            ?: throw IOException("Could not open the selected export destination")
        output.use { it.write(content) }
    }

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
                showRevokeConsentDialog = false
            }
        }
    }

    fun grantConsent(days: Int) {
        if (grantingConsent) return
        grantingConsent = true
        scope.launch {
            try {
                val response = repository.grantMemoryConsent(days)
                val consent = response["consent"]?.jsonObject
                consentStatus = consent?.get("status")?.jsonPrimitive?.contentOrNull ?: "Unknown"
                retentionPolicyDays = consent?.get("retention_days")
                    ?.jsonPrimitive?.contentOrNull?.toIntOrNull()
                retentionDays = retentionPolicyDays?.toString() ?: ""
                exportStatus = null
                error = null
            } catch (failure: Exception) {
                handleFailure(failure, "Could not enable personal memory")
            } finally {
                grantingConsent = false
                showGrantConsentDialog = false
            }
        }
    }

    fun requestMemoryExport() {
        if (exporting) return
        exportStatus = null
        error = null
        exporting = true
        try {
            exportPicker.launch { uri ->
                if (uri == null) {
                    exporting = false
                    exportStatus = "Export cancelled"
                } else {
                    scope.launch {
                        var content: ByteArray? = null
                        try {
                            val export = repository.exportMemory()
                            content = export.toString().encodeToByteArray()
                            exportWriter.write(uri, content)
                            val count = export["memories"]?.jsonArray?.size ?: 0
                            exportStatus = if (count == 0) {
                                "Export saved; no memory records were present"
                            } else {
                                "Export saved with $count memory records"
                            }
                        } catch (failure: Exception) {
                            handleFailure(failure, "Could not export personal memory")
                        } finally {
                            content?.fill(0)
                            exporting = false
                        }
                    }
                }
            }
        } catch (failure: Exception) {
            exporting = false
            handleFailure(failure, "Could not open the export destination")
        }
    }

    if (showGrantConsentDialog) {
        AlertDialog(
            onDismissRequest = { if (!grantingConsent) showGrantConsentDialog = false },
            title = { Text("Enable personal memory?") },
            text = {
                Column {
                    Text(
                        "Personal memory lets AIBrain use saved information to personalize assistance. " +
                            "Saved data can include preferences, goals, context, projects, and related " +
                            "source and change-history details for this account.",
                    )
                    Text(
                        "You choose the retention period. You can revoke consent at any time; " +
                            "revocation stops assistant retrieval, and you may separately purge saved records.",
                    )
                    OutlinedTextField(
                        value = retentionDays,
                        onValueChange = {
                            retentionDays = it.filter(Char::isDigit).take(4)
                        },
                        label = { Text("Retention days (1–3650)") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = !grantingConsent &&
                        retentionDays.toIntOrNull()?.let { it in 1..3650 } == true,
                    onClick = { retentionDays.toIntOrNull()?.let(::grantConsent) },
                ) {
                    Text(if (grantingConsent) "Enabling..." else "Grant consent")
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !grantingConsent,
                    onClick = { showGrantConsentDialog = false },
                ) {
                    Text("Not now")
                }
            },
        )
    }

    if (showRevokeConsentDialog) {
        AlertDialog(
            onDismissRequest = { showRevokeConsentDialog = false },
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
                    TextButton(onClick = { showRevokeConsentDialog = false }) {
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
        retentionPolicyDays?.let { Text("Retention policy: $it days") }
        if (consentStatus != "active") {
            Button(
                enabled = !grantingConsent,
                onClick = {
                    if (retentionDays.isBlank()) retentionDays = "365"
                    showGrantConsentDialog = true
                },
            ) {
                Text("Enable personal memory")
            }
        }
        if (consentStatus == "active") {
            TextButton(onClick = { showRevokeConsentDialog = true }) {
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
                                val response = repository.updateMemoryRetention(days)
                                retentionPolicyDays = response["retention_days"]
                                    ?.jsonPrimitive?.contentOrNull?.toIntOrNull()
                                retentionDays = retentionPolicyDays?.toString() ?: ""
                                error = null
                            } catch (failure: Exception) {
                                handleFailure(failure, "Could not update memory retention")
                            }
                        }
                    },
                ) { Text("Save retention") }
            }
        }
        Button(enabled = !exporting, onClick = ::requestMemoryExport) {
            Text(if (exporting) "Exporting..." else "Export my memory data")
        }
        exportStatus?.let { Text(it) }
        Row {
            Button(
                enabled = !loading,
                onClick = {
                    loading = true
                    scope.launch {
                        try {
                            val consent = repository.memoryConsent()
                            consentStatus = consent["status"]?.toString()?.trim('"') ?: "Unknown"
                            retentionPolicyDays = consent["retention_days"]
                                ?.jsonPrimitive?.contentOrNull?.toIntOrNull()
                            retentionDays = retentionPolicyDays?.toString() ?: ""
                            memories = repository.memories()
                            if (consentStatus == "active") {
                                val twin = repository.digitalTwin()
                                twinRecords = twin.preferences + twin.goals + twin.projects
                            } else {
                                twinRecords = emptyList()
                            }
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
