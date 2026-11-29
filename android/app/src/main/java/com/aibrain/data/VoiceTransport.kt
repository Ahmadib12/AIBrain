package com.aibrain.data

import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.AudioManager
import android.media.MediaRecorder
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Authenticated one-turn PCM voice transport. The caller must obtain explicit
 * microphone permission and explicit audio consent before constructing/starting.
 */
class VoiceTransport(
    private val client: OkHttpClient,
    baseUrl: String,
    private val token: String,
    private val speechProviderId: String,
    private val speechOutputProviderId: String? = null,
    private val onStatus: (String) -> Unit,
    private val onTranscript: (String) -> Unit,
    private val onResponse: (String) -> Unit,
    private val onError: (String) -> Unit,
    private val onComplete: () -> Unit,
) {
    private val baseUri = java.net.URI(baseUrl.trimEnd('/') + "/")
    private val base = baseUri.toString().trimEnd('/')
    private val json = Json { ignoreUnknownKeys = true }
    private val stopped = AtomicBoolean(false)
    @Volatile private var socket: WebSocket? = null
    @Volatile private var recorder: AudioRecord? = null
    @Volatile private var captureThread: Thread? = null
    @Volatile private var sessionId: String? = null
    @Volatile private var audioTrack: AudioTrack? = null

    init {
        require(
            baseUri.scheme == "https" ||
                (baseUri.scheme == "http" && baseUri.host in setOf("localhost", "127.0.0.1", "::1")),
        ) { "Voice transport requires HTTPS outside loopback" }
        require(baseUri.path.isNullOrEmpty() || baseUri.path == "/") {
            "Voice API base URL must be an origin only"
        }
        require(baseUri.userInfo == null && baseUri.query == null && baseUri.fragment == null) {
            "Voice API base URL must not contain credentials, query, or fragment"
        }
    }

    fun start() {
        if (stopped.get()) return
        require(token.isNotBlank()) { "An authenticated session is required" }
        require(speechProviderId.matches(Regex("[a-z0-9_-]{1,80}"))) {
            "Invalid speech provider selection"
        }
        try {
            val createBody = json.encodeToString(
                VoiceSessionCreateRequest(
                    explicit_audio_consent = true,
                    use_memory = false,
                ),
            ).toRequestBody("application/json".toMediaType())
            val createRequest = Request.Builder()
                .url("$base/api/v1/voice/sessions")
                .header("Authorization", "Bearer $token")
                .post(createBody)
                .build()
            val createdSessionId = client.newCall(createRequest).execute().use { response ->
                if (!response.isSuccessful) {
                    throw IllegalStateException("Could not create voice session (HTTP ${response.code})")
                }
                val body = response.body?.string() ?: error("Voice session response was empty")
                Json.parseToJsonElement(body).jsonObject["session_id"]?.jsonPrimitive?.content
                    ?: error("Voice session response was invalid")
            }
            sessionId = createdSessionId
            if (stopped.get()) {
                closeRemoteSession(createdSessionId)
                sessionId = null
                onComplete()
                return
            }
            val wsUrl = base.replaceFirst("https://", "wss://")
                .replaceFirst("http://", "ws://") +
                "/api/v1/voice/sessions/$createdSessionId/stream"
            val request = Request.Builder()
                .url(wsUrl)
                .header("Authorization", "Bearer $token")
                .build()
            socket = client.newWebSocket(request, object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: okhttp3.Response) {
                    if (stopped.get()) {
                        webSocket.close(1000, "Cancelled before connection")
                        sessionId?.let(::closeRemoteSession)
                        sessionId = null
                        onComplete()
                        return
                    }
                    val startPayload = buildJsonObject {
                        put("type", "start")
                        put("speech_provider_id", speechProviderId)
                        put("audio_format", "pcm_s16le_16000_mono")
                        speechOutputProviderId?.let { put("speech_output_provider_id", it) }
                    }
                    if (!webSocket.send(startPayload.toString())) {
                        onError("Voice transport rejected the start frame")
                        webSocket.close(1000, "Start frame rejected")
                        sessionId?.let(::closeRemoteSession)
                        sessionId = null
                        return
                    }
                    onStatus("Connected; waiting for voice server")
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    val event = runCatching { Json.parseToJsonElement(text).jsonObject }.getOrNull()
                    when (event?.get("type")?.jsonPrimitive?.content) {
                        "ready" -> startCapture()
                        "turn.completed" -> {
                            event["transcript"]?.jsonObject?.get("text")?.jsonPrimitive?.content?.let(onTranscript)
                            event["response"]?.jsonObject?.get("content")?.jsonPrimitive?.content?.let(onResponse)
                        }
                        "error" -> {
                            stopped.set(true)
                            stopCapture()
                            stopPlayback()
                            onError("The voice turn was rejected by the server")
                            onComplete()
                        }
                        "turn.end" -> {
                            stopCapture()
                            stopPlayback()
                            socket = null
                            sessionId = null
                            onStatus("Voice turn complete")
                            onComplete()
                        }
                    }
                }

                override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                    try {
                        var output = audioTrack
                        if (output == null) {
                            val minimum = AudioTrack.getMinBufferSize(24_000, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
                            check(minimum > 0) { "Audio output is unavailable" }
                            output = AudioTrack(AudioManager.STREAM_MUSIC, 24_000, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(minimum * 2, 8192), AudioTrack.MODE_STREAM)
                            output.play()
                            audioTrack = output
                        }
                        val chunk = bytes.toByteArray()
                        var offset = 0
                        while (offset < chunk.size) {
                            val written = output.write(chunk, offset, chunk.size - offset, AudioTrack.WRITE_BLOCKING)
                            check(written > 0) { "Audio output failed" }
                            offset += written
                        }
                    } catch (failure: Throwable) {
                        onError("Could not play the assistant voice response")
                        stopPlayback()
                    }
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: okhttp3.Response?) {
                    stopCapture()
                    stopPlayback()
                    sessionId?.let(::closeRemoteSession)
                    sessionId = null
                    socket = null
                    if (!stopped.get()) onError("Voice transport failed")
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    stopCapture()
                    stopPlayback()
                    socket = null
                    if (!stopped.get() && code != 1000) onError("Voice transport closed")
                }
            })
        } catch (failure: Throwable) {
            sessionId?.let(::closeRemoteSession)
            sessionId = null
            onError(failure.message?.take(240) ?: "Voice session could not start")
        }
    }

    fun stop() {
        if (!stopped.compareAndSet(false, true)) return
        stopCapture()
        socket?.send("""{"type":"end"}""")
        onStatus("Finishing voice turn…")
    }

    fun cancel() {
        stopped.set(true)
        stopCapture()
        stopPlayback()
        socket?.close(1000, "User cancelled")
        val activeSessionId = sessionId
        if (activeSessionId != null) {
            Thread({ closeRemoteSession(activeSessionId) }, "aibrain-voice-revoke").apply {
                isDaemon = true
                start()
            }
        }
        socket = null
        sessionId = null
        onStatus("Voice turn cancelled")
        onComplete()
    }

    private fun startCapture() {
        if (stopped.get()) return
        val sampleRate = 16_000
        val channel = AudioFormat.CHANNEL_IN_MONO
        val encoding = AudioFormat.ENCODING_PCM_16BIT
        val minimum = AudioRecord.getMinBufferSize(sampleRate, channel, encoding)
        if (minimum <= 0) {
            onError("This device does not support 16 kHz microphone capture")
            cancel()
            return
        }
        try {
            val audio = AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                sampleRate,
                channel,
                encoding,
                maxOf(minimum * 2, 8192),
            )
            check(audio.state == AudioRecord.STATE_INITIALIZED) {
                "Microphone could not be initialized"
            }
            recorder = audio
            audio.startRecording()
            captureThread = Thread({
                val buffer = ByteArray(4096)
                try {
                    while (!stopped.get()) {
                        val count = audio.read(buffer, 0, buffer.size)
                        if (count < 0) throw IllegalStateException("Microphone read failed")
                        if (count > 0 && !stopped.get()) {
                            val activeSocket = socket ?: break
                            if (activeSocket.queueSize() > 512L * 1024L) {
                                onError("Voice network is too slow; capture was stopped to bound memory")
                                cancel()
                                break
                            }
                            if (!activeSocket.send(ByteString.of(*buffer.copyOf(count)))) {
                                onError("Voice transport is no longer accepting audio")
                                cancel()
                                break
                            }
                        }
                    }
                } catch (failure: Throwable) {
                    if (!stopped.get()) onError("Microphone capture stopped unexpectedly")
                } finally {
                    runCatching { audio.stop() }
                    audio.release()
                }
            }, "aibrain-voice-capture").apply {
                isDaemon = true
                start()
            }
            onStatus("Listening — tap Stop when finished")
        } catch (failure: Throwable) {
            onError(failure.message?.take(240) ?: "Microphone capture failed")
            cancel()
        }
    }

    private fun stopPlayback() {
        val output = audioTrack
        audioTrack = null
        runCatching { output?.stop() }
        runCatching { output?.release() }
    }
    private fun closeRemoteSession(id: String) {
        runCatching {
            val request = Request.Builder()
                .url("$base/api/v1/voice/sessions/$id")
                .header("Authorization", "Bearer $token")
                .delete()
                .build()
            client.newCall(request).execute().close()
        }
    }
    private fun stopCapture() {
        val active = recorder
        recorder = null
        runCatching { active?.stop() }
        captureThread?.interrupt()
        captureThread = null
    }
}
