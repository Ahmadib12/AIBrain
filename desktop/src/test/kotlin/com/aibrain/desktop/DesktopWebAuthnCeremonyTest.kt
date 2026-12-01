package com.aibrain.desktop

import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlin.test.Test
import kotlin.test.assertFailsWith

class DesktopWebAuthnCeremonyTest {
    @Test fun acceptsCompleteRegistrationAndAuthenticationChallengeShapes() {
        val ceremony = DesktopWebAuthnCeremony()
        val registration = buildJsonObject {
            put("challenge_record_id", "challenge-registration")
            put("options", buildJsonObject {
                put("challenge", "base64url-challenge")
                put("rpId", "localhost")
            })
        }
        ceremony.validateOptionsResponse(registration)

        val authentication = buildJsonObject {
            put("challenge_record_id", "challenge-authentication")
            put("options", buildJsonObject {
                put("challenge", "base64url-authentication")
                put("rpId", "localhost")
                put("allowCredentials", kotlinx.serialization.json.buildJsonArray {})
            })
        }
        ceremony.validateOptionsResponse(authentication)
    }

    @Test fun rejectsMissingChallengeRecordOwnerBinding() {
        val ceremony = DesktopWebAuthnCeremony()
        val missingRecord = buildJsonObject {
            put("options", buildJsonObject {
                put("challenge", "challenge")
                put("rpId", "localhost")
            })
        }
        assertFailsWith<IllegalArgumentException> { ceremony.validateOptionsResponse(missingRecord) }
    }

    @Test fun rejectsMissingChallengeAndRpId() {
        val ceremony = DesktopWebAuthnCeremony()
        val missingChallenge = buildJsonObject {
            put("challenge_record_id", "challenge-1")
            put("options", buildJsonObject { put("rpId", "localhost") })
        }
        assertFailsWith<IllegalArgumentException> { ceremony.validateOptionsResponse(missingChallenge) }

        val missingRp = buildJsonObject {
            put("challenge_record_id", "challenge-1")
            put("options", buildJsonObject { put("challenge", "challenge") })
        }
        assertFailsWith<IllegalArgumentException> { ceremony.validateOptionsResponse(missingRp) }
    }
}
