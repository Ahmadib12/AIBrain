"""Consent-aware bridge from speech recognition into existing intelligence orchestration."""
import asyncio
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass
from threading import Event
from uuid import UUID

from backend.app.intelligence.core import CentralIntelligenceCore, OrchestrationCore
from backend.app.intelligence.memory_context import MemoryContextAssembler
from backend.app.intelligence.schemas import (
    ContextRole,
    IntelligenceMessage,
    IntelligenceRequest,
    IntelligenceResponse,
    ResponseStatus,
)
from backend.app.persistence.memory import MemoryRepository
from backend.app.voice.providers import SpeechRecognitionResult, bounded_audio_chunks
from backend.app.voice.registry import VoiceProviderError, VoiceProviderRegistry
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

    @staticmethod
    async def _await_active(
        awaitable: Awaitable,
        cancellation: Event,
        *,
        timeout_seconds: float,
    ):
        """Await work while observing synchronous logout/close/expiry cancellation."""
        task = asyncio.create_task(awaitable)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        try:
            while True:
                if cancellation.is_set():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise VoiceTurnError("Voice session is no longer active")
                remaining = deadline - loop.time()
                if remaining <= 0:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise VoiceTurnError("Voice provider timed out")
                done, _ = await asyncio.wait(
                    {task},
                    timeout=min(0.05, remaining),
                )
                if done:
                    return task.result()
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def process(
        self,
        *,
        owner_id: str,
        session_id: UUID,
        audio_chunks: AsyncIterator[bytes],
        speech_provider_id: str,
        core: CentralIntelligenceCore,
        speech_output_provider_id: str | None = None,
    ) -> VoiceTurnResult:
        try:
            session = self._sessions.get(owner_id, session_id)
            cancellation = self._sessions.cancellation_event(owner_id, session_id)
            speech_provider = self._providers.resolve_speech_to_text(
                speech_provider_id,
                language_code=session.language_code,
            )
            transcript = await self._await_active(
                speech_provider.transcribe(
                    bounded_audio_chunks(audio_chunks),
                    language_code=session.language_code,
                ),
                cancellation,
                timeout_seconds=30.0,
            )
            # A provider result is untrusted even when its adapter is registered.
            transcript = SpeechRecognitionResult.model_validate(
                transcript.model_dump()
            )
            if not transcript.is_final:
                raise VoiceTurnError("A final speech transcript is required")
            self._sessions.get(owner_id, session_id)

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
                response = await self._await_active(
                    core.process(request),
                    cancellation,
                    timeout_seconds=60.0,
                )
            else:
                if not isinstance(core, OrchestrationCore):
                    raise VoiceTurnError("Approved memory context is unavailable")
                response = await self._await_active(
                    core.process(request, memory_context=memory_context),
                    cancellation,
                    timeout_seconds=60.0,
                )

            audio_output = None
            if speech_output_provider_id is not None:
                if response.status != ResponseStatus.COMPLETED or not response.content:
                    raise VoiceTurnError(
                        "Speech output requires a completed assistant response"
                    )
                output_provider = self._providers.resolve_text_to_speech(
                    speech_output_provider_id,
                    language_code=session.language_code,
                )
                generated_audio = output_provider.synthesize(
                    response.content,
                    language_code=session.language_code,
                )

                async def guarded_audio_output():
                    bounded_output = bounded_audio_chunks(generated_audio)
                    iterator = bounded_output.__aiter__()
                    try:
                        while True:
                            try:
                                chunk = await self._await_active(
                                    iterator.__anext__(),
                                    cancellation,
                                    timeout_seconds=30.0,
                                )
                            except StopAsyncIteration:
                                break
                            self._sessions.get(owner_id, session_id)
                            yield chunk
                    finally:
                        # Propagate client disconnect/session cancellation to the
                        # provider iterator so it can release sockets and buffers.
                        close = getattr(iterator, "aclose", None)
                        if close is not None:
                            await close()

                audio_output = guarded_audio_output()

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
