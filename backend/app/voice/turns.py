"""Consent-aware bridge from speech recognition into existing intelligence orchestration."""
import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

from backend.app.intelligence.core import CentralIntelligenceCore
from backend.app.intelligence.memory_context import MemoryContextAssembler
from backend.app.intelligence.schemas import (
    ContextRole,
    IntelligenceMessage,
    IntelligenceRequest,
    IntelligenceResponse,
    ResponseStatus,
)
from backend.app.persistence.memory import MemoryRepository
from backend.app.voice.providers import (
    SpeechRecognitionResult,
    bounded_audio_chunks,
)
from backend.app.voice.registry import VoiceProviderRegistry, VoiceProviderError
from backend.app.voice.session import VoiceSessionError, VoiceSessionManager


class VoiceTurnError(ValueError):
    """Sanitized voice-turn failure that does not expose provider internals."""


@dataclass(frozen=True)
class VoiceTurnResult:
    transcript: SpeechRecognitionResult
    response: IntelligenceResponse
    audio_chunks: AsyncIterator[bytes] | None


class VoiceTurnCoordinator:
    """Transcribe untrusted speech, invoke the existing core, then optionally synthesize."""

    def __init__(
        self,
        *,
        sessions: VoiceSessionManager,
        providers: VoiceProviderRegistry,
        memory: MemoryRepository | None = None,
        memory_assembler: MemoryContextAssembler | None = None,
    ) -> None:
        self._sessions = sessions
        self._providers = providers
        self._memory = memory
        self._memory_assembler = memory_assembler or MemoryContextAssembler()

    async def process(
        self,
        *,
        owner_id: str,
        session_id,
        audio_chunks: AsyncIterator[bytes],
        speech_provider_id: str,
        core: CentralIntelligenceCore,
        speech_output_provider_id: str | None = None,
    ) -> VoiceTurnResult:
        try:
            session = self._sessions.get(owner_id, session_id)
            speech_provider = self._providers.resolve_speech_to_text(
                speech_provider_id,
                language_code=session.language_code,
            )
            bounded_input = bounded_audio_chunks(audio_chunks)
            transcript = await speech_provider.transcribe(
                bounded_input,
                language_code=session.language_code,
            )
            # A provider result is untrusted even when its adapter is registered.
            transcript = SpeechRecognitionResult.model_validate(
                transcript.model_dump()
            )
            memory_context = None
            if session.use_memory:
                if self._memory is None:
                    raise VoiceTurnError("Approved memory context is unavailable")
                memory_context = self._memory_assembler.assemble(
                    self._memory,
                    user_id=owner_id,
                    query=transcript.text,
                    limit=5,
                ).to_provider_context()

            request = IntelligenceRequest(
                messages=(
                    IntelligenceMessage(
                        role=ContextRole.USER,
                        content=transcript.text,
                    ),
                ),
                language_code=session.language_code,
                use_memory=False,
                allow_fallback=False,
            )
            if memory_context is None:
                response = await core.process(request)
            else:
                # The existing orchestration core owns how approved memory is
                # passed to providers. Other core implementations fail closed.
                from backend.app.intelligence.core import OrchestrationCore
                if not isinstance(core, OrchestrationCore):
                    raise VoiceTurnError("Approved memory context is unavailable")
                response = await core.process(request, memory_context=memory_context)

            audio_output = None
            if speech_output_provider_id is not None:
                if response.status != ResponseStatus.COMPLETED or not response.content:
                    raise VoiceTurnError("Speech output requires a completed assistant response")
                output_provider = self._providers.resolve_text_to_speech(
                    speech_output_provider_id,
                    language_code=session.language_code,
                )
                audio_output = output_provider.synthesize(
                    response.content,
                    language_code=session.language_code,
                )
            # Re-check after slow provider/core work. A logout, close, or TTL
            # expiry during the turn prevents stale output from being delivered.
            self._sessions.get(owner_id, session_id)
            return VoiceTurnResult(
                transcript=transcript,
                response=response,
                audio_chunks=audio_output,
            )
        except asyncio.CancelledError:
            raise
        except VoiceSessionError:
            raise VoiceTurnError("Voice session is no longer active") from None
        except VoiceProviderError:
            raise VoiceTurnError("Requested speech capability is unavailable") from None
        except PermissionError:
            raise VoiceTurnError("Active personal-memory consent is required") from None
        except VoiceTurnError:
            raise
        except Exception:
            raise VoiceTurnError("Voice turn could not be completed") from None
