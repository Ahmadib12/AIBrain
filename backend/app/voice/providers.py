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


@runtime_checkable
class SpeechToTextProvider(Protocol):
    provider_id: str

    async def transcribe(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        language_code: str,
    ) -> SpeechRecognitionResult:
        """Transcribe one bounded audio stream; implementations must not persist it."""


@runtime_checkable
class TextToSpeechProvider(Protocol):
    provider_id: str

    def synthesize(
        self,
        text: str,
        *,
        language_code: str,
    ) -> AsyncIterator[bytes]:
        """Yield audio chunks; implementations must not persist input or output."""
