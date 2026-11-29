package com.aibrain.desktop

import kotlinx.serialization.json.*
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.net.http.WebSocket
import java.time.Duration
import java.util.concurrent.CompletableFuture
import java.util.concurrent.atomic.AtomicBoolean
import javax.sound.sampled.AudioFormat
import javax.sound.sampled.AudioSystem
import javax.sound.sampled.TargetDataLine

/**
 * One-turn push-to-talk client. Audio is captured only while explicitly started
 * and streamed as PCM16/16 kHz/mono over an authenticated TLS WebSocket.
 */
class DesktopVoiceTransport(
    baseUrl: String,
    private val token: String,
    private val speechProviderId: String,
    private val speechOutputProviderId: String? = null,
    private val languageCode: String = "en",
    private val onStatus: (String) -> Unit,
    private val onTranscript: (String) -> Unit,
    private val onResponse: (String) -> Unit,
    private val onError: (String) -> Unit,
) {
    private val base = URI(baseUrl.trimEnd('/') + "/")
    private val http = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(15))
        .followRedirects(HttpClient.Redirect.NEVER)
        .build()
    private val stopped = AtomicBoolean(false)
    @Volatile private var socket: WebSocket? = null
    @Volatile private var line: TargetDataLine? = null
    @Volatile private var captureThread: Thread? = null
    @Volatile private var playback: javax.sound.sampled.SourceDataLine? = null
    @Volatile private var sessionId: String? = null

    init {
        require(token.isNotBlank()) { "A signed-in session is required" }
        require(speechProviderId.matches(Regex("[a-z0-9_-]{1,80}"))) { "Invalid speech provider selection" }
        require(base.scheme.equals("https", true) || base.host in setOf("localhost", "127.0.0.1", "::1")) {
            "Voice transport requires HTTPS outside loopback"
        }
        require(base.path.isNullOrEmpty() || base.path == "/") {
            "Voice API base URL must be an origin only"
        }
        require(base.userInfo == null && base.query == null && base.fragment == null) {
            "Voice API base URL must not contain credentials, query, or fragment"
        }
    }

    fun start() {
        check(socket == null) { "A voice turn is already active" }
        if (stopped.get()) return
        try {
            val requestBody = buildJsonObject {
                put("mode", "push_to_talk")
                put("language_code", languageCode)
                put("explicit_audio_consent", true)
                put("use_memory", false)
            }.toString()
            val create = HttpRequest.newBuilder(base.resolve("api/v1/voice/sessions"))
                .timeout(Duration.ofSeconds(20))
                .header("Authorization", "Bearer $token")
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(requestBody))
                .build()
            val response = http.send(create, HttpResponse.BodyHandlers.ofString())
            if (response.statusCode() !in 200..299) {
                throw IllegalStateException("Could not create a voice session (HTTP ${response.statusCode()})")
            }
            val id = Json.parseToJsonElement(response.body()).jsonObject["session_id"]
                ?.jsonPrimitive?.contentOrNull ?: error("Voice session response was invalid")
            sessionId = id
            if (stopped.get()) {
                closeRemoteSession(id)
                sessionId = null
                return
            }
            val wsUri = URI(
                (if (base.scheme.equals("https", true)) "wss" else "ws") + "://" +
                    base.rawAuthority + "/api/v1/voice/sessions/$id/stream"
            )
            http.newWebSocketBuilder()
                .connectTimeout(Duration.ofSeconds(15))
                .header("Authorization", "Bearer $token")
                .buildAsync(wsUri, Listener())
                .whenComplete { ws, failure ->
                    if (failure != null) fail(failure)
                    else {
                        socket = ws
                        onStatus("Connected; waiting for server readiness")
                    }
                }
        } catch (failure: Throwable) {
            fail(failure)
        }
    }

    fun stop() {
        if (!stopped.compareAndSet(false, true)) return
        stopCapture()
        socket?.sendText("""{"type":"end"}""", true)
        onStatus("Finishing voice turn…")
    }

    fun cancel() {
        stopped.set(true)
        stopCapture()
        stopPlayback()
        socket?.sendClose(WebSocket.NORMAL_CLOSURE, "User cancelled")
        val activeSessionId = sessionId
        if (activeSessionId != null) Thread({ closeRemoteSession(activeSessionId) }, "aibrain-voice-revoke").apply {
            isDaemon = true
            start()
        }
        socket = null
        sessionId = null
        onStatus("Voice turn cancelled")
    }

    private fun startCaptureWhenReady() {
        val format = AudioFormat(16_000f, 16, 1, true, false)
        val info = javax.sound.sampled.DataLine.Info(TargetDataLine::class.java, format)
        if (!AudioSystem.isLineSupported(info)) {
            fail(IllegalStateException("A 16 kHz mono microphone input is unavailable"))
            return
        }
        try {
            val microphone = AudioSystem.getLine(info) as TargetDataLine
            microphone.open(format, 16_384)
            microphone.start()
            line = microphone
            captureThread = Thread({
                val buffer = ByteArray(4096)
                try {
                    while (!stopped.get()) {
                        val count = microphone.read(buffer, 0, buffer.size)
                        if (count < 0) throw IllegalStateException("Microphone read failed")
                        if (count > 0 && !stopped.get()) {
                            socket?.sendBinary(java.nio.ByteBuffer.wrap(buffer.copyOf(count)), true)?.join()
                        }
                    }
                } catch (failure: Throwable) {
                    if (!stopped.get()) fail(failure)
                } finally {
                    microphone.stop()
                    microphone.close()
                }
            }, "aibrain-voice-capture").apply { isDaemon = true; start() }
            onStatus("Listening — press Stop when finished")
        } catch (failure: Throwable) {
            fail(failure)
        }
    }

    private fun stopCapture() {
        val microphone = line
        line = null
        runCatching { microphone?.stop() }
        runCatching { microphone?.close() }
        captureThread?.interrupt()
        captureThread = null
    }

    private fun stopPlayback() {
        val output = playback
        playback = null
        runCatching { output?.drain() }
        runCatching { output?.stop() }
        runCatching { output?.close() }
    }
    private fun closeRemoteSession(id: String) {
        runCatching {
            val request = HttpRequest.newBuilder(base.resolve("api/v1/voice/sessions/$id"))
                .timeout(Duration.ofSeconds(5))
                .header("Authorization", "Bearer $token")
                .DELETE()
                .build()
            http.send(request, HttpResponse.BodyHandlers.discarding())
        }
    }
    private fun fail(failure: Throwable) {
        stopped.set(true)
        stopCapture()
        stopPlayback()
        runCatching { socket?.sendClose(WebSocket.NORMAL_CLOSURE, "Voice client stopped") }
        sessionId?.let(::closeRemoteSession)
        socket = null
        sessionId = null
        onError(failure.message?.take(240) ?: "Voice turn failed")
    }

    private inner class Listener : WebSocket.Listener {
        private val text = StringBuilder()

        override fun onOpen(webSocket: WebSocket) {
            socket = webSocket
            if (stopped.get()) {
                webSocket.sendClose(WebSocket.NORMAL_CLOSURE, "Cancelled before connection")
                sessionId?.let(::closeRemoteSession)
                sessionId = null
                return
            }
            webSocket.sendText(
                buildJsonObject {
                    put("type", "start")
                    put("speech_provider_id", speechProviderId)
                    put("audio_format", "pcm_s16le_16000_mono")
                    speechOutputProviderId?.let { put("speech_output_provider_id", it) }
                }.toString(),
                true,
            )
            webSocket.request(1)
            onStatus("Voice transport connected")
        }

        override fun onText(webSocket: WebSocket, data: CharSequence, last: Boolean): CompletableFuture<*>? {
            text.append(data)
            if (last) {
                val event = runCatching { Json.parseToJsonElement(text.toString()).jsonObject }.getOrNull()
                text.setLength(0)
                when (event?.get("type")?.jsonPrimitive?.contentOrNull) {
                    "ready" -> startCaptureWhenReady()
                    "turn.completed" -> {
                        event["transcript"]?.jsonObject?.get("text")?.jsonPrimitive?.contentOrNull?.let(onTranscript)
                        event["response"]?.jsonObject?.get("content")?.jsonPrimitive?.contentOrNull?.let(onResponse)
                    }
                    "error" -> {
                        stopped.set(true)
                        onError("The voice turn was rejected by the server")
                    }
                    "turn.end" -> {
                        stopCapture()
                        stopPlayback()
                        onStatus("Voice turn complete")
                        socket = null
                        sessionId = null
                    }
                }
            }
            webSocket.request(1)
            return null
        }

        override fun onBinary(webSocket: WebSocket, data: java.nio.ByteBuffer, last: Boolean): CompletableFuture<*>? {
            try {
                var output = playback
                if (output == null) {
                    val format = AudioFormat(24_000f, 16, 1, true, false)
                    val info = javax.sound.sampled.DataLine.Info(javax.sound.sampled.SourceDataLine::class.java, format)
                    output = AudioSystem.getLine(info) as javax.sound.sampled.SourceDataLine
                    output.open(format)
                    output.start()
                    playback = output
                }
                val bytes = ByteArray(data.remaining())
                data.get(bytes)
                var offset = 0
                while (offset < bytes.size) {
                    val written = output.write(bytes, offset, bytes.size - offset)
                    check(written > 0) { "Audio output stopped accepting data" }
                    offset += written
                }
            } catch (failure: Throwable) {
                onError("Could not play the assistant voice response")
                stopPlayback()
            }
            webSocket.request(1)
            return null
        }

        override fun onError(webSocket: WebSocket, error: Throwable) {
            fail(error)
        }

        override fun onClose(webSocket: WebSocket, statusCode: Int, reason: String): CompletableFuture<*>? {
            stopCapture()
            stopPlayback()
            socket = null
            sessionId = null
            if (!stopped.get() && statusCode != WebSocket.NORMAL_CLOSURE) onError("Voice transport closed")
            return null
        }
    }
}
