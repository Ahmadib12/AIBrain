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
