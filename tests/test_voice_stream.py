from fastapi.testclient import TestClient

from backend.app.app_state import get_app_state
from backend.app.voice.contracts import VoiceProviderCapabilities
from backend.app.voice.testing import FakeSpeechToTextProvider


def test_voice_stream_runs_authenticated_bounded_turn(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    created = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True, "language_code": "en"},
    )
    assert created.status_code == 201
    session_id = created.json()["session_id"]

    provider = FakeSpeechToTextProvider("Please summarize my notes")
    state = get_app_state()
    state.voice_providers.register(
        VoiceProviderCapabilities(
            provider_id="fake",
            speech_to_text=True,
            streaming_input=True,
            supported_languages=("en",),
        ),
        speech_to_text=provider,
    )

    with client.websocket_connect(
        f"/api/v1/voice/sessions/{session_id}/stream",
        headers=auth_headers,
    ) as websocket:
        websocket.send_json({"type": "start", "speech_provider_id": "fake", "audio_format": "pcm_s16le_16000_mono"})
        assert websocket.receive_json()["type"] == "ready"
        websocket.send_bytes(b"bounded-test-audio")
        websocket.send_json({"type": "end"})
        completed = websocket.receive_json()
        assert completed["type"] == "turn.completed"
        assert completed["transcript"]["text"] == "Please summarize my notes"
        assert completed["response"]["status"] in {"completed", "error"}
        assert websocket.receive_json()["type"] == "turn.end"

    assert provider.calls == 1
    assert provider.bytes_received == len(b"bounded-test-audio")
    inactive = client.get(
        f"/api/v1/voice/sessions/{session_id}",
        headers=auth_headers,
    )
    assert inactive.status_code == 404


def test_voice_stream_rejects_missing_bearer_token(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    from starlette.websockets import WebSocketDisconnect

    created = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True},
    )
    assert created.status_code == 201
    session_id = created.json()["session_id"]

    try:
        with client.websocket_connect(
            f"/api/v1/voice/sessions/{session_id}/stream",
        ):
            raise AssertionError("Unauthenticated WebSocket unexpectedly connected")
    except WebSocketDisconnect as error:
        assert error.code == 4401



def test_voice_stream_rejects_unnegotiated_audio_format(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    from starlette.websockets import WebSocketDisconnect

    created = client.post(
        "/api/v1/voice/sessions",
        headers=auth_headers,
        json={"explicit_audio_consent": True},
    )
    session_id = created.json()["session_id"]
    try:
        with client.websocket_connect(
            f"/api/v1/voice/sessions/{session_id}/stream",
            headers=auth_headers,
        ) as websocket:
            websocket.send_json({
                "type": "start",
                "speech_provider_id": "fake",
                "audio_format": "unknown-codec",
            })
            assert websocket.receive_json()["type"] == "error"
    except WebSocketDisconnect:
        pass
