package com.aibrain.desktop

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import java.net.URI
import java.net.http.HttpClient
import java.net.http.WebSocket
import java.nio.ByteBuffer
import java.time.Duration
import java.util.concurrent.CompletionStage
import java.util.concurrent.CompletableFuture
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.TimeUnit
import javax.sound.sampled.AudioFormat
import javax.sound.sampled.AudioSystem
import javax.sound.sampled.DataLine
import javax.sound.sampled.SourceDataLine
import javax.sound.sampled.TargetDataLine

/** Two-party AGLI transport. Microphone capture begins only on explicit user action. */
class DesktopLiveTranslationTransport(
    baseUrl: String,
    private val token: String,
    private val sessionId: String,
    private val onStatus: (String) -> Unit,
    private val onTranslatedText: (String) -> Unit,
    private val onError: (String) -> Unit,
) {
    private val base = URI(baseUrl.trimEnd('/') + "/")
    private val http = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(15))
        .followRedirects(HttpClient.Redirect.NEVER)
        .build()
    private val json = Json { ignoreUnknownKeys = true; isLenient = false }
    private val stopped = AtomicBoolean(false)
    private val connecting = AtomicBoolean(false)
    private val connectionGeneration = AtomicLong(0)
    private val ready = AtomicBoolean(false)
    private val capturing = AtomicBoolean(false)
    private val clientSequence = AtomicLong(1)
    private val serverSequence = AtomicLong(1)
    @Volatile private var socket: WebSocket? = null
    @Volatile private var microphone: TargetDataLine? = null
    @Volatile private var captureThread: Thread? = null
    @Volatile private var playback: SourceDataLine? = null
    private val incomingText = StringBuilder()

    init {
        require(token.isNotBlank()) { "A signed-in session is required" }
        require(sessionId.matches(Regex("[0-9a-fA-F-]{36}"))) { "Invalid live session ID" }
        require(base.scheme.equals("https", true) || base.host in setOf("localhost", "127.0.0.1", "::1")) {
            "Live translation requires HTTPS outside loopback"
        }
        require(base.path.isNullOrEmpty() || base.path == "/") { "API base URL must be an origin only" }
        require(base.userInfo == null && base.query == null && base.fragment == null) {
            "API base URL must not contain credentials, query, or fragment"
        }
    }

    fun connect() {
        check(!stopped.get()) { "Live translation transport has been stopped" }
        check(socket == null && connecting.compareAndSet(false, true)) {
            "Live translation is already connecting or connected"
        }
        ready.set(false)
        capturing.set(false)
        clientSequence.set(1L)
        serverSequence.set(1L)
        val generation = connectionGeneration.incrementAndGet()
        val wsUri = URI(
            (if (base.scheme.equals("https", true)) "wss" else "ws") +
                "://" + base.rawAuthority + "/api/v1/agli/live-sessions/$sessionId/stream"
        )
        http.newWebSocketBuilder()
            .connectTimeout(Duration.ofSeconds(15))
            .header("Authorization", "Bearer $token")
            .buildAsync(wsUri, Listener(generation))
            .whenComplete { ws, failure ->
                if (generation != connectionGeneration.get()) {
                    if (ws != null) ws.sendClose(WebSocket.NORMAL_CLOSURE, "Superseded connection")
                    return@whenComplete
                }
                connecting.set(false)
                if (failure != null) fail(failure)
                else if (stopped.get()) {
                    ws.sendClose(WebSocket.NORMAL_CLOSURE, "Cancelled before connection")
                } else {
                    socket = ws
                    onStatus("Connecting to the other participant…")
                }
            }
    }

    fun startUtterance() {
        check(ready.get()) { "Wait until both participants are connected" }
        check(!stopped.get()) { "Live translation has ended" }
        if (!capturing.compareAndSet(false, true)) return
        val format = AudioFormat(16_000f, 16, 1, true, false)
        val info = DataLine.Info(TargetDataLine::class.java, format)
        if (!AudioSystem.isLineSupported(info)) {
            capturing.set(false)
            fail(IllegalStateException("A 16 kHz mono microphone is unavailable"))
            return
        }
        try {
            val line = AudioSystem.getLine(info) as TargetDataLine
            line.open(format, 16_384)
            line.start()
            microphone = line
            captureThread = Thread({
                val buffer = ByteArray(4096)
                try {
                    while (capturing.get() && !stopped.get()) {
                        val count = line.read(buffer, 0, buffer.size)
                        if (count < 0) throw IllegalStateException("Microphone read failed")
                        if (count > 0 && capturing.get() && !stopped.get()) {
                            val sequence = clientSequence.getAndIncrement()
                            val framed = ByteBuffer.allocate(8 + count).putLong(sequence).put(buffer, 0, count).flip() as ByteBuffer
                            socket?.sendBinary(framed, true)
                                ?.get(5, TimeUnit.SECONDS)
                        }
                    }
                } catch (failure: Throwable) {
                    if (capturing.get() && !stopped.get()) fail(failure)
                } finally {
                    runCatching { line.stop() }
                    runCatching { line.close() }
                }
            }, "aibrain-agli-capture").apply {
                isDaemon = true
                start()
            }
            onStatus("Listening — click Stop speaking when finished")
        } catch (failure: Throwable) {
            capturing.set(false)
            fail(failure)
        }
    }

    fun stopUtterance() {
        if (!capturing.compareAndSet(true, false)) return
        stopMicrophone()
        val sequence = clientSequence.getAndIncrement()
        socket?.sendText("""{"type":"utterance.end","sequence":$sequence}""", true)
        onStatus("Translating your utterance…")
    }

    /** Reconnect explicitly after a recoverable close; the server re-authenticates
     * the bearer token and issues fresh fencing and sequence cursors. */
    fun reconnect() {
        check(!stopped.get()) { "Live translation was explicitly disconnected" }
        check(socket == null && !connecting.get()) { "Close the current connection before reconnecting" }
        connect()
    }

    fun disconnect() {
        if (!stopped.compareAndSet(false, true)) return
        ready.set(false)
        capturing.set(false)
        stopMicrophone()
        stopPlayback()
        socket?.sendClose(WebSocket.NORMAL_CLOSURE, "Participant disconnected")
        socket = null
        onStatus("Disconnected from live translation")
    }

    private fun stopMicrophone() {
        val line = microphone
        microphone = null
        runCatching { line?.stop() }
        runCatching { line?.close() }
        val thread = captureThread
        captureThread = null
        thread?.interrupt()
        if (thread != null && thread !== Thread.currentThread()) {
            runCatching { thread.join(5_000) }
        }
    }

    private fun playAudio(bytes: ByteArray) {
        if (stopped.get() || bytes.isEmpty()) return
        try {
            var output = playback
            if (output == null) {
                val format = AudioFormat(24_000f, 16, 1, true, false)
                val info = DataLine.Info(SourceDataLine::class.java, format)
                if (!AudioSystem.isLineSupported(info)) {
                    onError("A 24 kHz mono speaker output is unavailable")
                    return
                }
                output = AudioSystem.getLine(info) as SourceDataLine
                output.open(format, 16_384)
                output.start()
                playback = output
            }
            output.write(bytes, 0, bytes.size)
        } catch (failure: Throwable) {
            fail(failure)
        }
    }

    private fun stopPlayback() {
        val output = playback
        playback = null
        runCatching { output?.stop() }
        runCatching { output?.flush() }
        runCatching { output?.close() }
    }

    private fun recoveryMessage(code: Int, reason: String): String = when (code) {
        4410 -> "Shared coordination is temporarily unavailable. Reconnect when the service is restored."
        4411 -> "Your transport lease expired. Reconnect to obtain a fresh secure connection."
        4412 -> "This live session ended, expired, or its consent was withdrawn. Start a new session if appropriate."
        4413 -> "The other participant or delivery path is unavailable. Reconnect before continuing."
        4414 -> "The live connection must be re-established. Interrupted audio will not be replayed."
        4401 -> "Your sign-in expired. Sign in again."
        4403 -> "The secure connection or origin was rejected."
        4404 -> "This live session is unavailable or no longer exists."
        4400 -> "The utterance was rejected. You can try a new utterance if the session remains active."
        else -> if (reason.startsWith("AGLI_RECOVERY:")) {
            "The live connection needs recovery. Reconnect before continuing."
        } else {
            "Live translation connection closed (code $code). Reconnect before continuing."
        }
    }

    private fun fail(failure: Throwable) {
        if (stopped.get()) return
        ready.set(false)
        connecting.set(false)
        capturing.set(false)
        stopMicrophone()
        stopPlayback()
        val failedSocket = socket
        socket = null
        runCatching { failedSocket?.sendClose(WebSocket.NORMAL_CLOSURE, "Reconnect required") }
        onError(failure.message?.take(240) ?: "Live translation failed; reconnect before continuing")
    }

    private inner class Listener(private val generation: Long) : WebSocket.Listener {
        override fun onOpen(webSocket: WebSocket) {
            if (generation != connectionGeneration.get()) {
                webSocket.sendClose(WebSocket.NORMAL_CLOSURE, "Superseded connection")
                return
            }
            connecting.set(false)
            socket = webSocket
            if (stopped.get()) {
                webSocket.sendClose(WebSocket.NORMAL_CLOSURE, "Cancelled before connection")
                return
            }
            val start = buildJsonObject {
                put("type", "start")
                put("audio_format", "pcm_s16le_16000_mono")
                put("protocol_version", 1)
            }
            webSocket.sendText(start.toString(), true)
            webSocket.request(1)
        }

        override fun onText(
            webSocket: WebSocket,
            data: CharSequence,
            last: Boolean,
        ): CompletionStage<*>? {
            if (generation != connectionGeneration.get() || socket !== webSocket || stopped.get()) return CompletableFuture.completedFuture(null)
            synchronized(incomingText) {
                incomingText.append(data)
                if (last) {
                    val event = runCatching {
                        json.parseToJsonElement(incomingText.toString()).jsonObject
                    }.getOrNull()
                    incomingText.setLength(0)
                    val type = event?.get("type")?.jsonPrimitive?.contentOrNull
                    val sequence = event?.get("event_sequence")?.jsonPrimitive?.contentOrNull?.toLongOrNull()
                    if ((type == "ready" || type == "waiting") && sequence != null) {
                        serverSequence.set(sequence)
                    }
                    if (sequence != null) {
                        if (sequence != serverSequence.getAndIncrement()) {
                            fail(IllegalStateException("Server event sequence is invalid"))
                            webSocket.request(1)
                            return CompletableFuture.completedFuture(null)
                        }
                    } else if (type != "error") {
                        fail(IllegalStateException("Server event is missing its sequence"))
                        webSocket.request(1)
                        return CompletableFuture.completedFuture(null)
                    }
                    if (type == "ready" || type == "waiting") {
                        event?.get("next_client_sequence")?.jsonPrimitive?.contentOrNull?.toLongOrNull()?.let(clientSequence::set)
                        event?.get("next_server_event_sequence")?.jsonPrimitive?.contentOrNull?.toLongOrNull()?.let(serverSequence::set)
                    }
                    when (type) {
                        "ready", "participant.connected" -> {
                            ready.set(true)
                            onStatus("Connected — hold a conversation using Push to talk")
                        }
                        "waiting" -> {
                            ready.set(false)
                            capturing.set(false)
                            stopMicrophone()
                            stopPlayback()
                            onStatus("Waiting for the other participant to connect…")
                        }
                        "peer.disconnected" -> {
                            ready.set(false)
                            capturing.set(false)
                            stopMicrophone()
                            stopPlayback()
                            onStatus("Other participant disconnected — waiting for them to reconnect")
                        }
                        "peer.connected" -> {
                            ready.set(true)
                            onStatus("Connected — the other participant reconnected; ready for translation")
                        }
                        "session.ping" -> Unit
                        "utterance.translated" -> {
                            event?.get("translated_text")?.jsonPrimitive?.contentOrNull?.let(onTranslatedText)
                            onStatus("Translated audio is being delivered to the other participant")
                        }
                        "utterance.end" -> onStatus("Ready for the next utterance")
                        "session.closed" -> {
                            ready.set(false)
                            onStatus("The session owner ended the translation")
                            disconnect()
                        }
                        "error" -> onError("The server could not translate this utterance")
                    }
                }
            }
            webSocket.request(1)
            return null
        }

        override fun onBinary(
            webSocket: WebSocket,
            data: ByteBuffer,
            last: Boolean,
        ): CompletionStage<*>? {
            if (generation != connectionGeneration.get() || socket !== webSocket || stopped.get()) return CompletableFuture.completedFuture(null)
            val bytes = ByteArray(data.remaining())
            data.get(bytes)
            if (bytes.size <= 8) {
                fail(IllegalStateException("Invalid sequenced audio event"))
                webSocket.request(1)
                return CompletableFuture.completedFuture(null)
            }
            val sequence = ByteBuffer.wrap(bytes, 0, 8).long
            if (sequence != serverSequence.getAndIncrement()) {
                fail(IllegalStateException("Server audio sequence is invalid"))
                webSocket.request(1)
                return CompletableFuture.completedFuture(null)
            }
            playAudio(bytes.copyOfRange(8, bytes.size))
            webSocket.request(1)
            return null
        }

        override fun onClose(webSocket: WebSocket, statusCode: Int, reason: String): CompletionStage<*>? {
            if (generation != connectionGeneration.get()) return null
            connecting.set(false)
            if (socket !== webSocket) return null
            ready.set(false)
            capturing.set(false)
            stopMicrophone()
            stopPlayback()
            socket = null
            if (!stopped.get()) onError(recoveryMessage(statusCode, reason))
            return null
        }

        override fun onError(webSocket: WebSocket, error: Throwable) {
            if (generation == connectionGeneration.get() && socket === webSocket && !stopped.get()) fail(error)
        }
    }
}
