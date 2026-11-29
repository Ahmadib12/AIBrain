import pytest
from datetime import datetime, timedelta, timezone

from backend.app.app_state import get_app_state


def test_interval_automation_requires_explicit_activation_and_review(client, auth_headers):
    created = client.post(
        "/api/v1/automation/workflows",
        headers=auth_headers,
        json={
            "name": "Morning preparation",
            "description": "Prepare a daily checklist",
            "trigger_type": "interval",
            "trigger": {"interval_seconds": 3600},
            "steps": ["Prepare a checklist", "Show it to me for review"],
        },
    )
    assert created.status_code == 201
    workflow = created.json()
    assert workflow["status"] == "draft"

    denied = client.post(
        f"/api/v1/automation/workflows/{workflow['id']}/activate",
        headers=auth_headers,
        json={"confirmed": False},
    )
    assert denied.status_code == 403

    activated = client.post(
        f"/api/v1/automation/workflows/{workflow['id']}/activate",
        headers=auth_headers,
        json={"confirmed": True},
    )
    assert activated.status_code == 200
    due = datetime.fromisoformat(activated.json()["next_run_at"]) + timedelta(seconds=1)
    assert get_app_state().automations.enqueue_due(now=due) == 1
    # Repeated scheduler scans must not duplicate the same scheduled occurrence.
    assert get_app_state().automations.enqueue_due(now=due) == 0

    pending = client.get(
        "/api/v1/automation/runs?status=pending_review",
        headers=auth_headers,
    )
    assert pending.status_code == 200
    run = pending.json()["items"][0]
    assert run["status"] == "pending_review"
    assert run["steps"] == workflow["steps"]

    accepted = client.post(
        f"/api/v1/automation/runs/{run['id']}/review",
        headers=auth_headers,
        json={"decision": "accept", "reason": "I reviewed this occurrence"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"

    # Acceptance is a review decision only; no workflow action is dispatched.
    events = client.get(
        f"/api/v1/automation/workflows/{workflow['id']}/events",
        headers=auth_headers,
    )
    assert events.status_code == 200
    assert all(event["event_type"] != "run.executed" for event in events.json()["items"])


def test_one_time_automation_is_paused_after_single_proposal(client, auth_headers):
    run_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    created = client.post(
        "/api/v1/automation/workflows",
        headers=auth_headers,
        json={
            "name": "One-time reminder",
            "trigger_type": "once",
            "trigger": {"run_at": run_at},
            "steps": ["Remind me to review the project"],
        },
    )
    assert created.status_code == 201
    workflow = client.post(
        f"/api/v1/automation/workflows/{created.json()['id']}/activate",
        headers=auth_headers,
        json={"confirmed": True},
    )
    assert workflow.status_code == 200
    due = datetime.fromisoformat(run_at) + timedelta(seconds=1)
    assert get_app_state().automations.enqueue_due(now=due) == 1
    refreshed = client.get(
        f"/api/v1/automation/workflows/{created.json()['id']}",
        headers=auth_headers,
    )
    assert refreshed.json()["status"] == "paused"
    assert refreshed.json()["next_run_at"] is None


def test_automation_rejects_unbounded_or_unknown_workflow_fields(client, auth_headers):
    invalid = client.post(
        "/api/v1/automation/workflows",
        headers=auth_headers,
        json={
            "name": "Unsafe workflow",
            "trigger_type": "interval",
            "trigger": {"interval_seconds": 1, "execute": True},
            "steps": ["Do something"],
            "auto_execute": True,
        },
    )
    assert invalid.status_code == 422



def test_account_erasure_removes_automation_runs_and_trigger_links(client, auth_headers):
    from backend.app.app_state import get_app_state

    state = get_app_state()
    created = client.post(
        "/api/v1/automation/workflows",
        headers=auth_headers,
        json={
            "name": "Erasure fixture",
            "trigger_type": "interval",
            "trigger": {"interval_seconds": 3600},
            "steps": ["Review the account data"],
        },
    )
    assert created.status_code == 201
    workflow_id = created.json()["id"]
    activated = client.post(
        f"/api/v1/automation/workflows/{workflow_id}/activate",
        headers=auth_headers,
        json={"confirmed": True},
    )
    assert activated.status_code == 200
    due = datetime.fromisoformat(activated.json()["next_run_at"]) + timedelta(seconds=1)
    assert state.automations.enqueue_due(now=due) == 1

    owner_id = state.identity.resolve_token(auth_headers["Authorization"].removeprefix("Bearer "))["id"]
    connection = state.database.connect()
    # Insert a representative accepted event and immutable event-to-run link
    # so the account-erasure path must explicitly remove the association too.
    consent_id = "test-erasure-consent"
    event_id = "test-erasure-event"
    run_id = connection.execute(
        "SELECT id FROM automation_runs WHERE user_id=? AND workflow_id=?",
        (owner_id, workflow_id),
    ).fetchone()["id"]
    now = datetime.now(timezone.utc).isoformat()
    with state.database.transaction(immediate=True):
        connection.execute(
            """INSERT INTO automation_trigger_consents
               (id,user_id,source_type,source_id,scopes_json,consent_version,status,
                consented_at,revoked_at,workflow_id)
               VALUES (?,?, 'device', ?, '["device.event"]', '1', 'active', ?, NULL, ?)""",
            (consent_id, owner_id, "test-device", now, workflow_id),
        )
        connection.execute(
            """INSERT INTO automation_trigger_events
               (id,user_id,consent_id,scope,source_event_id,provenance_json,status,created_at)
               VALUES (?,?,?,'device.event',?,'{}','accepted',?)""",
            (event_id, owner_id, consent_id, "test-source-event-123456", now),
        )
        connection.execute(
            """INSERT INTO automation_trigger_run_links
               (id,user_id,trigger_event_id,workflow_id,run_id,created_at)
               VALUES (?,?,?,?,?,?)""",
            ("test-erasure-link", owner_id, event_id, workflow_id, run_id, now),
        )

    state.identity.delete_user(owner_id)
    for table in (
        "automation_trigger_run_links",
        "automation_trigger_events",
        "automation_trigger_consents",
        "automation_runs",
        "automation_workflows",
    ):
        remaining = connection.execute(
            f"SELECT COUNT(*) FROM {table} WHERE user_id=?",
            (owner_id,),
        ).fetchone()[0]
        assert remaining == 0, table



def test_agent_proposal_approval_is_atomic_and_idempotent(client, auth_headers):
    proposal = client.post(
        "/api/v1/automation/agent-proposals",
        headers=auth_headers,
        json={
            "name": "Owner-reviewed proposal",
            "description": "A draft created only after explicit review",
            "trigger_type": "interval",
            "trigger": {"interval_seconds": 3600},
            "planner_label": "test-planner",
            "graph": {
                "version": 1,
                "nodes": [{
                    "id": "review",
                    "tool_id": "echo",
                    "arguments": {"message": "prepare a review"},
                    "depends_on": [],
                }],
            },
        },
    )
    assert proposal.status_code == 201
    proposal_id = proposal.json()["id"]

    approved = client.post(
        f"/api/v1/automation/agent-proposals/{proposal_id}/review",
        headers=auth_headers,
        json={"decision": "approve", "confirmed": True},
    )
    assert approved.status_code == 200
    result = approved.json()
    assert result["proposal"]["status"] == "approved"
    assert result["proposal"]["workflow_id"] == result["workflow"]["id"]
    assert result["workflow"]["status"] == "draft"

    repeated = client.post(
        f"/api/v1/automation/agent-proposals/{proposal_id}/review",
        headers=auth_headers,
        json={"decision": "approve", "confirmed": True},
    )
    assert repeated.status_code == 200
    assert repeated.json()["workflow"]["id"] == result["workflow"]["id"]

    owner_id = get_app_state().identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    count = get_app_state().database.connect().execute(
        "SELECT COUNT(*) FROM automation_workflows WHERE user_id=?",
        (owner_id,),
    ).fetchone()[0]
    assert count == 1


def test_agent_proposal_rejection_creates_no_workflow(client, auth_headers):
    proposal = client.post(
        "/api/v1/automation/agent-proposals",
        headers=auth_headers,
        json={
            "name": "Rejected proposal",
            "trigger_type": "interval",
            "trigger": {"interval_seconds": 3600},
            "planner_label": "test-planner",
            "graph": {
                "version": 1,
                "nodes": [{
                    "id": "review",
                    "tool_id": "echo",
                    "arguments": {"message": "do not execute"},
                    "depends_on": [],
                }],
            },
        },
    )
    assert proposal.status_code == 201
    proposal_id = proposal.json()["id"]
    rejected = client.post(
        f"/api/v1/automation/agent-proposals/{proposal_id}/review",
        headers=auth_headers,
        json={"decision": "reject", "confirmed": False},
    )
    assert rejected.status_code == 200
    assert rejected.json()["proposal"]["status"] == "rejected"
    assert rejected.json()["proposal"]["workflow_id"] is None
    assert rejected.json()["workflow"] is None



def test_workflow_execution_lease_fencing_rejects_stale_worker(client, auth_headers):
    from backend.app.app_state import get_app_state

    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Lease fencing fixture",
        description="A workflow used to exercise lease ownership",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={
            "version": 1,
            "nodes": [{
                "id": "lease-step",
                "tool_id": "echo",
                "arguments": {"message": "lease fixture"},
                "depends_on": [],
            }],
        },
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    assert state.automations.enqueue_due(now=due) == 1
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])

    # Fixture the authoritative gateway projection as approved/ready. This test
    # exercises lease fencing only; it does not dispatch or execute a tool.
    with state.database.transaction(immediate=True):
        state.database.connect().execute(
            """UPDATE automation_run_steps
               SET status='ready',tool_request_id='approved-fixture-request'
               WHERE user_id=? AND run_id=? AND node_id='lease-step'""",
            (owner_id, run["id"]),
        )

    start = datetime.now(timezone.utc)
    first = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "lease-step", "worker-a",
        lease_seconds=30, now=start,
    )
    assert first["acquired"] is True
    assert first["fencing_token"] == 1

    busy = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "lease-step", "worker-b",
        lease_seconds=30, now=start + timedelta(seconds=1),
    )
    assert busy["acquired"] is False

    reclaimed = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "lease-step", "worker-b",
        lease_seconds=30, now=start + timedelta(seconds=31),
    )
    assert reclaimed["acquired"] is True
    assert reclaimed["fencing_token"] == 2

    with pytest.raises(PermissionError):
        state.automation_advanced.renew_step_execution_lease(
            owner_id, run["id"], "lease-step", "worker-a", 1,
            now=start + timedelta(seconds=32),
        )
    with pytest.raises(PermissionError):
        state.automation_advanced.release_step_execution_lease(
            owner_id, run["id"], "lease-step", "worker-a", 1,
            now=start + timedelta(seconds=32),
        )

    renewed = state.automation_advanced.renew_step_execution_lease(
        owner_id, run["id"], "lease-step", "worker-b", 2,
        now=start + timedelta(seconds=32),
    )
    assert renewed["renewed"] is True
    released = state.automation_advanced.release_step_execution_lease(
        owner_id, run["id"], "lease-step", "worker-b", 2,
        now=start + timedelta(seconds=33),
    )
    assert released["released"] is True


