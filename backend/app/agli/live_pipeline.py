"""Consent-bound AGLI speech -> translation -> speech pipeline."""
import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

from backend.app.agli.contracts import TranslationRequest, TranslationResult
from backend.app.agli.engine_registry import LanguageEngineRegistry
from backend.app.agli.execution import (
    LanguageCapabilityUnavailableError,
    LanguageEngineExecutionError,
    LanguageEngineExecutor,
)
from backend.app.agli.live_sessions import (
    AsyncLiveTranslationLifecycleStore,
    InMemoryAsyncLiveTranslationLifecycleAdapter,
    LiveTranslationError,
)
from backend.app.voice.providers import (
    SpeechRecognitionResult,
    VoiceAudioInputError,
    bounded_audio_chunks,
)
from backend.app.voice.registry import VoiceProviderError, VoiceProviderRegistry


class LiveTranslationPipelineError(ValueError):
    """Sanitized live-translation failure."""


@dataclass(frozen=True)
class LiveTranslationUtterance:
    transcript: SpeechRecognitionResult
    translation: TranslationResult
    audio_chunks: AsyncIterator[bytes]


class LiveTranslationCoordinator:
    """Translate one bounded utterance for the other explicitly consenting peer."""

    def __init__(
        self,
        *,
        sessions: AsyncLiveTranslationLifecycleStore,
        voice_providers: VoiceProviderRegistry,
        language_engines: LanguageEngineRegistry,
        max_audio_seconds: int = 45,
    ) -> None:
        if not 1 <= max_audio_seconds <= 120:
            raise ValueError("Utterance duration limit is outside supported bounds")
        # Preserve direct construction by existing local callers while all
        # coordinator internals use the async lifecycle contract.
        if not asyncio.iscoroutinefunction(getattr(sessions, "runtime", None)):
            sessions = InMemoryAsyncLiveTranslationLifecycleAdapter(sessions)
        self._sessions: AsyncLiveTranslationLifecycleStore = sessions
        self._voice_providers = voice_providers
        self._executor = LanguageEngineExecutor(language_engines)
        self._max_audio_bytes = max_audio_seconds * 16_000 * 2

    async def translate_utterance(
        self,
        *,
        user_id: str,
        session_id: UUID,
        audio_chunks: AsyncIterator[bytes],
    ) -> LiveTranslationUtterance:
        try:
            runtime = await self._sessions.runtime(user_id, session_id)
            provider = self._voice_providers.resolve_speech_to_text(
                runtime.speech_provider_id,
                language_code=runtime.source_language,
            )
            bounded = bounded_audio_chunks(
                audio_chunks,
                max_chunk_bytes=65_536,
                max_total_bytes=self._max_audio_bytes,
            )
            try:
                transcript = await asyncio.wait_for(
                    provider.transcribe(
                        bounded,
                        language_code=runtime.source_language,
                    ),
                    timeout=35.0,
                )
            finally:
                close_input = getattr(bounded, "aclose", None)
                if close_input is not None:
                    await close_input()
            transcript = SpeechRecognitionResult.model_validate(
                transcript.model_dump()
            )
            if not transcript.is_final:
                raise LiveTranslationPipelineError("A final utterance transcript is required")
            if transcript.language_code.split("-")[0] != runtime.source_language.split("-")[0]:
                raise LiveTranslationPipelineError("Speech language does not match the participant's session language")

            translation = await asyncio.wait_for(
                self._executor.translate(
                    TranslationRequest(
                        text=transcript.text,
                        source_language=runtime.source_language,
                        target_language=runtime.target_language,
                        data_classification=runtime.data_classification,
                        processing_preference=runtime.processing_preference,
                    ),
                    engine_id=runtime.translation_engine_id,
                ),
                timeout=45.0,
            )
            if (
                translation.source_language.lower() != runtime.source_language
                or translation.target_language.lower() != runtime.target_language
            ):
                raise LiveTranslationPipelineError("Translation language pair does not match the session")

            await self._sessions.get(user_id, session_id)
            synthesis = self._voice_providers.resolve_text_to_speech(
                runtime.synthesis_provider_id,
                language_code=runtime.target_language,
            )
            generated = synthesis.synthesize(
                translation.translated_text,
                language_code=runtime.target_language,
            )

            async def guarded_audio():
                iterator = bounded_audio_chunks(
                    generated,
                    max_chunk_bytes=65_536,
                    max_total_bytes=12_000_000,
                ).__aiter__()
                try:
                    while True:
                        try:
                            chunk = await asyncio.wait_for(iterator.__anext__(), timeout=30.0)
                        except StopAsyncIteration:
                            break
                        # Re-check authoritative lifecycle state before
                        # releasing each generated audio chunk. This must be
                        # awaited for Redis-backed sessions; otherwise a
                        # coroutine is created but consent/revocation is never
                        # observed.
                        await self._sessions.get(user_id, session_id)
                        yield chunk
                finally:
                    close = getattr(iterator, "aclose", None)
                    if close is not None:
                        await close()

            return LiveTranslationUtterance(
                transcript=transcript,
                translation=translation,
                audio_chunks=guarded_audio(),
            )
        except asyncio.CancelledError:
            raise
        except (LiveTranslationError, VoiceProviderError, VoiceAudioInputError):
            raise LiveTranslationPipelineError("Live translation capability is unavailable") from None
        except (LanguageCapabilityUnavailableError, LanguageEngineExecutionError):
            raise LiveTranslationPipelineError("No trusted translation engine satisfies this session") from None
        except asyncio.TimeoutError:
            raise LiveTranslationPipelineError("Live translation stage timed out") from None
        except LiveTranslationPipelineError:
            raise
        except Exception:
            raise LiveTranslationPipelineError("Live translation could not be completed") from None
