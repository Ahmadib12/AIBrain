import asyncio
import logging
import uuid

from backend.app.persistence.automation import AutomationRepository


class AutomationSchedulerWorker:
    """Turns due schedules into review proposals; it never dispatches actions."""

    def __init__(self, repository: AutomationRepository, *, interval_seconds: int = 30) -> None:
        if not 5 <= interval_seconds <= 3600:
            raise ValueError("Automation scheduler interval must be between 5 and 3600 seconds")
        self.repository = repository
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        stop = asyncio.Event()
        self._stop_event = stop
        self._task = asyncio.create_task(self._run(stop))

    async def _run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.repository.enqueue_due)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("aibrain.automation").warning(
                    "Automation schedule scan failed"
                )
            if stop.is_set():
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        task, stop = self._task, self._stop_event
        self._task = None
        self._stop_event = None
        if task is None:
            return
        if stop is not None:
            stop.set()
        await task


class AutomationRunReconciliationWorker:
    """Periodically projects gateway ledger outcomes into accepted workflows.

    It never approves, dispatches, retries, or resolves uncertain provider
    outcomes. Every tool still follows its normal authorization lifecycle.
    """

    def __init__(self, repository, tool_requests, *, interval_seconds: int = 30) -> None:
        if not 5 <= interval_seconds <= 3600:
            raise ValueError("Automation reconciliation interval must be between 5 and 3600 seconds")
        self.repository = repository
        self.tool_requests = tool_requests
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        stop = asyncio.Event()
        self._stop_event = stop
        self._task = asyncio.create_task(self._run(stop))

    async def _run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(
                    self.repository.reconcile_accepted_runs,
                    self.tool_requests,
                    limit=100,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("aibrain.automation").warning(
                    "Automation run reconciliation sweep failed"
                )
            if stop.is_set():
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        task, stop = self._task, self._stop_event
        self._task = None
        self._stop_event = None
        if task is None:
            return
        if stop is not None:
            stop.set()
        await task


class AutomationStepLeaseRecoveryWorker:
    """Reclaims expired workflow execution leases without dispatch or retries.

    It never approves tools, executes providers, or changes uncertain outcomes.
    Authoritative gateway and reconciliation workers remain responsible for the
    tool request ledger.
    """

    def __init__(self, repository, *, interval_seconds: int = 30,
                 lease_seconds: int = 60) -> None:
        if not 5 <= interval_seconds <= 3600:
            raise ValueError("Automation lease recovery interval must be between 5 and 3600 seconds")
        if not 10 <= lease_seconds <= 900:
            raise ValueError("Automation execution lease duration must be between 10 and 900 seconds")
        self.repository = repository
        self.interval_seconds = interval_seconds
        self.lease_seconds = lease_seconds
        self.worker_id = f"automation-lease-recovery-{uuid.uuid4().hex}"
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        stop = asyncio.Event()
        self._stop_event = stop
        self._task = asyncio.create_task(self._run(stop), name="aibrain-automation-lease-recovery")

    async def _run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(
                    self.repository.reconcile_expired_step_execution_leases,
                    limit=100,
                )
                await asyncio.to_thread(
                    self.repository.reconcile_workflow_execution_attempts,
                    None,
                    limit=100,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("aibrain.automation").warning(
                    "Automation step lease recovery sweep failed",
                    exc_info=True,
                )
            if stop.is_set():
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        task, stop = self._task, self._stop_event
        self._task = None
        self._stop_event = None
        if task is None:
            return
        if stop is not None:
            stop.set()
        await task