def test_explicit_read_only_workflow_execution_uses_and_releases_lease(client, auth_headers):
    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Fenced read-only execution",
        description="Executes only through the owner action and gateway",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={
            "version": 1,
            "nodes": [{
                "id": "echo-step",
                "tool_id": "echo",
                "arguments": {"text": "bounded workflow result"},
                "depends_on": [],
            }],
        },
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    assert state.automations.enqueue_due(now=due) == 1
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])

    authorized = client.post(
        f"/api/v1/automation/runs/{run['id']}/steps/echo-step/authorization-request",
        headers=auth_headers,
    )
    assert authorized.status_code == 201

    executed = client.post(
        f"/api/v1/automation/runs/{run['id']}/steps/echo-step/execute",
        headers=auth_headers,
    )
    assert executed.status_code == 200
    assert executed.json()["status"] == "completed"
    assert executed.json()["result"]["result"]["text"] == "bounded workflow result"

    lease = state.database.connect().execute(
        """SELECT worker_id,fencing_token,lease_until
           FROM automation_step_execution_leases
           WHERE user_id=? AND run_id=? AND node_id='echo-step'""",
        (owner_id, run["id"]),
    ).fetchone()
    assert lease["worker_id"] is None
    assert lease["lease_until"] is None


def test_workflow_cancellation_is_serialized_against_active_execution_lease(client, auth_headers):
    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Lease cancellation race",
        description="Cancellation must not conceal an actively leased step",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={
            "version": 1,
            "nodes": [{
                "id": "cancel-step",
                "tool_id": "echo",
                "arguments": {"text": "lease protected"},
                "depends_on": [],
            }],
        },
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    assert state.automations.enqueue_due(now=due) == 1
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])
    with state.database.transaction(immediate=True):
        state.database.connect().execute(
            """UPDATE automation_run_steps
               SET status='ready',tool_request_id='approved-cancel-fixture'
               WHERE user_id=? AND run_id=? AND node_id='cancel-step'""",
            (owner_id, run["id"]),
        )

    now = datetime.now(timezone.utc)
    lease = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "cancel-step", "cancel-race-worker",
        lease_seconds=60, now=now,
    )
    assert lease["acquired"] is True

    with pytest.raises(PermissionError, match="execution lease is active"):
        state.automation_advanced.cancel_run(owner_id, run["id"])

    state.automation_advanced.release_step_execution_lease(
        owner_id, run["id"], "cancel-step", "cancel-race-worker",
        lease["fencing_token"],
    )
    cancelled = state.automation_advanced.cancel_run(owner_id, run["id"])
    assert cancelled["run_status"] == "cancelled"
    assert cancelled["items"][0]["status"] == "cancelled"


