from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state


router = APIRouter(prefix="/agent-workers", tags=["agent-workers"])


class WorkerRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deployment_id: str = Field(min_length=1, max_length=128)
    instance_key: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=100)
    worker_kind: str = Field(default="general", min_length=1, max_length=64)
    labels: list[str] = Field(default_factory=list, max_length=20)
    credential_ttl_seconds: int = Field(default=86400, ge=300, le=7776000)
    heartbeat_interval_seconds: int = Field(default=30, ge=1, le=3600)
    degraded_after_seconds: int = Field(default=90, ge=1, le=7776000)
    lost_after_seconds: int = Field(default=300, ge=1, le=7776000)


class WorkerCredentialRotationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credential_ttl_seconds: int = Field(default=86400, ge=300, le=7776000)


class WorkerRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=500)


class WorkerTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["healthy", "degraded", "stopping", "stopped", "lost"]
    reason: str = Field(default="", max_length=500)


class WorkerHeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation: int = Field(ge=1, strict=True)
    sequence: int = Field(ge=1, le=9223372036854775807, strict=True)


class WorkerShutdownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation: int = Field(ge=1, le=2147483647, strict=True)
    sequence: int = Field(ge=1, le=9223372036854775807, strict=True)
    reason: str = Field(default="", max_length=500)


def _owner_error(exc: Exception):
    if isinstance(exc, LookupError):
        raise HTTPException(
            status_code=404,
            detail={"code": "WORKER_NOT_FOUND", "message": "Worker not found"},
        ) from None
    if isinstance(exc, PermissionError):
        raise HTTPException(
            status_code=409,
            detail={"code": "WORKER_NOT_ACTIVE", "message": "Worker registration is not active"},
        ) from None
    if isinstance(exc, ValueError):
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_WORKER_OPERATION", "message": "Worker operation is invalid"},
        ) from None
    raise exc


@router.post("", status_code=201)
async def register_worker(
    request: WorkerRegisterRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().agent_workers.register(
            user["id"],
            deployment_id=request.deployment_id,
            instance_key=request.instance_key,
            display_name=request.display_name,
            worker_kind=request.worker_kind,
            labels=request.labels,
            credential_ttl_seconds=request.credential_ttl_seconds,
            heartbeat_interval_seconds=request.heartbeat_interval_seconds,
            degraded_after_seconds=request.degraded_after_seconds,
            lost_after_seconds=request.lost_after_seconds,
        )
    except (LookupError, PermissionError, ValueError) as exc:
        _owner_error(exc)


@router.get("")
async def list_workers(
    deployment_id: str | None = Query(default=None, min_length=1, max_length=128),
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return get_app_state().agent_workers.list(
        user["id"], deployment_id=deployment_id, limit=limit, offset=offset,
    )


@router.get("/supervisor/status")
async def supervisor_status(
    deployment_id: str = Query(default="default", min_length=1, max_length=128),
    user: dict = Depends(get_current_user),
) -> dict:
    return get_app_state().agent_supervisors.status(
        user["id"],
        deployment_id=deployment_id,
    )


@router.post("/{worker_id}/reconcile")
async def reconcile_lost_worker(
    worker_id: str,
    deployment_id: str = Query(default="default", min_length=1, max_length=128),
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().agent_supervisors.operator_reconcile_lost_worker(
            user["id"],
            deployment_id=deployment_id,
            worker_id=worker_id,
            operator_id=user["id"],
        )
    except LookupError as exc:
        _owner_error(exc)
    except PermissionError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "WORKER_RECONCILIATION_FENCED",
                "message": "Worker reconciliation authority is not current",
            },
        ) from exc


@router.get("/{worker_id}")
async def get_worker(
    worker_id: str, user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().agent_workers.get(user["id"], worker_id)
    except LookupError as exc:
        _owner_error(exc)


@router.get("/{worker_id}/events")
async def list_worker_events(
    worker_id: str,
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    try:
        return get_app_state().agent_workers.list_events(
            user["id"], worker_id, limit=limit,
        )
    except LookupError as exc:
        _owner_error(exc)


@router.post("/{worker_id}/credential", status_code=200)
async def rotate_worker_credential(
    worker_id: str,
    request: WorkerCredentialRotationRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().agent_workers.rotate_credential(
            user["id"], worker_id,
            credential_ttl_seconds=request.credential_ttl_seconds,
        )
    except (LookupError, PermissionError, ValueError) as exc:
        _owner_error(exc)


@router.post("/{worker_id}/revoke")
async def revoke_worker(
    worker_id: str,
    request: WorkerRevokeRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().agent_workers.revoke(
            user["id"], worker_id, reason=request.reason,
        )
    except (LookupError, PermissionError, ValueError) as exc:
        _owner_error(exc)


@router.patch("/{worker_id}/lifecycle")
async def transition_worker(
    worker_id: str,
    request: WorkerTransitionRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().agent_workers.transition(
            user["id"], worker_id, target_state=request.state, reason=request.reason,
        )
    except (LookupError, PermissionError, ValueError) as exc:
        _owner_error(exc)


@router.post("/liveness/detect")
async def detect_worker_liveness(
    user: dict = Depends(get_current_user),
) -> list[dict]:
    try:
        return get_app_state().agent_workers.detect_liveness(user["id"])
    except LookupError as exc:
        _owner_error(exc)


@router.post("/{worker_id}/shutdown")
async def worker_graceful_shutdown(
    worker_id: str,
    request: WorkerShutdownRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    scheme, separator, credential = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not credential.strip():
        raise HTTPException(
            status_code=401,
            detail={"code": "WORKER_AUTH_REQUIRED", "message": "Worker bearer credential required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return get_app_state().agent_workers.graceful_shutdown(
            worker_id,
            credential=credential.strip(),
            generation=request.generation,
            sequence=request.sequence,
            reason=request.reason,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "WORKER_NOT_FOUND", "message": "Worker not found"},
        ) from None
    except PermissionError:
        raise HTTPException(
            status_code=401,
            detail={"code": "WORKER_AUTH_FAILED", "message": "Worker credential or shutdown is invalid"},
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_WORKER_SHUTDOWN", "message": "Worker shutdown is invalid"},
        ) from None


@router.post("/{worker_id}/heartbeat")
async def worker_heartbeat(
    worker_id: str,
    request: WorkerHeartbeatRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    scheme, separator, credential = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not credential.strip():
        raise HTTPException(
            status_code=401,
            detail={"code": "WORKER_AUTH_REQUIRED", "message": "Worker bearer credential required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return get_app_state().agent_workers.heartbeat(
            worker_id, credential=credential.strip(),
            generation=request.generation, sequence=request.sequence,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "WORKER_NOT_FOUND", "message": "Worker not found"},
        ) from None
    except PermissionError:
        raise HTTPException(
            status_code=401,
            detail={"code": "WORKER_AUTH_FAILED", "message": "Worker credential or heartbeat is invalid"},
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_WORKER_HEARTBEAT", "message": "Worker heartbeat is invalid"},
        ) from None
