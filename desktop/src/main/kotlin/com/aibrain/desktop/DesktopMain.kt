package com.aibrain.desktop

import java.awt.BorderLayout
import java.awt.Dimension
import java.awt.Font
import java.awt.GridBagConstraints
import java.awt.GridBagLayout
import java.awt.GridLayout
import java.awt.Insets
import java.nio.file.Path
import java.nio.file.Files
import javax.swing.*
import kotlinx.serialization.json.*

private class DesktopWindow : JFrame("AIBrain") {
    private val baseUrl = JTextField(System.getenv("AIBRAIN_API_BASE_URL") ?: "https://api.aibrain.invalid/")
    private val email = JTextField()
    private val password = JPasswordField()
    private val vaultPassphrase = JPasswordField()
    private val displayName = JTextField()
    private val transcript = JTextArea()
    private val composer = JTextField()
    private val provider = JComboBox<String>()
    private val voiceProvider = JComboBox<String>()
    private val voiceButton = JButton("Push to talk").apply { isEnabled = false }
    private val liveTranslateButton = JButton("Live translate").apply { isEnabled = false }
    private val liveTalkButton = JButton("Start speaking").apply { isEnabled = false }
    private val liveEndButton = JButton("End translation").apply { isEnabled = false }
    private val status = JLabel("Not connected")
    private val vault = SecureTokenVault(Path.of(System.getProperty("user.home"), ".aibrain", "session.enc"))
    @Volatile private var api: AIBrainApiClient? = null
    @Volatile private var voiceTransport: DesktopVoiceTransport? = null
    @Volatile private var liveTransport: DesktopLiveTranslationTransport? = null
    @Volatile private var liveSessionId: String? = null
    @Volatile private var liveSessionOwner: Boolean = false
    @Volatile private var liveSpeaking: Boolean = false
    @Volatile private var voiceOutputProviderIds: Set<String> = emptySet()
    @Volatile private var token: String? = null
    @Volatile private var sending = false
    @Volatile private var sessionEpoch = 0L
    // Short-lived conversation context; never persisted with the session token.
    private val conversation = mutableListOf<Pair<String, String>>()

    init {
        defaultCloseOperation = DO_NOTHING_ON_CLOSE
        minimumSize = Dimension(900, 640)
        setSize(1100, 760)
        setLocationRelativeTo(null)
        layout = BorderLayout(12, 12)
        add(header(), BorderLayout.NORTH)
        add(authPanel(), BorderLayout.WEST)
        add(chatPanel(), BorderLayout.CENTER)
        add(status, BorderLayout.SOUTH)
        addWindowListener(object : java.awt.event.WindowAdapter() {
            override fun windowClosing(e: java.awt.event.WindowEvent?) {
                if (token != null) {
                    val choice = JOptionPane.showConfirmDialog(this@DesktopWindow,
                        "Log out and revoke this session before closing?", "Close AIBrain",
                        JOptionPane.YES_NO_CANCEL_OPTION)
                    if (choice == JOptionPane.CANCEL_OPTION || choice == JOptionPane.CLOSED_OPTION) return
                    if (choice == JOptionPane.YES_OPTION) logout()
                    else {
                        sessionEpoch++
                        sending = false
                        token = null
                        api = null
                        conversation.clear()
                        status.text = "Session not revoked; local token remains encrypted"
                    }
                }
                voiceTransport?.cancel()
                voiceTransport = null
                liveTransport?.disconnect()
                liveTransport = null
                dispose()
            }
        })
        setVisible(true)
    }

    private fun header(): JPanel = JPanel(BorderLayout()).apply {
        border = BorderFactory.createEmptyBorder(14, 18, 8, 18)
        add(JLabel("AIBrain").apply { font = Font(Font.SANS_SERIF, Font.BOLD, 26) }, BorderLayout.WEST)
        add(JLabel("Your personal intelligence workspace"), BorderLayout.EAST)
    }

    private fun authPanel(): JPanel = JPanel(GridBagLayout()).apply {
        preferredSize = Dimension(300, 0)
        border = BorderFactory.createCompoundBorder(
            BorderFactory.createTitledBorder("Account"),
            BorderFactory.createEmptyBorder(10, 10, 10, 10))
        val c = GridBagConstraints().apply {
            gridx = 0; fill = GridBagConstraints.HORIZONTAL; weightx = 1.0
            insets = Insets(5, 4, 5, 4)
        }
        fun field(label: String, component: JComponent) {
            c.gridy++; add(JLabel(label), c); c.gridy++; add(component, c)
        }
        field("API base URL", baseUrl)
        field("Display name (registration)", displayName)
        field("Email", email)
        field("Account password", password)
        field("Local vault passphrase (12+ characters)", vaultPassphrase)
        c.gridy++
        add(JButton("Sign in").apply { addActionListener { authenticate(false) } }, c)
        c.gridy++
        add(JButton("Create account").apply { addActionListener { authenticate(true) } }, c)
        c.gridy++
        add(JButton("Unlock saved session").apply { addActionListener { unlock() } }, c)
        c.gridy++
        add(JButton("Account & sessions").apply { addActionListener { manageAccount() } }, c)
        c.gridy++
        add(JButton("Log out").apply { addActionListener { logout() } }, c)
        c.gridy++; c.weighty = 1.0; add(Box.createVerticalGlue(), c)
    }

    private fun chatPanel(): JPanel = JPanel(BorderLayout(8, 8)).apply {
        border = BorderFactory.createEmptyBorder(8, 8, 8, 18)
        transcript.isEditable = false
        transcript.lineWrap = true
        transcript.wrapStyleWord = true
        transcript.font = Font(Font.SANS_SERIF, Font.PLAIN, 15)
        add(JScrollPane(transcript), BorderLayout.CENTER)
        val controls = JPanel(BorderLayout(8, 8))
        val leftActions = JPanel()
        leftActions.add(provider)
        leftActions.add(JLabel("Speech"))
        leftActions.add(voiceProvider)
        voiceProvider.addActionListener {
            if (voiceTransport == null) voiceButton.isEnabled = voiceProvider.selectedItem != null
        }
        voiceButton.addActionListener { toggleVoice() }
        leftActions.add(voiceButton)
        liveTranslateButton.addActionListener { startLiveTranslation() }
        liveTalkButton.addActionListener { toggleLiveSpeaking() }
        liveEndButton.addActionListener { endLiveTranslation() }
        leftActions.add(liveTranslateButton)
        leftActions.add(liveTalkButton)
        leftActions.add(liveEndButton)
        leftActions.add(JButton("Multi-agent").apply { addActionListener { createMultiAgentPlan() } })
        leftActions.add(JButton("Plans").apply { addActionListener { manageMultiAgentPlans() } })
        leftActions.add(JButton("Memory").apply { addActionListener { managePersonalMemory() } })
        leftActions.add(JButton("Security").apply { addActionListener { manageSecurity() } })
        leftActions.add(JButton("Automation").apply { addActionListener { manageAutomation() } })
        leftActions.add(JButton("Devices & sync").apply { addActionListener { manageDeviceContinuity() } })
        controls.add(leftActions, BorderLayout.WEST)
        controls.add(composer, BorderLayout.CENTER)
        controls.add(JButton("Send").apply { addActionListener { sendMessage() } }, BorderLayout.EAST)
        composer.addActionListener { sendMessage() }
        add(controls, BorderLayout.SOUTH)
    }

    private fun authenticate(register: Boolean) {
        val authEpoch = sessionEpoch
        val client = runCatching { AIBrainApiClient(baseUrl.text) }.getOrElse { showError(it); return }
        val accountPassword = password.password
        val vaultPassword = vaultPassphrase.password
        if (email.text.isBlank() || accountPassword.isEmpty()) {
            accountPassword.fill('\u0000')
            vaultPassword.fill('\u0000')
            showError(IllegalArgumentException("Email and account password are required")); return
        }
        if (vaultPassword.size < 12) {
            accountPassword.fill('\u0000')
            vaultPassword.fill('\u0000')
            showError(IllegalArgumentException("Use a separate vault passphrase of at least 12 characters")); return
        }
        busy(true)
        Thread {
            try {
                if (register) client.register(email.text.trim(), String(accountPassword), displayName.text.trim())
                val newToken = client.login(email.text.trim(), String(accountPassword))
                if (sessionEpoch != authEpoch) {
                    runCatching { client.logout(newToken) }
                    return@Thread
                }
                vault.save(newToken, vaultPassword)
                accountPassword.fill('\u0000')
                vaultPassword.fill('\u0000')
                SwingUtilities.invokeLater {
                    if (sessionEpoch != authEpoch) {
                        runCatching { vault.clear() }
                        runCatching { client.logout(newToken) }
                        return@invokeLater
                    }
                    sessionEpoch++
                    api = client; token = newToken; status.text = "Signed in"
                    password.text = ""; vaultPassphrase.text = ""
                    loadProviders()
                    loadVoiceProviders()
                    transcript.append("Connected to AIBrain. Your session is encrypted locally.\n")
                    busy(false)
                }
            } catch (error: Throwable) {
                accountPassword.fill('\u0000'); vaultPassword.fill('\u0000')
                SwingUtilities.invokeLater {
                    if (sessionEpoch == authEpoch) {
                        busy(false)
                        showError(error)
                    }
                }
            }
        }.start()
    }

    private fun unlock() {
        val vaultPassword = vaultPassphrase.password
        if (vaultPassword.size < 12) { showError(IllegalArgumentException("Enter your vault passphrase")); return }
        try {
            val saved = vault.load(vaultPassword) ?: error("No saved session exists")
            val client = AIBrainApiClient(baseUrl.text)
            sessionEpoch++
            token = saved; api = client
            vaultPassphrase.text = ""
            status.text = "Saved session unlocked"
            loadProviders()
            loadVoiceProviders()
        } catch (error: Throwable) { showError(error) }
        finally { vaultPassword.fill('\u0000') }
    }

    private fun isCurrentSession(currentToken: String, epoch: Long): Boolean =
        token == currentToken && sessionEpoch == epoch

