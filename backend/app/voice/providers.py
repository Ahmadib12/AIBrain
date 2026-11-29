"""Provider-neutral asynchronous speech interfaces and safe result contracts."""
from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.intelligence.schemas import contains_credential_content


class SpeechRecognitionResult(BaseModel):
    """Untrusted speech-recognition output; it is not an authorized command."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    text: str = Field(min_length=1, max_length=8_000)
    language_code: str = Field(min_length=2, max_length=35)
    is_final: bool = True
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("text")
    @classmethod
    def reject_credentials(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Recognized speech must not be blank")
        if contains_credential_content(value):
            raise ValueError("Recognized speech contains credential-like content")
        return value

    @field_validator("language_code")
    @classmethod
    def normalize_language(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not all(part and part.isalnum() for part in normalized.split("-")):
            raise ValueError("Language code must use BCP 47-style segments")
        return normalized


class VoiceAudioInputError(ValueError):
    """Raised when an incoming audio stream exceeds its resource limits."""


async def bounded_audio_chunks(
    chunks: AsyncIterator[bytes],
    *,
    max_chunk_bytes: int = 65_536,
    max_total_bytes: int = 25_000_000,
) -> AsyncIterator[bytes]:
    """Validate and bound an ephemeral audio stream before passing it to an adapter."""
    if not 1 <= max_chunk_bytes <= 1_048_576:
        raise ValueError("Audio chunk limit is outside supported bounds")
    if not max_chunk_bytes <= max_total_bytes <= 100_000_000:
        raise ValueError("Audio stream limit is outside supported bounds")
    total = 0
    iterator = chunks.__aiter__()
    try:
        while True:
            try:
                chunk = await iterator.__anext__()
            except StopAsyncIteration:
                break
            if not isinstance(chunk, bytes):
                raise VoiceAudioInputError("Audio chunks must be bytes")
            if not chunk or len(chunk) > max_chunk_bytes:
                raise VoiceAudioInputError("Audio chunk is empty or exceeds its size limit")
            total += len(chunk)
            if total > max_total_bytes:
                raise VoiceAudioInputError("Audio stream exceeds its size limit")
            yield chunk
    finally:
        # Closing the bounded wrapper must also close its source iterator.
        # This matters when a provider is cancelled or times out while
        # consuming a WebSocket-backed utterance.
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()


@runtime_checkable
class SpeechToTextProvider(Protocol):
    provider_id: str

    async def transcribe(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        language_code: str,
    ) -> SpeechRecognitionResult:
        """Transcribe bounded audio without persistence. Propagate cancellation promptly, close provider-owned streaming resources in finally, and never detach untracked background work."""


@runtime_checkable
class TextToSpeechProvider(Protocol):
    provider_id: str

    def synthesize(
        self,
        text: str,
        *,
        language_code: str,
    ) -> AsyncIterator[bytes]:
        """Yield audio without persistence. The iterator must release provider-owned resources on aclose or cancellation and must not detach untracked synthesis work."""
