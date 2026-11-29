package com.aibrain.ui

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import java.util.Locale

class VoiceController(context: Context) : RecognitionListener, TextToSpeech.OnInitListener {
    private var recognition: SpeechRecognizer? =
        if (SpeechRecognizer.isRecognitionAvailable(context)) {
            SpeechRecognizer.createSpeechRecognizer(context)
        } else null
    private var tts: TextToSpeech? = TextToSpeech(context, this)
    var listening = false
        private set
    var onTranscript: (String) -> Unit = {}
    var onError: (String) -> Unit = {}
    var onListeningChanged: (Boolean) -> Unit = {}
    val speechRecognitionAvailable: Boolean
        get() = recognition != null

    init {
        recognition?.setRecognitionListener(this)
    }

    fun startListening(locale: Locale = Locale.getDefault()) {
        val service = recognition
        if (service == null) {
            listening = false
            onListeningChanged(false)
            onError("Speech recognition is unavailable on this device")
            return
        }
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, locale.toLanguageTag())
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
        }
        listening = true
        onListeningChanged(true)
        service.startListening(intent)
    }

    fun stopListening() {
        listening = false
        onListeningChanged(false)
        recognition?.stopListening()
    }

    fun speak(text: String, locale: Locale = Locale.getDefault()) {
        tts?.language = locale
        tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "aibrain-response")
    }

    fun stopSpeaking() {
        tts?.stop()
    }

    fun release() {
        stopListening()
        stopSpeaking()
        recognition?.destroy()
        recognition = null
        tts?.shutdown()
        tts = null
    }

    override fun onInit(status: Int) = Unit
    override fun onReadyForSpeech(params: Bundle?) = Unit
    override fun onBeginningOfSpeech() = Unit
    override fun onRmsChanged(rmsdB: Float) = Unit
    override fun onBufferReceived(buffer: ByteArray?) = Unit
    override fun onEndOfSpeech() {
        listening = false
        onListeningChanged(false)
    }
    override fun onPartialResults(partialResults: Bundle?) {
        partialResults
            ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
            ?.firstOrNull()
            ?.let(onTranscript)
    }
    override fun onResults(results: Bundle?) {
        listening = false
        onListeningChanged(false)
        results
            ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
            ?.firstOrNull()
            ?.let(onTranscript)
    }
    override fun onError(error: Int) {
        listening = false
        onListeningChanged(false)
        onError("Speech recognition unavailable")
    }
    override fun onEvent(eventType: Int, params: Bundle?) = Unit
}
