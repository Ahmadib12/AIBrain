from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.agli.contracts import (
    EngineCapabilityProfile,
    EngineCapabilityState,
    EngineExecutionLocation,
    TranslationResult,
)
from backend.app.agli.schemas import LanguageCapability
from backend.app.app_state import get_app_state
from backend.app.voice.contracts import VoiceProviderCapabilities
from backend.app.voice.testing import FakeSpeechToTextProvider, FakeTextToSpeechProvider


class FakeTranslationEngine:
    def __init__(self, engine_id: str) -> None:
        self.engine_id = engine_id

    async def translate(self, request):
        return TranslationResult(
            translated_text="Bonjour",
            source_language=request.source_language or "und",
            target_language=request.target_language,
            engine_id=self.engine_id,
            engine_version="1",
        )


def _local_translation_profile(state):
    engine_id = f"agli-test-translator-{uuid4().hex[:12]}"
    profile = EngineCapabilityProfile(
        engine_id=engine_id,
        engine_version="1",
        capability=LanguageCapability.TEXT_TRANSLATION,
        state=EngineCapabilityState.AVAILABLE,
        execution_location=EngineExecutionLocation.LOCAL,
        supported_languages=("en", "fr"),
    )
    state.agli_engines.register(profile, FakeTranslationEngine(engine_id))
    return profile


def _register_fake_voice_provider() -> str:
    state = get_app_state()
    provider_id = f"agli-test-{uuid4().hex[:12]}"
    state.voice_providers.register(
        VoiceProviderCapabilities(
            provider_id=provider_id,
            speech_to_text=True,
            text_to_speech=True,
            local_processing=True,
            supported_languages=("en", "fr"),
            supported_audio_formats=("pcm_s16le_16000_mono",),
            supported_output_audio_formats=("pcm_s16le_24000_mono",),
        ),
        speech_to_text=FakeSpeechToTextProvider("Hello"),
        text_to_speech=FakeTextToSpeechProvider(),
    )
    return provider_id


def test_agli_engine_discovery_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/v1/agli/engines")
    assert response.status_code == 401


def test_live_translation_create_and_join_require_separate_consent(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    provider_id = _register_fake_voice_provider()
    state = get_app_state()
    profile = _local_translation_profile(state)
    request = {
        "source_language": "en",
        "target_language": "fr",
        "translation_engine_id": profile.engine_id,
        "source_speech_provider_id": provider_id,
        "target_speech_provider_id": provider_id,
        "source_synthesis_provider_id": provider_id,
        "target_synthesis_provider_id": provider_id,
        "explicit_audio_consent": True,
        "data_classification": "confidential",
        "processing_preference": "local_only",
    }
    created = client.post(
        "/api/v1/agli/live-sessions",
        headers=auth_headers,
        json=request,
    )
    assert created.status_code == 201
    payload = created.json()
    session_id = payload["session"]["session_id"]
    invitation = payload["invitation_token"]
    assert len(invitation) >= 32

    guest_email = f"agli-live-{uuid4().hex}@example.com"
    password = "strong-live-test-password"
    registered = client.post(
        "/api/v1/auth/register",
        json={"email": guest_email, "password": password},
    )
    assert registered.status_code == 200
    login = client.post(
        "/api/v1/auth/login",
        json={"email": guest_email, "password": password},
    )
    assert login.status_code == 200
    guest_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    rejected = client.post(
        f"/api/v1/agli/live-sessions/{session_id}/join",
        headers=guest_headers,
        json={
            "invitation_token": invitation,
            "explicit_audio_consent": False,
        },
    )
    assert rejected.status_code == 404

    joined = client.post(
        f"/api/v1/agli/live-sessions/{session_id}/join",
        headers=guest_headers,
        json={
            "invitation_token": invitation,
            "explicit_audio_consent": True,
            "explicit_cloud_processing_consent": False,
        },
    )
    assert joined.status_code == 200
    assert joined.json()["target_language"] == "fr"

    closed = client.delete(
        f"/api/v1/agli/live-sessions/{session_id}",
        headers=auth_headers,
    )
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"



def test_cloud_speech_provider_requires_public_classification_and_explicit_consent(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    state = get_app_state()
    cloud_provider_id = f"agli-cloud-test-{uuid4().hex[:12]}"
    state.voice_providers.register(
        VoiceProviderCapabilities(
            provider_id=cloud_provider_id,
            speech_to_text=True,
            text_to_speech=True,
            local_processing=False,
            supported_languages=("en", "fr"),
            supported_audio_formats=("pcm_s16le_16000_mono",),
            supported_output_audio_formats=("pcm_s16le_24000_mono",),
        ),
        speech_to_text=FakeSpeechToTextProvider("Hello"),
        text_to_speech=FakeTextToSpeechProvider(),
    )
    profile = next(
        item
        for item in state.agli_engines.list_profiles()
        if item.capability == LanguageCapability.TEXT_TRANSLATION
        and item.execution_location == EngineExecutionLocation.LOCAL
    )
    request = {
        "source_language": "en",
        "target_language": "fr",
        "translation_engine_id": profile.engine_id,
        "source_speech_provider_id": cloud_provider_id,
        "target_speech_provider_id": cloud_provider_id,
        "source_synthesis_provider_id": cloud_provider_id,
        "target_synthesis_provider_id": cloud_provider_id,
        "explicit_audio_consent": True,
        "data_classification": "confidential",
        "processing_preference": "local_only",
        "explicit_cloud_processing_consent": False,
    }
    rejected = client.post(
        "/api/v1/agli/live-sessions",
        headers=auth_headers,
        json=request,
    )
    assert rejected.status_code == 403

    request.update(
        {
            "data_classification": "public",
            "processing_preference": "cloud_allowed",
            "explicit_cloud_processing_consent": True,
        }
    )
    accepted = client.post(
        "/api/v1/agli/live-sessions",
        headers=auth_headers,
        json=request,
    )
    assert accepted.status_code == 201
