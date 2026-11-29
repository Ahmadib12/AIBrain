import pytest

from backend.app.voice.contracts import VoiceProviderCapabilities
from backend.app.voice.providers import SpeechRecognitionResult
from backend.app.voice.registry import VoiceProviderError, VoiceProviderRegistry
from backend.app.voice.testing import FakeSpeechToTextProvider, FakeTextToSpeechProvider


async def audio_stream():
    yield b"frame-one"
    yield b"frame-two"


def test_registry_registers_and_resolves_explicit_stt_and_tts() -> None:
    registry = VoiceProviderRegistry()
    stt = FakeSpeechToTextProvider("hello")
    tts = FakeTextToSpeechProvider((b"one", b"two"))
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
    assert registry.resolve_speech_to_text("fake", language_code="en-US") is stt
    assert registry.resolve_text_to_speech("fake", language_code="en") is tts
    assert registry.capabilities()[0].provider_id == "fake"


@pytest.mark.asyncio
async def test_fake_stt_consumes_stream_and_returns_untrusted_transcript() -> None:
    provider = FakeSpeechToTextProvider("recognized words")
    result = await provider.transcribe(audio_stream(), language_code="en")
    assert result.text == "recognized words"
    assert provider.bytes_received == len(b"frame-one") + len(b"frame-two")


@pytest.mark.asyncio
async def test_fake_tts_yields_chunks() -> None:
    provider = FakeTextToSpeechProvider((b"a", b"b"))
    chunks = [chunk async for chunk in provider.synthesize("hello", language_code="en")]
    assert chunks == [b"a", b"b"]


def test_registry_never_silently_falls_back() -> None:
    registry = VoiceProviderRegistry()
    with pytest.raises(VoiceProviderError, match="unavailable"):
        registry.resolve_speech_to_text("unknown", language_code="en")


def test_registry_rejects_capability_implementation_mismatch() -> None:
    registry = VoiceProviderRegistry()
    with pytest.raises(VoiceProviderError, match="does not match"):
        registry.register(
            VoiceProviderCapabilities(provider_id="fake", speech_to_text=True)
        )


def test_registry_rejects_provider_identity_mismatch() -> None:
    registry = VoiceProviderRegistry()
    provider = FakeSpeechToTextProvider()
    provider.provider_id = "other"
    with pytest.raises(VoiceProviderError, match="identity mismatch"):
        registry.register(
            VoiceProviderCapabilities(provider_id="fake", speech_to_text=True),
            speech_to_text=provider,
        )


def test_registry_enforces_language_and_capacity() -> None:
    registry = VoiceProviderRegistry(max_providers=1)
    provider = FakeSpeechToTextProvider()
    registry.register(
        VoiceProviderCapabilities(
            provider_id="fake", speech_to_text=True, supported_languages=("en",)
        ),
        speech_to_text=provider,
    )
    with pytest.raises(VoiceProviderError, match="not supported"):
        registry.resolve_speech_to_text("fake", language_code="fr")
    with pytest.raises(VoiceProviderError, match="capacity"):
        registry.register(VoiceProviderCapabilities(provider_id="second"))


def test_recognition_result_rejects_credential_like_text() -> None:
    with pytest.raises(ValueError, match="credential-like"):
        SpeechRecognitionResult(text="password=hunter2", language_code="en")
