package com.aibrain.desktop

internal class ConversationContext(private val maxMessages: Int = 12) {
    private val messages = mutableListOf<Pair<String, String>>()

    init {
        require(maxMessages >= 2) { "Conversation context must hold at least one exchange" }
    }

    fun prepare(userMessage: String): List<Pair<String, String>> =
        (messages + ("user" to userMessage)).takeLast(maxMessages)

    fun commit(requestMessages: List<Pair<String, String>>, answer: String) {
        messages.clear()
        messages.addAll(requestMessages)
        messages.add("assistant" to answer)
        while (messages.size > maxMessages) messages.removeAt(0)
    }

    fun clear() {
        messages.clear()
    }

    fun snapshot(): List<Pair<String, String>> = messages.toList()
}
