import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state
from backend.app.intelligence.memory_context import MemoryContextAssembler
from backend.app.intelligence.digital_twin import PersonalDigitalTwinAssembler
from backend.app.persistence.validation import validate_personal_payload


router = APIRouter(prefix="/personal", tags=["personal"])


class MemoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: str = Field(pattern=r"^(preference|goal|context|project)$")
    key: str = Field(min_length=1, max_length=200)
    value: object
    source: str = Field(min_length=1, max_length=100)
    confidence: float = Field(ge=0.0, le=1.0)
    expires_at: str | None = None


class MemoryUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: object
    confidence: float = Field(ge=0.0, le=1.0)
    key: str | None = Field(default=None, min_length=1, max_length=200)
    memory_type: str | None = Field(
        default=None,
        pattern=r"^(preference|goal|context|project)$",
    )


class MemoryConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retention_days: int | None = Field(default=365, ge=1, le=3650)


class MemoryRetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retention_days: int | None = Field(ge=1, le=3650)


class MemorySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=5)


class MemoryContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=5)


class ObservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=100)
    observation: object


class AdaptationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal: object


class AdaptationStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(pattern=r"^(approved|rejected|suspended|revoked)$")
    reason: str = Field(default="", max_length=1000)


class LearningEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str = Field(pattern=r"^(improved|no_change|regressed|inconclusive)$")
    metric: str = Field(min_length=1, max_length=120)
    baseline_value: float
    observed_value: float
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: object


class MemoryCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str | None = Field(default=None, min_length=1, max_length=100)
    memory_type: str = Field(pattern=r"^(preference|goal|context|project)$")
    key: str = Field(min_length=1, max_length=200)
    value: object
    source: str = Field(min_length=1, max_length=100)
    confidence: float = Field(ge=0.0, le=1.0)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    provenance: dict = Field(default_factory=dict)


class MemoryCandidateResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: bool


class MemorySyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=100)
    stable_identity: str = Field(min_length=1, max_length=200)
    base_version: int = Field(ge=0)
    operation: str = Field(pattern=r"^(upsert|delete)$")
    payload: dict = Field(default_factory=dict)


@router.get("/digital-twin")
async def get_personal_digital_twin(
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        snapshot = PersonalDigitalTwinAssembler().assemble(
            get_app_state().memory,
            user_id=user["id"],
        )
        return snapshot.model_dump(mode="json")
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "MEMORY_CONSENT_REQUIRED",
                "message": "Active memory consent is required for the digital-twin view",
            },
        ) from None


@router.get("/memory/consent")
async def get_memory_consent(
    user: dict = Depends(get_current_user),
) -> dict:
    return get_app_state().memory.consent_status(user["id"])


@router.post("/memory/consent")
async def grant_memory_consent(
    request: MemoryConsentRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        consent = get_app_state().memory.grant_consent(
            user["id"],
            retention_days=request.retention_days,
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_MEMORY_POLICY", "message": "Invalid memory policy"},
        ) from None
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "The account is not active"},
        ) from None
    return {
        "consent": consent,
        "notice": (
            "Personal memory is enabled only for this account. You can revoke "
            "consent, export, change retention, or delete stored memories at any time."
        ),
    }


@router.patch("/memory/consent/retention")
async def update_memory_retention(
    request: MemoryRetentionRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().memory.set_retention_policy(
            user["id"],
            retention_days=request.retention_days,
        )
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "MEMORY_CONSENT_REQUIRED",
                "message": "Grant memory consent before changing its retention policy",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_MEMORY_POLICY", "message": "Invalid memory policy"},
        ) from None


@router.delete("/memory/consent")
async def revoke_memory_consent(
    purge_existing: bool = Query(default=False),
    user: dict = Depends(get_current_user),
) -> dict:
    # Revocation takes effect immediately. Existing records are locked from
    # retrieval; purge_existing=true additionally erases those records now.
    return get_app_state().memory.revoke_consent(
        user["id"],
        purge_existing=purge_existing,
    )


@router.post("/memory")
async def create_memory(
    request: MemoryCreateRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.key)
        validate_personal_payload(request.source)
        validate_personal_payload(request.value)
        return get_app_state().memory.create(
            user["id"],
            memory_type=request.memory_type,
            key=request.key,
            value=request.value,
            source=request.source,
            confidence=request.confidence,
            expires_at=request.expires_at,
        )
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "MEMORY_CONSENT_REQUIRED",
                "message": "Explicit memory consent is required before saving memories",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_MEMORY", "message": "Invalid memory"},
        ) from None
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "The account is not active"},
        ) from None


