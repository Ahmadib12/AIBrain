"""Authenticated two-party AGLI live translation API and WebSocket transport."""
import asyncio
import json
import struct
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict

from backend.app.agli.contracts import (
    EngineCapabilityState,
    EngineExecutionLocation,
    ProcessingPreference,
)
from backend.app.agli.live_pipeline import (
    LiveTranslationCoordinator,
    LiveTranslationPipelineError,
)
from backend.app.agli.live_sessions import (
    LiveTranslationCreate,
    LiveTranslationError,
    LiveTranslationJoin,
    LiveTranslationSnapshot,
)
from backend.app.agli.schemas import LanguageCapability
from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state


router = APIRouter(prefix="/agli/live-sessions", tags=["agli-live-translation"])
_AUDIO_INPUT_FORMAT = "pcm_s16le_16000_mono"
_AUDIO_OUTPUT_FORMAT = "pcm_s16le_24000_mono"


class LiveTranslationCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session: LiveTranslationSnapshot
    invitation_token: str


def _validate_pipeline_selection(state, request: LiveTranslationCreate) -> None:
    registry = state.agli_engines
    profile = registry.get_profile(
        LanguageCapability.TEXT_TRANSLATION,
        request.translation_engine_id,
    )
    if profile is None or profile.state not in {
        EngineCapabilityState.AVAILABLE,
        EngineCapabilityState.VERIFIED,
    }:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "TRANSLATION_ENGINE_UNAVAILABLE",
                "message": "The selected trusted translation engine is unavailable",
            },
        )

    languages = {value.lower() for value in profile.supported_languages}
    source_base = request.source_language.split("-")[0]
    target_base = request.target_language.split("-")[0]
    if profile.supported_language_pairs:
        pairs = {
            (pair.source_language.lower().split("-")[0], pair.target_language.lower().split("-")[0])
            for pair in profile.supported_language_pairs
        }
        required_pairs = {
            (source_base, target_base),
            (target_base, source_base),
        }
        if not required_pairs.issubset(pairs):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "LANGUAGE_PAIR_UNSUPPORTED",
                    "message": "The selected engine must support both translation directions",
                },
            )
    elif not {source_base, target_base}.issubset(languages):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "LANGUAGE_PAIR_UNSUPPORTED",
                "message": "The selected engine does not declare both session languages",
            },
        )

    providers = state.voice_providers
    try:
        providers.resolve_speech_to_text(
            request.source_speech_provider_id,
            language_code=request.source_language,
        )
        providers.resolve_speech_to_text(
            request.target_speech_provider_id,
            language_code=request.target_language,
        )
        providers.resolve_text_to_speech(
            request.source_synthesis_provider_id,
            language_code=request.source_language,
        )
        providers.resolve_text_to_speech(
            request.target_synthesis_provider_id,
            language_code=request.target_language,
        )
    except ValueError:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "SPEECH_PROVIDER_UNAVAILABLE",
                "message": "A selected speech provider does not satisfy the session languages",
            },
        ) from None

    selected_provider_ids = (
        request.source_speech_provider_id,
        request.target_speech_provider_id,
        request.source_synthesis_provider_id,
        request.target_synthesis_provider_id,
    )
    selected_capabilities = [
        providers.get_capabilities(provider_id)
        for provider_id in selected_provider_ids
    ]
    if any(capability is None for capability in selected_capabilities):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "SPEECH_PROVIDER_UNAVAILABLE",
                "message": "A selected speech provider is not registered",
            },
        )
    requires_cloud = (
        profile.execution_location == EngineExecutionLocation.CLOUD
        or any(not capability.local_processing for capability in selected_capabilities)
    )
    if requires_cloud and (
        request.data_classification.value != "public"
        or request.processing_preference != ProcessingPreference.CLOUD_ALLOWED
        or not request.explicit_cloud_processing_consent
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "PROCESSING_POLICY_REJECTED",
                "message": "Any cloud speech or translation stage requires public content, cloud-allowed preference, and separate explicit consent",
            },
        )

    if not providers.supports_audio_format(
        request.source_speech_provider_id, _AUDIO_INPUT_FORMAT
    ) or not providers.supports_audio_format(
        request.target_speech_provider_id, _AUDIO_INPUT_FORMAT
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "AUDIO_FORMAT_UNSUPPORTED",
                "message": "Both speech providers must support the negotiated input format",
            },
        )
    if not providers.supports_output_audio_format(
        request.source_synthesis_provider_id, _AUDIO_OUTPUT_FORMAT
    ) or not providers.supports_output_audio_format(
        request.target_synthesis_provider_id, _AUDIO_OUTPUT_FORMAT
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "AUDIO_FORMAT_UNSUPPORTED",
                "message": "Both synthesis providers must support the negotiated output format",
            },
        )