def test_expired_workflow_execution_lease_is_reclaimed_without_dispatch(client, auth_headers):
    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Expired lease recovery",
        description="Expired execution leases are cleared safely",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={
            "version": 1,
            "nodes": [{
                "id": "recovery-step",
                "tool_id": "echo",
                "arguments": {"text": "not automatically dispatched"},
            }],
        },
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    assert state.automations.enqueue_due(now=due) == 1
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])
    with state.database.transaction(immediate=True):
        state.database.connect().execute(
            """UPDATE automation_run_steps SET status='ready'
               WHERE user_id=? AND run_id=? AND node_id='recovery-step'""",
            (owner_id, run["id"]),
        )

    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    lease = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "recovery-step", "crashed-worker",
        lease_seconds=30, now=start,
    )
    assert lease["acquired"] is True

    reclaimed = state.automation_advanced.reconcile_expired_step_execution_leases(
        limit=100,
        now=start + timedelta(seconds=31),
    )
    assert reclaimed == 1
    row = state.database.connect().execute(
        """SELECT worker_id,lease_until
           FROM automation_step_execution_leases
           WHERE user_id=? AND run_id=? AND node_id='recovery-step'""",
        (owner_id, run["id"]),
    ).fetchone()
    assert row["worker_id"] is None
    assert row["lease_until"] is None

