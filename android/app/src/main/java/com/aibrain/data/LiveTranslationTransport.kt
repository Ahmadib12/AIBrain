package com.aibrain.data

import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONObject
import java.net.URI
import java.nio.ByteBuffer
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

/** Two-party AGLI transport. Capture is started only by an explicit push-to-talk action. */
class LiveTranslationTransport(
    client: OkHttpClient,
    baseUrl: String,
    private val token: String,
    private val sessionId: String,
    private val onStatus: (String) -> Unit,
    private val onTranslation: (String) -> Unit,
    private val onError: (String) -> Unit,
) {
    private val http = client
    private val baseUri = URI(baseUrl.trimEnd('/') + "/")
    private val stopped = AtomicBoolean(false)
    private val connecting = AtomicBoolean(false)
    private val connectionGeneration = AtomicLong(0)
    private val capturing = AtomicBoolean(false)
    private val clientSequence = AtomicLong(1)
    private val serverSequence = AtomicLong(1)
    @Volatile private var socket: WebSocket? = null
    @Volatile private var recorder: AudioRecord? = null
    @Volatile private var captureThread: Thread? = null
    @Volatile private var playback: AudioTrack? = null
    @Volatile private var ready = false

    init {
        require(token.isNotBlank()) { "An authenticated session is required" }
        require(sessionId.matches(Regex("[0-9a-fA-F-]{36}"))) { "Invalid live session ID" }
        require(baseUri.scheme == "https" ||
            (baseUri.scheme == "http" && baseUri.host in setOf("localhost", "127.0.0.1", "::1"))) {
            "Live translation requires HTTPS outside loopback"
        }
        require(baseUri.path.isNullOrEmpty() || baseUri.path == "/") {
            "API base URL must be an origin only"
        }
        require(baseUri.userInfo == null && baseUri.query == null && baseUri.fragment == null) {
            "API base URL must not contain credentials, query, or fragment"
        }
    }

    fun connect() {
        check(!stopped.get()) { "Live translation transport has ended" }
        check(socket == null && connecting.compareAndSet(false, true)) {
            "Live translation is already connecting or connected"
        }
        ready = false
        capturing.set(false)
        clientSequence.set(1L)
        serverSequence.set(1L)
        val generation = connectionGeneration.incrementAndGet()
        val scheme = if (baseUri.scheme == "https") "wss" else "ws"
        val url = "$scheme://${baseUri.rawAuthority}/api/v1/agli/live-sessions/$sessionId/stream"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $token")
            .build()
        val newSocket = http.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (generation != connectionGeneration.get()) {
                    webSocket.close(1000, "Superseded connection")
                    return
                }
                connecting.set(false)
                socket = webSocket
                if (stopped.get()) {
                    webSocket.close(1000, "Cancelled before connection")
                    return
                }
                webSocket.send(
                    JSONObject()
                        .put("type", "start")
                        .put("audio_format", "pcm_s16le_16000_mono")
                        .put("protocol_version", 1)
                        .toString(),
                )
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                if (generation != connectionGeneration.get() || socket !== webSocket || stopped.get()) return
                val event = runCatching { JSONObject(text) }.getOrNull() ?: return
                val type = event.optString("type")
                if ((type == "ready" || type == "waiting") && event.has("event_sequence")) {
                    serverSequence.set(event.optLong("event_sequence", 1L))
                }
                if (event.has("event_sequence")) {
                    val received = event.optLong("event_sequence", -1L)
                    if (received != serverSequence.getAndIncrement()) {
                        fail(IllegalStateException("Server event sequence is invalid"))
                        return
                    }
                } else if (type != "error") {
                    fail(IllegalStateException("Server event is missing its sequence"))
                    return
                }
                if (type == "ready" || type == "waiting") {
                    if (event.has("next_client_sequence")) {
                        clientSequence.set(event.optLong("next_client_sequence", 1L))
                    }
                    if (event.has("next_server_event_sequence")) {
                        serverSequence.set(event.optLong("next_server_event_sequence", 1L))
                    }
                }
                when (type) {
                    "ready", "participant.connected" -> {
                        ready = true
                        onStatus("Connected — ready for live translation")
                    }
                    "waiting" -> {
                        ready = false
                        capturing.set(false)
                        stopCapture()
                        stopPlayback()
                        onStatus("Waiting for the other participant to connect…")
                    }
                    "peer.disconnected" -> {
                        ready = false
                        capturing.set(false)
                        stopCapture()
                        stopPlayback()
                        onStatus("Other participant disconnected — waiting for them to reconnect")
                    }
                    "peer.connected" -> {
                        ready = true
                        onStatus("Connected — the other participant reconnected; ready for translation")
                    }
                    "session.ping" -> Unit
                    "utterance.translated" -> {
                        onTranslation(event.optString("translated_text"))
                        onStatus("Translated audio is being delivered")
                    }
                    "utterance.end" -> onStatus("Ready for the next utterance")
                    "session.closed" -> {
                        onStatus("The session owner ended the translation")
                        disconnect()
                    }
                    "error" -> onError("The server could not translate this utterance")
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (generation != connectionGeneration.get() || socket !== webSocket || stopped.get()) return
                val framed = bytes.toByteArray()
                if (framed.size <= 8) {
                    fail(IllegalStateException("Invalid sequenced audio event"))
                    return
                }
                val sequence = ByteBuffer.wrap(framed, 0, 8).long
                if (sequence != serverSequence.getAndIncrement()) {
                    fail(IllegalStateException("Server audio sequence is invalid"))
                    return
                }
                playAudio(framed.copyOfRange(8, framed.size))
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (generation != connectionGeneration.get()) return
                connecting.set(false)
                if (!stopped.get() && socket === webSocket) {
                    ready = false
                    capturing.set(false)
                    stopCapture()
                    stopPlayback()
                    socket = null
                    onError("Network or server connection was lost. Reconnect to continue; interrupted audio will not be replayed.")
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (generation != connectionGeneration.get()) return
                connecting.set(false)
                if (socket !== webSocket) return
                ready = false
                capturing.set(false)
                stopCapture()
                stopPlayback()
                socket = null
                if (!stopped.get()) onError(recoveryMessage(code, reason))
            }
        })
        socket = newSocket
        onStatus("Connecting to the other participant…")
    }

    /** Reconnect explicitly after a recoverable close. The server revalidates
     * the bearer token and supplies fresh fencing and sequence cursors. */
    fun reconnect() {
        check(!stopped.get()) { "Live translation was explicitly disconnected" }
        check(socket == null && !connecting.get()) { "Close the current connection before reconnecting" }
        connect()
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

    fun startUtterance() {
        check(ready) { "Wait until the other participant is connected" }
        check(!stopped.get()) { "Live translation has ended" }
        if (!capturing.compareAndSet(false, true)) return
        val minBuffer = AudioRecord.getMinBufferSize(
            16_000,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuffer <= 0) {
            capturing.set(false)
            fail(IllegalStateException("Microphone capture is unavailable"))
            return
        }
        try {
            val audioRecord = AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                16_000,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuffer, 8_192),
            )
            check(audioRecord.state == AudioRecord.STATE_INITIALIZED) {
                "Microphone could not be initialized"
            }
            recorder = audioRecord
            audioRecord.startRecording()
            captureThread = Thread({
                val buffer = ByteArray(4_096)
                try {
                    while (capturing.get() && !stopped.get()) {
                        val count = audioRecord.read(buffer, 0, buffer.size)
                        if (count < 0) throw IllegalStateException("Microphone read failed")
                        if (count > 0 && capturing.get() && !stopped.get()) {
                            val sequence = clientSequence.getAndIncrement()
                            val framed = ByteBuffer.allocate(8 + count).putLong(sequence).put(buffer, 0, count).array()
                            val frame = ByteString.of(*framed)
                            if (socket?.send(frame) != true) {
                                throw IllegalStateException("Live translation transport is unavailable")
                            }
                        }
                    }
                } catch (failure: Throwable) {
                    if (capturing.get() && !stopped.get()) fail(failure)
                } finally {
                    runCatching { audioRecord.stop() }
                }
            }, "aibrain-agli-capture").apply {
                isDaemon = true
                start()
            }
            onStatus("Listening — press Stop speaking when finished")
        } catch (failure: Throwable) {
            capturing.set(false)
            stopCapture()
            fail(failure)
        }
    }

    fun stopUtterance() {
        if (!capturing.compareAndSet(true, false)) return
        stopCapture()
        val sequence = clientSequence.getAndIncrement()
        if (socket?.send(JSONObject().put("type", "utterance.end").put("sequence", sequence).toString()) != true) {
            fail(IllegalStateException("Could not finish the audio utterance"))
            return
        }
        onStatus("Translating your utterance…")
    }

    fun disconnect() {
        if (!stopped.compareAndSet(false, true)) return
        ready = false
        capturing.set(false)
        stopCapture()
        stopPlayback()
        socket?.close(1000, "Participant disconnected")
        socket = null
        onStatus("Disconnected from live translation")
    }

    private fun stopCapture() {
        val active = recorder
        recorder = null
        runCatching { active?.stop() }
        val thread = captureThread
        captureThread = null
        thread?.interrupt()
        if (thread != null && thread !== Thread.currentThread()) {
            runCatching { thread.join(5_000) }
        }
        active?.release()
    }

    private fun playAudio(bytes: ByteArray) {
        if (stopped.get() || bytes.isEmpty()) return
        try {
            var output = playback
            if (output == null) {
                val minBuffer = AudioTrack.getMinBufferSize(
                    24_000,
                    AudioFormat.CHANNEL_OUT_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                )
                if (minBuffer <= 0) {
                    onError("Speaker playback is unavailable")
                    return
                }
                output = AudioTrack(
                    AudioManager.STREAM_MUSIC,
                    24_000,
                    AudioFormat.CHANNEL_OUT_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    maxOf(minBuffer, 8_192),
                    AudioTrack.MODE_STREAM,
                )
                output.play()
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
        output?.release()
    }

    private fun fail(failure: Throwable) {
        if (stopped.get()) return
        ready = false
        connecting.set(false)
        capturing.set(false)
        stopCapture()
        stopPlayback()
        val failedSocket = socket
        socket = null
        failedSocket?.close(1011, "Reconnect required")
        onError(failure.message?.take(240) ?: "Live translation failed; reconnect before continuing")
    }
}
