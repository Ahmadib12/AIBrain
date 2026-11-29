"""Explicit provider registration and capability-based resolution."""
from threading import RLock

from backend.app.voice.contracts import VoiceProviderCapabilities
from backend.app.voice.providers import SpeechToTextProvider, TextToSpeechProvider


class VoiceProviderError(ValueError):
    """Sanitized provider registration or selection error."""


class VoiceProviderRegistry:
    """In-memory registry; never silently selects or falls back to a provider."""

    def __init__(self, *, max_providers: int = 32) -> None:
        if not 1 <= max_providers <= 256:
            raise ValueError("Voice provider capacity is outside supported bounds")
        self._max_providers = max_providers
        self._capabilities: dict[str, VoiceProviderCapabilities] = {}
        self._stt: dict[str, SpeechToTextProvider] = {}
        self._tts: dict[str, TextToSpeechProvider] = {}
        self._lock = RLock()

    def register(
        self,
        capabilities: VoiceProviderCapabilities,
        *,
        speech_to_text: SpeechToTextProvider | None = None,
        text_to_speech: TextToSpeechProvider | None = None,
    ) -> None:
        provider_id = capabilities.provider_id
        if capabilities.speech_to_text != (speech_to_text is not None):
            raise VoiceProviderError("Speech-to-text implementation does not match declared capability")
        if capabilities.text_to_speech != (text_to_speech is not None):
            raise VoiceProviderError("Text-to-speech implementation does not match declared capability")
        if speech_to_text is not None and getattr(speech_to_text, "provider_id", None) != provider_id:
            raise VoiceProviderError("Speech-to-text provider identity mismatch")
        if text_to_speech is not None and getattr(text_to_speech, "provider_id", None) != provider_id:
            raise VoiceProviderError("Text-to-speech provider identity mismatch")

        with self._lock:
            if provider_id in self._capabilities:
                raise VoiceProviderError("Voice provider is already registered")
            if len(self._capabilities) >= self._max_providers:
                raise VoiceProviderError("Voice provider capacity is exhausted")
            self._capabilities[provider_id] = capabilities
            if speech_to_text is not None:
                self._stt[provider_id] = speech_to_text
            if text_to_speech is not None:
                self._tts[provider_id] = text_to_speech

    def get_capabilities(self, provider_id: str) -> VoiceProviderCapabilities | None:
        normalized = provider_id.strip().lower()
        with self._lock:
            return self._capabilities.get(normalized)

    def capabilities(self) -> tuple[VoiceProviderCapabilities, ...]:
        with self._lock:
            return tuple(self._capabilities[key] for key in sorted(self._capabilities))

    def supports_audio_format(self, provider_id: str, audio_format: str) -> bool:
        normalized = provider_id.strip().lower()
        with self._lock:
            capabilities = self._capabilities.get(normalized)
        return bool(
            capabilities
            and capabilities.speech_to_text
            and audio_format in capabilities.supported_audio_formats
        )
    def supports_output_audio_format(self, provider_id: str, audio_format: str) -> bool:
        normalized = provider_id.strip().lower()
        with self._lock:
            capabilities = self._capabilities.get(normalized)
        return bool(
            capabilities
            and capabilities.text_to_speech
            and audio_format in capabilities.supported_output_audio_formats
        )
    def resolve_speech_to_text(
        self,
        provider_id: str,
        *,
        language_code: str,
    ) -> SpeechToTextProvider:
        return self._resolve(provider_id, language_code, self._stt, "speech_to_text")

    def resolve_text_to_speech(
        self,
        provider_id: str,
        *,
        language_code: str,
    ) -> TextToSpeechProvider:
        return self._resolve(provider_id, language_code, self._tts, "text_to_speech")

    def _resolve(self, provider_id, language_code, implementations, capability):
        normalized = provider_id.strip().lower()
        language = language_code.strip().lower()
        with self._lock:
            capabilities = self._capabilities.get(normalized)
            implementation = implementations.get(normalized)
        if capabilities is None or implementation is None:
            raise VoiceProviderError("Requested voice provider is unavailable")
        if not getattr(capabilities, capability):
            raise VoiceProviderError("Requested voice capability is not declared")
        supported = capabilities.supported_languages
        if supported and language not in supported and language.split("-")[0] not in supported:
            raise VoiceProviderError("Requested language is not supported by this provider")
        return implementation
