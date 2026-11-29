import httpx
import pytest

from backend.app.voice.openai_provider import OpenAISpeechToTextProvider


@pytest.mark.asyncio
async def test_openai_speech_adapter_uploads_ephemeral_pcm_as_wav() -> None:
    observed: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        observed["method"] = request.method
        observed["url"] = str(request.url)
        observed["authorization"] = request.headers.get("authorization")
        body = request.read()
        observed["wav_header"] = b"RIFF" in body and b"WAVE" in body
        observed["audio_payload_present"] = b"\x01\x00\x02\x00" in body
        observed["language"] = b'name="language"\r\n\r\nen' in body
        return httpx.Response(200, json={"text": "hello from speech"})

    provider = OpenAISpeechToTextProvider(
        api_key="server-only-test-secret",
        base_url="https://speech.example.test/v1",
        transport=httpx.MockTransport(handler),
    )

    async def audio():
        yield b"\x01\x00"
        yield b"\x02\x00"

    result = await provider.transcribe(audio(), language_code="en-US")

    assert result.text == "hello from speech"
    assert result.language_code == "en-us"
    assert observed == {
        "method": "POST",
        "url": "https://speech.example.test/v1/audio/transcriptions",
        "authorization": "Bearer server-only-test-secret",
        "wav_header": True,
        "audio_payload_present": True,
        "language": True,
    }


@pytest.mark.asyncio
async def test_openai_speech_adapter_rejects_empty_and_odd_pcm() -> None:
    provider = OpenAISpeechToTextProvider(
        api_key="server-only-test-secret",
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )

    async def empty():
        if False:
            yield b""

    with pytest.raises(ValueError, match="empty"):
        await provider.transcribe(empty(), language_code="en")

    async def odd():
        yield b"\x01"

    with pytest.raises(ValueError, match="PCM16"):
        await provider.transcribe(odd(), language_code="en")


def test_openai_voice_adapter_registers_only_when_server_key_is_configured() -> None:
    from backend.app.app_state import AppState
    from backend.app.config import Settings

    state_without_key = AppState(Settings(openai_api_key=None))
    try:
        assert all(item.provider_id != "openai" for item in state_without_key.voice_providers.capabilities())
    finally:
        state_without_key.close()

    state_with_key = AppState(Settings(openai_api_key="server-only-test-secret"))
    try:
        capability = next(
            item for item in state_with_key.voice_providers.capabilities()
            if item.provider_id == "openai"
        )
        assert capability.speech_to_text is True
        assert capability.text_to_speech is True
        assert capability.streaming_output is True
        assert capability.local_processing is False
    finally:
        state_with_key.close()


@pytest.mark.asyncio
async def test_openai_speech_adapter_streams_pcm_tts_without_persisting_audio() -> None:
    observed: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        observed["url"] = str(request.url)
        observed["authorization"] = request.headers.get("authorization")
        observed["body"] = request.read()
        return httpx.Response(200, content=b"pcm-frame-onepcm-frame-two")

    provider = OpenAISpeechToTextProvider(
        api_key="server-only-test-secret",
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in provider.synthesize("Hello there", language_code="en")]
    assert b"".join(chunks) == b"pcm-frame-onepcm-frame-two"
    assert observed["url"] == "https://api.openai.com/v1/audio/speech"
    assert observed["authorization"] == "Bearer server-only-test-secret"
    assert b"gpt-4o-mini-tts" in observed["body"]
    assert b"pcm" in observed["body"]
