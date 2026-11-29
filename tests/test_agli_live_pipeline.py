import asyncio
from uuid import uuid4

import pytest

from backend.app.agli.contracts import (
    EngineCapabilityProfile,
    EngineCapabilityState,
    EngineExecutionLocation,
    LanguagePair,
    TranslationResult,
)
from backend.app.agli.engine_registry import LanguageEngineRegistry
from backend.app.agli.live_pipeline import (
    LiveTranslationCoordinator,
    LiveTranslationPipelineError,
)
from backend.app.agli.live_sessions import (
    LiveTranslationCreate,
    LiveTranslationJoin,
    LiveTranslationSessionManager,
)
from backend.app.agli.schemas import LanguageCapability
from backend.app.voice.contracts import VoiceProviderCapabilities
from backend.app.voice.registry import VoiceProviderRegistry
from backend.app.voice.testing import FakeSpeechToTextProvider, FakeTextToSpeechProvider


class FakeTranslationEngine:
    async def translate(self, request):
        return TranslationResult(
            translated_text="Bonjour",
            source_language=request.source_language,
            target_language=request.target_language,
            engine_id="translator",
            engine_version="1.0",
        )


async def audio():
    yield b"bounded-audio"


def build_pipeline():
    sessions = LiveTranslationSessionManager()
    request = LiveTranslationCreate(
        source_language="en",
        target_language="fr",
        translation_engine_id="translator",
        source_speech_provider_id="fake",
        target_speech_provider_id="fake",
        source_synthesis_provider_id="fake",
        target_synthesis_provider_id="fake",
        explicit_audio_consent=True,
    )
    session, invitation = sessions.create("owner", request)
    sessions.join(
        "guest",
        session.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )

    speech = FakeSpeechToTextProvider("Hello")
    synthesis = FakeTextToSpeechProvider((b"translated-audio",))
    voice = VoiceProviderRegistry()
    voice.register(
        VoiceProviderCapabilities(
            provider_id="fake",
            speech_to_text=True,
            text_to_speech=True,
            supported_languages=("en", "fr"),
            supported_audio_formats=("pcm_s16le_16000_mono",),
            supported_output_audio_formats=("pcm_s16le_24000_mono",),
        ),
        speech_to_text=speech,
        text_to_speech=synthesis,
    )

    engines = LanguageEngineRegistry()
    engines.register(
        EngineCapabilityProfile(
            engine_id="translator",
            engine_version="1.0",
            capability=LanguageCapability.TEXT_TRANSLATION,
            state=EngineCapabilityState.AVAILABLE,
            execution_location=EngineExecutionLocation.LOCAL,
            supported_languages=("en", "fr"),
            supported_language_pairs=(
                LanguagePair(source_language="en", target_language="fr"),
                LanguagePair(source_language="fr", target_language="en"),
            ),
        ),
        FakeTranslationEngine(),
    )
    return sessions, session.session_id, speech, synthesis, LiveTranslationCoordinator(
        sessions=sessions,
        voice_providers=voice,
        language_engines=engines,
    )


def test_live_pipeline_transcribes_translates_and_synthesizes_for_peer():
    sessions, session_id, speech, synthesis, coordinator = build_pipeline()
    result = asyncio.run(
        coordinator.translate_utterance(
            user_id="owner",
            session_id=session_id,
            audio_chunks=audio(),
        )
    )

    assert result.transcript.text == "Hello"
    assert result.translation.translated_text == "Bonjour"
    assert speech.calls == 1
    assert synthesis.calls == 1

    async def collect():
        return [chunk async for chunk in result.audio_chunks]

    assert asyncio.run(collect()) == [b"translated-audio"]


def test_live_pipeline_rejects_wrong_language_transcript():
    sessions, session_id, speech, synthesis, coordinator = build_pipeline()
    speech.transcript = "Bonjour"

    async def wrong_language(audio_chunks, *, language_code):
        async for _ in audio_chunks:
            pass
        from backend.app.voice.providers import SpeechRecognitionResult
        return SpeechRecognitionResult(
            text="Bonjour",
            language_code="fr",
            is_final=True,
        )

    speech.transcribe = wrong_language
    with pytest.raises(LiveTranslationPipelineError, match="Speech language does not match"):
        asyncio.run(
            coordinator.translate_utterance(
                user_id="owner",
                session_id=session_id,
                audio_chunks=audio(),
            )
        )


def test_live_pipeline_rejects_nonparticipant():
    sessions, session_id, speech, synthesis, coordinator = build_pipeline()
    with pytest.raises(LiveTranslationPipelineError):
        asyncio.run(
            coordinator.translate_utterance(
                user_id="stranger",
                session_id=session_id,
                audio_chunks=audio(),
            )
        )
