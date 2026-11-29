from uuid import uuid4

import pytest

from backend.app.voice.contracts import VoiceEvent, VoiceEventType, VoiceSessionCreate, VoiceSessionStatus
from backend.app.voice.session import VoiceSessionError, VoiceSessionManager


def test_voice_session_requires_explicit_audio_consent() -> None:
    with pytest.raises(VoiceSessionError, match="Explicit audio consent"):
        VoiceSessionManager().create("owner-1", VoiceSessionCreate(explicit_audio_consent=False))


def test_voice_session_is_owner_scoped_and_close_is_enforced() -> None:
    manager = VoiceSessionManager()
    snapshot = manager.create("owner-1", VoiceSessionCreate(explicit_audio_consent=True))
    assert snapshot.status == VoiceSessionStatus.ACTIVE
    with pytest.raises(VoiceSessionError, match="not found"):
        manager.get("owner-2", snapshot.session_id)
    assert manager.close("owner-1", snapshot.session_id).status == VoiceSessionStatus.CLOSED
    with pytest.raises(VoiceSessionError, match="not active"):
        manager.get("owner-1", snapshot.session_id)


def test_voice_session_expires_using_monotonic_deadline() -> None:
    now = [100.0]
    manager = VoiceSessionManager(ttl_seconds=30, clock=lambda: now[0])
    snapshot = manager.create("owner-1", VoiceSessionCreate(explicit_audio_consent=True))
    now[0] = 130.0
    with pytest.raises(VoiceSessionError, match="not active"):
        manager.get("owner-1", snapshot.session_id)


def test_account_revocation_closes_only_matching_owner_sessions() -> None:
    manager = VoiceSessionManager()
    request = VoiceSessionCreate(explicit_audio_consent=True)
    first = manager.create("owner-1", request)
    second = manager.create("owner-1", request)
    other = manager.create("owner-2", request)
    assert manager.revoke_owner("owner-1") == 2
    with pytest.raises(VoiceSessionError, match="not active"):
        manager.get("owner-1", first.session_id)
    assert manager.get("owner-2", other.session_id).status == VoiceSessionStatus.ACTIVE
    assert second.status == VoiceSessionStatus.ACTIVE


def test_voice_event_rejects_credentials_and_unknown_audio_payload() -> None:
    session_id = uuid4()
    with pytest.raises(ValueError, match="Credentials"):
        VoiceEvent(session_id=session_id, sequence=1, event_type=VoiceEventType.TRANSCRIPT_FINAL, text="password=secret-value")
    with pytest.raises(ValueError):
        VoiceEvent(session_id=session_id, sequence=1, event_type=VoiceEventType.ASSISTANT_AUDIO_STARTED, audio=b"not accepted")


def test_voice_event_is_sequenced_and_metadata_only() -> None:
    event = VoiceEvent(session_id=uuid4(), sequence=1, event_type=VoiceEventType.TRANSCRIPT_FINAL, text="Hello AIBrain")
    assert event.sequence == 1
    assert event.text == "Hello AIBrain"
    assert "audio" not in event.model_dump()


def test_voice_session_capacity_is_bounded() -> None:
    manager = VoiceSessionManager(max_sessions=1)
    request = VoiceSessionCreate(explicit_audio_consent=True)
    manager.create("owner-1", request)
    with pytest.raises(VoiceSessionError, match="capacity"):
        manager.create("owner-2", request)



def test_closed_sessions_release_registry_capacity() -> None:
    manager = VoiceSessionManager(max_sessions=1)
    request = VoiceSessionCreate(explicit_audio_consent=True)
    first = manager.create("owner-1", request)
    manager.close("owner-1", first.session_id)
    second = manager.create("owner-2", request)
    assert second.status == VoiceSessionStatus.ACTIVE



def test_voice_session_enforces_per_owner_capacity() -> None:
    manager = VoiceSessionManager(max_sessions=10, max_sessions_per_owner=1)
    request = VoiceSessionCreate(explicit_audio_consent=True)
    manager.create("owner-1", request)
    manager.create("owner-2", request)
    with pytest.raises(VoiceSessionError, match="Per-owner"):
        manager.create("owner-1", request)


def test_continuous_voice_mode_is_rejected_until_supported() -> None:
    manager = VoiceSessionManager()
    request = VoiceSessionCreate(
        explicit_audio_consent=True,
        mode="continuous",
    )
    with pytest.raises(VoiceSessionError, match="Continuous voice sessions are not available"):
        manager.create("owner-1", request)