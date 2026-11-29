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
