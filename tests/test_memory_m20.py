import pytest
from fastapi.testclient import TestClient

from backend.app.app_state import get_app_state


def register(client: TestClient, email: str) -> str:
    client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "safe-password-123"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "safe-password-123"},
    )
    return login.json()["access_token"]


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def grant(client: TestClient, token: str) -> None:
    response = client.post(
        "/api/v1/personal/memory/consent",
        headers=headers(token),
        json={"retention_days": 365},
    )
    assert response.status_code == 200


def test_duplicate_and_contradiction_candidates_are_classified(client: TestClient):
    token = register(client, "memory-candidates@example.com")
    grant(client, token)
    created = client.post(
        "/api/v1/personal/memory",
        headers=headers(token),
        json={
            "memory_type": "preference",
            "key": "language",
            "value": "English",
            "source": "owner_statement",
            "confidence": 1.0,
        },
    )
    assert created.status_code == 200

    duplicate = client.post(
        "/api/v1/personal/memory/candidates",
        headers=headers(token),
        json={
            "memory_type": "preference",
            "key": "language",
            "value": "English",
            "source": "conversation",
            "confidence": 0.9,
            "importance": 0.8,
            "provenance": {"origin": "conversation", "conversation_id": "c-1"},
        },
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate_of"] is not None
    assert duplicate.json()["contradiction_of"] is None

    contradiction = client.post(
        "/api/v1/personal/memory/candidates",
        headers=headers(token),
        json={
            "memory_type": "preference",
            "key": "language",
            "value": "French",
            "source": "conversation",
            "confidence": 0.7,
            "importance": 0.8,
        },
    )
    assert contradiction.status_code == 200
    assert contradiction.json()["contradiction_of"] is not None


def test_owner_can_resolve_candidate_and_export_audit(client: TestClient):
    token = register(client, "memory-resolution@example.com")
    grant(client, token)
    proposed = client.post(
        "/api/v1/personal/memory/candidates",
        headers=headers(token),
        json={
            "memory_type": "goal",
            "key": "learn_networking",
            "value": "Complete networking course",
            "source": "owner_statement",
            "confidence": 0.95,
            "importance": 0.9,
            "provenance": {"origin": "owner", "confirmed": True},
        },
    )
    assert proposed.status_code == 200
    candidate_id = proposed.json()["id"]

    resolved = client.post(
        f"/api/v1/personal/memory/candidates/{candidate_id}/resolve",
        headers=headers(token),
        json={"approved": True},
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "approved"

    exported = client.post(
        "/api/v1/personal/memory/export",
        headers=headers(token),
    )
    assert exported.status_code == 200
    assert exported.json()["schema_version"] == 3
    assert exported.json()["change_history"]
    assert any(
        memory["key"] == "learn_networking"
        for memory in exported.json()["memories"]
    )


def test_sync_version_conflict_is_rejected_and_isolated(client: TestClient):
    token_a = register(client, "memory-sync-a@example.com")
    token_b = register(client, "memory-sync-b@example.com")
    grant(client, token_a)
    grant(client, token_b)

    first = client.post(
        "/api/v1/personal/memory/sync",
        headers=headers(token_a),
        json={
            "device_id": "phone-a",
            "stable_identity": "preference-language",
            "base_version": 0,
            "operation": "upsert",
            "payload": {
                "memory_type": "preference",
                "key": "language",
                "value": "English",
                "confidence": 1.0,
            },
        },
    )
    assert first.status_code == 200
    assert first.json()["version"] == 1

    conflict = client.post(
        "/api/v1/personal/memory/sync",
        headers=headers(token_a),
        json={
            "device_id": "desktop-a",
            "stable_identity": "preference-language",
            "base_version": 0,
            "operation": "upsert",
            "payload": {
                "memory_type": "preference",
                "key": "language",
                "value": "French",
                "confidence": 1.0,
            },
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "MEMORY_SYNC_CONFLICT"

    other_sync = client.get(
        "/api/v1/personal/memory/sync",
        headers=headers(token_b),
    )
    assert other_sync.status_code == 200
    assert other_sync.json() == []


def test_agent_candidate_requires_active_agent_for_owner(client: TestClient):
    token = register(client, "memory-agent-boundary@example.com")
    grant(client, token)
    response = client.post(
        "/api/v1/personal/memory/candidates",
        headers=headers(token),
        json={
            "agent_id": "not-owned-agent",
            "memory_type": "context",
            "key": "project_context",
            "value": "Agent-derived context",
            "source": "agent",
            "confidence": 0.8,
            "importance": 0.6,
            "provenance": {"agent_id": "not-owned-agent"},
        },
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "MEMORY_ACCESS_DENIED"


def test_memory_history_is_owner_scoped(client: TestClient):
    token = register(client, "memory-history@example.com")
    grant(client, token)
    created = client.post(
        "/api/v1/personal/memory",
        headers=headers(token),
        json={
            "memory_type": "preference",
            "key": "timezone",
            "value": "UTC",
            "source": "owner_statement",
            "confidence": 1.0,
        },
    )
    assert created.status_code == 200
    history = client.get(
        "/api/v1/personal/memory/history",
        headers=headers(token),
    )
    assert history.status_code == 200
    assert history.json()


def test_account_deletion_erases_memory_candidates_sync_and_audit(client: TestClient):
    token = register(client, "memory-account-delete-m20@example.com")
    grant(client, token)
    candidate = client.post(
        "/api/v1/personal/memory/candidates",
        headers=headers(token),
        json={
            "memory_type": "goal",
            "key": "goal",
            "value": "Temporary goal",
            "source": "owner",
            "confidence": 1.0,
        },
    )
    assert candidate.status_code == 200
    sync = client.post(
        "/api/v1/personal/memory/sync",
        headers=headers(token),
        json={
            "device_id": "phone-delete",
            "stable_identity": "goal-delete",
            "base_version": 0,
            "operation": "upsert",
            "payload": {
                "memory_type": "goal",
                "key": "delete_goal",
                "value": "Delete me",
                "confidence": 1.0,
            },
        },
    )
    assert sync.status_code == 200
    state = get_app_state()
    user_id = state.identity.resolve_token(token)["id"]

    deleted = client.delete("/api/v1/auth/me", headers=headers(token))
    assert deleted.status_code == 200
    connection = state.database.connect()
    assert connection.execute(
        "SELECT COUNT(*) AS count FROM memory_candidates WHERE user_id=?",
        (user_id,),
    ).fetchone()["count"] == 0
    assert connection.execute(
        "SELECT COUNT(*) AS count FROM memory_change_events WHERE user_id=?",
        (user_id,),
    ).fetchone()["count"] == 0
    assert connection.execute(
        "SELECT COUNT(*) AS count FROM memory_sync_changes WHERE user_id=?",
        (user_id,),
    ).fetchone()["count"] == 0
