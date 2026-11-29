"""Authenticated voice-session control plane and provider discovery."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state
from backend.app.voice.contracts import VoiceProviderCapabilities, VoiceSessionCreate, VoiceSessionSnapshot
from backend.app.voice.session import VoiceSessionError


router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/providers", response_model=list[VoiceProviderCapabilities])
async def list_voice_providers(
    user: dict = Depends(get_current_user),
) -> list[VoiceProviderCapabilities]:
    """List only explicitly registered server-side speech capabilities."""
    del user  # Authentication is required; provider secrets/adapter objects are never returned.
    return list(get_app_state().voice_providers.capabilities())


@router.post("/sessions", response_model=VoiceSessionSnapshot, status_code=201)
async def create_voice_session(
    request: VoiceSessionCreate,
    user: dict = Depends(get_current_user),
) -> VoiceSessionSnapshot:
    state = get_app_state()
    if request.use_memory:
        consent = state.memory.consent_status(user["id"])
        if not consent["enabled"]:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "VOICE_MEMORY_CONSENT_REQUIRED",
                    "message": "Active personal-memory consent is required",
                },
            )
    try:
        return state.voice_sessions.create(user["id"], request)
    except VoiceSessionError as error:
        status = 403 if "consent" in str(error).lower() else 400
        raise HTTPException(
            status_code=status,
            detail={
                "code": "VOICE_SESSION_REJECTED",
                "message": str(error),
            },
        ) from None


@router.get("/sessions/{session_id}", response_model=VoiceSessionSnapshot)
async def get_voice_session(
    session_id: UUID,
    user: dict = Depends(get_current_user),
) -> VoiceSessionSnapshot:
    try:
        return get_app_state().voice_sessions.get(user["id"], session_id)
    except VoiceSessionError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "VOICE_SESSION_NOT_FOUND",
                "message": "Voice session was not found or is not active",
            },
        ) from None


@router.delete("/sessions/{session_id}", response_model=VoiceSessionSnapshot)
async def close_voice_session(
    session_id: UUID,
    user: dict = Depends(get_current_user),
) -> VoiceSessionSnapshot:
    try:
        return get_app_state().voice_sessions.close(user["id"], session_id)
    except VoiceSessionError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "VOICE_SESSION_NOT_FOUND",
                "message": "Voice session was not found",
            },
        ) from None
