"""Optional OpenAI speech-to-text adapter.

Audio is buffered only in bounded process memory, wrapped as WAV, sent directly
to the configured provider, and discarded after the response.
"""
from collections.abc import AsyncIterator
from io import BytesIO
import wave

import httpx

from backend.app.voice.providers import SpeechRecognitionResult


class OpenAISpeechToTextProvider:
    provider_id = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini-transcribe",
        tts_model: str = "gpt-4o-mini-tts",
        tts_voice: str = "alloy",
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("OpenAI speech API key is required")
        if not model or len(model) > 100:
            raise ValueError("OpenAI speech model is invalid")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._tts_model = tts_model
        self._tts_voice = tts_voice
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    async def transcribe(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        language_code: str,
    ) -> SpeechRecognitionResult:
        pcm = bytearray()
        try:
            async for chunk in audio_chunks:
                if len(pcm) + len(chunk) > 25_000_000:
                    raise ValueError("Voice input exceeds the configured audio limit")
                pcm.extend(chunk)
            if not pcm or len(pcm) % 2:
                raise ValueError("Voice input is empty or not valid PCM16 audio")

            wav_buffer = BytesIO()
            with wave.open(wav_buffer, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(16_000)
                wav_file.writeframes(pcm)
            wav_bytes = wav_buffer.getvalue()

            timeout = httpx.Timeout(self._timeout_seconds)
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._base_url + "/audio/transcriptions",
                    headers={"Authorization": "Bearer " + self._api_key},
                    data={
                        "model": self._model,
                        "language": language_code.split("-")[0],
                        "response_format": "json",
                    },
                    files={"file": ("voice.wav", wav_bytes, "audio/wav")},
                )
                response.raise_for_status()
                payload = response.json()
            text = payload.get("text") if isinstance(payload, dict) else None
            if not isinstance(text, str):
                raise ValueError("Speech provider returned an invalid transcript")
            return SpeechRecognitionResult(
                text=text,
                language_code=language_code,
                is_final=True,
            )
        finally:
            # Do not retain microphone audio in adapter state after this call.
            pcm.clear()

    async def synthesize(
        self,
        text: str,
        *,
        language_code: str,
    ) -> AsyncIterator[bytes]:
        del language_code
        if not text.strip() or len(text) > 8_000:
            raise ValueError("Speech output text is outside supported bounds")
        timeout = httpx.Timeout(self._timeout_seconds)
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            async with client.stream(
                "POST",
                self._base_url + "/audio/speech",
                headers={"Authorization": "Bearer " + self._api_key},
                json={
                    "model": self._tts_model,
                    "voice": self._tts_voice,
                    "input": text,
                    "response_format": "pcm",
                },
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(8_192):
                    if chunk:
                        yield chunk
