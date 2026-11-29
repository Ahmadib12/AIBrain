package com.aibrain.ui

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.aibrain.data.AIBrainRepository
import com.aibrain.data.CoordinationPlan
import com.aibrain.data.MemoryCandidate
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.launch

@Composable
fun AIBrainNavigation(repository: AIBrainRepository) {
    val nav = rememberNavController()
    val scope = rememberCoroutineScope()
    var selected by remember { mutableStateOf("conversation") }
    val loggedIn = repository.sessionStore.token() != null
    Column(modifier = Modifier.fillMaxSize()) {
        NavHost(
            navController = nav,
            startDestination = if (loggedIn) "conversation" else "login",
            modifier = Modifier.weight(1f),
        ) {
            composable("login") {
                LoginScreen(
                    onLogin = { email, password ->
                        repository.login(email, password)
                        nav.navigate("conversation") {
                            popUpTo("login") { inclusive = true }
                        }
                    },
                )
            }
            composable("conversation") {
                ConversationScreen(
                    repository = repository,
                    onLogout = {
                        scope.launch {
                            repository.logout()
                            nav.navigate("login") { popUpTo(0) { inclusive = true } }
                        }
                    },
                )
            }
            composable("agents") { AgentsScreen(repository) }
            composable("memory") { MemoryScreen(repository) }
        }
        NavigationBar {
            listOf("conversation", "agents", "memory").forEach { route ->
                NavigationBarItem(
                    selected = selected == route,
                    onClick = {
                        selected = route
                        nav.navigate(route)
                    },
                    label = { Text(route.replaceFirstChar { it.uppercase() }) },
                    icon = {},
                )
            }
        }
    }
}

