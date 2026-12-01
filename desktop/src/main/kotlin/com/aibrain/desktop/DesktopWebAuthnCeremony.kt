package com.aibrain.desktop

import com.sun.net.httpserver.HttpServer
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.net.InetSocketAddress
import java.net.URI
import java.nio.charset.StandardCharsets
import java.util.Base64
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

class DesktopWebAuthnCeremony(
    private val ceremonyTimeoutSeconds: Long = 300,
) {
    fun createCredential(optionsResponse: JsonObject, purpose: WebAuthnPurpose): JsonObject {
        validateOptionsResponse(optionsResponse)
        val options = optionsResponse["options"]!!.jsonObject
        val expectedChallenge = options["challenge"]?.jsonPrimitive?.content
            ?: throw IllegalArgumentException("Passkey challenge is missing")
        val rpId = options["rpId"]?.jsonPrimitive?.content
            ?: throw IllegalArgumentException("Passkey RP ID is missing")
        require(expectedChallenge.isNotBlank()) { "Passkey challenge is empty" }
        require(rpId.isNotBlank()) { "Passkey RP ID is empty" }

        val result = AtomicReference<JsonObject?>()
        val latch = CountDownLatch(1)
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val origin = "http://localhost:${server.address.port}"
        val callbackPath = "/aibrain-webauthn"

        server.createContext(callbackPath) { exchange ->
            try {
                if (exchange.requestMethod != "POST") {
                    exchange.sendResponseHeaders(405, -1)
                    return@createContext
                }
                val originHeader = exchange.requestHeaders.getFirst("Origin")
                if (originHeader != null && originHeader != origin) {
                    exchange.sendResponseHeaders(403, -1)
                    return@createContext
                }
                val body = exchange.requestBody.use { it.readBytes() }
                require(body.size <= 2 * 1024 * 1024) { "Passkey response is too large" }
                val parsed = kotlinx.serialization.json.Json.parseToJsonElement(
                    body.toString(StandardCharsets.UTF_8),
                ).jsonObject
                val credential = parsed["credential"]?.jsonObject
                    ?: throw IllegalArgumentException("Credential response is missing")
                val returnedChallenge = credential["response"]?.jsonObject
                    ?.get("clientDataJSON")?.jsonPrimitive?.content
                if (returnedChallenge.isNullOrBlank()) {
                    throw IllegalArgumentException("WebAuthn client data is missing")
                }
                val credentialOrigin = decodeClientDataOrigin(returnedChallenge)
                if (credentialOrigin != origin && credentialOrigin != "http://127.0.0.1:${server.address.port}") {
                    throw IllegalArgumentException("Passkey origin does not match the desktop ceremony")
                }
                result.set(credential)
                exchange.sendResponseHeaders(200, 2)
                exchange.responseBody.use { it.write("OK".toByteArray()) }
            } catch (error: Throwable) {
                result.set(null)
                exchange.sendResponseHeaders(400, -1)
            } finally {
                latch.countDown()
            }
        }

        val page = ceremonyPage(options.toString().replace("</", "<\\/"), purpose, callbackPath)
        server.createContext("/") { exchange ->
            exchange.responseHeaders.set("Content-Type", "text/html; charset=utf-8")
            exchange.sendResponseHeaders(200, page.toByteArray(StandardCharsets.UTF_8).size.toLong())
            exchange.responseBody.use { it.write(page.toByteArray(StandardCharsets.UTF_8)) }
        }
        server.start()

        try {
            openBrowser(URI(origin))
            if (!latch.await(ceremonyTimeoutSeconds, TimeUnit.SECONDS)) {
                throw IllegalStateException("Passkey ceremony timed out")
            }
        } finally {
            server.stop(0)
        }

        val credential = result.get() ?: throw IllegalArgumentException("Passkey ceremony returned no valid credential")
        return JsonObject(mapOf(
            "credential" to credential,
            "challenge_record_id" to (optionsResponse["challenge_record_id"] ?: JsonPrimitive("")),
            "rp_id" to JsonPrimitive(rpId),
            "challenge" to JsonPrimitive(expectedChallenge),
        ))
    }

    fun validateOptionsResponse(optionsResponse: JsonObject) {
        val challengeRecordId = optionsResponse["challenge_record_id"]?.jsonPrimitive?.content
            ?: throw IllegalArgumentException("Passkey challenge record ID is missing")
        require(challengeRecordId.isNotBlank()) { "Passkey challenge record ID is empty" }
        require(optionsResponse["options"] is JsonObject) { "Passkey options are missing" }
        val options = optionsResponse["options"]!!.jsonObject
        require(options["challenge"]?.jsonPrimitive?.content?.isNotBlank() == true) {
            "Passkey challenge is missing"
        }
        require(options["rpId"]?.jsonPrimitive?.content?.isNotBlank() == true) {
            "Passkey RP ID is missing"
        }
    }

    private fun decodeClientDataOrigin(clientDataBase64: String): String {
        val bytes = try {
            Base64.getUrlDecoder().decode(padding(clientDataBase64))
        } catch (_: IllegalArgumentException) {
            throw IllegalArgumentException("Passkey client data is not valid base64url")
        }
        val json = kotlinx.serialization.json.Json.parseToJsonElement(bytes.toString(StandardCharsets.UTF_8)).jsonObject
        return json["origin"]?.jsonPrimitive?.content
            ?: throw IllegalArgumentException("Passkey client data origin is missing")
    }

    private fun padding(value: String): String {
        val remainder = value.length % 4
        return if (remainder == 0) value else value + "=".repeat(4 - remainder)
    }

    private fun openBrowser(uri: URI) {
        try {
            if (java.awt.Desktop.isDesktopSupported()) {
                java.awt.Desktop.getDesktop().browse(uri)
                return
            }
        } catch (_: Throwable) {
            // Fall through to platform command launch.
        }
        val os = System.getProperty("os.name", "").lowercase()
        val command = when {
            os.contains("win") -> listOf("rundll32", "url.dll,FileProtocolHandler", uri.toString())
            os.contains("mac") -> listOf("open", uri.toString())
            else -> listOf("xdg-open", uri.toString())
        }
        val process = ProcessBuilder(command).start()
        if (!process.waitFor(10, TimeUnit.SECONDS)) {
            process.destroyForcibly()
            throw IllegalStateException("Could not open the passkey browser ceremony")
        }
        if (process.exitValue() != 0) throw IllegalStateException("Could not open the passkey browser ceremony")
    }

    private fun ceremonyPage(optionsJson: String, purpose: WebAuthnPurpose, callbackPath: String): String {
        val action = if (purpose == WebAuthnPurpose.REGISTRATION) "create" else "get"
        return """<!doctype html>
<html><head><meta charset="utf-8"><title>AIBrain Passkey</title></head>
<body style="font-family:system-ui;margin:40px"><h2>AIBrain Passkey</h2><p id="status">Waiting for authenticator…</p>
<script>
const options = $optionsJson;
const b64u = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
const b64to = (value) => Uint8Array.from(atob(value.replace(/-/g,'+').replace(/_/g,'/') + '='.repeat((4 - value.length % 4) % 4)), c => c.charCodeAt(0)).buffer;
const publicKey = Object.assign({}, options);
publicKey.challenge = b64to(publicKey.challenge);
if (publicKey.user && publicKey.user.id) publicKey.user.id = b64to(publicKey.user.id);
if (publicKey.allowCredentials) publicKey.allowCredentials = publicKey.allowCredentials.map(c => Object.assign({}, c, {id:b64to(c.id)}));
if (publicKey.excludeCredentials) publicKey.excludeCredentials = publicKey.excludeCredentials.map(c => Object.assign({}, c, {id:b64to(c.id)}));
async function run() {
  try {
    const credential = await navigator.credentials.$action(publicKey);
    if (!credential) throw new Error('Authenticator returned no credential');
    let response;
    if ('$action' === 'create') {
      response = {
        id: credential.id,
        rawId: b64u(credential.rawId),
        type: credential.type,
        response: {
          attestationObject: b64u(credential.response.attestationObject),
          clientDataJSON: b64u(credential.response.clientDataJSON),
          transports: typeof credential.response.getTransports === 'function' ? credential.response.getTransports() : []
        }
      };
    } else {
      response = {
        id: credential.id,
        rawId: b64u(credential.rawId),
        type: credential.type,
        response: {
          authenticatorData: b64u(credential.response.authenticatorData),
          clientDataJSON: b64u(credential.response.clientDataJSON),
          signature: b64u(credential.response.signature),
          userHandle: credential.response.userHandle ? b64u(credential.response.userHandle) : null
        }
      };
    }
    const sent = await fetch('$callbackPath', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({credential:response})});
    if (!sent.ok) throw new Error('The local passkey callback rejected the credential');
    document.getElementById('status').textContent = 'Passkey confirmed. Return to AIBrain.';
  } catch (error) {
    document.getElementById('status').textContent = 'Passkey ceremony failed: ' + error.message;
  }
}
run();
</script></body></html>"""
    }
}

enum class WebAuthnPurpose {
    REGISTRATION,
    AUTHENTICATION,
}
