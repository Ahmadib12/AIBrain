import pytest
from fastapi.testclient import TestClient

from backend.app.app_state import get_app_state
from backend.app.main import app
from backend.app.persistence.database import Database


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def owner_token(client: TestClient, email: str) -> str:
    registered = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "safe-password-123",
              "display_name": "Worker Registry Owner"},
    )
    assert registered.status_code == 200
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "safe-password-123"},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def owner_id_for(client: TestClient, token: str) -> str:
    response = client.post(
        "/api/v1/agents",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "Worker registry test agent"},
    )
    assert response.status_code == 201
    return response.json()["user_id"]


def register_worker(repository, owner_id: str, **kwargs):
    return repository.register(
        owner_id,
        deployment_id="codespace-dev",
        instance_key=kwargs.pop("instance_key", f"test-instance-{owner_id}"),
        display_name="Test worker",
        **kwargs,
    )


def test_worker_registration_returns_secret_once_and_is_owner_scoped(client):
    token = owner_token(client, "worker-registry-owner@example.com")
    owner_id = owner_id_for(client, token)
    other_token = owner_token(client, "worker-registry-other@example.com")
    other_owner_id = owner_id_for(client, other_token)
    repository = get_app_state().agent_workers

    registered = register_worker(repository, owner_id, labels=["linux", "cpu"])
    secret = registered["credential"]
    worker_id = registered["id"]

    assert registered["registration_generation"] == 1
    assert registered["state"] == "starting"
    assert registered["labels"] == ["linux", "cpu"]
    assert "token_hash" not in registered
    assert "credential" not in repository.get(owner_id, worker_id)
    assert repository.list(owner_id)[0]["id"] == worker_id
    assert repository.list(other_owner_id) == []
    with pytest.raises(LookupError):
        repository.get(other_owner_id, worker_id)

    assert secret
    assert repository.list_events(owner_id, worker_id)[0]["event_type"] == "registered"


