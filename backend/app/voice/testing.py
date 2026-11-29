"""Deterministic in-memory voice providers for tests and contract verification."""
from collections.abc import AsyncIterator

from backend.app.voice.providers import SpeechRecognitionResult


class FakeSpeechToTextProvider:
    provider_id = "fake"

    def __init__(self, transcript: str = "Test transcript") -> None:
        self.transcript = transcript
        self.calls = 0
        self.bytes_received = 0

    async def transcribe(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        language_code: str,
    ) -> SpeechRecognitionResult:
        self.calls += 1
        async for chunk in audio_chunks:
            if not isinstance(chunk, bytes):
                raise TypeError("Audio chunks must be bytes")
            self.bytes_received += len(chunk)
        return SpeechRecognitionResult(
            text=self.transcript,
            language_code=language_code,
            is_final=True,
            confidence=1.0,
        )


class FakeTextToSpeechProvider:
    provider_id = "fake"

    def __init__(self, chunks: tuple[bytes, ...] = (b"fake-audio",)) -> None:
        self.chunks = chunks
        self.calls = 0

    async def _yield_chunks(self):
        for chunk in self.chunks:
            yield chunk

    def synthesize(self, text: str, *, language_code: str):
        self.calls += 1
        return self._yield_chunks()
