"""Ed25519 verification for device-originated M26 automation triggers."""
from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timedelta, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class DeviceTriggerEventVerifier:
    """Verify a signed event from the exact active device named by its consent."""

    def __init__(self, database) -> None:
        self.database = database

    def __call__(self, *, owner_id: str, consent_id: str, scope: str,
                 source_event_id: str, provenance: dict, signed_event: dict) -> bool:
        if not isinstance(signed_event, dict) or set(signed_event) != {
            "device_id", "issued_at", "nonce", "signature_b64"
        }:
            return False
        device_id = signed_event["device_id"]
        issued_at = signed_event["issued_at"]
        nonce = signed_event["nonce"]
        signature_b64 = signed_event["signature_b64"]
        if not all(isinstance(value, str) and value for value in (
            device_id, issued_at, nonce, signature_b64
        )):
            return False
        # The event ID doubles as its one-time nonce. The database's unique
        # (consent_id, source_event_id) constraint therefore rejects replay.
        if nonce != source_event_id or not 20 <= len(nonce) <= 128:
            return False
        try:
            issued = datetime.fromisoformat(issued_at)
            if issued.tzinfo is None:
                return False
            now = datetime.now(timezone.utc)
            if abs(now - issued.astimezone(timezone.utc)) > timedelta(minutes=5):
                return False
            signature = base64.b64decode(signature_b64, validate=True)
            if len(signature) != 64:
                return False
        except (TypeError, ValueError, binascii.Error):
            return False

        connection = self.database.connect()
        consent = connection.execute(
            """SELECT source_type,source_id,scopes_json,status
               FROM automation_trigger_consents
               WHERE id=? AND user_id=?""",
            (consent_id, owner_id),
        ).fetchone()
        if (
            consent is None or consent["status"] != "active"
            or consent["source_type"] != "device"
            or consent["source_id"] != device_id
            or scope not in json.loads(consent["scopes_json"])
        ):
            return False
        device = connection.execute(
            """SELECT public_key_b64 FROM devices
               WHERE id=? AND user_id=? AND status='active'""",
            (device_id, owner_id),
        ).fetchone()
        if device is None or not device["public_key_b64"]:
            return False
        try:
            public_key = base64.b64decode(device["public_key_b64"], validate=True)
            if len(public_key) != 32:
                return False
            payload = {
                "version": 1,
                "owner_id": owner_id,
                "consent_id": consent_id,
                "device_id": device_id,
                "scope": scope,
                "source_event_id": source_event_id,
                "issued_at": issued.astimezone(timezone.utc).isoformat(timespec="microseconds"),
                "provenance": provenance,
            }
            canonical = json.dumps(
                payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, canonical)
        except (InvalidSignature, ValueError, TypeError):
            return False
        return True
