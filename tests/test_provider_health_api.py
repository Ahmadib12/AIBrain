import asyncio

from fastapi.testclient import TestClient

from backend.app.app_state import get_app_state
from backend.app.main import app
from backend.app.tools.provider_health import ProviderHealthResult


class HealthyProbe:
    async def check_health(self):
        return ProviderHealthResult(True)


def test_provider_health_endpoint_requires_authentication():
    with TestClient(app) as client:
        response = client.get("/api/v1/integrations/provider-health")
    assert response.status_code == 401


def test_provider_health_endpoint_exposes_only_safe_snapshot_fields():
    state = get_app_state()
    state.provider_health.register(
        "calendar", "calendar-adapter", "1.2", HealthyProbe()
    )
    snapshot = asyncio.run(state.provider_health.check("calendar"))
    with TestClient(app) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "email": "provider-health-api@example.com",
                "password": "safe-password-123",
                "display_name": "Health API",
            },
        )
        assert registered.status_code == 200
        login = client.post(
            "/api/v1/auth/login",
            json={
                "email": "provider-health-api@example.com",
                "password": "safe-password-123",
            },
        )
        assert login.status_code == 200
        response = client.get(
            "/api/v1/integrations/provider-health",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
    assert response.status_code == 200
    assert response.json() == [{
        "provider_id": "calendar",
        "adapter_id": "calendar-adapter",
        "adapter_version": "1.2",
        "state": "healthy",
        "checked_at": snapshot.checked_at,
        "latency_ms": snapshot.latency_ms,
        "reason_code": "ok",
    }]
