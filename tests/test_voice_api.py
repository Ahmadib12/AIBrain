from uuid import uuid4

from fastapi.testclient import TestClient


def test_voice_session_api_requires_authentication(client: TestClient) -> None:
    response = client.post(
        "/api/v1/voice/sessions",
        json={"explicit_audio_consent": True},
    )
    assert response.status_code == 401


def test_voice_session_api_requires_explicit_audio_consent(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    response = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": False},
    )
    assert response.status_code == 403


def test_voice_session_api_enforces_memory_consent(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    response = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True, "use_memory": True},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "VOICE_MEMORY_CONSENT_REQUIRED"


def test_voice_session_api_create_get_close(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    created = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={
            "explicit_audio_consent": True,
            "mode": "push_to_talk",
            "language_code": "en-US",
        },
    )
    assert created.status_code == 201
    payload = created.json()
    session_id = payload["session_id"]
    assert payload["status"] == "active"
    assert payload["language_code"] == "en-us"

    fetched = client.get(
        f"/api/v1/voice/sessions/{session_id}",
        headers=auth_headers,
    )
    assert fetched.status_code == 200
    assert fetched.json()["session_id"] == session_id

    closed = client.delete(
        f"/api/v1/voice/sessions/{session_id}",
        headers=auth_headers,
    )
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"

    inactive = client.get(
        f"/api/v1/voice/sessions/{session_id}",
        headers=auth_headers,
    )
    assert inactive.status_code == 404


def test_voice_session_api_isolated_between_accounts(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    email = f"voice-other-{uuid4().hex}@example.test"
    password = "Test-password-32chars!"
    assert client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
    ).status_code == 200
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    other_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    created = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True},
    )
    assert created.status_code == 201
    session_id = created.json()["session_id"]

    response = client.get(
        f"/api/v1/voice/sessions/{session_id}",
        headers=other_headers,
    )
    assert response.status_code == 404



def test_logout_revokes_active_voice_sessions(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    created = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True},
    )
    assert created.status_code == 201
    session_id = created.json()["session_id"]

    logout = client.post("/api/v1/auth/logout", headers=auth_headers)
    assert logout.status_code == 200

    after_logout = client.get(
        f"/api/v1/voice/sessions/{session_id}",
        headers=auth_headers,
    )
    assert after_logout.status_code == 401



def test_voice_session_allows_memory_only_with_active_memory_consent(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    from backend.app.app_state import get_app_state

    profile = client.get("/api/v1/auth/me", headers=auth_headers)
    assert profile.status_code == 200
    user_id = profile.json()["user"]["id"]
    get_app_state().memory.grant_consent(user_id)

    response = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True, "use_memory": True},
    )
    assert response.status_code == 201
    assert response.json()["use_memory"] is True



def test_voice_provider_discovery_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/v1/voice/providers")
    assert response.status_code == 401


def test_voice_provider_discovery_returns_capabilities_only(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    from backend.app.app_state import get_app_state
    from backend.app.voice.contracts import VoiceProviderCapabilities
    from backend.app.voice.testing import FakeSpeechToTextProvider

    provider = FakeSpeechToTextProvider("A deterministic test transcript")
    provider.provider_id = "discovery-fake"
    get_app_state().voice_providers.register(
        VoiceProviderCapabilities(
            provider_id="discovery-fake",
            speech_to_text=True,
            streaming_input=True,
            supported_languages=("en",),
            supported_audio_formats=("pcm_s16le_16000_mono",),
        ),
        speech_to_text=provider,
    )
    response = client.get("/api/v1/voice/providers", headers=auth_headers)
    assert response.status_code == 200
    payload = response.json()
    entry = next(item for item in payload if item["provider_id"] == "discovery-fake")
    assert entry["speech_to_text"] is True
    assert "provider_secret" not in entry
    assert "implementation" not in entry
