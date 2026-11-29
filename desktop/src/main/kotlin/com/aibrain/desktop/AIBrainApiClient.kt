package com.aibrain.desktop

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.*
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration

class AIBrainApiClient(baseUrl: String) {
    private val base = validateBaseUrl(baseUrl)
    private val http = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(15))
        .followRedirects(HttpClient.Redirect.NEVER)
        .build()
    private val json = Json { ignoreUnknownKeys = true; isLenient = false }

    fun register(email: String, password: String, displayName: String?) {
        val body = buildJsonObject {
            put("email", email); put("password", password)
            if (!displayName.isNullOrBlank()) put("display_name", displayName)
        }
        request("POST", "/api/v1/auth/register", body)
    }

    fun login(email: String, password: String): String {
        val body = buildJsonObject { put("email", email); put("password", password) }
        val response = request("POST", "/api/v1/auth/login", body)
        return response["access_token"]?.jsonPrimitive?.content
            ?.takeIf { it.isNotBlank() } ?: error("Login response did not contain a session token")
    }

    fun providers(token: String): List<String> {
        val response = request("GET", "/api/v1/providers/catalog", token = token)
        return response["providers"]?.jsonArray?.mapNotNull {
            it.jsonObject["id"]?.jsonPrimitive?.content
        } ?: emptyList()
    }

    fun chat(token: String, message: String, provider: String?): String {
        val body = buildJsonObject {
            put("messages", buildJsonArray {
                add(buildJsonObject { put("role", "user"); put("content", message) })
            })
            put("task_type", "general")
            put("allow_fallback", false)
            if (!provider.isNullOrBlank()) put("provider", provider)
        }
        val response = request("POST", "/api/v1/providers/chat", body, token)
        return response["content"]?.jsonPrimitive?.content
            ?: error("Chat response did not contain content")
    }

    fun logout(token: String) {
        request("POST", "/api/v1/auth/logout", token = token)
    }

    private fun request(
        method: String,
        path: String,
        body: JsonObject? = null,
        token: String? = null,
    ): JsonObject {
        val builder = HttpRequest.newBuilder(base.resolve(path))
            .timeout(Duration.ofSeconds(60))
            .header("Accept", "application/json")
        if (token != null) builder.header("Authorization", "Bearer $token")
        if (body != null) builder.header("Content-Type", "application/json")
        when (method) {
            "GET" -> builder.GET()
            "POST" -> builder.POST(HttpRequest.BodyPublishers.ofString(body?.let { json.encodeToString(it) } ?: "{}"))
            else -> error("Unsupported HTTP method")
        }
        val response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString())
        if (response.statusCode() !in 200..299) {
            if (response.statusCode() == 401) throw SessionExpiredException()
            val safeMessage = runCatching {
                json.parseToJsonElement(response.body()).jsonObject["detail"]?.jsonPrimitive?.content
            }.getOrNull()?.take(300) ?: "Request failed (HTTP ${response.statusCode()})"
            throw ApiException(safeMessage)
        }
        if (response.body().isBlank()) return buildJsonObject { }
        return json.parseToJsonElement(response.body()).jsonObject
    }

    companion object {
        fun validateBaseUrl(value: String): URI {
            val uri = URI(value.trim())
            require(uri.scheme == "https" || (uri.scheme == "http" && (uri.host == "localhost" || uri.host == "127.0.0.1"))) {
                "API URL must use HTTPS (HTTP is allowed only for localhost development)"
            }
            require(uri.host != null && uri.userInfo == null && uri.query == null && uri.fragment == null) {
                "API URL must be a plain origin or path without credentials, query, or fragment"
            }
            return URI(uri.toString().trimEnd('/') + "/")
        }
    }
}

class SessionExpiredException : IllegalStateException("Session expired. Sign in again.")
class ApiException(message: String) : IllegalStateException(message)