@router.post("", response_model=LiveTranslationCreateResponse, status_code=201)
async def create_live_translation(
    request: LiveTranslationCreate,
    user: dict = Depends(get_current_user),
) -> LiveTranslationCreateResponse:
    state = get_app_state()
    _validate_pipeline_selection(state, request)
    try:
        session, invitation = await state.agli_live_lifecycle.create(user["id"], request)
    except LiveTranslationError as error:
        raise HTTPException(
            status_code=409,
            detail={"code": "LIVE_SESSION_REJECTED", "message": str(error)},
        ) from None
    return LiveTranslationCreateResponse(
        session=session,
        invitation_token=invitation,
    )


@router.post("/{session_id}/join", response_model=LiveTranslationSnapshot)
async def join_live_translation(
    session_id: UUID,
    request: LiveTranslationJoin,
    user: dict = Depends(get_current_user),
) -> LiveTranslationSnapshot:
    try:
        return await get_app_state().agli_live_lifecycle.join(
            user["id"], session_id, request
        )
    except LiveTranslationError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "LIVE_SESSION_JOIN_REJECTED",
                "message": "The session is unavailable or the invitation is invalid",
            },
        ) from None


@router.delete("/{session_id}/leave", response_model=LiveTranslationSnapshot)
async def leave_live_translation(
    session_id: UUID,
    user: dict = Depends(get_current_user),
) -> LiveTranslationSnapshot:
    try:
        return await get_app_state().agli_live_lifecycle.leave(user["id"], session_id)
    except LiveTranslationError:
        raise HTTPException(
            status_code=404,
            detail={"code": "LIVE_SESSION_LEAVE_REJECTED", "message": "Live session could not be left"},
        ) from None


@router.get("/{session_id}", response_model=LiveTranslationSnapshot)
async def get_live_translation(
    session_id: UUID,
    user: dict = Depends(get_current_user),
) -> LiveTranslationSnapshot:
    try:
        return await get_app_state().agli_live_lifecycle.get(user["id"], session_id)
    except LiveTranslationError:
        raise HTTPException(
            status_code=404,
            detail={"code": "LIVE_SESSION_NOT_FOUND", "message": "Live session not found"},
        ) from None


@router.delete("/{session_id}", response_model=LiveTranslationSnapshot)
async def close_live_translation(
    session_id: UUID,
    user: dict = Depends(get_current_user),
) -> LiveTranslationSnapshot:
    try:
        return await get_app_state().agli_live_lifecycle.close(user["id"], session_id)
    except LiveTranslationError:
        raise HTTPException(
            status_code=404,
            detail={"code": "LIVE_SESSION_CLOSE_REJECTED", "message": "Live session could not be closed"},
        ) from None


