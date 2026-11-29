import pytest

from backend.app.voice.contracts import VoiceProviderCapabilities
from backend.app.voice.providers import (
    SpeechRecognitionResult,
    VoiceAudioInputError,
    bounded_audio_chunks,
)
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



@pytest.mark.asyncio
async def test_bounded_audio_stream_rejects_oversized_chunks_and_total() -> None:
    async def oversized():
        yield b"x" * 5

    with pytest.raises(VoiceAudioInputError, match="chunk"):
        _ = [chunk async for chunk in bounded_audio_chunks(
            oversized(), max_chunk_bytes=4, max_total_bytes=8
        )]

    async def too_long():
        yield b"1234"
        yield b"5678"
        yield b"9"

    with pytest.raises(VoiceAudioInputError, match="stream"):
        _ = [chunk async for chunk in bounded_audio_chunks(
            too_long(), max_chunk_bytes=4, max_total_bytes=8
        )]


@pytest.mark.asyncio
async def test_bounded_audio_stream_rejects_non_bytes_and_empty_chunks() -> None:
    async def invalid():
        yield b""

    with pytest.raises(VoiceAudioInputError):
        _ = [chunk async for chunk in bounded_audio_chunks(invalid())]


@pytest.mark.asyncio
async def test_bounded_audio_stream_forwards_valid_chunks_without_retaining_them() -> None:
    chunks = [b"first", b"second"]

    async def stream():
        for chunk in chunks:
            yield chunk

    result = [chunk async for chunk in bounded_audio_chunks(stream())]
    assert result == chunks


def test_recognition_result_normalizes_language_and_rejects_malformed_code() -> None:
    assert SpeechRecognitionResult(
        text="hello", language_code=" EN-us "
    ).language_code == "en-us"
    with pytest.raises(ValueError, match="BCP 47"):
        SpeechRecognitionResult(text="hello", language_code="en--us")



def test_registry_checks_explicit_audio_format_capability() -> None:
    registry = VoiceProviderRegistry()
    provider = FakeSpeechToTextProvider()
    provider.provider_id = "pcm-only"
    registry.register(
        VoiceProviderCapabilities(
            provider_id="pcm-only",
            speech_to_text=True,
            supported_audio_formats=("pcm_s16le_16000_mono",),
        ),
        speech_to_text=provider,
    )
    assert registry.supports_audio_format("pcm-only", "pcm_s16le_16000_mono")
    assert not registry.supports_audio_format("pcm-only", "opus")
    assert not registry.supports_audio_format("unknown", "pcm_s16le_16000_mono")


def test_voice_capabilities_reject_unsupported_audio_format() -> None:
    with pytest.raises(ValueError, match="Unsupported or duplicate"):
        VoiceProviderCapabilities(
            provider_id="bad-format",
            speech_to_text=True,
            supported_audio_formats=("not-a-real-format",),
        )