@router.get("/memory")
async def list_memory(
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(get_app_state().memory.list(user["id"]))


@router.get("/memory/sync")
async def list_memory_sync_static(
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(
        get_app_state().memory.list_sync_changes(user["id"], limit=limit)
    )


@router.get("/memory/history")
async def memory_history_static(
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(get_app_state().memory.change_history(user["id"], limit=limit))


@router.get("/memory/{memory_id}")
async def get_memory(
    memory_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().memory.get(user["id"], memory_id)
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "MEMORY_NOT_FOUND", "message": "Memory not found"},
        ) from None


@router.post("/memory/search")
async def search_memory(
    request: MemorySearchRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    state = get_app_state()
    try:
        assembled = MemoryContextAssembler().assemble(
            state.memory,
            user_id=user["id"],
            query=request.query,
            limit=request.limit,
        )
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "MEMORY_CONSENT_REQUIRED",
                "message": "Active memory consent is required for retrieval",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_MEMORY_QUERY", "message": "Invalid memory query"},
        ) from None
    return {
        "query": assembled.query,
        "matches": [
            item.model_dump(mode="json")
            for item in assembled.memories
        ],
        "truncated": assembled.truncated,
    }


@router.post("/memory/context")
async def assemble_memory_context(
    request: MemoryContextRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        result = MemoryContextAssembler().assemble(
            get_app_state().memory,
            user_id=user["id"],
            query=request.query,
            limit=request.limit,
        )
        return result.model_dump(mode="json")
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "MEMORY_CONSENT_REQUIRED",
                "message": "Active memory consent is required for context assembly",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_MEMORY_QUERY", "message": "Invalid memory query"},
        ) from None


@router.patch("/memory/{memory_id}")
async def update_memory(
    memory_id: str,
    request: MemoryUpdateRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.value)
        if request.key is not None:
            validate_personal_payload(request.key)
        return get_app_state().memory.update(
            user["id"],
            memory_id,
            value=request.value,
            confidence=request.confidence,
            key=request.key,
            memory_type=request.memory_type,
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_PERSONAL_DATA", "message": "Invalid personal data"},
        ) from None
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "MEMORY_NOT_FOUND", "message": "Memory not found"},
        ) from None


@router.delete("/memory/{memory_id}")
async def delete_memory(
    memory_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    deleted = get_app_state().memory.delete(user["id"], memory_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"code": "MEMORY_NOT_FOUND", "message": "Memory not found"},
        )
    return {"deleted": True}


@router.delete("/memory")
async def delete_all_memory(
    user: dict = Depends(get_current_user),
) -> dict:
    return {"deleted_count": get_app_state().memory.delete_all(user["id"])}


@router.post("/memory/export")
async def export_memory(
    user: dict = Depends(get_current_user),
) -> dict:
    return get_app_state().memory.export(user["id"])


@router.get("/memory/history")
async def memory_history(
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(get_app_state().memory.change_history(user["id"], limit=limit))


@router.post("/memory/candidates")
async def propose_memory_candidate(
    request: MemoryCandidateRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.value)
        validate_personal_payload(request.provenance)
        return get_app_state().memory.propose_candidate(
            user["id"],
            agent_id=request.agent_id,
            memory_type=request.memory_type,
            key=request.key,
            value=request.value,
            source=request.source,
            confidence=request.confidence,
            importance=request.importance,
            provenance=request.provenance,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "MEMORY_CANDIDATE_NOT_FOUND", "message": "Candidate not found"},
        ) from None
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={"code": "MEMORY_ACCESS_DENIED", "message": "Memory access is not permitted"},
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_MEMORY_CANDIDATE", "message": "Candidate is invalid"},
        ) from None


@router.get("/memory/candidates")
async def list_memory_candidates(
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(get_app_state().memory.list_candidates(user["id"]))


@router.post("/memory/candidates/{candidate_id}/resolve")
async def resolve_memory_candidate(
    candidate_id: str,
    request: MemoryCandidateResolutionRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().memory.resolve_candidate(
            user["id"],
            candidate_id,
            approved=request.approved,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "MEMORY_CANDIDATE_NOT_FOUND", "message": "Candidate not found"},
        ) from None
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={"code": "MEMORY_ACCESS_DENIED", "message": "Memory access is not permitted"},
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=409,
            detail={"code": "MEMORY_CANDIDATE_NOT_RESOLVABLE", "message": "Candidate is already resolved"},
        ) from None


