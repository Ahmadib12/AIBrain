import pytest

from backend.app.persistence.agent_supervisor import SupervisorLeaseRepository
from backend.app.persistence.agent_workers import WorkerRegistryRepository
from backend.app.persistence.database import Database
from backend.app.persistence.worker_supervision import WorkerSupervisionRuntime


def test_worker_supervision_runtime_is_bounded_and_starts_opt_in():
    database = Database("sqlite:///:memory:")
    try:
        connection = database.connect()
        connection.execute(
            "INSERT INTO users "
            "(id,email,password_salt,password_hash,display_name,created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "owner-runtime",
                "runtime@example.invalid",
                "salt",
                "hash",
                "Runtime owner",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        connection.commit()
        workers = WorkerRegistryRepository(database)
        supervisors = SupervisorLeaseRepository(database)
        runtime = WorkerSupervisionRuntime(
            workers,
            supervisors,
            deployment_id="runtime-deployment",
            supervisor_id="runtime-supervisor",
            interval_seconds=5,
            lease_seconds=30,
        )
        result = runtime.run_once_sync() if hasattr(runtime, "run_once_sync") else runtime._run_once()
        assert result["owner_count"] == 1
        assert result["detected"] == 0
        lease = supervisors.get("owner-runtime", deployment_id="runtime-deployment")
        assert lease["supervisor_id"] == "runtime-supervisor"
    finally:
        database.shutdown()
