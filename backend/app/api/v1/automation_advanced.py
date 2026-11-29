from typing import Literal
import sqlite3
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.auth import get_current_user
from backend.app.app_state import get_app_state

router = APIRouter(prefix="/automation", tags=["automation-advanced"])


class GraphWorkflowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    trigger_type: Literal["interval", "once"]
    trigger: dict = Field(max_length=10)
    graph: dict


class AgentProposalRequest(GraphWorkflowRequest):
    planner_label: str = Field(min_length=1, max_length=128)


class CoordinatorProposalRequest(GraphWorkflowRequest):
    model_config = ConfigDict(extra="forbid")
    plan_id: str = Field(min_length=1, max_length=128)


class AgentProposalReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]
    confirmed: bool = False


class TriggerConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_type: Literal["device", "calendar", "memory", "integration"]
    source_id: str = Field(min_length=1, max_length=128)
    scopes: list[str] = Field(min_length=1, max_length=20)
    consent_version: str = Field(min_length=1, max_length=64)
    workflow_id: str | None = Field(default=None, min_length=1, max_length=128)


class TriggerEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent_id: str = Field(min_length=1, max_length=128)
    scope: str = Field(min_length=2, max_length=96)
    source_event_id: str = Field(min_length=20, max_length=128)
    provenance: dict = Field(max_length=20)
    signed_event: dict = Field(max_length=8)


class DeviceEncryptionKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    public_key_b64: str = Field(min_length=44, max_length=64)
    signature_b64: str = Field(min_length=80, max_length=100)


class KeyEnvelopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_device_id: str = Field(min_length=1, max_length=64)
    recipient_device_id: str = Field(min_length=1, max_length=64)
    collection: str = Field(min_length=2, max_length=64)
    epoch: int = Field(ge=1)
    envelope_b64: str = Field(min_length=32, max_length=12000)
    envelope_sha256: str = Field(min_length=64, max_length=64)


class EncryptedSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=64)
    collection: str = Field(min_length=2, max_length=64)
    base_version: int = Field(ge=0)
    encryption_epoch: int = Field(ge=1)
    ciphertext_b64: str = Field(min_length=32, max_length=350000)
    ciphertext_sha256: str = Field(min_length=64, max_length=64)


class KeyRecoveryBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=64)
    kdf_id: Literal["argon2id-v1"]
    salt_b64: str = Field(min_length=16, max_length=64)
    nonce_b64: str = Field(min_length=16, max_length=32)
    ciphertext_b64: str = Field(min_length=32, max_length=350000)
    ciphertext_sha256: str = Field(min_length=64, max_length=64)


class KeyRotationIntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=64)
    from_epoch: int = Field(ge=0)


def _repo():
    return get_app_state().automation_advanced