def _recovery_close(error: Exception) -> tuple[int, str]:
    """Map internal transport failures to stable, non-sensitive client recovery codes."""
    detail = str(error).lower()
    if "redis" in detail or "coordination" in detail or "shared transport is unavailable" in detail:
        return 4410, "AGLI_RECOVERY:COORDINATION_UNAVAILABLE"
    if "lease" in detail or "renewal" in detail or "fencing" in detail:
        return 4411, "AGLI_RECOVERY:LEASE_EXPIRED"
    if any(term in detail for term in ("not found", "forbidden", "not authorized")):
        return 4404, "Live session unavailable"
    if any(term in detail for term in ("revok", "consent", "not active", "expired", "session is closed", "session unavailable")):
        return 4412, "AGLI_RECOVERY:SESSION_ENDED"
    if "peer" in detail or "delivery" in detail:
        return 4413, "AGLI_RECOVERY:PEER_UNAVAILABLE"
    return 4414, "AGLI_RECOVERY:RECONNECT_REQUIRED"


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


async def _utterance_audio(
    websocket: WebSocket, *, sessions, user_id: str, session_id: UUID, connection_token: str
) -> AsyncIterator[bytes]:
    total = 0
    frames = 0
    while True:
        message = await websocket.receive()
        if message.get("type") == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        payload = message.get("bytes")
        if payload is not None:
            if len(payload) <= 8 or len(payload) > 65_544:
                raise LiveTranslationPipelineError("Invalid audio frame")
            sequence = struct.unpack(">Q", payload[:8])[0]
            try:
                await sessions.accept_client_sequence(user_id, session_id, sequence, connection_token)
            except LiveTranslationError:
                raise LiveTranslationPipelineError("Invalid audio frame sequence") from None
            payload = payload[8:]
            total += len(payload)
            frames += 1
            if total > 1_440_000 or frames > 256:
                raise LiveTranslationPipelineError("Utterance exceeded its resource limits")
            yield payload
            continue
        text = message.get("text")
        if text is None or len(text.encode("utf-8")) > 1024:
            raise LiveTranslationPipelineError("Invalid utterance control frame")
        try:
            control = json.loads(text)
        except ValueError:
            raise LiveTranslationPipelineError("Invalid utterance control frame") from None
        if not isinstance(control, dict) or set(control) != {"type", "sequence"} or control["type"] != "utterance.end":
            raise LiveTranslationPipelineError("Unexpected utterance control frame")
        try:
            await sessions.accept_client_sequence(user_id, session_id, control["sequence"], connection_token)
        except LiveTranslationError:
            raise LiveTranslationPipelineError("Invalid control frame sequence") from None
        if frames == 0:
            raise LiveTranslationPipelineError("An utterance must contain audio")
        return


