import os
import threading
import uuid

import pytest

from backend.app.persistence.agent_supervisor import SupervisorLeaseRepository
from backend.app.persistence.postgres.database import PostgresDatabase
from backend.app.persistence.postgres.migrations import PostgresMigrationRunner


def _database_url() -> str | None:
    return os.getenv("AIBRAIN_POSTGRES_TEST_URL")


def _create_owner(database_url: str) -> str:
    import psycopg

    owner_id = str(uuid.uuid4())
    timestamp = "2026-01-01T00:00:00+00:00"
    with psycopg.connect(database_url) as connection:
        with connection.transaction():
            connection.execute(
                """
                INSERT INTO users (
                    id, email, password_salt, password_hash, display_name, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    owner_id,
                    f"supervisor-{owner_id}@example.invalid",
                    "salt",
                    "hash",
                    "Supervisor owner",
                    timestamp,
                ),
            )
    return owner_id


def test_real_postgres_only_one_supervisor_acquires_same_lease():
    database_url = _database_url()
    if not database_url:
        pytest.skip("set AIBRAIN_POSTGRES_TEST_URL for dedicated PostgreSQL supervisor tests")

    assert PostgresMigrationRunner(database_url).migrate() == 49
    owner_id = _create_owner(database_url)
    barrier = threading.Barrier(3)
    results = []
    errors = []

    def acquire(supervisor_id: str):
        database = PostgresDatabase(database_url)
        try:
            barrier.wait()
            lease = SupervisorLeaseRepository(database).acquire(
                owner_id,
                deployment_id="postgres-race",
                supervisor_id=supervisor_id,
                lease_seconds=30,
            )
            results.append(lease)
        except Exception as exc:
            errors.append(exc)
        finally:
            database.shutdown()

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