    private fun invalidateExpiredSession(expiredToken: String, expectedEpoch: Long) {
        if (!isCurrentSession(expiredToken, expectedEpoch)) return
        sessionEpoch++
        sending = false
        liveTransport?.disconnect()
        liveTransport = null
        liveSessionId = null
        liveSessionOwner = false
        liveTalkButton.isEnabled = false
        liveEndButton.isEnabled = false
        liveTranslateButton.isEnabled = false
        token = null
        api = null
        runCatching { vault.clear() }
        SwingUtilities.invokeLater {
            if (token == null && sessionEpoch == expectedEpoch + 1) {
                conversation.clear()
                provider.removeAllItems()
                status.text = "Session expired; sign in again"
            }
        }
    }

    private fun startLiveTranslation() {
        val currentToken = token ?: run {
            showError(IllegalStateException("Sign in before starting live translation")); return
        }
        val client = api ?: return
        val existingSessionId = liveSessionId
        if (existingSessionId != null && liveTransport == null) {
            if (!liveSessionOwner) {
                liveTranslateButton.isEnabled = false
                connectLiveTransport(currentToken, sessionEpoch)
                return
            }
            liveTranslateButton.isEnabled = false
            Thread {
                try {
                    val snapshot = client.liveTranslationSession(currentToken, existingSessionId)
                    val participantJoined = snapshot["target_participant_connected"]?.jsonPrimitive?.booleanOrNull == true
                    SwingUtilities.invokeLater {
                        if (!isCurrentSession(currentToken, sessionEpoch)) return@invokeLater
                        if (participantJoined) {
                            connectLiveTransport(currentToken, sessionEpoch)
                        } else {
                            liveTranslateButton.isEnabled = true
                            status.text = "Waiting for the invited participant to join"
                        }
                    }
                } catch (failure: Throwable) {
                    SwingUtilities.invokeLater {
                        liveTranslateButton.isEnabled = true
                        showError(failure)
                    }
                }
            }.start()
            return
        }
        if (liveTransport != null) {
            showError(IllegalStateException("A live translation session is already connected")); return
        }
        val action = JOptionPane.showOptionDialog(
            this,
            "Create or join a two-person microphone-based translation session. Direct SIM/PSTN call audio requires a separately approved platform or carrier bridge and may not be available.",
            "AGLI live translation",
            JOptionPane.DEFAULT_OPTION,
            JOptionPane.QUESTION_MESSAGE,
            null,
            arrayOf("Create session", "Join session", "Cancel"),
            "Create session",
        )
        if (action !in 0..1) return
        val requestEpoch = sessionEpoch
        liveTranslateButton.isEnabled = false

        if (action == 1) {
            val sessionId = JOptionPane.showInputDialog(this, "Session ID")?.trim()
            if (sessionId.isNullOrBlank()) { liveTranslateButton.isEnabled = true; return }
            val invitation = JOptionPane.showInputDialog(this, "One-time invitation token")?.trim()
            if (invitation.isNullOrBlank()) { liveTranslateButton.isEnabled = true; return }
            val consent = JOptionPane.showConfirmDialog(
                this,
                "I explicitly consent to microphone capture and server-side speech/translation processing for this conversation. If the session is configured for cloud processing, I also consent to that cloud processing. Audio and transcripts are not retained by the AGLI session by default.",
                "Participant audio and processing consent",
                JOptionPane.YES_NO_OPTION,
                JOptionPane.WARNING_MESSAGE,
            )
            if (consent != JOptionPane.YES_OPTION) { liveTranslateButton.isEnabled = true; return }
            Thread {
                try {
                    client.joinLiveTranslation(
                        currentToken, sessionId, invitation,
                        explicitCloudProcessingConsent = true,
                    )
                    liveSessionId = sessionId
                    liveSessionOwner = false
                    liveEndButton.isEnabled = true
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(currentToken, requestEpoch)) {
                            connectLiveTransport(currentToken, requestEpoch)
                        }
                    }
                } catch (failure: Throwable) {
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(currentToken, requestEpoch)) {
                            liveTranslateButton.isEnabled = true
                            status.text = "Could not join live translation"
                            showError(failure)
                        }
                    }
                }
            }.start()
            return
        }

        status.text = "Loading translation capabilities…"
        Thread {
            try {
                val engines = client.agliEngines(currentToken).filter {
                    it["capability"]?.jsonPrimitive?.contentOrNull == "text_translation" &&
                        it["state"]?.jsonPrimitive?.contentOrNull in setOf("available", "verified")
                }
                val speechProfiles = client.voiceProviderProfiles(currentToken).filter { profile ->
                    profile["speech_to_text"]?.jsonPrimitive?.booleanOrNull == true &&
                        profile["text_to_speech"]?.jsonPrimitive?.booleanOrNull == true &&
                        "pcm_s16le_16000_mono" in profile["supported_audio_formats"]?.jsonArray
                            ?.mapNotNull { it.jsonPrimitive.contentOrNull }.orEmpty() &&
                        "pcm_s16le_24000_mono" in profile["supported_output_audio_formats"]?.jsonArray
                            ?.mapNotNull { it.jsonPrimitive.contentOrNull }.orEmpty()
                }
                val speechProviders = speechProfiles.mapNotNull {
                    it["provider_id"]?.jsonPrimitive?.contentOrNull
                }.sorted()
                if (engines.isEmpty() || speechProviders.isEmpty()) {
                    throw IllegalStateException("A trusted translation engine and a speech provider supporting both input and output are required")
                }
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    try {
                        val source = JOptionPane.showInputDialog(this, "Your spoken language (BCP 47 code)", "en")?.trim()
                        if (source.isNullOrBlank()) { liveTranslateButton.isEnabled = true; return@invokeLater }
                        val target = JOptionPane.showInputDialog(this, "Other participant's language (BCP 47 code)", "fr")?.trim()
                        if (target.isNullOrBlank() || target.equals(source, true)) {
                            liveTranslateButton.isEnabled = true; return@invokeLater
                        }
                        val engineIds = engines.mapNotNull { it["engine_id"]?.jsonPrimitive?.contentOrNull }
                        val selectedEngine = JOptionPane.showInputDialog(
                            this, "Select a trusted AGLI translation engine", "Translation engine",
                            JOptionPane.QUESTION_MESSAGE, null, engineIds.toTypedArray(), engineIds.firstOrNull(),
                        ) as? String
                        if (selectedEngine == null) { liveTranslateButton.isEnabled = true; return@invokeLater }
                        val selectedProvider = JOptionPane.showInputDialog(
                            this, "Select a speech provider that supports recognition and synthesis", "Speech provider",
                            JOptionPane.QUESTION_MESSAGE, null, speechProviders.toTypedArray(), speechProviders.firstOrNull(),
                        ) as? String
                        if (selectedProvider == null) { liveTranslateButton.isEnabled = true; return@invokeLater }
                        val selectedEngineProfile = engines.firstOrNull {
                            it["engine_id"]?.jsonPrimitive?.contentOrNull == selectedEngine
                        }
                        val selectedSpeechProfile = speechProfiles.firstOrNull {
                            it["provider_id"]?.jsonPrimitive?.contentOrNull == selectedProvider
                        }
                        val cloudEngine = selectedEngineProfile
                            ?.get("execution_location")?.jsonPrimitive?.contentOrNull == "cloud"
                        val cloudSpeech = selectedSpeechProfile
                            ?.get("local_processing")?.jsonPrimitive?.booleanOrNull != true
                        val requiresCloud = cloudEngine || cloudSpeech
                        val consentText = if (requiresCloud) {
                            "At least one selected speech or translation stage processes content in the cloud. Only continue for content you explicitly classify as public. Both participants must consent. Audio is sent to the configured providers and is not retained by the AGLI session by default."
                        } else {
                            "All selected speech and translation stages are configured for local processing. Both participants must consent. Audio is not retained by the AGLI session by default."
                        }
                        val consent = JOptionPane.showConfirmDialog(
                            this, consentText, "Microphone and processing consent",
                            JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE,
                        )
                        if (consent != JOptionPane.YES_OPTION) { liveTranslateButton.isEnabled = true; return@invokeLater }
                        val result = client.createLiveTranslation(
                            currentToken, source, target, selectedEngine, selectedProvider,
                            dataClassification = if (requiresCloud) "public" else "confidential",
                            processingPreference = if (requiresCloud) "cloud_allowed" else "local_only",
                            explicitCloudProcessingConsent = requiresCloud,
                        )
                        val session = result["session"]?.jsonObject ?: error("Session response was incomplete")
                        val sessionId = session["session_id"]?.jsonPrimitive?.contentOrNull
                            ?: error("Session response did not contain an ID")
                        val invitation = result["invitation_token"]?.jsonPrimitive?.contentOrNull
                            ?: error("Session response did not contain an invitation")
                        liveSessionId = sessionId
                        liveSessionOwner = true
                        liveEndButton.isEnabled = true
                        liveTranslateButton.text = "Connect to participant"
                        liveTranslateButton.isEnabled = true
                        status.text = "Session created; waiting for the invited participant to join"
                        JOptionPane.showMessageDialog(
                            this,
                            "Share both values securely with the other participant. The invitation can be used once.\\n\\nSession ID:\\n$sessionId\\n\\nInvitation token:\\n$invitation",
                            "Invite the other participant",
                            JOptionPane.INFORMATION_MESSAGE,
                        )
                    } catch (failure: Throwable) {
                        liveTranslateButton.isEnabled = true
                        status.text = "Live translation setup failed"
                        showError(failure)
                    }
                }
            } catch (failure: Throwable) {
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        liveTranslateButton.isEnabled = true
                        status.text = "Live translation capabilities unavailable"
                        showError(failure)
                    }
                }
            }
        }.start()
    }

    private fun connectLiveTransport(currentToken: String, requestEpoch: Long) {
        val sessionId = liveSessionId ?: return
        val transport = DesktopLiveTranslationTransport(
            baseUrl = baseUrl.text,
            token = currentToken,
            sessionId = sessionId,
            onStatus = { message ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        status.text = message
                        if (message.startsWith("Connected")) {
                            liveTalkButton.isEnabled = true
                            liveEndButton.isEnabled = true
                            liveTranslateButton.isEnabled = false
                        } else if (
                            message.startsWith("Other participant disconnected") ||
                            message.startsWith("Waiting for the other participant")
                        ) {
                            liveSpeaking = false
                            liveTalkButton.text = "Start speaking"
                            liveTalkButton.isEnabled = false
                            liveEndButton.isEnabled = true
                        }
                    }
                }
            },
            onTranslatedText = { translated ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        transcript.append("Translated speech received: $translated\n")
                    }
                }
            },
            onError = { message ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        liveTalkButton.isEnabled = false
                        liveTransport = null
                        liveTranslateButton.text = "Reconnect"
                        liveTranslateButton.isEnabled = true
                        status.text = "Live translation unavailable"
                        showError(IllegalStateException(message))
                    }
                }
            },
        )
        liveTransport = transport
        status.text = "Connecting to the other participant…"
        Thread({ transport.connect() }, "aibrain-agli-connect").apply { isDaemon = true; start() }
    }

    private fun toggleLiveSpeaking() {
        val transport = liveTransport ?: return
        try {
            if (liveSpeaking) {
                transport.stopUtterance()
                liveSpeaking = false
                liveTalkButton.text = "Start speaking"
            } else {
                transport.startUtterance()
                liveSpeaking = true
                liveTalkButton.text = "Stop speaking"
            }
        } catch (failure: Throwable) {
            showError(failure)
        }
    }

    private fun endLiveTranslation() {
        val transport = liveTransport
        val sessionId = liveSessionId
        val currentToken = token
        val client = api
        liveTransport = null
        liveSessionId = null
        liveSessionOwner = false
        liveSpeaking = false
        transport?.disconnect()
        liveTalkButton.isEnabled = false
        liveTalkButton.text = "Start speaking"
        liveEndButton.isEnabled = false
        liveTranslateButton.text = "Live translate"
        liveTranslateButton.isEnabled = currentToken != null
        if (sessionId != null && currentToken != null && client != null) {
            Thread({
                val revoked = runCatching {
                    client.leaveLiveTranslation(currentToken, sessionId)
                }.isSuccess
                SwingUtilities.invokeLater {
                    status.text = if (revoked) {
                        "Session ended; participant consent revoked"
                    } else {
                        "Disconnected locally; server-side consent revocation could not be confirmed"
                    }
                }
            }, "aibrain-agli-leave").apply { isDaemon = true; start() }
        }
        status.text = "Live translation ended"
    }

    private fun loadVoiceProviders() {
        val currentToken = token ?: return
        liveTranslateButton.isEnabled = true
        val requestEpoch = sessionEpoch
        val currentClient = api ?: return
        Thread {
            try {
                val names = currentClient.voiceProviders(currentToken)
                val outputNames = currentClient.voiceOutputProviders(currentToken)
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    voiceProvider.removeAllItems()
                    voiceOutputProviderIds = outputNames
                    names.forEach(voiceProvider::addItem)
                    if (names.size != 1) voiceProvider.selectedIndex = -1
                    voiceButton.isEnabled = names.size == 1
                    voiceButton.toolTipText = if (names.isEmpty()) {
                        "No server-side speech recognition provider is configured"
                    } else {
                        "Start a private push-to-talk voice turn"
                    }
                    if (names.isEmpty()) status.text = "Signed in · no speech provider configured"
                }
            } catch (error: Throwable) {
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        voiceProvider.removeAllItems()
                        voiceButton.isEnabled = false
                        status.text = "Voice provider discovery unavailable"
                    }
                }
            }
        }.start()
    }

    private fun toggleVoice() {
        val active = voiceTransport
        if (active != null) {
            active.stop()
            voiceButton.isEnabled = false
            voiceButton.text = "Finishing…"
            return
        }
        val currentToken = token ?: run {
            showError(IllegalStateException("Sign in before using voice")); return
        }
        val selected = voiceProvider.selectedItem as? String ?: run {
            showError(IllegalStateException("No speech recognition provider is configured")); return
        }
        val consent = JOptionPane.showConfirmDialog(
            this,
            "Allow AIBrain to capture microphone audio for this voice turn? Audio is streamed to the configured server speech provider and is not stored by the voice session.",
            "Microphone and audio consent",
            JOptionPane.YES_NO_OPTION,
            JOptionPane.WARNING_MESSAGE,
        )
        if (consent != JOptionPane.YES_OPTION) return

        val requestEpoch = sessionEpoch
        val transport = DesktopVoiceTransport(
            baseUrl = baseUrl.text,
            token = currentToken,
            speechProviderId = selected,
            speechOutputProviderId = selected.takeIf { it in voiceOutputProviderIds },
            onStatus = { message ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        status.text = message
                        if (message.startsWith("Listening")) {
                            voiceButton.text = "Stop"
                            voiceButton.isEnabled = true
                        } else if (message == "Voice turn complete" || message == "Voice turn cancelled") {
                            voiceTransport = null
                            voiceButton.text = "Push to talk"
                            voiceButton.isEnabled = voiceProvider.selectedItem != null
                        }
                    }
                }
            },
            onTranscript = { text ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        transcript.append("You (voice): $text\\n")
                    }
                }
            },
            onResponse = { text ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        transcript.append("AIBrain: $text\\n")
                    }
                }
            },
            onError = { message ->
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        voiceTransport = null
                        voiceButton.text = "Push to talk"
                        voiceButton.isEnabled = voiceProvider.selectedItem != null
                        status.text = "Voice unavailable"
                        showError(IllegalStateException(message))
                    }
                }
            },
        )
        voiceTransport = transport
        voiceButton.isEnabled = false
        voiceButton.text = "Connecting…"
        Thread({ transport.start() }, "aibrain-voice-connect").apply { isDaemon = true; start() }
    }

    private fun loadProviders() {
        val currentToken = token ?: return
        val requestEpoch = sessionEpoch
        val currentClient = api ?: return
        Thread {
            try {
                val names = currentClient.providers(currentToken)
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    provider.removeAllItems()
                    names.forEach(provider::addItem)
                    if (names.isEmpty()) provider.addItem("Automatic")
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun createMultiAgentPlan() {
        val currentToken = token
        val client = api
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before creating a multi-agent plan")); return
        }
        val requestEpoch = sessionEpoch
        status.text = "Loading specialist roles…"
        Thread {
            try {
                val roles = client.multiAgentRoles(currentToken).mapNotNull { item ->
                    val id = item["role_id"]?.jsonPrimitive?.contentOrNull
                    val name = item["name"]?.jsonPrimitive?.contentOrNull
                    if (id == null || name == null) null else AgentRole(id, name)
                }
                if (roles.isEmpty()) throw IllegalStateException("The backend returned no available specialist roles")
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showMultiAgentPlanForm(client, currentToken, roles)
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun manageMultiAgentPlans() {
        val currentToken = token
        val client = api
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before viewing multi-agent plans")); return
        }
        val requestEpoch = sessionEpoch
        status.text = "Loading saved multi-agent plans…"
        Thread {
            try {
                val plans = client.listMultiAgentPlans(currentToken)
                val rows = plans.map { plan ->
                    val id = plan["id"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    val state = plan["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    val request = plan["request"]?.jsonObject?.get("request")?.jsonPrimitive?.contentOrNull ?: "No request text"
                    PlanRow(plan, id.take(8) + " · " + state + " · " + request.take(70))
                }
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    status.text = "Saved multi-agent plans: " + rows.size
                    if (rows.isEmpty()) {
                        JOptionPane.showMessageDialog(this, "No saved multi-agent plans yet.")
                    } else {
                        val selected = JOptionPane.showInputDialog(this, "Select a saved plan:",
                            "Multi-agent plan history", JOptionPane.QUESTION_MESSAGE, null,
                            rows.toTypedArray(), rows.first()) as? PlanRow
                        if (selected != null) reviewMultiAgentPlan(selected.plan, client, currentToken)
                    }
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun showMultiAgentPlanForm(
        client: AIBrainApiClient,
        currentToken: String,
        roles: List<AgentRole>,
    ) {
        val form = JPanel(GridLayout(0, 2, 8, 6))
        val overall = JTextArea(2, 32)
        val titles = (1..3).map { JTextField(if (it <= 2) "Subtask $it" else "") }
        val goals = (1..3).map { JTextArea(3, 32) }
        val assignments = (1..3).map { JComboBox(roles.toTypedArray()) }
        form.add(JLabel("Overall objective (required)"))
        form.add(JScrollPane(overall))
        for (index in 0..2) {
            form.add(JLabel("Specialist task " + (index + 1) + " title"))
            form.add(titles[index])
            form.add(JLabel("Specialist role"))
            form.add(assignments[index])
            form.add(JLabel("Task goal"))
            form.add(JScrollPane(goals[index]))
        }
        val result = JOptionPane.showConfirmDialog(this, JScrollPane(form),
            "Build a multi-agent plan (2–3 specialist tasks)",
            JOptionPane.OK_CANCEL_OPTION, JOptionPane.PLAIN_MESSAGE)
        if (result != JOptionPane.OK_OPTION) {
            status.text = "Ready"
            return
        }
        val overallText = overall.text.trim()
        val tasks = (0..2).mapNotNull { index ->
            val title = titles[index].text.trim()
            val goal = goals[index].text.trim()
            if (title.isEmpty() && goal.isEmpty()) null
            else {
                val role = assignments[index].selectedItem as? AgentRole
                if (title.isEmpty() || goal.isEmpty() || role == null) {
                    showError(IllegalArgumentException("Each specialist task needs a title, role, and goal"))
                    return
                }
                Triple(role.id, title, goal)
            }
        }
        if (overallText.isEmpty() || overallText.length > 4_000 || tasks.size < 2) {
            showError(IllegalArgumentException("Provide an overall objective and at least two complete specialist tasks"))
            return
        }
        if (tasks.any { it.second.length > 160 || it.third.length > 4_000 }) {
            showError(IllegalArgumentException("Task titles are limited to 160 characters and goals to 4,000"))
            return
        }
        val requestEpoch = sessionEpoch
        status.text = "Creating multi-agent plan…"
        Thread {
            try {
                val plan = client.createMultiAgentPlan(currentToken, overallText, tasks)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) reviewMultiAgentPlan(plan, client, currentToken)
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        showError(error)
                        status.text = "Plan creation failed"
                    } else if (error is SessionExpiredException && token == null) {
                        status.text = "Session expired; sign in again"
                    }
                }
            }
        }.start()
    }

    private fun reviewMultiAgentPlan(plan: JsonObject, client: AIBrainApiClient, currentToken: String) {
        val planId = plan["id"]?.jsonPrimitive?.contentOrNull ?: return
        val planStatus = plan["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
        val subtasks = plan["subtasks"]?.jsonArray.orEmpty()
        val details = subtasks.mapIndexed { index, element ->
            val item = element.jsonObject
            val title = item["title"]?.jsonPrimitive?.contentOrNull ?: "Untitled task"
            val role = item["role_id"]?.jsonPrimitive?.contentOrNull ?: "unassigned"
            val state = item["status"]?.jsonPrimitive?.contentOrNull ?: "pending"
            (index + 1).toString() + ". " + title + " — " + role + " [" + state + "]"
        }.joinToString("\n")
        val summary = "Plan: " + planId + "\nStatus: " + planStatus + "\n\n" + details +
            "\n\nExecution uses backend-managed specialist roles and provider responses. " +
            "It does not grant tools or authorize consequential actions."
        val options = mutableListOf<String>()
        if (planStatus == "proposed") options += "Execute plan"
        if (planStatus !in setOf("completed", "failed", "cancelled")) options += "Cancel plan"
        options += "Close"
        val choice = JOptionPane.showOptionDialog(this, summary, "Review multi-agent plan",
            JOptionPane.DEFAULT_OPTION, JOptionPane.INFORMATION_MESSAGE, null, options.toTypedArray(), options.last())
        when (options.getOrNull(choice)) {
            "Execute plan" -> {
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Start the specialist tasks now? This will send the task goals to the configured AI providers.",
                    "Confirm multi-agent execution", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) executeMultiAgentPlan(client, currentToken, planId)
            }
            "Cancel plan" -> {
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Cancel this plan?", "Confirm plan cancellation",
                    JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) cancelMultiAgentPlan(client, currentToken, planId)
            }
            else -> status.text = "Plan status: " + planStatus
        }
    }

    private fun executeMultiAgentPlan(client: AIBrainApiClient, currentToken: String, planId: String) {
        val requestEpoch = sessionEpoch
        status.text = "Executing multi-agent plan…"
        Thread {
            try {
                val result = client.executeMultiAgentPlan(currentToken, planId)
                val state = result["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                val summary = result["result"]?.jsonObject?.get("summary")?.jsonPrimitive?.contentOrNull
                    ?: "Plan finished with status: " + state
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    status.text = "Multi-agent plan: " + state
                    JOptionPane.showMessageDialog(this, summary, "Multi-agent result", JOptionPane.INFORMATION_MESSAGE)
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun cancelMultiAgentPlan(client: AIBrainApiClient, currentToken: String, planId: String) {
        val requestEpoch = sessionEpoch
        status.text = "Cancelling multi-agent plan…"
        Thread {
            try {
                client.cancelMultiAgentPlan(currentToken, planId)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) status.text = "Multi-agent plan cancelled"
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        status.text = "Plan cancellation failed"
                        showError(error)
                    } else if (error is SessionExpiredException && token == null) {
                        status.text = "Session expired; sign in again"
                    }
                }
            }
        }.start()
    }


    private fun manageAutomation() {
        val currentToken = token ?: run {
            showError(IllegalStateException("Sign in before managing personal automation")); return
        }
        val client = api ?: return
        val requestEpoch = sessionEpoch
        status.text = "Loading personal automation…"
        Thread {
            try {
                val workflows = client.automationWorkflows(currentToken)
                val runs = client.automationRuns(currentToken)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        showAutomationMenu(client, currentToken, workflows, runs)
                    }
                }
            } catch (failure: Throwable) {
                if (failure is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(failure)
                }
            }
        }.apply { isDaemon = true; name = "aibrain-automation-load"; start() }
    }

    private fun showAutomationMenu(
        client: AIBrainApiClient,
        currentToken: String,
        workflows: List<JsonObject>,
        runs: List<JsonObject>,
    ) {
        val choices = arrayOf(
            "Create draft workflow", "Manage a workflow", "Review a scheduled run",
            "Refresh workflow execution status", "Create coordinator proposal", "Review agent proposals",
            "Create signed device trigger", "Manage trigger consents",
            "Refresh", "Close",
        )
        val selected = JOptionPane.showInputDialog(
            this,
            "Schedules create owner-review proposals only. Accepting a run does not authorize or execute tools.",
            "Personal automation",
            JOptionPane.PLAIN_MESSAGE,
            null,
            choices,
            choices.first(),
        ) as? String ?: return
        when (selected) {
            "Create draft workflow" -> {
                val name = JOptionPane.showInputDialog(this, "Workflow name")?.trim().orEmpty()
                if (name.isEmpty()) return
                val description = JOptionPane.showInputDialog(this, "Description (optional)") ?: ""
                val toolId = JOptionPane.showInputDialog(this, "Registered tool ID")?.trim().orEmpty()
                val argsText = JOptionPane.showInputDialog(this, "Tool arguments as a JSON object", "{}") ?: return
                val intervalText = JOptionPane.showInputDialog(this, "Repeat interval in seconds (60–2592000)", "3600") ?: return
                val args = runCatching { Json.parseToJsonElement(argsText).jsonObject }.getOrElse {
                    showError(IllegalArgumentException("Tool arguments must be a valid JSON object")); return
                }
                val interval = intervalText.toLongOrNull()
                if (interval == null || interval !in 60L..2_592_000L) {
                    showError(IllegalArgumentException("Interval must be between 60 seconds and 30 days")); return
                }
                val confirmed = JOptionPane.showConfirmDialog(
                    this,
                    "Create a disabled draft for tool '$toolId' every $interval seconds? It will not execute until separately activated, reviewed, and authorized.",
                    "Confirm draft creation",
                    JOptionPane.YES_NO_OPTION,
                )
                if (confirmed != JOptionPane.YES_OPTION) return
                Thread {
                    try {
                        client.createAutomationGraphWorkflow(currentToken, name, description, interval, toolId, args)
                        SwingUtilities.invokeLater {
                            if (isCurrentSession(currentToken, sessionEpoch)) {
                                status.text = "Draft workflow created; activation remains a separate owner action"
                                JOptionPane.showMessageDialog(this, "Draft created. Review and activate it separately.")
                            }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Manage a workflow" -> {
                if (workflows.isEmpty()) {
                    JOptionPane.showMessageDialog(this, "No workflows have been created yet.")
                    return
                }
                val rows = workflows.map { item ->
                    val id = item["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                    val name = item["name"]?.jsonPrimitive?.contentOrNull ?: "Workflow"
                    val state = item["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    "$name [$id] · $state"
                }
                val row = JOptionPane.showInputDialog(this, "Select a workflow", "Workflows",
                    JOptionPane.QUESTION_MESSAGE, null, rows.toTypedArray(), rows.first()) as? String ?: return
                val id = row.substringAfter("[").substringBefore("]")
                val state = workflows.firstOrNull { it["id"]?.jsonPrimitive?.contentOrNull == id }
                    ?.get("status")?.jsonPrimitive?.contentOrNull ?: return
                val actions = when (state) {
                    "draft", "paused" -> arrayOf("Activate", "Archive", "Cancel")
                    "active" -> arrayOf("Pause", "Archive", "Cancel")
                    else -> arrayOf("Close")
                }
                val action = JOptionPane.showInputDialog(this, "Choose an action", "Workflow controls",
                    JOptionPane.QUESTION_MESSAGE, null, actions, actions.first()) as? String ?: return
                if (action == "Cancel" || action == "Close") return
                if (action == "Activate" && JOptionPane.showConfirmDialog(
                        this, "Activate this schedule? Due times create review proposals; they do not execute tools.",
                        "Confirm activation", JOptionPane.YES_NO_OPTION) != JOptionPane.YES_OPTION) return
                Thread {
                    try {
                        when (action) {
                            "Activate" -> client.activateAutomationWorkflow(currentToken, id)
                            "Pause" -> client.pauseAutomationWorkflow(currentToken, id)
                            "Archive" -> client.archiveAutomationWorkflow(currentToken, id)
                        }
                        SwingUtilities.invokeLater { status.text = "Workflow $action completed" }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Review a scheduled run" -> {
                val pending = runs.filter { it["status"]?.jsonPrimitive?.contentOrNull == "pending_review" }
                if (pending.isEmpty()) {
                    JOptionPane.showMessageDialog(this, "No scheduled runs are waiting for review.")
                    return
                }
                val rows = pending.map { item ->
                    val id = item["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                    val workflow = item["workflow_id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                    "$workflow · $id"
                }
                val row = JOptionPane.showInputDialog(this, "Select a run proposal", "Run review",
                    JOptionPane.QUESTION_MESSAGE, null, rows.toTypedArray(), rows.first()) as? String ?: return
                val runId = row.substringAfter("·").trim()
                val decision = JOptionPane.showOptionDialog(this,
                    "Accepting creates step intents only. Each tool still requires its own gateway authorization and any required passkey approval.",
                    "Review scheduled run", JOptionPane.DEFAULT_OPTION, JOptionPane.WARNING_MESSAGE,
                    null, arrayOf("Accept for preparation", "Reject", "Cancel"), "Cancel")
                if (decision !in 0..1) return
                Thread {
                    try {
                        client.reviewAutomationRun(currentToken, runId, if (decision == 0) "accept" else "reject")
                        if (decision == 0) {
                            client.prepareAutomationRun(currentToken, runId)
                            val steps = client.automationRunSteps(currentToken, runId)["items"]?.jsonArray
                                ?.map { it.jsonObject }.orEmpty()
                            SwingUtilities.invokeLater {
                                val summary = steps.joinToString("\n") { step ->
                                    "${step["node_id"]?.jsonPrimitive?.contentOrNull} · ${step["status"]?.jsonPrimitive?.contentOrNull}"
                                }
                                val requestApproval = JOptionPane.showConfirmDialog(
                                    this,
                                    "Prepared steps:\n$summary\n\nCreate a gateway authorization request for the first eligible step? This does not execute it.",
                                    "Workflow prepared",
                                    JOptionPane.YES_NO_OPTION,
                                )
                                if (requestApproval == JOptionPane.YES_OPTION) {
                                    val eligible = steps.firstOrNull { step ->
                                        val dependencies = step["dependencies"]?.jsonArray.orEmpty()
                                        val completed = dependencies.all { dependency ->
                                            val dependencyId = dependency.jsonPrimitive.contentOrNull
                                            steps.any { candidate ->
                                                candidate["node_id"]?.jsonPrimitive?.contentOrNull == dependencyId &&
                                                    candidate["status"]?.jsonPrimitive?.contentOrNull == "completed"
                                            }
                                        }
                                        completed && step["status"]?.jsonPrimitive?.contentOrNull == "awaiting_authorization"
                                    }
                                    val nodeId = eligible?.get("node_id")?.jsonPrimitive?.contentOrNull
                                    if (nodeId != null) {
                                        Thread {
                                            try {
                                                client.requestAutomationStepAuthorization(currentToken, runId, nodeId)
                                                SwingUtilities.invokeLater {
                                                    status.text = "Gateway authorization request created; complete the normal approval flow"
                                                }
                                            } catch (failure: Throwable) {
                                                SwingUtilities.invokeLater { showError(failure) }
                                            }
                                        }.apply { isDaemon = true; start() }
                                    }
                                }
                            }
                        } else {
                            SwingUtilities.invokeLater { status.text = "Scheduled run rejected" }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Refresh workflow execution status" -> {
                val accepted = runs.filter { it["status"]?.jsonPrimitive?.contentOrNull == "accepted" }
                if (accepted.isEmpty()) {
                    JOptionPane.showMessageDialog(this, "No accepted workflow runs are available to refresh.")
                    return
                }
                val rows = accepted.map { item ->
                    "${item["workflow_id"]?.jsonPrimitive?.contentOrNull} · ${item["id"]?.jsonPrimitive?.contentOrNull}"
                }
                val selectedRow = JOptionPane.showInputDialog(
                    this, "Select an accepted workflow run", "Refresh execution status",
                    JOptionPane.QUESTION_MESSAGE, null, rows.toTypedArray(), rows.first(),
                ) as? String ?: return
                val runId = selectedRow.substringAfter("·").trim()
                Thread {
                    try {
                        client.refreshAutomationRun(currentToken, runId)
                        val steps = client.automationRunSteps(currentToken, runId)["items"]?.jsonArray
                            ?.map { it.jsonObject }.orEmpty()
                        val summary = steps.joinToString("\n") { step ->
                            "${step["node_id"]?.jsonPrimitive?.contentOrNull} · ${step["status"]?.jsonPrimitive?.contentOrNull}"
                        }
                        SwingUtilities.invokeLater {
                            if (isCurrentSession(currentToken, sessionEpoch)) {
                                val readyStep = steps.firstOrNull { step ->
                                    val dependencies = step["dependencies"]?.jsonArray.orEmpty()
                                    val dependenciesComplete = dependencies.all { dependency ->
                                        val dependencyId = dependency.jsonPrimitive.contentOrNull
                                        steps.any { candidate ->
                                            candidate["node_id"]?.jsonPrimitive?.contentOrNull == dependencyId &&
                                                candidate["status"]?.jsonPrimitive?.contentOrNull == "completed"
                                        }
                                    }
                                    dependenciesComplete &&
                                        step["status"]?.jsonPrimitive?.contentOrNull == "ready"
                                }
                                val nodeId = readyStep?.get("node_id")?.jsonPrimitive?.contentOrNull
                                if (nodeId != null && JOptionPane.showConfirmDialog(
                                    this,
                                    "Workflow state refreshed:\n$summary\n\nExecute ready step '$nodeId' through the normal gateway? Only read-only tools are executable here.",
                                    "Read-only workflow step",
                                    JOptionPane.YES_NO_OPTION,
                                ) == JOptionPane.YES_OPTION) {
                                    Thread {
                                        try {
                                            client.executeAutomationStep(currentToken, runId, nodeId)
                                            client.refreshAutomationRun(currentToken, runId)
                                            SwingUtilities.invokeLater {
                                                if (isCurrentSession(currentToken, sessionEpoch)) {
                                                    status.text = "Read-only workflow step executed and reconciled"
                                                }
                                            }
                                        } catch (failure: Throwable) {
                                            SwingUtilities.invokeLater { showError(failure) }
                                        }
                                    }.apply { isDaemon = true; start() }
                                } else {
                                    JOptionPane.showMessageDialog(
                                        this,
                                        "Workflow state refreshed from the authoritative tool-request ledger:\n$summary",
                                    )
                                    status.text = "Workflow execution status refreshed"
                                }
                            }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Create coordinator proposal" -> {
                val planId = JOptionPane.showInputDialog(this, "Existing owner-owned coordinator plan ID")?.trim().orEmpty()
                if (planId.isEmpty()) return
                val name = JOptionPane.showInputDialog(this, "Draft workflow name")?.trim().orEmpty()
                if (name.isEmpty()) return
                val description = JOptionPane.showInputDialog(this, "Description (optional)") ?: ""
                val toolId = JOptionPane.showInputDialog(this, "Registered tool ID")?.trim().orEmpty()
                val argsText = JOptionPane.showInputDialog(this, "Typed tool arguments as JSON object", "{}") ?: return
                val intervalText = JOptionPane.showInputDialog(this, "Repeat interval in seconds (60–2592000)", "3600") ?: return
                val args = runCatching { Json.parseToJsonElement(argsText).jsonObject }.getOrElse {
                    showError(IllegalArgumentException("Tool arguments must be a valid JSON object")); return
                }
                val interval = intervalText.toLongOrNull()
                if (interval == null || interval !in 60L..2_592_000L) {
                    showError(IllegalArgumentException("Interval must be between 60 seconds and 30 days")); return
                }
                if (JOptionPane.showConfirmDialog(
                    this,
                    "Submit this separately mapped graph for owner review? Coordinator plan text will not be executed. Approval creates a draft only.",
                    "Confirm coordinator proposal",
                    JOptionPane.YES_NO_OPTION,
                ) != JOptionPane.YES_OPTION) return
                Thread {
                    try {
                        client.createCoordinatorAutomationProposal(
                            currentToken, planId, name, description, interval, toolId, args,
                        )
                        SwingUtilities.invokeLater {
                            if (isCurrentSession(currentToken, sessionEpoch)) {
                                status.text = "Coordinator proposal submitted for owner review"
                            }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Review agent proposals" -> {
                Thread {
                    try {
                        val proposals = client.automationAgentProposals(currentToken)
                        SwingUtilities.invokeLater {
                            if (!isCurrentSession(currentToken, sessionEpoch)) return@invokeLater
                            if (proposals.isEmpty()) {
                                JOptionPane.showMessageDialog(this, "No agent proposals are awaiting review.")
                                return@invokeLater
                            }
                            val rows = proposals.map { proposal ->
                                val payload = proposal["proposal"]?.jsonObject
                                "${payload?.get("name")?.jsonPrimitive?.contentOrNull ?: "Proposal"} · ${proposal["id"]?.jsonPrimitive?.contentOrNull}"
                            }
                            val selectedRow = JOptionPane.showInputDialog(
                                this, "Select a proposal", "Agent proposals",
                                JOptionPane.QUESTION_MESSAGE, null, rows.toTypedArray(), rows.first(),
                            ) as? String ?: return@invokeLater
                            val proposalId = selectedRow.substringAfter("·").trim()
                            val proposal = proposals.firstOrNull {
                                it["id"]?.jsonPrimitive?.contentOrNull == proposalId
                            } ?: return@invokeLater
                            val payload = proposal["proposal"]?.jsonObject
                            val summary = "Planner label: ${payload?.get("planner_label")?.jsonPrimitive?.contentOrNull}\n" +
                                "This is untrusted metadata. Approval creates a disabled draft only."
                            val decision = JOptionPane.showOptionDialog(
                                this, summary, "Review agent proposal",
                                JOptionPane.DEFAULT_OPTION, JOptionPane.WARNING_MESSAGE,
                                null, arrayOf("Approve into draft", "Reject", "Cancel"), "Cancel",
                            )
                            if (decision !in 0..1) return@invokeLater
                            Thread {
                                try {
                                    client.reviewAutomationAgentProposal(
                                        currentToken, proposalId, if (decision == 0) "approve" else "reject",
                                    )
                                    SwingUtilities.invokeLater {
                                        if (isCurrentSession(currentToken, sessionEpoch)) {
                                            status.text = if (decision == 0)
                                                "Proposal approved; draft created and activation remains separate"
                                            else "Agent proposal rejected"
                                        }
                                    }
                                } catch (failure: Throwable) {
                                    SwingUtilities.invokeLater { showError(failure) }
                                }
                            }.apply { isDaemon = true; start() }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Create signed device trigger" -> {
                val preferences = java.util.prefs.Preferences.userNodeForPackage(DesktopWindow::class.java)
                val deviceId = preferences.get("device_id", null)
                if (deviceId.isNullOrBlank()) {
                    showError(IllegalStateException("Enroll this desktop device before creating a trigger"))
                    return
                }
                val workflowId = JOptionPane.showInputDialog(this, "Already-active workflow ID")?.trim().orEmpty()
                if (workflowId.isEmpty()) return
                val scope = JOptionPane.showInputDialog(this, "Trigger scope", "device.event")?.trim().orEmpty()
                if (!scope.matches(Regex("[a-z][a-z0-9_.:-]{1,95}"))) {
                    showError(IllegalArgumentException("Trigger scope is invalid")); return
                }
                val phraseField = JPasswordField()
                if (JOptionPane.showConfirmDialog(
                    this, phraseField, "Unlock enrolled device identity (16+ characters)",
                    JOptionPane.OK_CANCEL_OPTION, JOptionPane.PLAIN_MESSAGE,
                ) != JOptionPane.OK_OPTION) return
                val phrase = phraseField.password
                if (phrase.size < 16) {
                    phrase.fill(0.toChar())
                    showError(IllegalArgumentException("Device identity passphrase must contain at least 16 characters"))
                    return
                }
                val identityPath = Path.of(System.getProperty("user.home"), ".aibrain", "device-identity.enc")
                val vault = DesktopDeviceIdentityVault(identityPath)
                val requestEpoch = sessionEpoch
                Thread {
                    var identity: DesktopDeviceIdentityVault.Identity? = null
                    try {
                        val unlockedIdentity = vault.load(phrase)
                        identity = unlockedIdentity
                        val ownerId = client.accountProfile(currentToken)["id"]?.jsonPrimitive?.content
                            ?: error("Account identity is unavailable")
                        val consent = client.createDeviceAutomationTriggerConsent(
                            currentToken, deviceId, workflowId, scope,
                        )
                        val consentId = consent["id"]?.jsonPrimitive?.content
                            ?: error("Trigger consent response is incomplete")
                        val event = client.submitSignedDeviceAutomationTriggerEvent(
                            currentToken, ownerId, deviceId, consentId, scope, unlockedIdentity,
                            buildJsonObject { put("source", "owner_manual") },
                        )
                        SwingUtilities.invokeLater {
                            if (isCurrentSession(currentToken, requestEpoch)) {
                                val proposalId = event["review_proposal_id"]?.jsonPrimitive?.content
                                status.text = if (proposalId != null)
                                    "Signed trigger accepted; run proposal awaits owner review"
                                else "Signed trigger accepted; no proposal was created"
                                JOptionPane.showMessageDialog(
                                    this,
                                    if (proposalId != null) "Run proposal $proposalId is waiting for review."
                                    else "Event accepted. Confirm the workflow is active and consent is bound correctly.",
                                )
                            }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater {
                            if (isCurrentSession(currentToken, requestEpoch)) showError(failure)
                        }
                    } finally {
                        phrase.fill(0.toChar())
                        identity?.destroy()
                    }
                }.apply { isDaemon = true; name = "aibrain-device-trigger"; start() }
            }
            "Manage trigger consents" -> {
                Thread {
                    try {
                        val consents = client.automationTriggerConsents(currentToken)
                        SwingUtilities.invokeLater {
                            if (!isCurrentSession(currentToken, sessionEpoch)) return@invokeLater
                            if (consents.isEmpty()) {
                                JOptionPane.showMessageDialog(this, "No active automation trigger consents.")
                                return@invokeLater
                            }
                            val rows = consents.map { consent ->
                                "${consent["source_type"]?.jsonPrimitive?.contentOrNull}:${consent["source_id"]?.jsonPrimitive?.contentOrNull} · ${consent["id"]?.jsonPrimitive?.contentOrNull}"
                            }
                            val selectedRow = JOptionPane.showInputDialog(
                                this, "Select a consent to revoke", "Active trigger consents",
                                JOptionPane.WARNING_MESSAGE, null, rows.toTypedArray(), rows.first(),
                            ) as? String ?: return@invokeLater
                            val consentId = selectedRow.substringAfter("·").trim()
                            if (JOptionPane.showConfirmDialog(
                                this, "Revoke this trigger consent? Future events under it will be rejected.",
                                "Confirm revocation", JOptionPane.YES_NO_OPTION,
                            ) != JOptionPane.YES_OPTION) return@invokeLater
                            Thread {
                                try {
                                    client.revokeAutomationTriggerConsent(currentToken, consentId)
                                    SwingUtilities.invokeLater { status.text = "Trigger consent revoked" }
                                } catch (failure: Throwable) {
                                    SwingUtilities.invokeLater { showError(failure) }
                                }
                            }.apply { isDaemon = true; start() }
                        }
                    } catch (failure: Throwable) {
                        SwingUtilities.invokeLater { showError(failure) }
                    }
                }.apply { isDaemon = true; start() }
            }
            "Refresh" -> manageAutomation()
        }
    }

    private fun manageDeviceContinuity() {
        val accountToken = token
        val client = api
        if (accountToken == null || client == null) {
            showError(IllegalStateException("Sign in before managing device continuity")); return
        }
        val phraseField = JPasswordField()
        val prompt = JPanel(BorderLayout(8, 8)).apply {
            add(JLabel("Device identity vault passphrase (16+ characters)"), BorderLayout.NORTH)
            add(phraseField, BorderLayout.CENTER)
        }
        if (JOptionPane.showConfirmDialog(this, prompt, "Unlock desktop device identity",
                JOptionPane.OK_CANCEL_OPTION, JOptionPane.PLAIN_MESSAGE) != JOptionPane.OK_OPTION) return
        val identityPassphrase = phraseField.password
        if (identityPassphrase.size < 16) {
            identityPassphrase.fill(0.toChar())
            showError(IllegalArgumentException("Use at least 16 characters for the device identity passphrase")); return
        }
        val requestEpoch = sessionEpoch
        val identityPath = Path.of(System.getProperty("user.home"), ".aibrain", "device-identity.enc")
        val identityVault = DesktopDeviceIdentityVault(identityPath)
        val preferences = java.util.prefs.Preferences.userNodeForPackage(DesktopWindow::class.java)
        val storedDeviceId = if (Files.exists(identityPath)) preferences.get("device_id", null)
            else null.also { preferences.remove("device_id") }
        status.text = "Preparing secure desktop device…"
        Thread {
            var identity: DesktopDeviceIdentityVault.Identity? = null
            try {
                val unlockedIdentity = if (Files.exists(identityPath)) identityVault.load(identityPassphrase)
                    else identityVault.create(identityPassphrase)
                identity = unlockedIdentity
                val deviceId = storedDeviceId?.let { existingId ->
                    val owned = client.ownedDevices(accountToken)
                    val current = owned.firstOrNull {
                        it["device_id"]?.jsonPrimitive?.contentOrNull == existingId
                    } ?: error("Stored desktop device is not present in this account")
                    when (current["status"]?.jsonPrimitive?.contentOrNull) {
                        "active", "pending" -> existingId
                        else -> error("This desktop device was revoked; use a fresh device identity")
                    }
                }
                val session = if (deviceId == null) {
                    client.enrollDesktopDevice(
                        accountToken,
                        when {
                            System.getProperty("os.name").lowercase().contains("win") -> "windows"
                            System.getProperty("os.name").lowercase().contains("mac") -> "macos"
                            else -> "linux"
                        },
                        "0.1.0", "AIBrain Desktop", unlockedIdentity,
                    ) { createdId -> preferences.put("device_id", createdId) }
                } else {
                    val current = client.ownedDevices(accountToken).first {
                        it["device_id"]?.jsonPrimitive?.contentOrNull == deviceId
                    }
                    if (current["status"]?.jsonPrimitive?.contentOrNull == "pending") {
                        client.resumeDesktopDeviceEnrollment(accountToken, deviceId, unlockedIdentity)
                    } else {
                        client.createDesktopDeviceSession(accountToken, deviceId, unlockedIdentity)
                    }
                }
                val ownerId = client.accountProfile(session.accessToken)["id"]?.jsonPrimitive?.content
                    ?: error("Account ID unavailable")
                client.registerDesktopAutomationEncryptionKey(session, ownerId, unlockedIdentity)
                val deviceRows = client.ownedDevices(session.accessToken)
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(accountToken, requestEpoch)) return@invokeLater
                    sessionEpoch++
                    token = session.accessToken
                    api = client
                    status.text = "Desktop device enrolled; encrypted sync identity registered"
                    showDesktopDeviceList(client, session.accessToken, session.deviceId, ownerId, deviceRows)
                }
            } catch (error: Throwable) {
                SwingUtilities.invokeLater {
                    if (isCurrentSession(accountToken, requestEpoch)) {
                        status.text = "Desktop device setup failed"
                        showError(error)
                    }
                }
            } finally {
                identityPassphrase.fill(0.toChar())
                identity?.destroy()
            }
        }.start()
    }

    private fun showDesktopDeviceList(
        client: AIBrainApiClient,
        deviceToken: String,
        currentDeviceId: String,
        ownerId: String,
        devices: List<JsonObject>,
    ) {
        val rows = devices.map { item ->
            val id = item["device_id"]?.jsonPrimitive?.contentOrNull.orEmpty()
            val name = item["display_name"]?.jsonPrimitive?.contentOrNull ?: "Device"
            val platform = item["platform"]?.jsonPrimitive?.contentOrNull ?: "unknown"
            val state = item["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
            DeviceRow(id, state == "active", "$name · $platform · $state" + if (id == currentDeviceId) " · THIS DEVICE" else "")
        }
        val list = JList(rows.toTypedArray()).apply { selectionMode = ListSelectionModel.SINGLE_SELECTION }
        val panel = JPanel(BorderLayout(8, 8)).apply {
            add(JLabel("Revoking a device blocks server access, but cannot erase keys or plaintext already copied to it."), BorderLayout.NORTH)
            add(JScrollPane(list), BorderLayout.CENTER)
            preferredSize = java.awt.Dimension(680, 380)
        }
        val choice = JOptionPane.showOptionDialog(this, panel, "Enrolled devices",
            JOptionPane.DEFAULT_OPTION, JOptionPane.PLAIN_MESSAGE, null,
            arrayOf("Restore encrypted collections", "Create recovery backup", "Revoke selected device", "Close"), "Close")
        if (choice == 0) {
            val phraseField = JPasswordField()
            if (JOptionPane.showConfirmDialog(this, phraseField,
                    "Enter your recovery passphrase", JOptionPane.OK_CANCEL_OPTION,
                    JOptionPane.PLAIN_MESSAGE) != JOptionPane.OK_OPTION) return
            val phrase = phraseField.password
            if (phrase.size < 16) {
                phrase.fill(0.toChar())
                showError(IllegalArgumentException("Recovery passphrase must contain at least 16 characters")); return
            }
            val requestEpoch = sessionEpoch
            status.text = "Restoring encrypted collection keys…"
            Thread {
                try {
                    val backups = client.automationKeyRecoveryBackups(deviceToken)
                    val latest = backups["items"]?.jsonArray?.firstOrNull()?.jsonObject
                        ?: error("No encrypted recovery backup exists for this account")
                    val version = latest["backup_version"]?.jsonPrimitive?.longOrNull
                        ?: error("Recovery backup version is invalid")
                    val records = client.restoreAutomationKeyRecoveryBackup(
                        deviceToken, ownerId, version, phrase.copyOf(),
                    )
                    val collectionKeyStore = DesktopAutomationCollectionKeyStore.forOwner(ownerId)
                    records.forEach { record ->
                        val key = java.util.Base64.getDecoder().decode(record.key_b64)
                        try {
                            collectionKeyStore.put(ownerId, record.collection, record.epoch, key, phrase)
                            client.provisionAutomationCollectionEpoch(
                                deviceToken, ownerId, currentDeviceId,
                                record.collection, record.epoch, key,
                            )
                        } finally { key.fill(0) }
                    }
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(deviceToken, requestEpoch)) {
                            status.text = "Encrypted collection keys restored"
                            JOptionPane.showMessageDialog(this,
                                "Recovery completed. This device has current key envelopes for the backed-up collections.")
                        }
                    }
                } catch (error: Throwable) {
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(deviceToken, requestEpoch)) showError(error)
                    }
                } finally { phrase.fill(0.toChar()) }
            }.start()
            return
        }
        if (choice == 1) {
            val collection = JOptionPane.showInputDialog(
                this, "Collection ID (for example, memory)", "Create recovery backup",
                JOptionPane.QUESTION_MESSAGE,
            )?.trim() ?: return
            val epochText = JOptionPane.showInputDialog(this, "Current encryption epoch", "1") ?: return
            val epoch = epochText.toLongOrNull()
            if (!collection.matches(Regex("[a-z][a-z0-9_-]{1,63}")) || epoch == null || epoch < 1) {
                showError(IllegalArgumentException("Enter a valid collection ID and positive epoch")); return
            }
            val phraseField = JPasswordField()
            val confirmField = JPasswordField()
            val phrasePanel = JPanel().apply {
                layout = BoxLayout(this, BoxLayout.Y_AXIS)
                add(JLabel("Recovery passphrase (at least 16 characters)"))
                add(phraseField)
                add(JLabel("Confirm recovery passphrase"))
                add(confirmField)
            }
            if (JOptionPane.showConfirmDialog(this, phrasePanel,
                    "Create encrypted recovery backup", JOptionPane.OK_CANCEL_OPTION,
                    JOptionPane.PLAIN_MESSAGE) != JOptionPane.OK_OPTION) return
            val phrase = phraseField.password
            val confirmation = confirmField.password
            if (phrase.size < 16 || !phrase.contentEquals(confirmation)) {
                phrase.fill(0.toChar())
                confirmation.fill(0.toChar())
                showError(IllegalArgumentException(
                    if (phrase.size < 16) "Recovery passphrase must contain at least 16 characters"
                    else "Recovery passphrases do not match",
                )); return
            }
            confirmation.fill(0.toChar())
            val requestEpoch = sessionEpoch
            status.text = "Creating encrypted recovery backup…"
            Thread {
                try {
                    client.createRecoveryBackupForLocalCollection(
                        deviceToken, ownerId, currentDeviceId, collection, epoch, phrase,
                    )
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(deviceToken, requestEpoch)) {
                            status.text = "Encrypted recovery backup created"
                            JOptionPane.showMessageDialog(
                                this,
                                "Encrypted recovery backup created. Keep the passphrase safe; AIBrain cannot recover it.",
                            )
                        }
                    }
                } catch (error: Throwable) {
                    phrase.fill(0.toChar())
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(deviceToken, requestEpoch)) showError(error)
                    }
                }
            }.apply { isDaemon = true; start() }
            return
        }
        if (choice != 2) return
        val selected = list.selectedValue
        if (selected == null || !selected.active) {
            showError(IllegalArgumentException("Select an active device first")); return
        }
        if (JOptionPane.showConfirmDialog(this, "Revoke ${selected.label}?",
                "Confirm device revocation", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE) != JOptionPane.YES_OPTION) return
        val requestEpoch = sessionEpoch
        Thread {
            try {
                client.revokeOwnedDevice(deviceToken, selected.id)
                val refreshedDevices = if (selected.id == currentDeviceId) emptyList()
                    else client.ownedDevices(deviceToken)
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(deviceToken, requestEpoch)) return@invokeLater
                    if (selected.id == currentDeviceId) {
                        token = null; api = null; sessionEpoch++
                        runCatching { vault.clear() }
                        status.text = "This desktop device was revoked; sign in on an active device"
                    } else {
                        status.text = "Selected device revoked"
                        showDesktopDeviceList(client, deviceToken, currentDeviceId, ownerId, refreshedDevices)
                    }
                }
            } catch (error: Throwable) {
                SwingUtilities.invokeLater { if (isCurrentSession(deviceToken, requestEpoch)) showError(error) }
            }
        }.start()
    }

    private fun manageSecurity() {
        val currentToken = token
        val client = api
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before reviewing account security")); return
        }
        val requestEpoch = sessionEpoch
        status.text = "Loading passkeys and security events…"
        Thread {
            try {
                val keys = client.passkeys(currentToken)
                val recovery = client.passkeyRecoveryStatus(currentToken)
                val events = client.securityEvents(currentToken)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showSecurityManager(client, currentToken, keys, recovery, events)
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun showSecurityManager(
        client: AIBrainApiClient,
        currentToken: String,
        keys: List<JsonObject>,
        recovery: JsonObject,
        events: List<JsonObject>,
    ) {
        val rows = keys.map { item ->
            val id = item["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
            val name = item["name"]?.jsonPrimitive?.contentOrNull ?: "Unnamed passkey"
            val device = item["device_type"]?.jsonPrimitive?.contentOrNull ?: "unknown device"
            val created = item["created_at"]?.jsonPrimitive?.contentOrNull ?: "unknown"
            val revoked = item["revoked_at"]?.jsonPrimitive?.contentOrNull
            val state = if (revoked == null) "active" else "revoked"
            PasskeyRow(id, revoked == null, name + " · " + device + " · " + state + " · " + created)
        }
        val activeEvents = events.take(15).map { item ->
            val type = item["event_type"]?.jsonPrimitive?.contentOrNull ?: "security event"
            val method = item["auth_method"]?.jsonPrimitive?.contentOrNull ?: "unknown method"
            val whenAt = item["occurred_at"]?.jsonPrimitive?.contentOrNull ?: "unknown time"
            type + " · " + method + " · " + whenAt
        }
        val recoveryRemaining = recovery["remaining"]?.jsonPrimitive?.intOrNull ?: 0
        val summary = JTextArea(
            "Registered passkeys: " + keys.size +
            "\nUnused recovery codes: " + recoveryRemaining +
            "\n\nRecent session security events:\n" + (activeEvents.joinToString("\n").ifBlank { "No recent events." }) +
            "\n\nPasskey enrollment and sign-in require a WebAuthn authenticator ceremony and are not yet available in this desktop UI."
        )
        summary.isEditable = false
        summary.lineWrap = true
        summary.wrapStyleWord = true
        val list = JList(rows.toTypedArray())
        list.selectionMode = ListSelectionModel.SINGLE_SELECTION
        val panel = JPanel(BorderLayout(8, 8))
        panel.add(summary, BorderLayout.NORTH)
        panel.add(JScrollPane(list), BorderLayout.CENTER)
        panel.preferredSize = java.awt.Dimension(700, 440)
        val options = arrayOf("Revoke selected active passkey", "Close")
        val choice = JOptionPane.showOptionDialog(this, panel, "Account security",
            JOptionPane.DEFAULT_OPTION, JOptionPane.PLAIN_MESSAGE, null, options, options[1])
        if (choice == 0) {
            val selected = list.selectedIndex
            if (selected < 0 || !rows[selected].active) {
                showError(IllegalArgumentException("Select an active passkey first")); return
            }
            val confirm = JOptionPane.showConfirmDialog(this,
                "Revoke this passkey? Password reauthentication is required.",
                "Confirm passkey revocation", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
            if (confirm != JOptionPane.YES_OPTION) return
            val passwordField = JPasswordField()
            val entered = JOptionPane.showConfirmDialog(this, passwordField,
                "Re-enter account password", JOptionPane.OK_CANCEL_OPTION, JOptionPane.WARNING_MESSAGE)
            if (entered != JOptionPane.OK_OPTION) return
            val password = passwordField.password
            val requestEpoch = sessionEpoch
            status.text = "Reauthenticating and revoking passkey…"
            Thread {
                try {
                    client.revokePasskey(currentToken, rows[selected].id, password)
                    SwingUtilities.invokeLater {
                        if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                        status.text = "Passkey revoked"
                        JOptionPane.showMessageDialog(this, "The selected passkey was revoked.")
                        manageSecurity()
                    }
                } catch (error: Throwable) {
                    if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                        else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                    }
                } finally {
                    password.fill('\u0000')
                }
            }.start()
        }
    }

    private fun managePersonalMemory() {
        val currentToken = token
        val client = api
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before managing personal memory")); return
        }
        val requestEpoch = sessionEpoch
        status.text = "Loading personal-memory consent and records…"
        Thread {
            try {
                val consent = client.memoryConsent(currentToken)
                val records = client.listMemories(currentToken)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showPersonalMemoryManager(client, currentToken, consent, records)
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun showPersonalMemoryManager(
        client: AIBrainApiClient,
        currentToken: String,
        consent: JsonObject,
        records: List<JsonObject>,
    ) {
        val enabled = consent["enabled"]?.jsonPrimitive?.booleanOrNull == true
        val consentStatus = consent["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
        val retention = consent["retention_days"]?.jsonPrimitive?.intOrNull ?: 365
        val rows = records.map { item ->
            val id = item["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
            val type = item["memory_type"]?.jsonPrimitive?.contentOrNull ?: "memory"
            val key = item["key"]?.jsonPrimitive?.contentOrNull ?: "unnamed"
            val value = item["value"]?.toString() ?: "null"
            MemoryRow(id, type + " · " + key + " · " + value.take(100))
        }
        val list = JList(rows.toTypedArray())
        list.selectionMode = ListSelectionModel.SINGLE_SELECTION
        val summary = JTextArea(
            "Personal memory consent: " + consentStatus +
            "\nAssistant retrieval: " + (if (enabled) "enabled" else "disabled") +
            "\nRetention: " + retention + " days" +
            "\nRecords stored: " + rows.size +
            "\n\nConsent is account-scoped. You can revoke it, change retention, export your records, or erase them."
        )
        summary.isEditable = false
        summary.lineWrap = true
        summary.wrapStyleWord = true
        val panel = JPanel(BorderLayout(8, 8))
        panel.add(summary, BorderLayout.NORTH)
        panel.add(JScrollPane(list), BorderLayout.CENTER)
        panel.preferredSize = java.awt.Dimension(680, 390)
        val options = mutableListOf<String>()
        if (enabled) {
            options += "Change retention"
            options += "Revoke consent (keep records)"
            options += "Revoke consent and purge records"
        } else {
            options += "Enable personal-memory consent"
        }
        options += "Export records"
        options += "Delete selected record"
        options += "Delete all records"
        options += "Close"
        val choice = JOptionPane.showOptionDialog(this, panel, "Personal memory & consent",
            JOptionPane.DEFAULT_OPTION, JOptionPane.PLAIN_MESSAGE, null, options.toTypedArray(), options.last())
        val action = options.getOrNull(choice) ?: return
        when (action) {
            "Enable personal-memory consent" -> {
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Enable personal memory for this account? This permits AIBrain to retrieve approved personal-memory records for assistance. You can revoke consent later.",
                    "Confirm personal-memory consent", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) runMemoryAction("Enabling personal memory…", client, currentToken) {
                    client.grantMemoryConsent(currentToken, retention)
                }
            }
            "Change retention" -> {
                val value = JOptionPane.showInputDialog(this, "Retention in days (1–3650):", retention.toString()) ?: return
                val days = value.toIntOrNull()
                if (days == null || days !in 1..3650) {
                    showError(IllegalArgumentException("Enter a whole number from 1 to 3650")); return
                }
                runMemoryAction("Updating memory retention…", client, currentToken) {
                    client.updateMemoryRetention(currentToken, days)
                }
            }
            "Revoke consent (keep records)" -> {
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Revoke personal-memory consent? Assistant retrieval will stop; your records will remain available for your own review.",
                    "Confirm consent revocation", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) runMemoryAction("Revoking consent…", client, currentToken) {
                    client.revokeMemoryConsent(currentToken, false)
                }
            }
            "Revoke consent and purge records" -> {
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Revoke consent and permanently purge existing personal-memory records?",
                    "Confirm memory purge", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) runMemoryAction("Revoking consent and purging records…", client, currentToken) {
                    client.revokeMemoryConsent(currentToken, true)
                }
            }
            "Export records" -> {
                val exportEpoch = sessionEpoch
                runMemoryAction("Exporting personal memory…", client, currentToken, refresh = false) {
                    val exported = client.exportMemories(currentToken)
                    SwingUtilities.invokeLater {
                        if (sessionEpoch == exportEpoch && token == currentToken) {
                            val chooser = JFileChooser().apply {
                                dialogTitle = "Save personal-memory export"
                                selectedFile = java.io.File("aibrain-personal-memory-export.json")
                                fileFilter = javax.swing.filechooser.FileNameExtensionFilter("JSON files", "json")
                            }
                            if (chooser.showSaveDialog(this) == JFileChooser.APPROVE_OPTION) {
                                runCatching {
                                    Files.writeString(chooser.selectedFile.toPath(), exported.toString())
                                }.onSuccess {
                                    JOptionPane.showMessageDialog(this,
                                        "Personal-memory export saved to:\n" + chooser.selectedFile.absolutePath,
                                        "Export complete", JOptionPane.INFORMATION_MESSAGE)
                                }.onFailure { showError(it) }
                            }
                        }
                    }
                    exported
                }
            }
            "Delete selected record" -> {
                val selected = list.selectedIndex
                if (selected < 0) {
                    showError(IllegalArgumentException("Select a memory record first")); return
                }
                val row = rows[selected]
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Permanently delete this record?\n" + row.label,
                    "Confirm memory deletion", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) runMemoryAction("Deleting selected memory…", client, currentToken) {
                    client.deleteMemory(currentToken, row.id)
                }
            }
            "Delete all records" -> {
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Permanently delete every personal-memory record for this account?",
                    "Confirm deletion of all memory", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) runMemoryAction("Deleting all personal memory…", client, currentToken) {
                    client.deleteAllMemories(currentToken)
                }
            }
        }
    }

    private fun runMemoryAction(
        progress: String,
        client: AIBrainApiClient,
        currentToken: String,
        refresh: Boolean = true,
        action: () -> Any,
    ) {
        val requestEpoch = sessionEpoch
        status.text = progress
        Thread {
            try {
                action()
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    status.text = "Personal-memory action completed"
                    if (refresh) managePersonalMemory()
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun manageAccount() {
        val currentToken = token
        val client = api
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before managing your account")); return
        }
        val requestEpoch = sessionEpoch
        status.text = "Loading account and active sessions…"
        Thread {
            try {
                val profile = client.accountProfile(currentToken)
                val sessions = client.activeSessions(currentToken)
                val emailValue = profile["email"]?.jsonPrimitive?.contentOrNull ?: "Not provided"
                val displayValue = profile["display_name"]?.jsonPrimitive?.contentOrNull ?: "—"
                val userId = profile["id"]?.jsonPrimitive?.contentOrNull ?: "—"
                val sessionLines = sessions.map { item ->
                    val ref = item["session_ref"]?.jsonPrimitive?.contentOrNull.orEmpty()
                    val current = item["is_current"]?.jsonPrimitive?.booleanOrNull == true
                    val authMethod = item["auth_method"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    val created = item["created_at"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    val expires = item["expires_at"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    val suffix = if (current) " · THIS DEVICE" else ""
                    SessionRow(ref, current, "$authMethod · created $created · expires $expires$suffix")
                }
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    status.text = "Account and sessions loaded"
                    val summary = JTextArea("Email: $emailValue\nName: $displayValue\nAccount ID: $userId\n\nActive sessions: ${sessionLines.size}\nSelect a non-current session below to revoke it.")
                    summary.isEditable = false
                    summary.lineWrap = true
                    summary.wrapStyleWord = true
                    val list = JList(sessionLines.map { it.label }.toTypedArray())
                    list.selectionMode = ListSelectionModel.SINGLE_SELECTION
                    val panel = JPanel(BorderLayout(8, 8))
                    panel.add(summary, BorderLayout.NORTH)
                    panel.add(JScrollPane(list), BorderLayout.CENTER)
                    panel.preferredSize = java.awt.Dimension(620, 360)
                    val choice = JOptionPane.showConfirmDialog(this, panel, "AIBrain account & sessions",
                        JOptionPane.OK_CANCEL_OPTION, JOptionPane.INFORMATION_MESSAGE)
                    val selected = list.selectedIndex
                    if (choice == JOptionPane.OK_OPTION && selected >= 0) {
                        val row = sessionLines[selected]
                        if (row.current) {
                            showError(IllegalArgumentException("The current session cannot be revoked here. Use Log out."))
                        } else {
                            val confirm = JOptionPane.showConfirmDialog(this,
                                "Revoke this session?\n${row.label}", "Confirm session revocation",
                                JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                            if (confirm == JOptionPane.YES_OPTION) revokeSession(currentToken, client, row.ref)
                        }
                    }
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showError(error)
                    else if (error is SessionExpiredException && token == null) status.text = "Session expired; sign in again"
                }
            }
        }.start()
    }

    private fun revokeSession(currentToken: String, client: AIBrainApiClient, sessionRef: String) {
        val requestEpoch = sessionEpoch
        status.text = "Revoking selected session…"
        Thread {
            try {
                client.revokeSession(currentToken, sessionRef)
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    status.text = "Selected session revoked"
                    JOptionPane.showMessageDialog(this, "The selected session was revoked successfully.")
                    manageAccount()
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        status.text = "Session revocation failed"
                        showError(error)
                    } else if (error is SessionExpiredException && token == null) {
                        status.text = "Session expired; sign in again"
                    }
                }
            }
        }.start()
    }

    private data class AgentRole(val id: String, val name: String) { override fun toString() = name }
    private data class PlanRow(val plan: JsonObject, val label: String) { override fun toString() = label }
    private data class MemoryRow(val id: String, val label: String) { override fun toString() = label }
    private data class DeviceRow(val id: String, val active: Boolean, val label: String) { override fun toString() = label }

    private data class PasskeyRow(val id: String, val active: Boolean, val label: String) { override fun toString() = label }
    private data class SessionRow(val ref: String, val current: Boolean, val label: String)

    private fun sendMessage() {
        val message = composer.text.trim()
        val currentToken = token
        val client = api
        if (message.isEmpty() || sending) return
        if (message.length > 4_000) {
            showError(IllegalArgumentException("Keep each message under 4,000 characters")); return
        }
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before sending a message")); return
        }
        sending = true
        composer.text = ""
        val requestMessages = (conversation + ("user" to message)).takeLast(12)
        transcript.append("\nYou: $message\nAIBrain: ")
        val selectedProvider = provider.selectedItem?.toString()?.takeIf { it != "Automatic" }
        val requestEpoch = sessionEpoch
        Thread {
            val answer = StringBuilder()
            try {
                client.streamChat(currentToken, requestMessages, selectedProvider) { chunk ->
                    answer.append(chunk)
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(currentToken, requestEpoch)) transcript.append(chunk)
                    }
                }
                if (answer.isEmpty()) throw IllegalStateException("The AI stream completed without a response")
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        conversation.clear()
                        conversation.addAll(requestMessages)
                        conversation.add("assistant" to answer.toString())
                        while (conversation.size > 12) conversation.removeAt(0)
                        transcript.append("\n")
                    }
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        transcript.append("\n[Response interrupted; this turn was not saved to conversation context.]\n")
                        showError(error)
                    }
                }
            } finally {
                SwingUtilities.invokeLater {
                    if (sessionEpoch == requestEpoch) sending = false
                }
            }
        }.start()
    }

    private fun logout() {
        voiceTransport?.cancel()
        voiceTransport = null
        liveTransport?.disconnect()
        liveTransport = null
        liveSessionId = null
        liveSessionOwner = false
        liveTalkButton.isEnabled = false
        liveEndButton.isEnabled = false
        liveTranslateButton.isEnabled = false
        voiceButton.isEnabled = false
        // Invalidate the local session immediately; network revocation must not block the UI.
        sessionEpoch++
        sending = false
        val currentToken = token
        val client = api
        token = null
        api = null
        conversation.clear()
        provider.removeAllItems()
        runCatching { vault.clear() }.onFailure {
            status.text = "Signed out locally; encrypted vault cleanup failed"
        }
        transcript.append("\nSigned out locally. Encrypted session removed.\n")
        if (currentToken == null || client == null) {
            status.text = "Signed out"
            return
        }
        status.text = "Signed out locally; confirming server revocation…"
        Thread {
            val revoked = runCatching { client.logout(currentToken) }.isSuccess
            SwingUtilities.invokeLater {
                status.text = if (revoked) "Signed out; server revocation confirmed"
                    else "Signed out locally; server revocation could not be confirmed"
            }
        }.start()
    }

    private fun busy(value: Boolean) { status.text = if (value) "Connecting…" else "Ready" }
    private fun showError(error: Throwable) {
        JOptionPane.showMessageDialog(this, error.message ?: "Unexpected error", "AIBrain", JOptionPane.ERROR_MESSAGE)
    }
}

fun main() {
    SwingUtilities.invokeLater { DesktopWindow() }
}
