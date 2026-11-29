package com.aibrain.desktop

import java.awt.BorderLayout
import java.awt.Dimension
import java.awt.Font
import java.awt.GridBagConstraints
import java.awt.GridBagLayout
import java.awt.Insets
import java.nio.file.Path
import javax.swing.*

private class DesktopWindow : JFrame("AIBrain") {
    private val baseUrl = JTextField(System.getenv("AIBRAIN_API_BASE_URL") ?: "https://api.aibrain.invalid/")
    private val email = JTextField()
    private val password = JPasswordField()
    private val vaultPassphrase = JPasswordField()
    private val displayName = JTextField()
    private val transcript = JTextArea()
    private val composer = JTextField()
    private val provider = JComboBox<String>()
    private val status = JLabel("Not connected")
    private val vault = SecureTokenVault(Path.of(System.getProperty("user.home"), ".aibrain", "session.enc"))
    private var api: AIBrainApiClient? = null
    private var token: String? = null
    @Volatile private var sending = false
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
                    else { token = null; status.text = "Session not revoked; local token remains encrypted" }
                }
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
        controls.add(provider, BorderLayout.WEST)
        controls.add(composer, BorderLayout.CENTER)
        controls.add(JButton("Send").apply { addActionListener { sendMessage() } }, BorderLayout.EAST)
        composer.addActionListener { sendMessage() }
        add(controls, BorderLayout.SOUTH)
    }

    private fun authenticate(register: Boolean) {
        val client = runCatching { AIBrainApiClient(baseUrl.text) }.getOrElse { showError(it); return }
        val accountPassword = password.password
        val vaultPassword = vaultPassphrase.password
        if (email.text.isBlank() || accountPassword.isEmpty()) {
            showError(IllegalArgumentException("Email and account password are required")); return
        }
        if (vaultPassword.size < 12) {
            showError(IllegalArgumentException("Use a separate vault passphrase of at least 12 characters")); return
        }
        busy(true)
        Thread {
            try {
                if (register) client.register(email.text.trim(), String(accountPassword), displayName.text.trim())
                val newToken = client.login(email.text.trim(), String(accountPassword))
                vault.save(newToken, vaultPassword)
                accountPassword.fill('\u0000')
                vaultPassword.fill('\u0000')
                SwingUtilities.invokeLater {
                    api = client; token = newToken; status.text = "Signed in"
                    password.text = ""; vaultPassphrase.text = ""
                    loadProviders()
                    transcript.append("Connected to AIBrain. Your session is encrypted locally.\n")
                    busy(false)
                }
            } catch (error: Throwable) {
                accountPassword.fill('\u0000'); vaultPassword.fill('\u0000')
                SwingUtilities.invokeLater { busy(false); showError(error) }
            }
        }.start()
    }

    private fun unlock() {
        val vaultPassword = vaultPassphrase.password
        if (vaultPassword.size < 12) { showError(IllegalArgumentException("Enter your vault passphrase")); return }
        try {
            val saved = vault.load(vaultPassword) ?: error("No saved session exists")
            val client = AIBrainApiClient(baseUrl.text)
            token = saved; api = client
            vaultPassphrase.text = ""
            status.text = "Saved session unlocked"
            loadProviders()
        } catch (error: Throwable) { showError(error) }
        finally { vaultPassword.fill('\u0000') }
    }

    private fun loadProviders() {
        val currentToken = token ?: return
        Thread {
            try {
                val names = api?.providers(currentToken).orEmpty()
                SwingUtilities.invokeLater {
                    provider.removeAllItems()
                    names.forEach(provider::addItem)
                    if (names.isEmpty()) provider.addItem("Automatic")
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) {
                    token = null
                    vault.clear()
                    SwingUtilities.invokeLater { status.text = "Session expired; sign in again" }
                }
                SwingUtilities.invokeLater { showError(error) }
            }
        }.start()
    }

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
        Thread {
            val answer = StringBuilder()
            try {
                client.streamChat(currentToken, requestMessages, selectedProvider) { chunk ->
                    answer.append(chunk)
                    SwingUtilities.invokeLater { transcript.append(chunk) }
                }
                if (answer.isEmpty()) throw IllegalStateException("The AI stream completed without a response")
                conversation.clear()
                conversation.addAll(requestMessages)
                conversation.add("assistant" to answer.toString())
                while (conversation.size > 12) conversation.removeAt(0)
                SwingUtilities.invokeLater { transcript.append("\n") }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) {
                    token = null
                    vault.clear()
                    conversation.clear()
                    SwingUtilities.invokeLater { status.text = "Session expired; sign in again" }
                }
                SwingUtilities.invokeLater {
                    transcript.append("\n[Response interrupted; this turn was not saved to conversation context.]\n")
                    showError(error)
                }
            }
        }.start()
    }

    private fun logout() {
        val currentToken = token
        val client = api
        try {
            if (currentToken != null && client != null) client.logout(currentToken)
            status.text = "Signed out; server revocation confirmed"
        } catch (error: Throwable) {
            status.text = "Local sign-out; server revocation could not be confirmed"
            showError(error)
        } finally {
            token = null
            conversation.clear()
            vault.clear()
            provider.removeAllItems()
            transcript.append("\nSigned out. Local encrypted session removed.\n")
        }
    }

    private fun busy(value: Boolean) { status.text = if (value) "Connecting…" else "Ready" }
    private fun showError(error: Throwable) {
        JOptionPane.showMessageDialog(this, error.message ?: "Unexpected error", "AIBrain", JOptionPane.ERROR_MESSAGE)
    }
}

fun main() {
    SwingUtilities.invokeLater { DesktopWindow() }
}
