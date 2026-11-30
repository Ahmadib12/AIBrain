"""Bounded operational health for explicitly configured provider adapters.

Health is advisory operational telemetry only. It never grants trust,
authorization, consent, certification, or permission to dispatch an action.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Protocol


class ProviderHealthState(str, Enum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ProviderHealthResult:
    available: bool
    degraded: bool = False
    reason_code: str = "ok"

    def __post_init__(self) -> None:
        if type(self.available) is not bool or type(self.degraded) is not bool:
            raise ValueError("Provider health flags must be Boolean")
        if not isinstance(self.reason_code, str) or not self.reason_code or len(self.reason_code) > 64:
            raise ValueError("Provider health reason code is invalid")
        if not self.reason_code.replace("_", "").isalnum():
            raise ValueError("Provider health reason code must be a safe identifier")
        if not self.available and self.degraded:
            raise ValueError("An unavailable provider cannot be marked degraded")


class ProviderHealthProbe(Protocol):
    async def check_health(self) -> ProviderHealthResult:
        """Perform a bounded, side-effect-free provider health check."""
        ...


@dataclass(frozen=True)
class ProviderHealthSnapshot:
    provider_id: str
    adapter_id: str
    adapter_version: str
    state: ProviderHealthState
    checked_at: str
    latency_ms: int | None
    reason_code: str


@dataclass(frozen=True)
class _Registration:
    adapter_id: str
    adapter_version: str
    probe: ProviderHealthProbe


class ProviderHealthRegistry:
    """Application-composed provider health registry with bounded probes."""

    def __init__(self, *, timeout_seconds: float = 3.0, max_concurrent_checks: int = 4) -> None:
        if not 0.1 <= timeout_seconds <= 30:
            raise ValueError("Provider health timeout must be between 0.1 and 30 seconds")
        if type(max_concurrent_checks) is not int or not 1 <= max_concurrent_checks <= 32:
            raise ValueError("Provider health concurrency bound is invalid")
        self.timeout_seconds = timeout_seconds
        self._semaphore = asyncio.Semaphore(max_concurrent_checks)
        self._registrations: dict[str, _Registration] = {}
        self._snapshots: dict[str, ProviderHealthSnapshot] = {}

    def register(
        self, provider_id: str, adapter_id: str, adapter_version: str,
        probe: ProviderHealthProbe,
    ) -> None:
        for value, label in (
            (provider_id, "provider ID"),
            (adapter_id, "adapter ID"),
            (adapter_version, "adapter version"),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise ValueError(f"Provider {label} is invalid")
        if not callable(getattr(probe, "check_health", None)):
            raise TypeError("Provider health probe must implement check_health")
        if provider_id in self._registrations:
            raise ValueError("Provider health probe is already registered")
        self._registrations[provider_id] = _Registration(adapter_id, adapter_version, probe)
        self._snapshots[provider_id] = ProviderHealthSnapshot(
            provider_id, adapter_id, adapter_version, ProviderHealthState.UNKNOWN,
            datetime.now(timezone.utc).isoformat(), None, "not_checked",
        )

    def get(self, provider_id: str) -> ProviderHealthSnapshot | None:
        return self._snapshots.get(provider_id)

    def list(self) -> tuple[ProviderHealthSnapshot, ...]:
        return tuple(self._snapshots[key] for key in sorted(self._snapshots))

    async def check_all(self) -> tuple[ProviderHealthSnapshot, ...]:
        """Refresh every server-registered provider in a deterministic order."""
        provider_ids = tuple(sorted(self._registrations))
        if not provider_ids:
            return ()
        return tuple(await asyncio.gather(*(self.check(provider_id) for provider_id in provider_ids)))

    async def check(self, provider_id: str) -> ProviderHealthSnapshot:
        registration = self._registrations.get(provider_id)
        if registration is None:
            raise LookupError("Provider health probe is not registered")
        started = asyncio.get_running_loop().time()
        checked_at = datetime.now(timezone.utc).isoformat()
        state = ProviderHealthState.UNKNOWN
        reason_code = "probe_error"
        latency_ms: int | None = None
        try:
            async with self._semaphore:
                result = await asyncio.wait_for(
                    registration.probe.check_health(), timeout=self.timeout_seconds
                )
            elapsed = asyncio.get_running_loop().time() - started
            latency_ms = max(0, min(int(elapsed * 1000), 2_147_483_647))
            if not isinstance(result, ProviderHealthResult):
                reason_code = "invalid_probe_result"
            else:
                state = (
                    ProviderHealthState.UNAVAILABLE if not result.available
                    else ProviderHealthState.DEGRADED if result.degraded
                    else ProviderHealthState.HEALTHY
                )
                reason_code = result.reason_code
        except asyncio.TimeoutError:
            reason_code = "probe_timeout"
        except Exception:
            # Provider exception text may contain URLs, headers, or credentials.
            reason_code = "probe_error"

        snapshot = ProviderHealthSnapshot(
            provider_id, registration.adapter_id, registration.adapter_version,
            state, checked_at, latency_ms, reason_code,
        )
        self._snapshots[provider_id] = snapshot
        return snapshot


class ProviderHealthRefreshWorker:
    """Periodically refreshes only server-composed, side-effect-free probes."""

    def __init__(self, registry: ProviderHealthRegistry, *, interval_seconds: float = 300.0) -> None:
        if not 0.05 <= interval_seconds <= 3600:
            raise ValueError("Provider health refresh interval must be between 0.05 and 3600 seconds")
        self.registry = registry
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        stop = asyncio.Event()
        self._stop_event = stop
        self._task = asyncio.create_task(self._run(stop), name="aibrain-provider-health-refresh")

    async def _run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.registry.check_all()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Never log provider exception text; probes may include secrets.
                import logging
                logging.getLogger("aibrain.integrations").warning(
                    "Provider health refresh failed"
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