@Composable
private fun LoginScreen(onLogin: suspend (String, String) -> Unit) {
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    Column(modifier = Modifier.fillMaxSize().padding(24.dp)) {
        Text("Sign in to AIBrain")
        OutlinedTextField(
            value = email,
            onValueChange = { email = it },
            label = { Text("Email") },
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = password,
            onValueChange = { password = it },
            label = { Text("Password") },
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            onClick = {
                scope.launch {
                    try {
                        onLogin(email, password)
                        error = null
                    } catch (_: Exception) {
                        error = "Sign-in failed"
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Sign in")
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun ConversationScreen(
    repository: AIBrainRepository,
    onLogout: () -> Unit,
) {
    var message by remember { mutableStateOf(repository.sessionStore.draft()) }
    var responseText by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var sending by remember { mutableStateOf(false) }
    var streamJob by remember { mutableStateOf<Job?>(null) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val voice = remember(context) { VoiceController(context) }
    var listening by remember { mutableStateOf(false) }

    voice.onTranscript = { transcript -> message = transcript }
    voice.onError = { error = it }

    DisposableEffect(Unit) {
        onDispose {
            streamJob?.cancel()
            voice.release()
        }
    }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Row(modifier = Modifier.fillMaxWidth()) {
            Button(onClick = onLogout) { Text("Logout") }
            Button(
                onClick = {
                    val activity = context as? Activity
                    if (activity != null &&
                        ContextCompat.checkSelfPermission(activity, Manifest.permission.RECORD_AUDIO)
                        != PackageManager.PERMISSION_GRANTED
                    ) {
                        ActivityCompat.requestPermissions(
                            activity,
                            arrayOf(Manifest.permission.RECORD_AUDIO),
                            1001,
                        )
                    } else {
                        listening = !listening
                        if (listening) voice.startListening() else voice.stopListening()
                    }
                },
            ) {
                Text(if (listening) "Stop listening" else "Push to talk")
            }
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            item {
                if (responseText.isNotBlank()) {
                    Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                        Column(modifier = Modifier.padding(12.dp)) {
                            Text(responseText)
                            Row {
                                Button(onClick = { voice.speak(responseText) }) { Text("Speak") }
                                Button(onClick = { voice.stopSpeaking() }) { Text("Stop") }
                            }
                        }
                    }
                }
            }
        }
        OutlinedTextField(
            value = message,
            onValueChange = {
                message = it
                repository.sessionStore.saveDraft(it)
            },
            label = { Text("Message") },
            modifier = Modifier.fillMaxWidth(),
        )
        Row(modifier = Modifier.fillMaxWidth()) {
            Button(
                enabled = !sending && message.isNotBlank(),
                onClick = {
                    val submitted = message
                    message = ""
                    repository.sessionStore.clearDraft()
                    responseText = ""
                    sending = true
                    streamJob = scope.launch {
                        try {
                            var completed = false
                            repository.chatStream(submitted, null, null)
                                .catch { error = "Stream interrupted" }
                                .collect { chunk ->
                                    completed = true
                                    responseText += chunk
                                }
                            if (!completed) error = "No response received"
                        } catch (_: Exception) {
                            error = "Could not send message"
                        } finally {
                            sending = false
                        }
                    }
                },
            ) {
                Text(if (sending) "Streaming..." else "Send")
            }
            if (sending) {
                Button(onClick = {
                    streamJob?.cancel()
                    sending = false
                }) {
                    Text("Cancel")
                }
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun AgentsScreen(repository: AIBrainRepository) {
    var request by remember { mutableStateOf("") }
    var plans by remember { mutableStateOf(listOf<CoordinationPlan>()) }
    var error by remember { mutableStateOf<String?>(null) }
    var submitting by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        OutlinedTextField(
            value = request,
            onValueChange = { request = it },
            label = { Text("Agent task") },
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            enabled = !submitting && request.isNotBlank(),
            onClick = {
                val submitted = request
                request = ""
                submitting = true
                scope.launch {
                    try {
                        val plan = repository.createPlan(submitted)
                        plans = plans + plan
                        error = null
                    } catch (_: Exception) {
                        error = "Could not create plan"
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
                        error = null
                    } catch (_: Exception) {
                        error = "Could not refresh plans"
                    }
                }
            },
        ) {
            Text("Refresh")
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            items(plans) { plan ->
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text("Plan ${plan.id}")
                        Text("Status: ${plan.status}")
                        plan.subtasks.forEach { subtask ->
                            Text("${subtask.title}: ${subtask.status}")
                        }
                        Row {
                            Button(onClick = {
                                scope.launch {
                                    try {
                                        val updated = repository.executePlan(plan.id)
                                        plans = plans.map { if (it.id == plan.id) updated else it }
                                    } catch (_: Exception) {
                                        error = "Could not execute plan"
                                    }
                                }
                            }) { Text("Execute") }
                            Button(onClick = {
                                scope.launch {
                                    try {
                                        val updated = repository.cancelPlan(plan.id)
                                        plans = plans.map { if (it.id == plan.id) updated else it }
                                    } catch (_: Exception) {
                                        error = "Could not cancel plan"
                                    }
                                }
                            }) { Text("Cancel") }
                        }
                    }
                }
            }
        }
        error?.let { Text(it) }
    }
}

@Composable
private fun MemoryScreen(repository: AIBrainRepository) {
    var candidates by remember { mutableStateOf(listOf<MemoryCandidate>()) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Button(
            enabled = !loading,
            onClick = {
                loading = true
                scope.launch {
                    try {
                        candidates = repository.memoryCandidates()
                        error = null
                    } catch (_: Exception) {
                        error = "Could not load memory candidates"
                    } finally {
                        loading = false
                    }
                }
            },
        ) {
            Text(if (loading) "Loading..." else "Refresh candidates")
        }
        LazyColumn(modifier = Modifier.weight(1f)) {
            items(candidates) { candidate ->
                Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text("${candidate.key}: ${candidate.value}")
                        Text("Source: ${candidate.source} Confidence: ${candidate.confidence}")
                        Row {
                            Button(onClick = {
                                scope.launch {
                                    try {
                                        repository.resolveCandidate(candidate.id, true)
                                        candidates = candidates.filter { it.id != candidate.id }
                                        error = null
                                    } catch (_: Exception) {
                                        error = "Could not approve candidate"
                                    }
                                }
                            }) { Text("Approve") }
                            Button(onClick = {
                                scope.launch {
                                    try {
                                        repository.resolveCandidate(candidate.id, false)
                                        candidates = candidates.filter { it.id != candidate.id }
                                        error = null
                                    } catch (_: Exception) {
                                        error = "Could not reject candidate"
                                    }
                                }
                            }) { Text("Reject") }
                        }
                    }
                }
            }
        }
        error?.let { Text(it) }
    }
}