@router.post("/graphs/workflows", status_code=201)
async def create_graph_workflow(request: GraphWorkflowRequest,
                                user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().create_graph_workflow(
            user["id"], name=request.name, description=request.description,
            trigger_type=request.trigger_type, trigger=request.trigger, graph=request.graph,
        )
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/graphs/workflows/{workflow_id}")
async def get_graph_workflow(workflow_id: str,
                             user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().get_graph(user["id"], workflow_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Typed action graph not found") from None


@router.post("/runs/{run_id}/prepare")
async def prepare_run(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().prepare_run(user["id"], run_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None



@router.post("/runs/{run_id}/steps/{node_id}/authorization-request", status_code=201)
async def create_step_authorization_request(
    run_id: str, node_id: str, user: dict = Depends(get_current_user)
) -> dict:
    """Create a normal tool-gateway request for one step; never dispatch it."""
    from backend.app.api.v1.tools import _get_tool_gateway, tool_registry

    try:
        steps = _repo().get_run_steps(user["id"], run_id)
        step = next((item for item in steps["items"] if item["node_id"] == node_id), None)
        if step is None:
            raise LookupError("Automation step not found")
        if step["tool_request_id"]:
            request = get_app_state().tool_requests.get(
                user["id"], step["tool_request_id"]
            )
            refreshed = _repo().refresh_run_progress(
                user["id"], run_id, get_app_state().tool_requests
            )
            refreshed_step = next(
                item for item in refreshed["items"] if item["node_id"] == node_id
            )
            return {
                "run_id": run_id, "node_id": node_id,
                "tool_request_id": request["id"],
                "tool_status": request["status"], "reused": True,
                "step_status": refreshed_step["status"],
                "dispatch_started": False,
            }
        if step["status"] not in {"awaiting_authorization", "ready"}:
            raise PermissionError("Step is not eligible for a new authorization request")
        status_by_node = {item["node_id"]: item["status"] for item in steps["items"]}
        if any(status_by_node.get(dependency) != "completed"
               for dependency in (step["dependencies"] or [])):
            raise PermissionError("All dependent steps must be definitively completed first")
        contract = tool_registry.get(step["tool_id"])
        if contract is None:
            raise LookupError("Tool is not registered in the application gateway")
        proposal = _get_tool_gateway().propose(
            user["id"], tool_id=step["tool_id"], arguments=step["arguments"]
        )
        bound = _repo().bind_step_tool_request(
            user["id"], run_id, node_id, proposal["id"]
        )
        bound = _repo().refresh_run_progress(
            user["id"], run_id, get_app_state().tool_requests
        )
        return {
            "run_id": run_id, "node_id": node_id,
            "tool_request_id": proposal["id"],
            "tool_status": proposal["status"],
            "step_status": next(
                item["status"] for item in bound["items"] if item["node_id"] == node_id
            ),
            "authorization_policy": (
                "read_only" if contract.risk.value == "read_only" else "passkey"
            ),
            "dispatch_started": False,
            "note": "This request uses the existing tool gateway. It is not workflow execution approval.",
        }
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/runs/{run_id}/steps/{node_id}/execute")
async def execute_read_only_workflow_step(
    run_id: str, node_id: str, user: dict = Depends(get_current_user),
) -> dict:
    """Explicitly execute an already-authorized read-only workflow step.

    State-changing tools remain blocked until the normal gateway grows its
    complete human/passkey execution lifecycle. This endpoint never dispatches
    an unapproved request or bypasses the existing gateway.
    """
    from backend.app.api.v1.tools import _get_tool_gateway, tool_registry
    from backend.app.tools import ToolRisk

    state = get_app_state()
    try:
        steps = _repo().get_run_steps(user["id"], run_id)
        if steps["run_status"] != "accepted":
            raise PermissionError("Workflow run is not accepted")
        step = next((item for item in steps["items"] if item["node_id"] == node_id), None)
        if step is None:
            raise LookupError("Workflow step not found")
        if step["status"] != "ready" or not step["tool_request_id"]:
            raise PermissionError("Workflow step is not ready for execution")
        states = {item["node_id"]: item["status"] for item in steps["items"]}
        if any(states.get(dep) != "completed" for dep in (step["dependencies"] or [])):
            raise PermissionError("Workflow step dependencies are not complete")
        request = state.tool_requests.get(user["id"], step["tool_request_id"])
        contract = tool_registry.get(request["tool_id"])
        if contract is None:
            raise LookupError("Registered tool not found")
        if contract.risk != ToolRisk.READ_ONLY:
            raise PermissionError(
                "Only read-only steps can execute here; state-changing execution remains disabled"
            )
        worker_id = f"workflow-api-{uuid.uuid4().hex}"
        lease = _repo().acquire_step_execution_lease(
            user["id"], run_id, node_id, worker_id,
            lease_seconds=60,
        )
        if not lease["acquired"]:
            raise PermissionError("Workflow step is already leased by another execution worker")
        fencing_token = lease["fencing_token"]
        attempt = _repo().begin_workflow_execution_attempt(
            user["id"], run_id, node_id, step["tool_request_id"],
            worker_id, fencing_token,
        )
        try:
            _repo().renew_step_execution_lease(
                user["id"], run_id, node_id, worker_id, fencing_token,
                lease_seconds=60,
            )
            execution_fence = {
                "run_id": run_id,
                "node_id": node_id,
                "worker_id": worker_id,
                "fencing_token": fencing_token,
            }
            try:
                result = _get_tool_gateway().execute(
                    {"id": request["id"], "user_id": user["id"]},
                    user_id=user["id"],
                    execution_fence={
                        "run_id": execution_fence["run_id"],
                        "node_id": execution_fence["node_id"],
                        "worker_id": execution_fence["worker_id"],
                        "fencing_token": execution_fence["fencing_token"],
                    },
                )
            except (LookupError, PermissionError, ValueError):
                current = state.tool_requests.get(user["id"], step["tool_request_id"])
                outcome = "failed" if current["status"] == "failed" else "outcome_unknown"
                _repo().fail_workflow_execution_attempt(
                    user["id"], run_id, node_id, attempt["id"],
                    worker_id, fencing_token, outcome=outcome,
                    error_code="workflow_gateway_execution_failed",
                )
                raise
            _repo().renew_step_execution_lease(
                user["id"], run_id, node_id, worker_id, fencing_token,
                lease_seconds=60,
            )
            _repo().complete_workflow_execution_attempt(
                user["id"], run_id, node_id, attempt["id"],
                worker_id, fencing_token,
                tool_requests=state.tool_requests,
            )
            refreshed = _repo().refresh_run_progress(user["id"], run_id, state.tool_requests)
        finally:
            try:
                _repo().release_step_execution_lease(
                    user["id"], run_id, node_id, worker_id, fencing_token,
                )
            except PermissionError:
                # The lease may have expired or been reclaimed. It must not
                # permit stale completion reporting; the ledger/recovery worker
                # remains authoritative.
                pass
        return {
            "run_id": run_id,
            "node_id": node_id,
            "status": "completed",
            "result": result,
            "steps": refreshed["items"],
        }
    except LookupError:
        raise HTTPException(status_code=404, detail="Workflow step or tool request not found") from None
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/runs/{run_id}/refresh")
async def refresh_run_progress(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    """Reconcile workflow step states from the existing tool execution ledger."""
    state = get_app_state()
    try:
        return _repo().refresh_run_progress(user["id"], run_id, state.tool_requests)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation run not found") from None


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().cancel_run(user["id"], run_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation run not found") from None
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/runs/{run_id}/steps")
async def get_run_steps(run_id: str, user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().get_run_steps(user["id"], run_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Automation run not found") from None


@router.post("/agent-proposals", status_code=201)
async def create_agent_proposal(request: AgentProposalRequest,
                                user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().create_agent_proposal(
            user["id"], name=request.name, description=request.description,
            trigger_type=request.trigger_type, trigger=request.trigger,
            graph=request.graph, planner_label=request.planner_label,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/agent-proposals/from-coordination/{plan_id}", status_code=201)
async def create_coordinator_agent_proposal(
    plan_id: str, request: CoordinatorProposalRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    """Create a proposal from an existing owner-scoped coordinator plan."""
    try:
        return _repo().create_coordinator_proposal(
            user["id"], get_app_state().multi_agent_coordinator,
            plan_id=plan_id, name=request.name, description=request.description,
            trigger_type=request.trigger_type, trigger=request.trigger,
            graph=request.graph,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Coordinator plan not found") from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/agent-proposals")
async def list_agent_proposals(
    status: Literal["pending_owner_review", "approved", "rejected"] | None = None,
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> dict:
    return _repo().list_agent_proposals(user["id"], status=status, limit=limit)


@router.get("/agent-proposals/{proposal_id}")
async def get_agent_proposal(proposal_id: str,
                             user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().get_agent_proposal(user["id"], proposal_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Agent workflow proposal not found") from None


@router.post("/agent-proposals/{proposal_id}/review")
async def review_agent_proposal(proposal_id: str, request: AgentProposalReviewRequest,
                               user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().review_agent_proposal(
            user["id"], proposal_id, decision=request.decision, confirmed=request.confirmed,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Agent workflow proposal not found") from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/trigger-consents")
async def list_trigger_consents(
    status: Literal["active", "revoked"] | None = None,
    limit: int = Query(default=100, ge=1, le=100),
    user: dict = Depends(get_current_user),
) -> dict:
    return _repo().list_trigger_consents(user["id"], status=status, limit=limit)


@router.post("/trigger-consents", status_code=201)
async def grant_trigger_consent(request: TriggerConsentRequest,
                                user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().grant_trigger_consent(
            user["id"], source_type=request.source_type, source_id=request.source_id,
            scopes=request.scopes, consent_version=request.consent_version,
            workflow_id=request.workflow_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/trigger-consents/{consent_id}/revoke")
async def revoke_trigger_consent(consent_id: str,
                                 user: dict = Depends(get_current_user)) -> dict:
    try:
        return _repo().revoke_trigger_consent(user["id"], consent_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Trigger consent not found") from None


@router.post("/trigger-events", status_code=201)
async def ingest_device_trigger_event(
    request: TriggerEventRequest, user: dict = Depends(get_current_user)
) -> dict:
    """Accept only an event signed by the active device bound to its consent."""
    try:
        return _repo().record_verified_trigger_event(
            user["id"], request.consent_id, scope=request.scope,
            source_event_id=request.source_event_id,
            provenance=request.provenance, signed_event=request.signed_event,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Trigger consent not found") from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409, detail="Trigger event was already received"
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None



@router.post("/sync/encryption-key")
async def register_sync_encryption_key(request: DeviceEncryptionKeyRequest,
                                       user: dict = Depends(get_current_user)) -> dict:
    device_id = user.get("device_id")
    if not device_id:
        raise HTTPException(status_code=403, detail="A device-bound session is required")
    try:
        return _repo().register_device_encryption_key(
            user["id"], device_id=device_id,
            public_key_b64=request.public_key_b64,
            signature_b64=request.signature_b64,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/sync/encryption-keys")
async def list_sync_encryption_keys(user: dict = Depends(get_current_user)) -> dict:
    return _repo().list_device_encryption_keys(user["id"])


@router.put("/sync/key-envelope")
async def store_sync_key_envelope(request: KeyEnvelopeRequest,
                                  user: dict = Depends(get_current_user)) -> dict:
    if user.get("device_id") != request.sender_device_id:
        raise HTTPException(status_code=403, detail="A matching device-bound session is required")
    try:
        return _repo().put_key_envelope(
            user["id"], sender_device_id=request.sender_device_id,
            recipient_device_id=request.recipient_device_id,
            collection=request.collection, epoch=request.epoch,
            envelope_b64=request.envelope_b64,
            envelope_sha256=request.envelope_sha256,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/sync/key-envelopes/{device_id}/{collection}")
async def read_sync_key_envelopes(device_id: str, collection: str,
                                 after_epoch: int = 0,
                                 user: dict = Depends(get_current_user)) -> dict:
    if user.get("device_id") != device_id:
        raise HTTPException(status_code=403, detail="A matching device-bound session is required")
    try:
        return _repo().get_key_envelopes(
            user["id"], device_id=device_id, collection=collection,
            after_epoch=after_epoch,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/sync/key-rotation/{collection}", status_code=201)
async def create_key_rotation_intent(
    collection: str, request: KeyRotationIntentRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    if user.get("device_id") != request.device_id:
        raise HTTPException(status_code=403, detail="A matching device-bound session is required")
    try:
        return _repo().create_key_rotation_intent(
            user["id"], device_id=request.device_id,
            collection=collection, from_epoch=request.from_epoch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="A rotation is already in progress") from None


@router.get("/sync/key-rotation/{collection}")
async def get_key_rotation_intent(
    collection: str, user: dict = Depends(get_current_user),
) -> dict:
    try:
        return _repo().get_key_rotation_intent(user["id"], collection=collection)
    except LookupError:
        raise HTTPException(status_code=404, detail="Key rotation intent not found") from None


@router.put("/sync/recovery-backup", status_code=201)
async def store_key_recovery_backup(
    request: KeyRecoveryBackupRequest, user: dict = Depends(get_current_user),
) -> dict:
    if user.get("device_id") != request.device_id:
        raise HTTPException(status_code=403, detail="A matching device-bound session is required")
    try:
        return _repo().store_key_recovery_backup(
            user["id"], device_id=request.device_id, kdf_id=request.kdf_id,
            salt_b64=request.salt_b64, nonce_b64=request.nonce_b64,
            ciphertext_b64=request.ciphertext_b64,
            ciphertext_sha256=request.ciphertext_sha256,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


@router.get("/sync/recovery-backups")
async def list_key_recovery_backups(user: dict = Depends(get_current_user)) -> dict:
    return _repo().list_key_recovery_backups(user["id"])


@router.get("/sync/recovery-backups/{backup_version}")
async def get_key_recovery_backup(
    backup_version: int, user: dict = Depends(get_current_user),
) -> dict:
    try:
        return _repo().get_key_recovery_backup(user["id"], backup_version=backup_version)
    except LookupError:
        raise HTTPException(status_code=404, detail="Recovery backup not found") from None


@router.get("/sync/key-rotation/{collection}/{epoch}")
async def automation_key_rotation_status(
    collection: str, epoch: int, user: dict = Depends(get_current_user),
) -> dict:
    try:
        return _repo().key_rotation_status(
            user["id"], collection=collection, epoch=epoch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.put("/sync")
async def sync_encrypted_automation_state(request: EncryptedSyncRequest,
                                          user: dict = Depends(get_current_user)) -> dict:
    # A bearer session is not sufficient to impersonate another enrolled device.
    if user.get("device_id") != request.device_id:
        raise HTTPException(status_code=403, detail="A device-bound session is required")
    try:
        return _repo().sync_encrypted_state(
            user["id"], device_id=request.device_id, collection=request.collection,
            base_version=request.base_version, encryption_epoch=request.encryption_epoch,
            ciphertext_b64=request.ciphertext_b64,
            ciphertext_sha256=request.ciphertext_sha256,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/sync/{device_id}/{collection}")
async def read_encrypted_automation_state(device_id: str, collection: str,
                                          user: dict = Depends(get_current_user)) -> dict:
    if user.get("device_id") != device_id:
        raise HTTPException(status_code=403, detail="A device-bound session is required")
    try:
        return _repo().read_encrypted_state(
            user["id"], device_id=device_id, collection=collection,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
