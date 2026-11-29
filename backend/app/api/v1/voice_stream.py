"""Authenticated, bounded one-turn WebSocket transport for voice sessions.

Audio is accepted only as binary frames. Control messages are small JSON text
frames. The bearer token is accepted only in the Authorization header.
"""
import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.app.api.v1.dependencies import get_intelligence_core
from backend.app.app_state import get_app_state
from backend.app.voice.turns import VoiceTurnCoordinator, VoiceTurnError
from backend.app.voice.contracts import VoiceSessionMode


router = APIRouter(tags=["voice"])


def _authenticated_owner(websocket: WebSocket) -> dict | None:
    authorization = websocket.headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        return None
    token = authorization[7:].strip()
    if not token:
        return None
    try:
        return get_app_state().identity.resolve_token(token)
    except LookupError:
        return None


def _origin_is_allowed(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    try:
        from urllib.parse import urlsplit
        parsed = urlsplit(origin)
        return (
            parsed.scheme in {"https", "http"}
            and parsed.hostname is not None
            and parsed.hostname.lower() == (websocket.url.hostname or "").lower()
            and (parsed.port is None or parsed.port == websocket.url.port)
        )
    except ValueError:
        return False


async def _incoming_audio(websocket: WebSocket) -> AsyncIterator[bytes]:
    total = 0
    while True:
        message = await websocket.receive()
        message_type = message.get("type")
        if message_type == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        payload = message.get("bytes")
        if payload is not None:
            if not payload or len(payload) > 65_536:
                raise VoiceTurnError("Audio frame is empty or exceeds its size limit")
            total += len(payload)
            if total > 25_000_000:
                raise VoiceTurnError("Audio stream exceeds its size limit")
            yield payload
            continue
        text = message.get("text")
        if text is not None:
            if len(text.encode("utf-8")) > 4096:
                raise VoiceTurnError("Voice control frame exceeds its size limit")
            try:
                control = json.loads(text)
            except (TypeError, ValueError):
                raise VoiceTurnError("Invalid voice control frame") from None
            if not isinstance(control, dict) or set(control) != {"type"}:
                raise VoiceTurnError("Invalid voice control frame")
            if control["type"] == "end":
                return
            raise VoiceTurnError("Unexpected voice control frame")


@router.websocket("/voice/sessions/{session_id}/stream")
async def stream_voice_turn(websocket: WebSocket, session_id: UUID) -> None:
    """Run one push-to-talk turn; disconnect/close cancels all in-flight work."""
    state = get_app_state()
    owner = _authenticated_owner(websocket)
    if owner is None:
        await websocket.close(code=4401, reason="Authentication required")
        return
    if not _origin_is_allowed(websocket):
        await websocket.close(code=4403, reason="Origin is not allowed")
        return
    # TLS is mandatory outside loopback/test clients. Never accept audio over
    # an externally reachable plaintext WebSocket.
    host = (websocket.url.hostname or "").lower()
    loopback = host in {"localhost", "127.0.0.1", "::1", "testserver"}
    if websocket.url.scheme != "wss" and not loopback:
        await websocket.close(code=4403, reason="Secure WebSocket is required")
        return
    try:
        session = state.voice_sessions.get(owner["id"], session_id)
    except Exception:
        await websocket.close(code=4404, reason="Voice session unavailable")
        return
    if session.mode != VoiceSessionMode.PUSH_TO_TALK:
        await websocket.close(code=4403, reason="This transport currently supports push-to-talk only")
        return

    await websocket.accept()
    try:
        first = await websocket.receive_text()
        if len(first.encode("utf-8")) > 4096:
            raise VoiceTurnError("Voice start frame exceeds its size limit")
        try:
            start = json.loads(first)
        except (TypeError, ValueError):
            raise VoiceTurnError("Invalid voice start frame") from None
        if (
            not isinstance(start, dict)
            or set(start) - {"type", "speech_provider_id", "speech_output_provider_id", "audio_format"}
            or start.get("type") != "start"
            or start.get("audio_format") != "pcm_s16le_16000_mono"
            or not isinstance(start.get("speech_provider_id"), str)
            or not 1 <= len(start["speech_provider_id"]) <= 80
        ):
            raise VoiceTurnError("Invalid voice start frame")
        output_provider = start.get("speech_output_provider_id")
        if output_provider is not None and (
            not isinstance(output_provider, str) or not 1 <= len(output_provider) <= 80
        ):
            raise VoiceTurnError("Invalid speech output provider selection")

        if not state.voice_providers.supports_audio_format(
            start["speech_provider_id"],
            start["audio_format"],
        ):
            raise VoiceTurnError("Selected speech provider does not support this audio format")
        if output_provider is not None and not state.voice_providers.supports_output_audio_format(
            output_provider,
            "pcm_s16le_24000_mono",
        ):
            raise VoiceTurnError("Selected speech provider does not support this output format")
        await websocket.send_json({"type": "ready", "session_id": str(session_id)})
        coordinator = VoiceTurnCoordinator(
            sessions=state.voice_sessions,
            providers=state.voice_providers,
            memory=state.memory,
        )
        result = await coordinator.process(
            owner_id=owner["id"],
            session_id=session_id,
            audio_chunks=_incoming_audio(websocket),
            speech_provider_id=start["speech_provider_id"],
            core=get_intelligence_core(),
            speech_output_provider_id=output_provider,
        )
        await websocket.send_json({
            "type": "turn.completed",
            "transcript": result.transcript.model_dump(mode="json"),
            "response": result.response.model_dump(mode="json"),
            "audio_format": "pcm_s16le_24000_mono" if output_provider is not None else None,
        })
        if result.audio_chunks is not None:
            async for chunk in result.audio_chunks:
                await asyncio.wait_for(websocket.send_bytes(chunk), timeout=30.0)
        await websocket.send_json({"type": "turn.end"})
    except WebSocketDisconnect:
        return
    except VoiceTurnError:
        try:
            await websocket.send_json({
                "type": "error",
                "code": "VOICE_TURN_REJECTED",
                "message": "The voice turn could not be completed",
            })
            await websocket.close(code=4400)
        except RuntimeError:
            pass
    except Exception:
        try:
            await websocket.close(code=1011, reason="Voice turn failed")
        except RuntimeError:
            pass
    finally:
        # A stream is a single-turn resource. Closing it cancels any remaining
        # provider work and makes late frames from this session unusable.
        try:
            state.voice_sessions.close(owner["id"], session_id)
        except Exception:
            pass
