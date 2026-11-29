package com.aibrain

import android.view.WindowManager
import androidx.compose.ui.test.assertExists
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.aibrain.data.SessionStore
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class MainActivityLifecycleTest {
    @get:Rule
    val composeRule = createAndroidComposeRule<MainActivity>()

    @Test
    fun startup_session_recreation_and_logout_cleanup_are_secure() {
        val sessionStore = SessionStore(composeRule.activity)
        sessionStore.clear()
        composeRule.activityRule.scenario.recreate()
        composeRule.onNodeWithText("Sign in to AIBrain").assertExists()
        assertTrue(
            composeRule.activity.window.attributes.flags and WindowManager.LayoutParams.FLAG_SECURE != 0,
        )

        sessionStore.saveToken("test-session")
        composeRule.activityRule.scenario.recreate()
        composeRule.onNodeWithText("Chat").assertExists()
        assertTrue(SessionStore(composeRule.activity).token() == "test-session")

        sessionStore.clear()
        composeRule.activityRule.scenario.recreate()
        composeRule.onNodeWithText("Sign in to AIBrain").assertExists()
    }
}
