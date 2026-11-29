"""Server-composed verifiers for M26 external automation trigger sources.

Device events use enrolled-device Ed25519 signatures. Calendar/integration
providers must be explicitly registered by trusted server composition; there
is intentionally no client-controlled verifier registration endpoint.
"""
from __future__ import annotations

from typing import Any, Callable

from backend.app.automation.trigger_verifier import DeviceTriggerEventVerifier


class TrustedProviderTriggerVerifierRegistry:
    """Allow-listed provider webhook verifiers, installed only at startup."""

    def __init__(self) -> None:
        self._verifiers: dict[str, Callable[..., bool]] = {}

    def register(self, source_type: str, source_id: str,
                 verifier: Callable[..., bool]) -> None:
        if source_type not in {"calendar", "integration"}:
            raise ValueError("Only calendar and integration providers use this registry")
        if not isinstance(source_id, str) or not 1 <= len(source_id) <= 128:
            raise ValueError("Trigger provider source ID is invalid")
        if not callable(verifier):
            raise TypeError("Provider trigger verifier must be callable")
        key = f"{source_type}:{source_id}"
        if key in self._verifiers:
            raise ValueError("A verifier is already registered for this provider source")
        self._verifiers[key] = verifier

    def verify(self, *, source_type: str, source_id: str, **event: Any) -> bool:
        verifier = self._verifiers.get(f"{source_type}:{source_id}")
        if verifier is None:
            return False
        try:
            return verifier(**event) is True
        except Exception:
            # Provider verifier outages and malformed provider evidence fail closed.
            return False


class AutomationTriggerSourceVerifier:
    """Route source events to cryptographic verifiers and re-check active consent."""

    def __init__(self, database, devices: DeviceTriggerEventVerifier,
                 providers: TrustedProviderTriggerVerifierRegistry,
                 integration_connections) -> None:
        self.database = database
        self.devices = devices
        self.providers = providers
        self.integration_connections = integration_connections

    def __call__(self, *, owner_id: str, consent_id: str, scope: str,
                 source_event_id: str, provenance: dict,
                 signed_event: dict) -> bool:
        row = self.database.connect().execute(
            """SELECT source_type,source_id,scopes_json,status
               FROM automation_trigger_consents WHERE id=? AND user_id=?""",
            (consent_id, owner_id),
        ).fetchone()
        if row is None or row["status"] != "active":
            return False
        import json
        if scope not in json.loads(row["scopes_json"]):
            return False
        source_type, source_id = row["source_type"], row["source_id"]
        if source_type == "device":
            return self.devices(
                owner_id=owner_id, consent_id=consent_id, scope=scope,
                source_event_id=source_event_id, provenance=provenance,
                signed_event=signed_event,
            )
        if source_type not in {"calendar", "integration"}:
            return False
        # Bind the grant to the exact owner-approved provider connection.
        # Integration sources must use a connection ID and active grant matching
        # the trigger scope; calendar providers use the same explicit contract.
        try:
            connection = self.integration_connections.get(owner_id, source_id)
        except LookupError:
            return False
        if connection["status"] != "active" or not any(
            grant["scope"] == scope and grant["status"] == "active"
            and grant["revoked_at"] is None
            for grant in connection["grants"]
        ):
            return False
        return self.providers.verify(
            source_type=source_type, source_id=source_id,
            owner_id=owner_id, consent_id=consent_id, scope=scope,
            source_event_id=source_event_id, provenance=provenance,
            signed_event=signed_event,
        )
