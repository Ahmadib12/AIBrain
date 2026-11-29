package com.aibrain.data

import android.app.Activity
import androidx.credentials.CredentialManager
import androidx.credentials.GetCredentialRequest
import androidx.credentials.GetPublicKeyCredentialOption
import androidx.credentials.PublicKeyCredential
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import java.io.IOException

class PasskeyAuthenticator(
    private val api: AIBrainApi,
    private val sessionStorage: SessionStorage,
) {
    private val credentialManagerJson = Json

    suspend fun authenticate(activity: Activity, email: String): String {
        val normalizedEmail = email.trim()
        val challenge = api.passkeyAuthenticationOptions(
            PasskeyAuthenticationOptionsRequest(normalizedEmail),
        )
        val requestJson = credentialManagerJson.encodeToString(challenge.options)
        val request = GetCredentialRequest(
            listOf(GetPublicKeyCredentialOption(requestJson)),
        )
        val credentialResponse = CredentialManager.create(activity)
            .getCredential(activity, request)
        val publicKeyCredential = credentialResponse.credential as? PublicKeyCredential
            ?: throw IOException("Credential Manager returned an unsupported credential type")
        val assertion = Json.parseToJsonElement(
            publicKeyCredential.authenticationResponseJson,
        ).jsonObject
        val verified = api.verifyPasskeyAuthentication(
            PasskeyAuthenticationVerifyRequest(
                email = normalizedEmail,
                challenge_record_id = challenge.challenge_record_id,
                assertion = assertion,
            ),
        )
        sessionStorage.saveToken(verified.access_token)
        return verified.access_token
    }
}
