from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state


router = APIRouter(prefix="/multi-agent", tags=["multi-agent"])


class SubtaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subtask_id: str | None = Field(default=None, min_length=1, max_length=64)
    role_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    goal: str = Field(min_length=1, max_length=4000)
    dependencies: list[str] = Field(default_factory=list, max_length=32)
    agent_id: str | None = Field(default=None, min_length=1, max_length=100)


class CoordinationPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=1, max_length=4000)
    subtasks: list[SubtaskRequest] | None = Field(default=None, max_length=32)
    max_concurrency: int = Field(default=4, ge=1, le=16)


@router.get("/roles")
async def list_agent_roles(user: dict = Depends(get_current_user)) -> list[dict]:
    return [
        {
            "role_id": role.role_id,
            "name": role.name,
            "description": role.description,
            "required_capabilities": list(role.required_capabilities),
            "preferred_capabilities": list(role.preferred_capabilities),
        }
        for role in get_app_state().agent_roles.list()
    ]


@router.post("/plans", status_code=201)
async def create_coordination_plan(
    request: CoordinationPlanRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        subtasks = (
            [item.model_dump() for item in request.subtasks]
            if request.subtasks is not None
            else None
        )
        return get_app_state().multi_agent_coordinator.create_plan(
            user["id"],
            request=request.request,
            subtasks=subtasks,
            max_concurrency=request.max_concurrency,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "OWNER_NOT_FOUND", "message": "Owner account not found"},
        ) from None
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": "AGENT_ASSIGNMENT_FORBIDDEN", "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_COORDINATION_PLAN", "message": str(exc)},
        ) from None


@router.get("/plans")
async def list_coordination_plans(
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return get_app_state().multi_agent_coordinator.list_plans(
        user["id"],
        limit=limit,
    )


@router.get("/plans/{plan_id}")
async def get_coordination_plan(
    plan_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().multi_agent_coordinator.get_plan(
            user["id"],
            plan_id,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "COORDINATION_PLAN_NOT_FOUND", "message": "Plan not found"},
        ) from None


@router.post("/plans/{plan_id}/execute")
async def execute_coordination_plan(
    plan_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return await get_app_state().multi_agent_coordinator.execute_plan(
            user["id"],
            plan_id,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "COORDINATION_PLAN_NOT_FOUND", "message": "Plan not found"},
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "COORDINATION_PLAN_NOT_EXECUTABLE", "message": str(exc)},
        ) from None


@router.post("/plans/{plan_id}/cancel")
async def cancel_coordination_plan(
    plan_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().multi_agent_coordinator.cancel_plan(
            user["id"],
            plan_id,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "COORDINATION_PLAN_NOT_FOUND", "message": "Plan not found"},
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "COORDINATION_PLAN_NOT_CANCELLABLE", "message": str(exc)},
        ) from None