@router.websocket("/{session_id}/stream")
async def live_translation_stream(websocket: WebSocket, session_id: UUID) -> None:
    state = get_app_state()
    authorization = websocket.headers.get("authorization", "")
    auth_token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    user = _authenticated_owner(websocket)
    if user is None or not auth_token:
        await websocket.close(code=4401, reason="Authentication required")
        return
    if not _origin_is_allowed(websocket):
        await websocket.close(code=4403, reason="Origin is not allowed")
        return
    host = (websocket.url.hostname or "").lower()
    loopback = host in {"localhost", "127.0.0.1", "::1", "testserver"}
    if websocket.url.scheme != "wss" and not loopback:
        await websocket.close(code=4403, reason="Secure WebSocket is required")
        return

    try:
        attachment = await state.agli_live_transport_async.attach_transport(user["id"], session_id)
        connection_token = attachment.connection_token
    except LiveTranslationError as error:
        code, reason = _recovery_close(error)
        await websocket.close(code=code, reason=reason)
        return

    await websocket.accept()
    try:
        start_text = await websocket.receive_text()
        if len(start_text.encode("utf-8")) > 1024:
            raise LiveTranslationPipelineError("Start frame is too large")
        try:
            start = json.loads(start_text)
        except ValueError:
            raise LiveTranslationPipelineError("Invalid start frame") from None
        if not isinstance(start, dict) or start != {
            "type": "start",
            "audio_format": _AUDIO_INPUT_FORMAT,
            "protocol_version": 1,
        }:
            raise LiveTranslationPipelineError("Invalid start frame")
        ready_sequence = await state.agli_live_transport_async.next_server_sequence(user["id"], session_id, connection_token)
        await websocket.send_json({
            "type": "ready" if attachment.peer_connected else "waiting",
            "audio_format": _AUDIO_INPUT_FORMAT,
            "protocol_version": 1,
            "event_sequence": ready_sequence,
            "next_client_sequence": attachment.next_client_sequence,
            # The ready/waiting frame itself consumed ready_sequence. Resume
            # after it, not at the pre-handshake attachment cursor.
            "next_server_event_sequence": ready_sequence + 1,
        })

        coordinator = LiveTranslationCoordinator(
            sessions=state.agli_live_lifecycle,
            voice_providers=state.voice_providers,
            language_engines=state.agli_engines,
        )

        async def receive_loop():
            while True:
                try:
                    current_owner = state.identity.resolve_token(auth_token)
                except LookupError:
                    raise WebSocketDisconnect(4401)
                if current_owner.get("id") != user.get("id"):
                    raise WebSocketDisconnect(4401)
                try:
                    await state.agli_live_transport_async.begin_utterance(user["id"], session_id, connection_token)
                    pipeline_task = await state.agli_live_transport_async.register_pipeline_task(
                        user["id"], session_id, connection_token
                    )
                except LiveTranslationError:
                    raise LiveTranslationPipelineError("Session utterance quota or consent is unavailable") from None
                result = None
                cancellation = getattr(state, "agli_cancellation", None)
                cancellation_task = None
                try:
                    if cancellation is not None:
                        cancellation_task = await cancellation.register_current_task(session_id)
                    result = await coordinator.translate_utterance(
                        user_id=user["id"],
                        session_id=session_id,
                        audio_chunks=_utterance_audio(
                            websocket, sessions=state.agli_live_transport_async,
                            user_id=user["id"], session_id=session_id,
                            connection_token=connection_token,
                        ),
                    )
                    await state.agli_live_transport_async.publish_to_peer(
                        user["id"],
                        session_id,
                        {
                            "type": "utterance.translated",
                            "translated_text": result.translation.translated_text,
                            "source_language": result.translation.source_language,
                            "target_language": result.translation.target_language,
                            "engine_id": result.translation.engine_id,
                            "engine_version": result.translation.engine_version,
                            "audio_format": _AUDIO_OUTPUT_FORMAT,
                        },
                        connection_token=connection_token,
                    )
                    audio_stream = result.audio_chunks
                    try:
                        async for chunk in audio_stream:
                            await state.agli_live_transport_async.publish_to_peer(
                                user["id"],
                                session_id,
                                {"type": "audio.chunk", "bytes": chunk},
                                connection_token=connection_token,
                            )
                    finally:
                        close_audio = getattr(audio_stream, "aclose", None)
                        if close_audio is not None:
                            await close_audio()
                    await state.agli_live_transport_async.publish_to_peer(
                        user["id"], session_id, {"type": "utterance.end"},
                        connection_token=connection_token,
                    )
                finally:
                    if result is not None:
                        close_audio = getattr(result.audio_chunks, "aclose", None)
                        if close_audio is not None:
                            await close_audio()
                    await state.agli_live_transport_async.unregister_pipeline_task(
                        user["id"], session_id, pipeline_task
                    )
                    if cancellation is not None and cancellation_task is not None:
                        await cancellation.unregister_task(session_id, cancellation_task)

        async def send_loop():
            peer_connected = attachment.peer_connected
            last_ping_at = asyncio.get_running_loop().time()
            while True:
                try:
                    event = await state.agli_live_transport_async.receive_event(
                        user["id"], session_id, connection_token, timeout=2.0
                    )
                except asyncio.TimeoutError:
                    try:
                        snapshot = await state.agli_live_lifecycle.get(user["id"], session_id)
                        runtime = await state.agli_live_lifecycle.runtime(user["id"], session_id)
                    except LiveTranslationError:
                        await websocket.close(code=4412, reason="AGLI_RECOVERY:SESSION_ENDED")
                        return
                    try:
                        current_owner = state.identity.resolve_token(auth_token)
                    except LookupError:
                        await websocket.close(code=4401, reason="Authentication expired")
                        return
                    if current_owner.get("id") != user.get("id"):
                        await websocket.close(code=4401, reason="Authentication expired")
                        return

                    # A crashed worker cannot send a disconnect event. The
                    # shared participant lease is authoritative, so poll the
                    # lifecycle snapshot and notify the surviving peer when
                    # that lease expires (or when the participant reconnects).
                    peer_now_connected = (
                        snapshot.target_participant_connected
                        if runtime.role.value == "source"
                        else snapshot.source_participant_connected
                    )
                    if peer_now_connected != peer_connected:
                        peer_connected = peer_now_connected
                        sequence = await state.agli_live_transport_async.next_server_sequence(
                            user["id"], session_id, connection_token
                        )
                        await websocket.send_json({
                            "type": "peer.connected" if peer_connected else "peer.disconnected",
                            "event_sequence": sequence,
                        })

                    now = asyncio.get_running_loop().time()
                    if now - last_ping_at >= 15.0:
                        sequence = await state.agli_live_transport_async.next_server_sequence(
                            user["id"], session_id, connection_token
                        )
                        await websocket.send_json({
                            "type": "session.ping",
                            "event_sequence": sequence,
                        })
                        last_ping_at = now
                    continue
                sequence = event.get("event_sequence")
                if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
                    sequence = await state.agli_live_transport_async.next_server_sequence(
                        user["id"], session_id, connection_token
                    )
                if event.get("type") == "audio.chunk":
                    framed_audio = struct.pack(">Q", sequence) + event["bytes"]
                    await asyncio.wait_for(
                        websocket.send_bytes(framed_audio), timeout=30.0
                    )
                else:
                    sequenced_event = {**event, "event_sequence": sequence}
                    await asyncio.wait_for(
                        websocket.send_json(sequenced_event), timeout=10.0
                    )
                event_id = event.get("event_id")
                if isinstance(event_id, str):
                    await state.agli_live_transport_async.acknowledge_event(
                        user["id"], session_id, connection_token, event_id
                    )
                if event.get("type") == "session.closed":
                    return

        receive_task = asyncio.create_task(receive_loop())
        send_task = asyncio.create_task(send_loop())
        lease_failure_task = asyncio.create_task(
            state.agli_live_transport_async.wait_for_failure(
                user["id"], session_id, connection_token
            )
        )
        watched_tasks = {receive_task, send_task, lease_failure_task}
        cancellation = getattr(state, "agli_cancellation", None)
        cancellation_stop = asyncio.Event()
        cancellation_task = None
        if cancellation is not None:
            cancellation_task = asyncio.create_task(
                cancellation.watch_session(session_id, cancellation_stop)
            )
            watched_tasks.add(cancellation_task)
        done, pending = await asyncio.wait(
            watched_tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )
        cancellation_stop.set()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exception = task.exception()
            if exception is not None:
                raise exception
    except WebSocketDisconnect:
        pass
    except LiveTranslationPipelineError:
        try:
            await websocket.send_json({
                "type": "error",
                "code": "LIVE_TRANSLATION_REJECTED",
                "message": "The utterance could not be translated",
            })
            await websocket.close(code=4400, reason="AGLI_RECOVERY:UTTERANCE_REJECTED")
        except RuntimeError:
            pass
    except LiveTranslationError as error:
        code, reason = _recovery_close(error)
        try:
            await websocket.close(code=code, reason=reason)
        except RuntimeError:
            pass
    except Exception as error:
        code, reason = _recovery_close(error)
        try:
            await websocket.close(code=code, reason=reason)
        except RuntimeError:
            pass
    finally:
        await state.agli_live_transport_async.detach_transport(user["id"], session_id, connection_token)
