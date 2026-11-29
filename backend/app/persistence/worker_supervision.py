from __future__ import annotations

import asyncio
import logging
import uuid

from backend.app.persistence.agent_supervisor import SupervisorLeaseRepository
from backend.app.persistence.agent_workers import WorkerRegistryRepository


class WorkerSupervisionRuntime:
    """Best-effort continuous M17 liveness and reconciliation loop.

    This component is opt-in and does not run unless explicitly enabled.
    It is not a claim of deployed or production availability.
    """

    def __init__(
        self,
        worker_registry: WorkerRegistryRepository,
        supervisor_leases: SupervisorLeaseRepository,
        *,
        deployment_id: str,
        supervisor_id: str | None = None,
        interval_seconds: int = 15,
        lease_seconds: int = 60,
    ) -> None:
        if not 1 <= interval_seconds <= 3600:
            raise ValueError("Worker supervision interval is invalid")
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("Worker supervision lease is invalid")
        self.worker_registry = worker_registry
        self.supervisor_leases = supervisor_leases
        self.deployment_id = deployment_id.strip()
        self.supervisor_id = (supervisor_id or "").strip() or f"supervisor-{uuid.uuid4().hex}"
        self.interval_seconds = interval_seconds
        self.lease_seconds = lease_seconds
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self.last_cycle: dict = {}

    def _active_owner_ids(self) -> list[str]:
        connection = self.worker_registry.database.connect()
        rows = connection.execute(
            "SELECT id FROM users WHERE deleted_at IS NULL"
        ).fetchall()
        return [str(row["id"]) for row in rows]

    async def run_once(self) -> dict:
        return await asyncio.to_thread(self._run_once)

    def _run_once(self) -> dict:
        detected = 0
        reconciled = 0
        outcome_unknown = 0
        owner_count = 0
        for owner_id in self._active_owner_ids():
            owner_count += 1
            try:
                lease = self.supervisor_leases.acquire(
                    owner_id,
                    deployment_id=self.deployment_id,
                    supervisor_id=self.supervisor_id,
                    lease_seconds=self.lease_seconds,
                )
                changed = self.worker_registry.detect_liveness(owner_id)
                detected += len(changed)
                lost = [
                    worker for worker in changed
                    if worker["state"] == "lost"
                ]
                for worker in lost:
                    result = self.supervisor_leases.reconcile_lost_worker(
                        owner_id,
                        deployment_id=self.deployment_id,
                        worker_id=worker["id"],
                        supervisor_id=self.supervisor_id,
                        generation=lease["generation"],
                        fencing_token=lease["fencing_token"],
                    )
                    reconciled += int(result["requeued"])
                    outcome_unknown += int(result["outcome_unknown"])
            except PermissionError:
                continue
            except LookupError:
                continue
            except Exception:
                logging.getLogger("aibrain.worker-supervision").warning(
                    "Worker supervision cycle failed",
                    exc_info=True,
                )
        result = {
            "owner_count": owner_count,
            "detected": detected,
            "reconciled": reconciled,
            "outcome_unknown": outcome_unknown,
        }
        self.last_cycle = result
        return result

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        stop_event = asyncio.Event()
        self._stop_event = stop_event
        self._task = asyncio.create_task(
            self._run(stop_event),
            name="aibrain-worker-supervision",
        )

    async def _run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("aibrain.worker-supervision").warning(
                    "Worker supervision loop failed",
                    exc_info=True,
                )
            if stop_event.is_set():
                break
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def stop(self) -> None:
        task = self._task
        stop_event = self._stop_event
        self._task = None
        self._stop_event = None
        if task is None:
            return
        if stop_event is not None:
            stop_event.set()
        await task