def test_workflow_tool_claim_rejects_reclaimed_fencing_generation(
    client, auth_headers, monkeypatch
):
    from backend.app.app_state import get_app_state
    from backend.app.tools.runtime import ToolExecutionGateway

    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Fenced workflow claim",
        description="A stale lease generation must not claim a tool request",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={
            "version": 1,
            "nodes": [{
                "id": "fenced-claim",
                "tool_id": "echo",
                "arguments": {"text": "must not execute under stale fencing"},
                "depends_on": [],
            }],
        },
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    assert state.automations.enqueue_due(now=due) == 1
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])

    authorized = client.post(
        f"/api/v1/automation/runs/{run['id']}/steps/fenced-claim/authorization-request",
        headers=auth_headers,
    )
    assert authorized.status_code == 201
    request_id = authorized.json()["tool_request_id"]

    original_execute = ToolExecutionGateway.execute

    def reclaim_before_claim(gateway, proposal, *, user_id=None, execution_fence=None):
        assert execution_fence is not None
        with state.database.transaction(immediate=True):
            state.database.connect().execute(
                """UPDATE automation_step_execution_leases
                   SET fencing_token=fencing_token+1
                   WHERE user_id=? AND run_id=? AND node_id='fenced-claim'""",
                (owner_id, run["id"]),
            )
        return original_execute(
            gateway, proposal, user_id=user_id, execution_fence=execution_fence
        )

    monkeypatch.setattr(ToolExecutionGateway, "execute", reclaim_before_claim)
    response = client.post(
        f"/api/v1/automation/runs/{run['id']}/steps/fenced-claim/execute",
        headers=auth_headers,
    )
    assert response.status_code == 409
    assert state.tool_requests.get(owner_id, request_id)["status"] == "approved"
    attempt_count = state.database.connect().execute(
        "SELECT COUNT(*) FROM tool_execution_attempts WHERE request_id=?",
        (request_id,),
    ).fetchone()[0]
    assert attempt_count == 0


