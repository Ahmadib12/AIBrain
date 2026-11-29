import threading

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
              "display_name": "Supervisor Lease Owner"},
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
        json={"name": "Supervisor lease test agent"},
    )
    assert response.status_code == 201
    return response.json()["user_id"]


def test_supervisor_lease_acquire_renew_release_and_audit(client):
    token = owner_token(client, "supervisor-lease-owner@example.com")
    owner_id = owner_id_for(client, token)
    leases = get_app_state().agent_supervisors

    first = leases.acquire(
        owner_id,
        deployment_id="desktop-1",
        supervisor_id="supervisor-a",
        lease_seconds=30,
    )
    assert first["generation"] == 1
    assert first["fencing_token"]
    assert first["released_at"] is None

    renewed = leases.renew(
        owner_id,
        deployment_id="desktop-1",
        supervisor_id="supervisor-a",
        generation=first["generation"],
        fencing_token=first["fencing_token"],
        lease_seconds=60,
    )
    assert renewed["generation"] == 1
    assert renewed["renewed_at"] >= first["renewed_at"]

    released = leases.release(
        owner_id,
        deployment_id="desktop-1",
        supervisor_id="supervisor-a",
        generation=1,
        fencing_token=first["fencing_token"],
    )
    assert released["released_at"] is not None

    events = leases.list_events(owner_id, deployment_id="desktop-1")
    assert {event["event_type"] for event in events} >= {
        "acquired",
        "renewed",
        "released",
    }


def test_concurrent_acquisition_only_one_supervisor_succeeds(client):
    token = owner_token(client, "supervisor-race-owner@example.com")
    owner_id = owner_id_for(client, token)
    database = get_app_state().database
    leases = get_app_state().agent_supervisors
    barrier = threading.Barrier(3)
    results = []
    errors = []

    def acquire(supervisor_id: str):
        barrier.wait()
        try:
            result = leases.acquire(
                owner_id,
                deployment_id="race-deployment",
                supervisor_id=supervisor_id,
                lease_seconds=30,
            )
            results.append(result)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=acquire, args=("supervisor-a",)),
        threading.Thread(target=acquire, args=("supervisor-b",)),
    ]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()

    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], PermissionError)
    assert database.connect().execute(
        """
        SELECT COUNT(*) AS count
        FROM agent_supervisor_leases
        WHERE owner_id = ? AND deployment_id = ? AND released_at IS NULL
        """,
        (owner_id, "race-deployment"),
    ).fetchone()["count"] == 1


def test_expiry_takeover_increments_generation_and_fences_old_holder(client):
    token = owner_token(client, "supervisor-takeover-owner@example.com")
    owner_id = owner_id_for(client, token)
    leases = get_app_state().agent_supervisors
    first = leases.acquire(
        owner_id,
        deployment_id="takeover-deployment",
        supervisor_id="supervisor-old",
        lease_seconds=30,
    )

    connection = get_app_state().database.connect()
    connection.execute(
        """
        UPDATE agent_supervisor_leases
        SET expires_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now', '-1 second')
        WHERE owner_id = ? AND deployment_id = ?
        """,
        (owner_id, "takeover-deployment"),
    )
    connection.commit()

    replacement = leases.acquire(
        owner_id,
        deployment_id="takeover-deployment",
        supervisor_id="supervisor-new",
        lease_seconds=30,
    )
    assert replacement["generation"] == first["generation"] + 1
    assert replacement["fencing_token"] != first["fencing_token"]

    with pytest.raises(PermissionError, match="no longer current"):
        leases.require_authority(
            owner_id,
            deployment_id="takeover-deployment",
            supervisor_id="supervisor-old",
            generation=first["generation"],
            fencing_token=first["fencing_token"],
        )
    current = leases.require_authority(
        owner_id,
        deployment_id="takeover-deployment",
        supervisor_id="supervisor-new",
        generation=replacement["generation"],
        fencing_token=replacement["fencing_token"],
    )
    assert current["generation"] == replacement["generation"]


def test_supervisor_lease_migrations_are_applied():
    database = Database("sqlite:///:memory:")
    try:
        latest = database.connect().execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()["version"]
        assert latest == 58
        tables = {
            row["name"] for row in database.connect().execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "agent_supervisor_leases",
            "agent_supervisor_lease_events",
        }.issubset(tables)
    finally:
        database.shutdown()