def test_worker_heartbeat_requires_secret_generation_and_increasing_sequence(client):
    token = owner_token(client, "worker-heartbeat-owner@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    worker = register_worker(repository, owner_id)
    secret = worker["credential"]

    heartbeat = repository.heartbeat(
        worker["id"], credential=secret, generation=1, sequence=1,
    )
    assert heartbeat["last_heartbeat_at"] is not None
    heartbeat_rows = get_app_state().database.connect().execute(
        "SELECT COUNT(*) AS count FROM agent_worker_heartbeat_events WHERE worker_id = ?",
        (worker["id"],),
    ).fetchone()["count"]
    assert heartbeat_rows == 1

    with pytest.raises(PermissionError, match="invalid"):
        repository.heartbeat(
            worker["id"], credential="incorrect-secret", generation=1, sequence=2,
        )
    with pytest.raises(PermissionError, match="Replayed"):
        repository.heartbeat(
            worker["id"], credential=secret, generation=1, sequence=1,
        )
    with pytest.raises(ValueError, match="positive integer"):
        repository.heartbeat(
            worker["id"], credential=secret, generation=1, sequence=0,
        )
    with pytest.raises(PermissionError, match="Stale"):
        repository.heartbeat(
            worker["id"], credential=secret, generation=2, sequence=2,
        )


def test_worker_credential_rotation_fences_old_generation(client):
    token = owner_token(client, "worker-rotation-owner@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    first = register_worker(repository, owner_id)

    rotated = repository.rotate_credential(owner_id, first["id"])
    assert rotated["registration_generation"] == 2
    assert rotated["credential"] != first["credential"]

    with pytest.raises(PermissionError, match="Stale"):
        repository.heartbeat(
            first["id"], credential=first["credential"], generation=1, sequence=1,
        )
    accepted = repository.heartbeat(
        first["id"], credential=rotated["credential"], generation=2, sequence=1,
    )
    assert accepted["registration_generation"] == 2
    assert {event["event_type"] for event in repository.list_events(owner_id, first["id"])} == {
        "registered", "credential_rotated", "state_changed",
    }


def test_worker_revocation_and_terminal_states_reject_heartbeat(client):
    token = owner_token(client, "worker-revoke-owner@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    worker = register_worker(repository, owner_id)

    healthy = repository.transition(owner_id, worker["id"], target_state="healthy")
    assert healthy["state"] == "healthy"
    degraded = repository.transition(owner_id, worker["id"], target_state="degraded")
    assert degraded["state"] == "degraded"

    revoked = repository.revoke(owner_id, worker["id"], reason="Owner revoked")
    assert revoked["state"] == "stopped"
    assert revoked["revoked_at"] is not None
    with pytest.raises(PermissionError, match="revoked or stopped"):
        repository.heartbeat(
            worker["id"], credential=worker["credential"], generation=1, sequence=1,
        )
    with pytest.raises(ValueError, match="already revoked"):
        repository.revoke(owner_id, worker["id"])


def test_active_worker_instance_key_cannot_be_registered_twice_across_owners(client):
    owner_token_value = owner_token(client, "worker-duplicate-owner@example.com")
    other_token_value = owner_token(client, "worker-duplicate-other@example.com")
    owner_id = owner_id_for(client, owner_token_value)
    other_owner_id = owner_id_for(client, other_token_value)
    repository = get_app_state().agent_workers

    worker = register_worker(repository, owner_id, instance_key="shared-instance-key")
    assert worker["instance_key"] == "shared-instance-key"
    with pytest.raises(ValueError, match="already uses this instance key"):
        register_worker(repository, other_owner_id, instance_key="shared-instance-key")

    repository.revoke(owner_id, worker["id"], reason="Retire test instance")
    replacement = register_worker(
        repository, other_owner_id, instance_key="shared-instance-key",
    )
    assert replacement["owner_id"] == other_owner_id


def test_worker_labels_and_pagination_are_bounded(client):
    token = owner_token(client, "worker-validation-owner@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers

    with pytest.raises(ValueError, match="unique"):
        register_worker(repository, owner_id, labels=["duplicate", "duplicate"])
    with pytest.raises(ValueError, match="TTL"):
        register_worker(repository, owner_id, credential_ttl_seconds=1)
    worker = register_worker(repository, owner_id)
    with pytest.raises(ValueError, match="limit"):
        repository.list(owner_id, limit=101)
    assert repository.list(owner_id, limit=1)[0]["id"] == worker["id"]


def test_account_deletion_erases_worker_identity_and_credentials(client):
    token = owner_token(client, "worker-delete-owner@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    worker = register_worker(repository, owner_id)

    get_app_state().identity.delete_user(owner_id)

    assert repository.list(owner_id) == []
    with pytest.raises(LookupError):
        repository.get(owner_id, worker["id"])
    with pytest.raises(LookupError):
        repository.heartbeat(
            worker["id"], credential=worker["credential"], generation=1, sequence=1,
        )



def test_sqlite_worker_registry_migrations_are_applied_atomically():
    database = Database("sqlite:///:memory:")
    try:
        connection = database.connect()
        latest = connection.execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()["version"]
        assert latest == 58
        tables = {
            row["name"] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "agent_workers", "agent_worker_credentials", "agent_worker_events",
            "agent_worker_heartbeat_events",
        }.issubset(tables)
        columns = {
            row["name"] for row in connection.execute(
                "PRAGMA table_info(agent_workers)"
            ).fetchall()
        }
        assert "last_heartbeat_sequence" in columns
    finally:
        database.shutdown()


def test_worker_registry_owner_api_and_worker_bearer_heartbeat(client):
    token = owner_token(client, "worker-api-owner@example.com")
    owner_id = owner_id_for(client, token)
    auth = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/api/v1/agent-workers",
        headers=auth,
        json={
            "deployment_id": "desktop-prod",
            "instance_key": f"desktop-worker-{owner_id}",
            "display_name": "Desktop worker",
            "worker_kind": "desktop",
            "labels": ["windows", "gpu"],
        },
    )
    assert created.status_code == 201
    worker = created.json()
    credential = worker["credential"]
    worker_id = worker["id"]

    details = client.get(f"/api/v1/agent-workers/{worker_id}", headers=auth)
    assert details.status_code == 200
    assert "credential" not in details.json()
    assert "token_hash" not in details.json()

    missing_auth = client.post(
        f"/api/v1/agent-workers/{worker_id}/heartbeat",
        json={"generation": 1, "sequence": 1},
    )
    assert missing_auth.status_code == 401

    invalid_counter = client.post(
        f"/api/v1/agent-workers/{worker_id}/heartbeat",
        headers={"Authorization": f"Bearer {credential}"},
        json={"generation": 1, "sequence": True},
    )
    assert invalid_counter.status_code == 422

    heartbeat = client.post(
        f"/api/v1/agent-workers/{worker_id}/heartbeat",
        headers={"Authorization": f"Bearer {credential}"},
        json={"generation": 1, "sequence": 1},
    )
    assert heartbeat.status_code == 200
    assert heartbeat.json()["last_heartbeat_at"] is not None

    replay = client.post(
        f"/api/v1/agent-workers/{worker_id}/heartbeat",
        headers={"Authorization": f"Bearer {credential}"},
        json={"generation": 1, "sequence": 1},
    )
    assert replay.status_code == 401

    listed = client.get("/api/v1/agent-workers", headers=auth)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [worker_id]


def test_worker_registry_api_rotation_and_cross_owner_isolation(client):
    token = owner_token(client, "worker-api-rotation-owner@example.com")
    owner_id = owner_id_for(client, token)
    other = owner_token(client, "worker-api-rotation-other@example.com")
    auth = {"Authorization": f"Bearer {token}"}
    other_auth = {"Authorization": f"Bearer {other}"}
    created = client.post(
        "/api/v1/agent-workers",
        headers=auth,
        json={
            "deployment_id": "desktop",
            "instance_key": f"desktop-worker-{owner_id}",
            "display_name": "Worker",
        },
    )
    assert created.status_code == 201
    worker = created.json()

    foreign = client.get(
        f"/api/v1/agent-workers/{worker['id']}", headers=other_auth,
    )
    assert foreign.status_code == 404

    rotated = client.post(
        f"/api/v1/agent-workers/{worker['id']}/credential",
        headers=auth,
        json={},
    )
    assert rotated.status_code == 200
    new_credential = rotated.json()["credential"]
    assert rotated.json()["registration_generation"] == 2

    stale = client.post(
        f"/api/v1/agent-workers/{worker['id']}/heartbeat",
        headers={"Authorization": f"Bearer {worker['credential']}"},
        json={"generation": 1, "sequence": 1},
    )
    assert stale.status_code == 401

    accepted = client.post(
        f"/api/v1/agent-workers/{worker['id']}/heartbeat",
        headers={"Authorization": f"Bearer {new_credential}"},
        json={"generation": 2, "sequence": 1},
    )
    assert accepted.status_code == 200

    revoked = client.post(
        f"/api/v1/agent-workers/{worker['id']}/revoke",
        headers=auth,
        json={"reason": "Owner revoked access"},
    )
    assert revoked.status_code == 200
    assert revoked.json()["state"] == "stopped"


def test_worker_heartbeat_moves_starting_worker_to_healthy(client):
    token = owner_token(client, "worker-liveness-heartbeat@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    worker = register_worker(
        repository,
        owner_id,
        heartbeat_interval_seconds=5,
        degraded_after_seconds=15,
        lost_after_seconds=30,
    )

    heartbeat = repository.heartbeat(
        worker["id"],
        credential=worker["credential"],
        generation=1,
        sequence=1,
    )

    assert heartbeat["state"] == "healthy"
    assert heartbeat["heartbeat_interval_seconds"] == 5
    assert heartbeat["degraded_after_seconds"] == 15
    assert heartbeat["lost_after_seconds"] == 30
    assert "state_changed" in {
        event["event_type"] for event in repository.list_events(owner_id, worker["id"])
    }


def test_database_time_detects_degraded_and_lost_workers(client):
    token = owner_token(client, "worker-liveness-detection@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    worker = register_worker(
        repository,
        owner_id,
        heartbeat_interval_seconds=5,
        degraded_after_seconds=15,
        lost_after_seconds=30,
    )
    connection = get_app_state().database.connect()
    connection.execute(
        """
        UPDATE agent_workers
        SET last_heartbeat_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now', '-20 seconds')
          , last_heartbeat_sequence = 1
        WHERE id = ?
        """,
        (worker["id"],),
    )
    connection.commit()

    degraded = repository.detect_liveness(owner_id)
    assert len(degraded) == 1
    assert degraded[0]["state"] == "degraded"

    connection.execute(
        """
        UPDATE agent_workers
        SET last_heartbeat_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now', '-40 seconds')
          , last_heartbeat_sequence = 2
        WHERE id = ?
        """,
        (worker["id"],),
    )
    connection.commit()
    lost = repository.detect_liveness(owner_id)
    assert len(lost) == 1
    assert lost[0]["state"] == "lost"
    assert lost[0]["revoked_at"] is not None

    with pytest.raises(PermissionError, match="revoked or stopped"):
        repository.heartbeat(
            worker["id"],
            credential=worker["credential"],
            generation=1,
            sequence=1,
        )


def test_authenticated_graceful_shutdown_is_fenced_from_heartbeat(client):
    token = owner_token(client, "worker-graceful-shutdown@example.com")
    owner_id = owner_id_for(client, token)
    repository = get_app_state().agent_workers
    worker = register_worker(repository, owner_id)

    stopping = repository.graceful_shutdown(
        worker["id"],
        credential=worker["credential"],
        generation=1,
        sequence=1,
        reason="Planned restart",
    )
    assert stopping["state"] == "stopping"

    with pytest.raises(PermissionError, match="shutting down"):
        repository.heartbeat(
            worker["id"],
            credential=worker["credential"],
            generation=1,
            sequence=2,
        )
    with pytest.raises(PermissionError, match="Replayed"):
        repository.graceful_shutdown(
            worker["id"],
            credential=worker["credential"],
            generation=1,
            sequence=1,
        )

    stopped = repository.transition(
        owner_id,
        worker["id"],
        target_state="stopped",
        reason="Shutdown complete",
    )
    assert stopped["state"] == "stopped"