def test_workflow_attempt_survives_worker_termination_as_outcome_unknown(client, auth_headers):
    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Crash recovery fixture",
        description="Worker termination cannot be treated as failed",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={"version": 1, "nodes": [{
            "id": "crash-step",
            "tool_id": "echo",
            "arguments": {"text": "may or may not have executed"},
        }]},
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    state.automations.enqueue_due(now=due)
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])
    authorized = client.post(
        f"/api/v1/automation/runs/{run['id']}/steps/crash-step/authorization-request",
        headers=auth_headers,
    )
    assert authorized.status_code == 201
    step = state.automation_advanced.get_run_steps(owner_id, run["id"])["items"][0]
    start = datetime.now(timezone.utc)
    lease = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "crash-step", "crashed-worker",
        lease_seconds=30, now=start,
    )
    attempt = state.automation_advanced.begin_workflow_execution_attempt(
        owner_id, run["id"], "crash-step", step["tool_request_id"],
        "crashed-worker", lease["fencing_token"], now=start,
    )
    duplicate = state.automation_advanced.begin_workflow_execution_attempt(
        owner_id, run["id"], "crash-step", step["tool_request_id"],
        "crashed-worker", lease["fencing_token"], now=start,
    )
    assert duplicate["id"] == attempt["id"]
    recovered = state.automation_advanced.reconcile_workflow_execution_attempts(
        state.tool_requests,
        limit=100,
        now=start + timedelta(seconds=31),
    )
    assert recovered == 1
    persisted = state.database.connect().execute(
        "SELECT status,error_code FROM automation_execution_attempts WHERE id=?",
        (attempt["id"],),
    ).fetchone()
    assert persisted["status"] == "outcome_unknown"
    assert persisted["error_code"] == "recovery_outcome_unknown"


def test_workflow_attempt_rejects_stale_fencing_and_duplicate_recovery(client, auth_headers):
    state = get_app_state()
    owner_id = state.identity.resolve_token(
        auth_headers["Authorization"].removeprefix("Bearer ")
    )["id"]
    created = state.automation_advanced.create_graph_workflow(
        owner_id,
        name="Stale attempt fixture",
        description="Stale fencing cannot complete a workflow attempt",
        trigger_type="interval",
        trigger={"interval_seconds": 3600},
        graph={"version": 1, "nodes": [{
            "id": "stale-step",
            "tool_id": "echo",
            "arguments": {"text": "safe result"},
        }]},
    )
    workflow_id = created["workflow"]["id"]
    activated = state.automations.activate(owner_id, workflow_id, confirmed=True)
    due = datetime.fromisoformat(activated["next_run_at"]) + timedelta(seconds=1)
    state.automations.enqueue_due(now=due)
    run = state.automations.list_runs(owner_id)[0]
    state.automations.review_run(owner_id, run["id"], decision="accept")
    state.automation_advanced.prepare_run(owner_id, run["id"])
    authorized = client.post(
        f"/api/v1/automation/runs/{run['id']}/steps/stale-step/authorization-request",
        headers=auth_headers,
    )
    assert authorized.status_code == 201
    step = state.automation_advanced.get_run_steps(owner_id, run["id"])["items"][0]
    start = datetime.now(timezone.utc)
    first = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "stale-step", "worker-a",
        lease_seconds=30, now=start,
    )
    attempt = state.automation_advanced.begin_workflow_execution_attempt(
        owner_id, run["id"], "stale-step", step["tool_request_id"],
        "worker-a", first["fencing_token"], now=start,
    )
    reclaimed = state.automation_advanced.acquire_step_execution_lease(
        owner_id, run["id"], "stale-step", "worker-b",
        lease_seconds=30, now=start + timedelta(seconds=31),
    )
    assert reclaimed["fencing_token"] == first["fencing_token"] + 1
    with pytest.raises(PermissionError, match="stale"):
        state.automation_advanced.complete_workflow_execution_attempt(
            owner_id, run["id"], "stale-step", attempt["id"],
            "worker-a", first["fencing_token"],
            now=start + timedelta(seconds=32),
            tool_requests=state.tool_requests,
        )