def test_account_deletion_erases_supervisor_lease_and_audit(client):
    token = owner_token(client, "supervisor-delete-owner@example.com")
    owner_id = owner_id_for(client, token)
    leases = get_app_state().agent_supervisors
    leases.acquire(
        owner_id,
        deployment_id="delete-deployment",
        supervisor_id="supervisor-delete",
    )

    get_app_state().identity.delete_user(owner_id)

    with pytest.raises(LookupError):
        leases.get(owner_id, deployment_id="delete-deployment")


def test_lost_worker_reconciliation_requires_current_supervisor_fence(client):
    token = owner_token(client, "supervisor-reconcile-owner@example.com")
    owner_id = owner_id_for(client, token)
    worker_repo = get_app_state().agent_workers
    lease_repo = get_app_state().agent_supervisors
    worker = worker_repo.register(
        owner_id,
        deployment_id="reconcile-deployment",
        instance_key="reconcile-worker",
        display_name="Lost reconciliation worker",
        heartbeat_interval_seconds=5,
        degraded_after_seconds=15,
        lost_after_seconds=30,
    )
    connection = get_app_state().database.connect()
    connection.execute(
        """
        UPDATE agent_workers
        SET state = 'lost', revoked_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
        WHERE id = ? AND owner_id = ?
        """,
        (worker["id"], owner_id),
    )
    connection.commit()

    lease = lease_repo.acquire(
        owner_id,
        deployment_id="reconcile-deployment",
        supervisor_id="reconciliation-supervisor",
    )
    result = lease_repo.reconcile_lost_worker(
        owner_id,
        deployment_id="reconcile-deployment",
        worker_id=worker["id"],
        supervisor_id="reconciliation-supervisor",
        generation=lease["generation"],
        fencing_token=lease["fencing_token"],
    )
    assert result["requeued"] == 0
    assert result["outcome_unknown"] == 0

    lease_repo.release(
        owner_id,
        deployment_id="reconcile-deployment",
        supervisor_id="reconciliation-supervisor",
        generation=lease["generation"],
        fencing_token=lease["fencing_token"],
    )
    with pytest.raises(PermissionError, match="no longer current"):
        lease_repo.reconcile_lost_worker(
            owner_id,
            deployment_id="reconcile-deployment",
            worker_id=worker["id"],
            supervisor_id="reconciliation-supervisor",
            generation=lease["generation"],
            fencing_token=lease["fencing_token"],
        )


def test_supervisor_status_and_operator_reconciliation_api(client):
    token = owner_token(client, "supervisor-api-owner@example.com")
    owner_id = owner_id_for(client, token)
    auth = {"Authorization": f"Bearer {token}"}
    worker = get_app_state().agent_workers.register(
    owner_id,
    deployment_id="api-supervision",
    instance_key="api-supervision-worker",
    display_name="API supervision worker",
    )
    lease = get_app_state().agent_supervisors.acquire(
    owner_id,
    deployment_id="api-supervision",
    supervisor_id="api-supervisor",
    )

    status = client.get(
    "/api/v1/agent-workers/supervisor/status",
    headers=auth,
    params={"deployment_id": "api-supervision"},
    )
    assert status.status_code == 200
    assert status.json()["lease_status"] == "active"
    assert status.json()["lease_generation"] == lease["generation"]
    assert "fencing_token" not in status.json()

    get_app_state().database.connect().execute(
    """
    UPDATE agent_workers
    SET state = 'lost', revoked_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
    WHERE id = ? AND owner_id = ?
    """,
    (worker["id"], owner_id),
    )
    get_app_state().database.connect().commit()
    get_app_state().agent_supervisors.release(
    owner_id,
    deployment_id="api-supervision",
    supervisor_id="api-supervisor",
    generation=lease["generation"],
    fencing_token=lease["fencing_token"],
    )
    reconcile = client.post(
    f"/api/v1/agent-workers/{worker['id']}/reconcile",
    headers=auth,
    params={"deployment_id": "api-supervision"},
    )
    assert reconcile.status_code == 200
