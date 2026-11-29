import asyncio

import pytest

from backend.app.tools.provider_health import ProviderHealthRegistry, ProviderHealthResult, ProviderHealthState


class Probe:
    def __init__(self, result=None, error=None, delay=0):
        self.result, self.error, self.delay = result, error, delay

    async def check_health(self):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise RuntimeError(self.error)
        return self.result


def test_registration_starts_unknown():
    registry = ProviderHealthRegistry()
    registry.register("calendar", "calendar-adapter", "1.2", Probe(ProviderHealthResult(True)))
    snapshot = registry.get("calendar")
    assert snapshot.state is ProviderHealthState.UNKNOWN
    assert snapshot.reason_code == "not_checked"


@pytest.mark.parametrize(("result", "expected"), [
    (ProviderHealthResult(True), ProviderHealthState.HEALTHY),
    (ProviderHealthResult(True, degraded=True, reason_code="rate_limited"), ProviderHealthState.DEGRADED),
    (ProviderHealthResult(False, reason_code="provider_unavailable"), ProviderHealthState.UNAVAILABLE),
])
def test_check_maps_typed_health(result, expected):
    registry = ProviderHealthRegistry()
    registry.register("calendar", "calendar-adapter", "1.2", Probe(result))
    snapshot = asyncio.run(registry.check("calendar"))
    assert snapshot.state is expected
    assert snapshot.reason_code == result.reason_code
    assert snapshot.latency_ms is not None


def test_timeout_becomes_unknown():
    registry = ProviderHealthRegistry(timeout_seconds=0.1)
    registry.register("calendar", "calendar-adapter", "1.2", Probe(delay=0.2))
    snapshot = asyncio.run(registry.check("calendar"))
    assert snapshot.state is ProviderHealthState.UNKNOWN
    assert snapshot.reason_code == "probe_timeout"


def test_probe_exception_text_is_not_exposed():
    registry = ProviderHealthRegistry()
    registry.register("calendar", "calendar-adapter", "1.2", Probe(error="Authorization: bearer secret"))
    snapshot = asyncio.run(registry.check("calendar"))
    assert snapshot.state is ProviderHealthState.UNKNOWN
    assert snapshot.reason_code == "probe_error"
    assert "secret" not in repr(snapshot)


def test_duplicate_and_unregistered_provider_are_rejected():
    registry = ProviderHealthRegistry()
    registry.register("calendar", "calendar-adapter", "1.2", Probe(ProviderHealthResult(True)))
    with pytest.raises(ValueError, match="already registered"):
        registry.register("calendar", "other", "2", Probe(ProviderHealthResult(True)))
    with pytest.raises(LookupError):
        asyncio.run(registry.check("unknown"))


def test_invalid_health_contract_is_rejected():
    with pytest.raises(ValueError):
        ProviderHealthResult(available=1)
    with pytest.raises(ValueError):
        ProviderHealthResult(available=False, degraded=True)
    with pytest.raises(ValueError):
        ProviderHealthResult(available=True, reason_code="Bearer secret")
