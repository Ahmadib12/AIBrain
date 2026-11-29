package com.aibrain.ui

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
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.platform.LocalContext
import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.aibrain.data.AIBrainRepository
import com.aibrain.data.ChatResponse
import com.aibrain.data.CoordinationPlan
import com.aibrain.data.MemoryCandidate
import kotlinx.coroutines.launch
import retrofit2.HttpException

@Composable
fun AIBrainNavigation(repository: AIBrainRepository) {
    val nav = rememberNavController()
    val scope = rememberCoroutineScope()
    var selected by remember { mutableStateOf("conversation") }
    Column(modifier = Modifier.fillMaxSize()) {
        NavHost(
            navController = nav,
            startDestination = if (repository.sessionStore.token() == null) "login" else "conversation",
            modifier = Modifier.weight(1f),
        ) {
            composable("login") {
                LoginScreen(
                    onLogin = { email, password ->
                        try {
                            repository.login(email, password)
                            nav.navigate("conversation") {
                                popUpTo("login") { inclusive = true }
                            }
                        } catch (_: Exception) {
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
                            } catch (exception: Exception) {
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
            var messages by remember { mutableStateOf(listOf<ChatResponse>()) }
            var error by remember { mutableStateOf<String?>(null) }
            val scope = rememberCoroutineScope()
            val context = LocalContext.current
            val voice = remember(context) { VoiceController(context) }
            var listening by remember { mutableStateOf(false) }
            voice.onTranscript = { transcript ->
                message = transcript
            }
            voice.onError = { error = it }
            Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
                Row(modifier = Modifier.fillMaxWidth()) {
                    Button(onClick = onLogout) { Text("Logout") }
                }
                LazyColumn(modifier = Modifier.weight(1f)) {
                    items(messages) { response ->
                        Card(modifier = Modifier.fillMaxWidth().padding(8.dp)) {
                            Column(modifier = Modifier.padding(12.dp)) {
                                Text(response.content)
                                Text("${response.provider_id}/${response.model_id}")
                                Row {
                                    Button(onClick = { voice.speak(response.content) }) {
                                        Text("Speak")
                                    }
                                    Button(onClick = { voice.stopSpeaking() }) {
                                        Text("Stop")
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
                Button(
                    onClick = {
                        val submitted = message
                        message = ""
                        repository.sessionStore.clearDraft()
                        scope.launch {
                            try {
                                val response = repository.chat(submitted, null, null)
                                messages = messages + response
                                error = null
                            } catch (exception: Exception) {
                                error = "Could not send message"
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Send")
                }
                error?.let { Text(it) }
            }
        }

        @Composable
        private fun AgentsScreen(repository: AIBrainRepository) {
            var request by remember { mutableStateOf("") }
            var plans by remember { mutableStateOf(listOf<CoordinationPlan>()) }
            var error by remember { mutableStateOf<String?>(null) }
            val scope = rememberCoroutineScope()
            Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
                OutlinedTextField(
                    value = request,
                    onValueChange = { request = it },
                    label = { Text("Agent task") },
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    onClick = {
                        val submitted = request
                        request = ""
                        scope.launch {
                            try {
                                val plan = repository.createPlan(submitted)
                                plans = plans + plan
                            } catch (exception: Exception) {
                                error = "Could not create plan"
                            }
                        }
                    },
                ) {
                    Text("Create plan")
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
            val scope = rememberCoroutineScope()
            Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
                Button(
                    onClick = {
                        scope.launch {
                            try {
                                candidates = repository.memoryCandidates()
                                error = null
                            } catch (exception: Exception) {
                                error = "Could not load memory candidates"
                            }
                        }
                    },
                ) {
                    Text("Refresh candidates")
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
                                            } catch (exception: Exception) {
                                                error = "Could not approve candidate"
                                            }
                                        }
                                    }) { Text("Approve") }
                                    Button(onClick = {
                                        scope.launch {
                                            try {
                                                repository.resolveCandidate(candidate.id, false)
                                                candidates = candidates.filter { it.id != candidate.id }
                                            } catch (exception: Exception) {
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
    }
}
