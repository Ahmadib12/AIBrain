package com.aibrain.desktop

import kotlin.test.Test
import kotlin.test.assertEquals

class ConversationContextTest {
    @Test fun clearingContextPreventsPreviousAccountMessagesFromEnteringNextRequest() {
        val context = ConversationContext()
        val firstRequest = context.prepare("first account question")
        context.commit(firstRequest, "first account response")

        context.clear()

        assertEquals(emptyList(), context.snapshot())
        assertEquals(
            listOf("user" to "second account question"),
            context.prepare("second account question"),
        )
    }

    @Test fun committedConversationRemainsBoundedToTwelveMessages() {
        val context = ConversationContext()
        repeat(8) { index ->
            val request = context.prepare("question $index")
            context.commit(request, "answer $index")
        }

        assertEquals(12, context.snapshot().size)
        assertEquals("assistant" to "answer 7", context.snapshot().last())
    }
}
