from uuid import uuid4

import pytest

from backend.app.intelligence.schemas import IntelligenceResponse, ResponseStatus, TaskType
from backend.app.voice.contracts import VoiceProviderCapabilities, VoiceSessionCreate
from backend.app.voice.registry import VoiceProviderRegistry
from backend.app.voice.session import VoiceSessionManager
from backend.app.voice.testing import FakeSpeechToTextProvider, FakeTextToSpeechProvider
from backend.app.voice.turns import VoiceTurnCoordinator, VoiceTurnError


class FakeCore:
    async def process(self, request):
        assert request.messages[0].content == "turn the lights on"
        return IntelligenceResponse(
            task_type=TaskType.CONVERSATION,
            status=ResponseStatus.COMPLETED,
            content="I can help with that.",
        )


async def audio_stream():
    yield b"pcm-frame-1"
    yield b"pcm-frame-2"


def build_coordinator(*, transcript="turn the lights on"):
    sessions = VoiceSessionManager()
    session = sessions.create(
        "owner-1",
        VoiceSessionCreate(explicit_audio_consent=True),
    )
    registry = VoiceProviderRegistry()
    stt = FakeSpeechToTextProvider(transcript)
    tts = FakeTextToSpeechProvider((b"audio-frame",))
    registry.register(
        VoiceProviderCapabilities(
            provider_id="fake",
            speech_to_text=True,
            text_to_speech=True,
            supported_languages=("en",),
        ),
        speech_to_text=stt,
        text_to_speech=tts,
    )
    return VoiceTurnCoordinator(sessions=sessions, providers=registry), sessions, session, tts


@pytest.mark.asyncio
async def test_voice_turn_routes_transcript_through_existing_intelligence_core():
    coordinator, _, session, tts = build_coordinator()
    result = await coordinator.process(
        owner_id="owner-1",
        session_id=session.session_id,
        audio_chunks=audio_stream(),
        speech_provider_id="fake",
        core=FakeCore(),
        speech_output_provider_id="fake",
    )
    assert result.transcript.text == "turn the lights on"
    assert result.response.content == "I can help with that."
    assert [chunk async for chunk in result.audio_chunks] == [b"audio-frame"]
    assert tts.calls == 1


@pytest.mark.asyncio
async def test_voice_turn_rejects_closed_session_before_provider_work():
    coordinator, sessions, session, _ = build_coordinator()
    sessions.close("owner-1", session.session_id)
    with pytest.raises(VoiceTurnError, match="no longer active"):
        await coordinator.process(
            owner_id="owner-1",
            session_id=session.session_id,
            audio_chunks=audio_stream(),
            speech_provider_id="fake",
            core=FakeCore(),
        )


@pytest.mark.asyncio
async def test_voice_turn_rejects_provider_transcript_with_credentials():
    coordinator, _, session, _ = build_coordinator(transcript="password=secret-value")
    with pytest.raises(VoiceTurnError, match="could not be completed"):
        await coordinator.process(
            owner_id="owner-1",
            session_id=session.session_id,
            audio_chunks=audio_stream(),
            speech_provider_id="fake",
            core=FakeCore(),
        )


@pytest.mark.asyncio
async def test_voice_turn_rejects_unknown_provider_without_fallback():
    coordinator, _, session, _ = build_coordinator()
    with pytest.raises(VoiceTurnError, match="unavailable"):
        await coordinator.process(
            owner_id="owner-1",
            session_id=session.session_id,
            audio_chunks=audio_stream(),
            speech_provider_id="missing",
            core=FakeCore(),
        )



@pytest.mark.asyncio
async def test_closing_session_cancels_inflight_speech_recognition():
    import asyncio

    from backend.app.voice.contracts import VoiceProviderCapabilities
    from backend.app.voice.registry import VoiceProviderRegistry
    from backend.app.voice.session import VoiceSessionManager
    from backend.app.voice.turns import VoiceTurnCoordinator, VoiceTurnError

    started = asyncio.Event()

    class BlockingSpeechProvider:
        provider_id = "blocking"

        async def transcribe(self, audio_chunks, *, language_code):
            started.set()
            await asyncio.Future()

    class UnusedCore:
        async def process(self, request):
            raise AssertionError("Core must not run after session cancellation")

    sessions = VoiceSessionManager()
    session = sessions.create(
        "owner-1",
        VoiceSessionCreate(explicit_audio_consent=True),
    )
    providers = VoiceProviderRegistry()
    providers.register(
        VoiceProviderCapabilities(
            provider_id="blocking",
            speech_to_text=True,
            supported_languages=("en",),
        ),
        speech_to_text=BlockingSpeechProvider(),
    )
    coordinator = VoiceTurnCoordinator(sessions=sessions, providers=providers)
    task = asyncio.create_task(
        coordinator.process(
            owner_id="owner-1",
            session_id=session.session_id,
            audio_chunks=audio_stream(),
            speech_provider_id="blocking",
            core=UnusedCore(),
        )
    )
    await started.wait()
    sessions.close("owner-1", session.session_id)
    with pytest.raises(VoiceTurnError, match="no longer active"):
        await task