@router.post("/memory/sync")
async def submit_memory_sync(
    request: MemorySyncRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.payload)
        return get_app_state().memory.submit_sync_change(
            user["id"],
            device_id=request.device_id,
            stable_identity=request.stable_identity,
            base_version=request.base_version,
            operation=request.operation,
            payload=request.payload,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "MEMORY_NOT_FOUND", "message": "Memory not found"},
        ) from None
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={"code": "MEMORY_ACCESS_DENIED", "message": "Memory access is not permitted"},
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "MEMORY_SYNC_CONFLICT", "message": str(exc)},
        ) from None


@router.get("/memory/sync")
async def list_memory_sync(
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(
        get_app_state().memory.list_sync_changes(user["id"], limit=limit)
    )


@router.get("/learning/observations")
async def list_observations(
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(get_app_state().learning.list_observations(user["id"]))


@router.get("/learning/observations/{observation_id}")
async def get_observation(
    observation_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().learning.get_observation(
            user["id"],
            observation_id,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "OBSERVATION_NOT_FOUND",
                "message": "Observation not found",
            },
        ) from None


@router.post("/learning/observations")
async def record_observation(
    request: ObservationRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.observation)
        return get_app_state().learning.record_observation(
            user["id"],
            source=request.source,
            observation=request.observation,
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_PERSONAL_DATA", "message": "Invalid personal data"},
        ) from None


@router.post("/learning/adaptations")
async def propose_adaptation(
    request: AdaptationRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.proposal)
        return get_app_state().learning.propose_adaptation(
            user["id"],
            proposal=request.proposal,
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_PERSONAL_DATA", "message": "Invalid personal data"},
        ) from None


@router.get("/learning/adaptations")
async def list_adaptations(
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return list(get_app_state().learning.list_adaptations(user["id"]))


@router.get("/learning/adaptations/{adaptation_id}")
async def get_adaptation(
    adaptation_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().learning.get_adaptation(
            user["id"],
            adaptation_id,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "ADAPTATION_NOT_FOUND",
                "message": "Adaptation not found",
            },
        ) from None


@router.patch("/learning/adaptations/{adaptation_id}")
async def update_adaptation(
    adaptation_id: str,
    request: AdaptationStatusRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        return get_app_state().learning.update_adaptation(
            user["id"],
            adaptation_id,
            status=request.status,
            reason=request.reason,
        )
    except ValueError:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "INVALID_ADAPTATION_TRANSITION",
                "message": "The requested adaptation transition is not permitted",
            },
        ) from None
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "ADAPTATION_NOT_FOUND",
                "message": "Adaptation not found",
            },
        ) from None

@router.get("/learning/adaptations/{adaptation_id}/events")
async def list_adaptation_events(
    adaptation_id: str,
    user: dict = Depends(get_current_user),
) -> list[dict]:
    try:
        return list(
            get_app_state().learning.list_adaptation_events(
                user["id"], adaptation_id
            )
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "ADAPTATION_NOT_FOUND", "message": "Adaptation not found"},
        ) from None


@router.get("/learning/adaptations/{adaptation_id}/evaluations")
async def list_adaptation_evaluations(
    adaptation_id: str,
    user: dict = Depends(get_current_user),
) -> list[dict]:
    try:
        return list(
            get_app_state().learning.list_evaluations(user["id"], adaptation_id)
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "ADAPTATION_NOT_FOUND", "message": "Adaptation not found"},
        ) from None


@router.post("/learning/adaptations/{adaptation_id}/evaluations")
async def record_adaptation_evaluation(
    adaptation_id: str,
    request: LearningEvaluationRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    try:
        validate_personal_payload(request.evidence)
        return get_app_state().learning.record_evaluation(
            user["id"],
            adaptation_id,
            outcome=request.outcome,
            metric=request.metric,
            baseline_value=request.baseline_value,
            observed_value=request.observed_value,
            confidence=request.confidence,
            evidence=request.evidence,
        )
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "LEARNING_STATE_CHANGED",
                "message": "The adaptation changed state; refresh and retry",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_LEARNING_EVALUATION",
                "message": "Invalid learning evaluation",
            },
        ) from None
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"code": "ADAPTATION_NOT_FOUND", "message": "Adaptation not found"},
        ) from None
