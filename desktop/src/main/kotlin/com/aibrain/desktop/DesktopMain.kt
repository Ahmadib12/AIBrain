package com.aibrain.desktop

import java.awt.BorderLayout
import java.awt.Dimension
import java.awt.Font
import java.awt.GridBagConstraints
import java.awt.GridBagLayout
import java.awt.GridLayout
import java.awt.Insets
import java.io.IOException
import java.nio.file.Files
import javax.swing.*
import kotlinx.serialization.json.*

private class DesktopWindow : JFrame("AIBrain") {
    private val baseUrl = JTextField(System.getenv("AIBRAIN_API_BASE_URL") ?: "https://api.aibrain.invalid/")
    private val email = JTextField()
    private val password = JPasswordField()
    private val vaultPassphrase = JPasswordField()
    private val passkeyCeremony = DesktopWebAuthnCeremony()
    private val displayName = JTextField()
    private val transcript = JTextArea()
    private val composer = JTextField()
    private val provider = JComboBox<String>()
    private val cancelChatButton = JButton("Cancel").apply { isEnabled = false }
    private val status = JLabel("Not connected")
    private val sessionStore = SessionCredentialStore.forUserHome()
    @Volatile private var api: AIBrainApiClient? = null
    @Volatile private var token: String? = null
    @Volatile private var currentAccount: String? = null
    @Volatile private var sending = false
    @Volatile private var sessionEpoch = 0L
    @Volatile private var chatGeneration = 0L
    @Volatile private var chatThread: Thread? = null
    @Volatile private var chatCancellation: ChatCancellation? = null
    // Short-lived conversation context; never persisted with the session token.
    private val conversation = ConversationContext()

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
                        stopActiveChat()
                        token = null
                        api = null
                        clearSessionConversation()
                        status.text = "Session not revoked; local token remains encrypted"
                    }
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
        add(JButton("Sign in with passkey").apply { addActionListener { authenticateWithPasskey() } }, c)
        c.gridy++
        add(JButton("Create account").apply { addActionListener { authenticate(true) } }, c)
        c.gridy++
        add(JButton("Unlock saved session").apply { addActionListener { unlock() } }, c)
        c.gridy++
        add(JButton("Account & sessions").apply { addActionListener { manageAccount() } }, c)
        c.gridy++
        add(JButton("Delete account").apply { addActionListener { deleteAccount() } }, c)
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
        leftActions.add(JButton("Multi-agent").apply { addActionListener { createMultiAgentPlan() } })
        leftActions.add(JButton("Plans").apply { addActionListener { manageMultiAgentPlans() } })
        leftActions.add(JButton("Memory").apply { addActionListener { managePersonalMemory() } })
        leftActions.add(JButton("Security").apply { addActionListener { manageSecurity() } })
        controls.add(leftActions, BorderLayout.WEST)
        controls.add(composer, BorderLayout.CENTER)
        controls.add(JPanel().apply {
            add(cancelChatButton)
            add(JButton("Send").apply { addActionListener { sendMessage() } })
        }, BorderLayout.EAST)
        cancelChatButton.addActionListener { cancelChat() }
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
        busy(true)
        Thread {
            try {
                if (register) client.register(email.text.trim(), String(accountPassword), displayName.text.trim())
                val newToken = client.login(email.text.trim(), String(accountPassword))
                if (sessionEpoch != authEpoch) {
                    runCatching { client.logout(newToken) }
                    return@Thread
                }
                val account = email.text.trim()
                if (currentAccount != null && currentAccount != account) {
                    sessionStore.clear(currentAccount!!)
                }
                val storageMode = sessionStore.save(account, newToken, vaultPassword)
                accountPassword.fill('\u0000')
                vaultPassword.fill('\u0000')
                SwingUtilities.invokeLater {
                    if (sessionEpoch != authEpoch) {
                        runCatching { sessionStore.clear(account) }
                        runCatching { client.logout(newToken) }
                        return@invokeLater
                    }
                    sessionEpoch++
                    stopActiveChat()
                    clearSessionConversation()
                    api = client; token = newToken; currentAccount = account
                    status.text = if (storageMode == SessionCredentialStorageMode.NATIVE)
                        "Signed in with native credential storage"
                    else "Signed in with encrypted vault fallback"
                    password.text = ""; vaultPassphrase.text = ""
                    loadProviders()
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

    private fun authenticateWithPasskey() {
        val account = email.text.trim()
        if (account.isBlank()) {
            showError(IllegalArgumentException("Enter the account email for passkey sign-in")); return
        }
        val authEpoch = sessionEpoch
        val client = runCatching { AIBrainApiClient(baseUrl.text) }.getOrElse { showError(it); return }
        busy(true)
        Thread {
            try {
                val options = client.passkeyAuthenticationOptions(account)
                val ceremony = passkeyCeremony.createCredential(options, WebAuthnPurpose.AUTHENTICATION)
                val challengeRecordId = ceremony["challenge_record_id"]!!.jsonPrimitive.content
                val credential = ceremony["credential"]!!.jsonObject
                val newToken = client.verifyPasskeyAuthentication(account, challengeRecordId, credential)
                if (sessionEpoch != authEpoch) {
                    runCatching { client.logout(newToken) }
                    return@Thread
                }
                val vaultPassword = vaultPassphrase.password
                val storageMode = sessionStore.save(account, newToken, vaultPassword)
                vaultPassword.fill('\u0000')
                SwingUtilities.invokeLater {
                    if (sessionEpoch != authEpoch) {
                        runCatching { sessionStore.clear(account) }
                        runCatching { client.logout(newToken) }
                        return@invokeLater
                    }
                    sessionEpoch++
                    stopActiveChat()
                    clearSessionConversation()
                    api = client; token = newToken; currentAccount = account
                    status.text = if (storageMode == SessionCredentialStorageMode.NATIVE)
                        "Signed in with passkey and native credential storage"
                    else "Signed in with passkey and encrypted vault fallback"
                    password.text = ""; vaultPassphrase.text = ""
                    loadProviders()
                    busy(false)
                }
            } catch (error: Throwable) {
                SwingUtilities.invokeLater { if (sessionEpoch == authEpoch) { busy(false); showError(error) } }
            }
        }.start()
    }

    private fun unlock() {
        val vaultPassword = vaultPassphrase.password
        val account = email.text.trim()
        if (account.isBlank()) {
            vaultPassword.fill('\u0000')
            showError(IllegalArgumentException("Enter the saved session account email")); return
        }
        try {
            val fallbackPassphrase = vaultPassword.takeIf { it.size >= 12 }
            val saved = sessionStore.load(account, fallbackPassphrase) ?: error("No saved session exists")
            val client = AIBrainApiClient(baseUrl.text)
            sessionEpoch++
            stopActiveChat()
            clearSessionConversation()
            token = saved; api = client; currentAccount = account
            vaultPassphrase.text = ""
            status.text = "Saved session unlocked"
            loadProviders()
        } catch (error: Throwable) { showError(error) }
        finally { vaultPassword.fill('\u0000') }
    }

    private fun isCurrentSession(currentToken: String, epoch: Long): Boolean =
        token == currentToken && sessionEpoch == epoch

    private fun invalidateExpiredSession(expiredToken: String, expectedEpoch: Long) {
        val invalidate = {
            if (isCurrentSession(expiredToken, expectedEpoch)) {
                sessionEpoch++
                stopActiveChat()
                token = null
                api = null
                runCatching { sessionStore.clear(currentAccount ?: "") }
                clearSessionConversation()
                provider.removeAllItems()
                status.text = "Session expired; sign in again"
            }
        }
        if (SwingUtilities.isEventDispatchThread()) invalidate()
        else SwingUtilities.invokeLater(invalidate)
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
                var plan = client.executeMultiAgentPlan(currentToken, planId)
                for (attempt in 0 until 90) {
                    val state = plan["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                    SwingUtilities.invokeLater {
                        if (isCurrentSession(currentToken, requestEpoch))
                            status.text = "Multi-agent plan: $state"
                    }
                    if (state in setOf("completed", "failed", "cancelled", "conflicted")) break
                    Thread.sleep(2_000)
                    plan = client.getMultiAgentPlan(currentToken, planId)
                }
                val state = plan["status"]?.jsonPrimitive?.contentOrNull ?: "unknown"
                val summary = plan["result"]?.jsonObject?.get("summary")?.jsonPrimitive?.contentOrNull
                    ?: "Plan finished with status: $state"
                SwingUtilities.invokeLater {
                    if (!isCurrentSession(currentToken, requestEpoch)) return@invokeLater
                    status.text = "Multi-agent plan: $state"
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

    private fun registerPasskey(client: AIBrainApiClient, currentToken: String) {
        val passwordField = JPasswordField()
        val nameField = JTextField()
        val panel = JPanel(GridLayout(0, 1, 4, 4)).apply {
            add(JLabel("Passkey name")); add(nameField)
            add(JLabel("Account password (reauthentication)")); add(passwordField)
        }
        val confirmed = JOptionPane.showConfirmDialog(this, panel, "Register passkey",
            JOptionPane.OK_CANCEL_OPTION, JOptionPane.WARNING_MESSAGE)
        if (confirmed != JOptionPane.OK_OPTION) return
        val password = passwordField.password
        val requestEpoch = sessionEpoch
        busy(true)
        Thread {
            try {
                val options = client.passkeyRegistrationOptions(currentToken, password)
                password.fill('\u0000')
                val ceremony = passkeyCeremony.createCredential(options, WebAuthnPurpose.REGISTRATION)
                val challengeRecordId = ceremony["challenge_record_id"]!!.jsonPrimitive.content
                val credential = ceremony["credential"]!!.jsonObject
                client.verifyPasskeyRegistration(
                    currentToken,
                    challengeRecordId,
                    credential,
                    nameField.text.trim().ifBlank { null },
                )
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) {
                        busy(false)
                        status.text = "Passkey registered and verified by the backend"
                        JOptionPane.showMessageDialog(this, "The passkey was registered successfully.")
                    }
                }
            } catch (error: Throwable) {
                password.fill('\u0000')
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) { busy(false); showError(error) }
                }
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
            "\n\nPasskey enrollment and sign-in use a system-browser WebAuthn ceremony; every ceremony is verified by the backend."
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
        val options = arrayOf("Register passkey", "Revoke selected active passkey", "Close")
        val choice = JOptionPane.showOptionDialog(this, panel, "Account security",
            JOptionPane.DEFAULT_OPTION, JOptionPane.PLAIN_MESSAGE, null, options, options[1])
        if (choice == 0) {
            registerPasskey(client, currentToken); return
        }
        if (choice == 1) {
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
                val history = client.memoryHistory(currentToken)
                val candidates = client.memoryCandidates(currentToken)
                SwingUtilities.invokeLater {
                    if (isCurrentSession(currentToken, requestEpoch)) showPersonalMemoryManager(client, currentToken, consent, records, history, candidates)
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
        history: List<JsonObject>,
        candidates: List<JsonObject>,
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
            "\nPending candidates: " + candidates.count { it["status"]?.jsonPrimitive?.contentOrNull == "pending" } +
            "\nHistory entries: " + history.size +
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
        options += "Edit selected record"
        options += "Review memory candidates"
        options += "View memory history"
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
            "Edit selected record" -> {
                val selected = list.selectedIndex
                if (selected < 0) { showError(IllegalArgumentException("Select a memory record first")); return }
                val row = rows[selected]
                val original = records[selected]["value"]?.toString().orEmpty()
                val valueText = JOptionPane.showInputDialog(this, "New JSON value:", original) ?: return
                val confidenceText = JOptionPane.showInputDialog(this, "Confidence (0.0–1.0):", "1.0") ?: return
                val confidence = confidenceText.toDoubleOrNull()
                if (confidence == null || confidence !in 0.0..1.0) {
                    showError(IllegalArgumentException("Confidence must be from 0.0 to 1.0")); return
                }
                val confirm = JOptionPane.showConfirmDialog(this,
                    "Replace this memory record?\n" + row.label,
                    "Confirm memory edit", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                if (confirm == JOptionPane.YES_OPTION) runMemoryAction("Editing personal memory…", client, currentToken) {
                    val value = runCatching { Json.parseToJsonElement(valueText) }
                        .getOrElse { JsonPrimitive(valueText) }
                    client.updateMemory(currentToken, row.id, value, confidence)
                }
            }
            "Review memory candidates" -> {
                val pending = candidates.filter { it["status"]?.jsonPrimitive?.contentOrNull == "pending" }
                if (pending.isEmpty()) {
                    JOptionPane.showMessageDialog(this, "No pending memory candidates."); return
                }
                val candidateRows = pending.map {
                    val id = it["id"]?.jsonPrimitive?.contentOrNull.orEmpty()
                    val key = it["key"]?.jsonPrimitive?.contentOrNull ?: "unnamed"
                    val value = it["value"]?.toString() ?: "null"
                    MemoryRow(id, "$key · $value")
                }
                val selected = JOptionPane.showInputDialog(this, "Select a candidate:", "Memory candidates",
                    JOptionPane.QUESTION_MESSAGE, null, candidateRows.toTypedArray(), candidateRows.first()) as? MemoryRow
                if (selected != null) {
                    val approve = JOptionPane.showConfirmDialog(this,
                        "Approve this memory candidate?\n" + selected.label,
                        "Confirm candidate approval", JOptionPane.YES_NO_OPTION, JOptionPane.WARNING_MESSAGE)
                    if (approve == JOptionPane.YES_OPTION || approve == JOptionPane.NO_OPTION) {
                        runMemoryAction("Resolving memory candidate…", client, currentToken) {
                            client.resolveMemoryCandidate(currentToken, selected.id, approve == JOptionPane.YES_OPTION)
                        }
                    }
                }
            }
            "View memory history" -> {
                val lines = history.map { item ->
                    val action = item["action"]?.jsonPrimitive?.contentOrNull ?: "change"
                    val key = item["key"]?.jsonPrimitive?.contentOrNull ?: "unnamed"
                    val at = item["occurred_at"]?.jsonPrimitive?.contentOrNull ?: "unknown time"
                    "$action · $key · $at"
                }
                val view = JTextArea(lines.joinToString("\n").ifBlank { "No memory history." }, 16, 70)
                view.isEditable = false
                view.lineWrap = true
                JOptionPane.showMessageDialog(this, JScrollPane(view), "Personal-memory history", JOptionPane.INFORMATION_MESSAGE)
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
        val requestGeneration = ++chatGeneration
        val cancellation = ChatCancellation()
        chatCancellation = cancellation
        cancelChatButton.isEnabled = true
        composer.text = ""
        val requestMessages = conversation.prepare(message)
        transcript.append("\nYou: $message\nAIBrain: ")
        val selectedProvider = provider.selectedItem?.toString()?.takeIf { it != "Automatic" }
        val requestEpoch = sessionEpoch
        val worker = Thread {
            val answer = StringBuilder()
            try {
                client.streamChat(currentToken, requestMessages, selectedProvider, cancellation) { chunk ->
                    answer.append(chunk)
                    SwingUtilities.invokeLater {
                        if (isActiveChat(currentToken, requestEpoch, requestGeneration)) transcript.append(chunk)
                    }
                }
                if (answer.isEmpty()) throw IllegalStateException("The AI stream completed without a response")
                SwingUtilities.invokeLater {
                    if (isActiveChat(currentToken, requestEpoch, requestGeneration)) {
                        conversation.commit(requestMessages, answer.toString())
                        transcript.append("\n")
                    }
                }
            } catch (error: Throwable) {
                if (error is SessionExpiredException) invalidateExpiredSession(currentToken, requestEpoch)
                SwingUtilities.invokeLater {
                    if (isActiveChat(currentToken, requestEpoch, requestGeneration)) {
                        transcript.append("\n[Response interrupted; this turn was not saved to conversation context.]\n")
                        showError(error)
                    }
                }
            } finally {
                SwingUtilities.invokeLater {
                    if (chatGeneration == requestGeneration) {
                        sending = false
                        chatThread = null
                        chatCancellation = null
                        cancelChatButton.isEnabled = false
                    }
                }
            }
        }
        chatThread = worker
        worker.start()
    }

    private fun isActiveChat(currentToken: String, epoch: Long, generation: Long): Boolean =
        sending && chatGeneration == generation && isCurrentSession(currentToken, epoch)

    private fun cancelChat() {
        if (!sending) return
        stopActiveChat()
        transcript.append("\n[Response cancelled; this turn was not saved to conversation context.]\n")
        status.text = "Response cancelled"
    }

    private fun stopActiveChat() {
        chatGeneration++
        sending = false
        cancelChatButton.isEnabled = false
        val cancellation = chatCancellation
        chatCancellation = null
        val worker = chatThread
        chatThread = null
        var cleanupError: IOException? = null
        try {
            cancellation?.cancel()
        } catch (error: IOException) {
            cleanupError = error
        } finally {
            worker?.interrupt()
        }
        if (cleanupError != null) {
            status.text = "Chat cancellation requested; stream cleanup reported an error"
            showError(cleanupError)
        }
    }

    private fun clearSessionConversation() {
        conversation.clear()
        transcript.text = ""
    }

    private fun logout() {
        // Invalidate the local session immediately; network revocation must not block the UI.
        sessionEpoch++
        stopActiveChat()
        val currentToken = token
        val client = api
        token = null
        api = null
        clearSessionConversation()
        provider.removeAllItems()
        runCatching { sessionStore.clear(currentAccount ?: "") }.onFailure {
            status.text = "Signed out locally; local credential cleanup failed"
        }
        currentAccount = null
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

    private fun deleteAccount() {
        val currentToken = token
        val client = api
        if (currentToken == null || client == null) {
            showError(IllegalStateException("Sign in before deleting your account")); return
        }
        val confirmation = JTextField(20)
        val prompt = JPanel(GridLayout(0, 1, 4, 4)).apply {
            add(JLabel("This permanently deletes your AIBrain account and associated server-side data."))
            add(JLabel("Type DELETE to confirm."))
            add(confirmation)
        }
        val confirmed = JOptionPane.showConfirmDialog(
            this,
            prompt,
            "Delete AIBrain account",
            JOptionPane.OK_CANCEL_OPTION,
            JOptionPane.WARNING_MESSAGE,
        )
        if (confirmed != JOptionPane.OK_OPTION || confirmation.text != "DELETE") {
            if (confirmed == JOptionPane.OK_OPTION) showError(IllegalArgumentException("Type DELETE exactly to confirm"))
            return
        }
        val finalConfirmation = JOptionPane.showConfirmDialog(
            this,
            "Permanently delete this account? This cannot be undone.",
            "Confirm permanent account deletion",
            JOptionPane.YES_NO_OPTION,
            JOptionPane.WARNING_MESSAGE,
        )
        if (finalConfirmation != JOptionPane.YES_OPTION) return

        sessionEpoch++
        val deletionEpoch = sessionEpoch
        stopActiveChat()
        token = null
        api = null
        clearSessionConversation()
        provider.removeAllItems()
        val vaultCleared = try {
            sessionStore.clear(currentAccount ?: "")
            currentAccount = null
            true
        } catch (error: Exception) {
            showError(error)
            false
        }
        transcript.append("\nSigned out locally; account deletion is in progress.\n")
        status.text = if (vaultCleared) "Deleting account…" else "Deleting account; local credential cleanup failed"
        Thread {
            try {
                client.deleteAccount(currentToken)
                SwingUtilities.invokeLater {
                    if (sessionEpoch == deletionEpoch && token == null) {
                        status.text = "Account deleted"
                        transcript.append("AIBrain account and server-side data deleted.\n")
                    }
                }
            } catch (error: Exception) {
                SwingUtilities.invokeLater {
                    if (sessionEpoch == deletionEpoch && token == null) {
                        status.text = "Account deletion could not be confirmed; sign in to check its status"
                        showError(error)
                    }
                }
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
