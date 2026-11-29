from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state


router = APIRouter(prefix="/automation", tags=["automation"])


class AutomationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    trigger_type: Literal["interval", "once"]
    trigger: dict = Field(max_length=10)
    steps: list[str] = Field(min_length=1, max_length=20)


class AutomationActivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: bool


class AutomationReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["accept", "reject"]
    reason: str = Field(default="", max_length=500)


def _repo():
    return get_app_state().automations


@router.post("/workflows", status_code=201)
async def create_workflow(request: AutomationCreateRequest,
                          user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().create(
            user["id"], name=request.name, description=request.description,
            trigger_type=request.trigger_type, trigger=request.trigger,
            steps=request.steps,
        )
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/workflows")
async def list_workflows(limit: int = Query(default=50, ge=1, le=100),
                         user: dict = Depends(get_current_user)) -> dict:
    return {"items": _repo().list(user["id"], limit=limit)}


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str,
                       user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().get(user["id"], workflow_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation workflow not found") from None


@router.post("/workflows/{workflow_id}/activate")
async def activate_workflow(workflow_id: str, request: AutomationActivationRequest,
                            user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().activate(user["id"], workflow_id, confirmed=request.confirmed)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation workflow not found") from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/workflows/{workflow_id}/pause")
async def pause_workflow(workflow_id: str,
                         user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().pause(user["id"], workflow_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation workflow not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/workflows/{workflow_id}/archive")
async def archive_workflow(workflow_id: str,
                           user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().archive(user["id"], workflow_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation workflow not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/runs")
async def list_runs(status: Literal["pending_review", "accepted", "rejected", "cancelled"] | None = None,
                    limit: int = Query(default=50, ge=1, le=100),
                    user: dict = Depends(get_current_user)) -> dict:
    return {"items": _repo().list_runs(user["id"], status=status, limit=limit)}


@router.post("/runs/{run_id}/review")
async def review_run(run_id: str, request: AutomationReviewRequest,
                     user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().review_run(
            user["id"], run_id, decision=request.decision, reason=request.reason
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation run not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/workflows/{workflow_id}/events")
async def workflow_events(workflow_id: str,
                          limit: int = Query(default=50, ge=1, le=100),
                          user: dict = Depends(get_current_user)) -> dict:
    try:
        return {"items": _repo().list_events(user["id"], workflow_id, limit=limit)}
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation workflow not found") from None
