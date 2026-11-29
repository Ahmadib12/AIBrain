"""Provider-neutral metadata-only contracts for voice conversations."""
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.intelligence.schemas import contains_credential_content, contains_sensitive_metadata_key


class VoiceSessionMode(str, Enum):
    PUSH_TO_TALK = "push_to_talk"
    CONTINUOUS = "continuous"


class VoiceSessionStatus(str, Enum):
    ACTIVE = "active"
    CLOSED = "closed"
    EXPIRED = "expired"


class VoiceEventType(str, Enum):
    INPUT_STARTED = "input_started"
    INPUT_STOPPED = "input_stopped"
    TRANSCRIPT_PARTIAL = "transcript_partial"
    TRANSCRIPT_FINAL = "transcript_final"
    ASSISTANT_RESPONSE_STARTED = "assistant_response_started"
    ASSISTANT_TEXT_DELTA = "assistant_text_delta"
    ASSISTANT_AUDIO_STARTED = "assistant_audio_started"
    ASSISTANT_AUDIO_ENDED = "assistant_audio_ended"
    INTERRUPTION_REQUESTED = "interruption_requested"
    TURN_COMPLETED = "turn_completed"
    SESSION_CLOSED = "session_closed"
    ERROR = "error"


class VoiceSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: VoiceSessionMode = VoiceSessionMode.PUSH_TO_TALK
    language_code: str = Field(default="en", min_length=2, max_length=35)
    explicit_audio_consent: bool
    use_memory: bool = False

    @field_validator("language_code")
    @classmethod
    def normalize_language(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not all(part and part.isalnum() for part in normalized.split("-")):
            raise ValueError("Language code must use BCP 47-style segments")
        return normalized


class VoiceSessionSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: UUID
    status: VoiceSessionStatus
    mode: VoiceSessionMode
    language_code: str
    use_memory: bool
    created_at: datetime
    expires_at: datetime


class VoiceEvent(BaseModel):
    """Sequenced control/text event; audio bytes are never embedded here."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    event_id: UUID = Field(default_factory=uuid4)
    session_id: UUID
    sequence: int = Field(ge=1)
    event_type: VoiceEventType
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    text: str | None = Field(default=None, max_length=8_000)
    metadata: dict[str, Any] = Field(default_factory=dict, max_length=10)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is not None and contains_credential_content(value):
            raise ValueError("Credentials cannot be included in voice events")
        return value

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        if contains_sensitive_metadata_key(value):
            raise ValueError("Sensitive values cannot be included in voice metadata")
        return value


class VoiceProviderCapabilities(BaseModel):
    """Capability declaration only; availability requires a runtime health check."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider_id: str = Field(min_length=1, max_length=100)
    speech_to_text: bool = False
    text_to_speech: bool = False
    streaming_input: bool = False
    streaming_output: bool = False
    interruption: bool = False
    local_processing: bool = False
    supported_languages: tuple[str, ...] = Field(default_factory=tuple, max_length=100)
    supported_audio_formats: tuple[str, ...] = Field(default=("pcm_s16le_16000_mono",), max_length=16)
    supported_output_audio_formats: tuple[str, ...] = Field(default=("pcm_s16le_24000_mono",), max_length=16)

    @field_validator("provider_id")
    @classmethod
    def validate_provider_id(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not normalized or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in normalized):
            raise ValueError("Invalid voice provider identifier")
        return normalized
    @field_validator("supported_audio_formats")
    @classmethod
    def validate_audio_formats(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        allowed = {"pcm_s16le_16000_mono"}
        if len(set(value)) != len(value) or any(item not in allowed for item in value):
            raise ValueError("Unsupported or duplicate voice audio format")
        return value

    @field_validator("supported_output_audio_formats")
    @classmethod
    def validate_output_audio_formats(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        allowed = {"pcm_s16le_24000_mono"}
        if len(set(value)) != len(value) or any(item not in allowed for item in value):
            raise ValueError("Unsupported or duplicate voice output audio format")
        return value
