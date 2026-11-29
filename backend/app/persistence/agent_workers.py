from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.persistence.contracts import DatabaseProtocol


_STATES = {"starting", "healthy", "degraded", "stopping", "stopped", "lost"}
_TERMINAL_STATES = {"stopped", "lost"}
_MAX_LABELS = 20
_MAX_LABEL_LENGTH = 64


def _write_transaction(database):
    dialect = getattr(database, "dialect", "sqlite")
    if dialect not in {"sqlite", "postgresql"}:
        raise RuntimeError("Unsupported persistence dialect")
    return database.transaction(immediate=dialect == "sqlite")


class WorkerRegistryRepository:
    """Owner-scoped worker identity and replaceable credential persistence.

    Worker credentials authenticate only worker heartbeats. Registration never
    grants agent capabilities, task ownership, or tool-execution authority.
    """

    def __init__(self, database: DatabaseProtocol) -> None:
        self.database = database

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _worker_from_row(row) -> dict[str, Any]:
        item = dict(row)
        item["labels"] = json.loads(item.pop("labels_json"))
        return item

    @staticmethod
    def _validate_labels(labels: list[str] | None) -> list[str]:
        if labels is None:
            return []
        if not isinstance(labels, list) or len(labels) > _MAX_LABELS:
            raise ValueError("Worker labels must be a list of at most 20 strings")
        normalized = []
        for label in labels:
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= _MAX_LABEL_LENGTH:
                raise ValueError("Each worker label must contain 1 to 64 characters")
            value = label.strip()
            if value in normalized:
                raise ValueError("Worker labels must be unique")
            normalized.append(value)
        return normalized

    @staticmethod
    def _database_now(connection, dialect: str) -> str:
        if dialect == "postgresql":
            row = connection.execute(
                "SELECT CURRENT_TIMESTAMP::text AS current_time"
            ).fetchone()
            return row["current_time"]
        row = connection.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now') AS current_time"
        ).fetchone()
        return row["current_time"]

    def _event(
        self, connection, *, owner_id: str, worker_id: str,
        event_type: str, details: dict[str, Any], created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO agent_worker_events (
                id, owner_id, worker_id, event_type, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()), owner_id, worker_id, event_type,
                json.dumps(details, sort_keys=True, separators=(",", ":"), allow_nan=False),
                created_at,
            ),
        )

    def register(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        instance_key: str,
        display_name: str,
        worker_kind: str = "general",
        labels: list[str] | None = None,
        credential_ttl_seconds: int = 86400,
        heartbeat_interval_seconds: int = 30,
        degraded_after_seconds: int = 90,
        lost_after_seconds: int = 300,
    ) -> dict[str, Any]:
        if not isinstance(deployment_id, str) or not 1 <= len(deployment_id.strip()) <= 128:
            raise ValueError("Deployment ID must contain 1 to 128 characters")
        if not isinstance(instance_key, str) or not 1 <= len(instance_key.strip()) <= 128:
            raise ValueError("Worker instance key must contain 1 to 128 characters")
        if not isinstance(display_name, str) or not 1 <= len(display_name.strip()) <= 100:
            raise ValueError("Worker display name must contain 1 to 100 characters")
        if not isinstance(worker_kind, str) or not 1 <= len(worker_kind.strip()) <= 64:
            raise ValueError("Worker kind must contain 1 to 64 characters")
        if isinstance(credential_ttl_seconds, bool) or not 300 <= credential_ttl_seconds <= 7776000:
            raise ValueError("Worker credential TTL must be between 300 and 7776000 seconds")
        if isinstance(heartbeat_interval_seconds, bool) or not 1 <= heartbeat_interval_seconds <= 3600:
            raise ValueError("Worker heartbeat interval must be between 1 and 3600 seconds")
        if isinstance(degraded_after_seconds, bool) or not 1 <= degraded_after_seconds <= 7776000:
            raise ValueError("Worker degraded threshold is invalid")
        if isinstance(lost_after_seconds, bool) or not 1 <= lost_after_seconds <= 7776000:
            raise ValueError("Worker lost threshold is invalid")
        if degraded_after_seconds < heartbeat_interval_seconds:
            raise ValueError("Degraded threshold must not be below heartbeat interval")
        if lost_after_seconds <= degraded_after_seconds:
            raise ValueError("Lost threshold must exceed degraded threshold")
        clean_labels = self._validate_labels(labels)
        worker_id = str(uuid.uuid4())
        credential_id = str(uuid.uuid4())
        raw_token = secrets.token_urlsafe(48)
        token_hash = self._token_hash(raw_token)
        dialect = getattr(self.database, "dialect", "sqlite")

        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            owner = connection.execute(
                "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL" + lock,
                (owner_id,),
            ).fetchone()
            if owner is None:
                raise LookupError("Owner account not found")
            existing = connection.execute(
                """
                SELECT id FROM agent_workers
                WHERE deployment_id = ? AND instance_key = ?
                  AND revoked_at IS NULL AND state NOT IN ('stopped','lost')
                LIMIT 1
                """,
                (deployment_id.strip(), instance_key.strip()),
            ).fetchone()
            if existing is not None:
                raise ValueError("An active worker registration already uses this instance key")
            now = self._database_now(connection, dialect)
            expires_at = (
                datetime.fromisoformat(now.replace("Z", "+00:00"))
                + timedelta(seconds=credential_ttl_seconds)
            ).isoformat()
            connection.execute(
                """
                INSERT INTO agent_workers (
                    id, owner_id, deployment_id, instance_key, display_name, worker_kind,
                    labels_json, state, registration_generation, created_at, updated_at,
                    heartbeat_interval_seconds, degraded_after_seconds, lost_after_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'starting', 1, ?, ?,
                    ?, ?, ?)
                """,
                (
                    worker_id, owner_id, deployment_id.strip(), instance_key.strip(),
                    display_name.strip(), worker_kind.strip(),
                    json.dumps(clean_labels, separators=(",", ":")), now, now,
                    heartbeat_interval_seconds, degraded_after_seconds,
                    lost_after_seconds,
                ),
            )
            connection.execute(
                """
                INSERT INTO agent_worker_credentials (
                    id, owner_id, worker_id, generation, token_hash,
                    created_at, expires_at
                ) VALUES (?, ?, ?, 1, ?, ?, ?)
                """,
                (credential_id, owner_id, worker_id, token_hash, now, expires_at),
            )
            self._event(
                connection, owner_id=owner_id, worker_id=worker_id,
                event_type="registered",
                details={"generation": 1, "deployment_id": deployment_id.strip()},
                created_at=now,
            )

        worker = self.get(owner_id, worker_id)
        worker["credential"] = raw_token
        worker["credential_expires_at"] = expires_at
        return worker

    def get(self, owner_id: str, worker_id: str) -> dict[str, Any]:
        row = self.database.connect().execute(
            """
            SELECT id, owner_id, deployment_id, instance_key, display_name, worker_kind,
                   labels_json, state, registration_generation, created_at,
                   updated_at, last_heartbeat_at, revoked_at,
                   heartbeat_interval_seconds, degraded_after_seconds,
                   lost_after_seconds
            FROM agent_workers WHERE owner_id = ? AND id = ?
            """,
            (owner_id, worker_id),
        ).fetchone()
        if row is None:
            raise LookupError("Worker not found")
        return self._worker_from_row(row)

    def list(
        self, owner_id: str, *, deployment_id: str | None = None,
        limit: int = 100, offset: int = 0,
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("Worker list limit must be between 1 and 100")
        if isinstance(offset, bool) or not 0 <= offset <= 1000000:
            raise ValueError("Worker list offset must be between 0 and 1000000")
        sql = """
            SELECT id, owner_id, deployment_id, instance_key, display_name, worker_kind,
                   labels_json, state, registration_generation, created_at,
                   updated_at, last_heartbeat_at, revoked_at,
                   heartbeat_interval_seconds, degraded_after_seconds,
                   lost_after_seconds
            FROM agent_workers WHERE owner_id = ?
        """
        params: list[Any] = [owner_id]
        if deployment_id is not None:
            sql += " AND deployment_id = ?"
            params.append(deployment_id)
        sql += " ORDER BY created_at, id LIMIT ? OFFSET ?"
        params.extend((limit, offset))
        rows = self.database.connect().execute(sql, tuple(params)).fetchall()
        return [self._worker_from_row(row) for row in rows]

    def heartbeat(
        self, worker_id: str, *, credential: str, generation: int,
        sequence: int,
    ) -> dict[str, Any]:
        if not isinstance(credential, str) or not credential or len(credential) > 512:
            raise ValueError("Worker credential is invalid")
        if (isinstance(generation, bool) or not isinstance(generation, int)
                or not 1 <= generation <= 2147483647):
            raise ValueError("Worker registration generation is invalid")
        if (isinstance(sequence, bool) or not isinstance(sequence, int)
                or not 1 <= sequence <= 9223372036854775807):
            raise ValueError(
                "Worker heartbeat sequence must be a positive integer within 64-bit bounds"
            )
        dialect = getattr(self.database, "dialect", "sqlite")
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            worker = connection.execute(
                """
                SELECT id, owner_id, state, registration_generation,
                       last_heartbeat_sequence, revoked_at
                FROM agent_workers WHERE id = ?
                """ + lock,
                (worker_id,),
            ).fetchone()
            if worker is None:
                raise LookupError("Worker not found")
            if worker["revoked_at"] is not None or worker["state"] in _TERMINAL_STATES:
                raise PermissionError("Worker registration is revoked or stopped")
            if worker["state"] == "stopping":
                raise PermissionError("Worker registration is shutting down")
            if worker["registration_generation"] != generation:
                raise PermissionError("Stale worker registration generation")
            if sequence <= worker["last_heartbeat_sequence"]:
                raise PermissionError("Replayed or stale worker heartbeat sequence")
            credential_row = connection.execute(
                """
                SELECT id, token_hash, expires_at, revoked_at
                FROM agent_worker_credentials
                WHERE worker_id = ? AND owner_id = ? AND generation = ?
                """ + lock,
                (worker_id, worker["owner_id"], generation),
            ).fetchone()
            if credential_row is None or credential_row["revoked_at"] is not None:
                raise PermissionError("Worker credential is revoked")
            expiry_predicate = (
                "CAST(expires_at AS TIMESTAMPTZ) > CURRENT_TIMESTAMP"
                if dialect == "postgresql"
                else "julianday(expires_at) > julianday('now')"
            )
            valid = connection.execute(
                f"SELECT 1 FROM agent_worker_credentials WHERE id = ? AND {expiry_predicate}",
                (credential_row["id"],),
            ).fetchone()
            if valid is None:
                raise PermissionError("Worker credential has expired")
            supplied_hash = self._token_hash(credential)
            if not hmac.compare_digest(credential_row["token_hash"], supplied_hash):
                raise PermissionError("Worker credential is invalid")
            now = self._database_now(connection, dialect)
            old_state = worker["state"]
            next_state = "healthy" if old_state in {"starting", "healthy", "degraded"} else old_state
            connection.execute(
                """
                UPDATE agent_workers SET last_heartbeat_at = ?,
                    last_heartbeat_sequence = ?, state = ?, updated_at = ?
                WHERE id = ? AND owner_id = ? AND registration_generation = ?
                  AND last_heartbeat_sequence < ? AND revoked_at IS NULL
                """,
                (
                    now, sequence, next_state, now, worker_id,
                    worker["owner_id"], generation, sequence,
                ),
            )
            connection.execute(
                "UPDATE agent_worker_credentials SET last_used_at = ? WHERE id = ?",
                (now, credential_row["id"]),
            )
            if old_state != next_state:
                self._event(
                    connection,
                    owner_id=worker["owner_id"],
                    worker_id=worker_id,
                    event_type="state_changed",
                    details={
                        "from_state": old_state,
                        "to_state": next_state,
                        "reason": "authenticated heartbeat",
                    },
                    created_at=now,
                )
            connection.execute(
                """
                INSERT INTO agent_worker_heartbeat_events (
                    id, owner_id, worker_id, generation, sequence, received_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), worker["owner_id"], worker_id,
                 generation, sequence, now),
            )
        return self.get(worker["owner_id"], worker_id)

    def detect_liveness(self, owner_id: str) -> list[dict[str, Any]]:
        dialect = getattr(self.database, "dialect", "sqlite")
        changed: list[dict[str, Any]] = []
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            owner = connection.execute(
                "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL" + lock,
                (owner_id,),
            ).fetchone()
            if owner is None:
                raise LookupError("Owner account not found")
            now = self._database_now(connection, dialect)
            now_dt = datetime.fromisoformat(now.replace("Z", "+00:00"))
            if now_dt.tzinfo is None:
                now_dt = now_dt.replace(tzinfo=timezone.utc)
            rows = connection.execute(
                """
                SELECT id, owner_id, state, created_at, last_heartbeat_at,
                       degraded_after_seconds, lost_after_seconds
                FROM agent_workers
                WHERE owner_id = ? AND revoked_at IS NULL
                  AND state NOT IN ('stopping','stopped','lost')
                """ + lock,
                (owner_id,),
            ).fetchall()
            for row in rows:
                reference = row["last_heartbeat_at"] or row["created_at"]
                reference_dt = datetime.fromisoformat(
                    reference.replace("Z", "+00:00")
                )
                if reference_dt.tzinfo is None:
                    reference_dt = reference_dt.replace(tzinfo=timezone.utc)
                age_seconds = max(
                    0,
                    int((now_dt - reference_dt).total_seconds()),
                )
                target_state: str | None = None
                if age_seconds >= int(row["lost_after_seconds"]):
                    target_state = "lost"
                elif age_seconds >= int(row["degraded_after_seconds"]):
                    if row["state"] in {"starting", "healthy"}:
                        target_state = "degraded"
                if target_state is None:
                    continue
                connection.execute(
                    """
                    UPDATE agent_workers SET state = ?, updated_at = ?
                    WHERE owner_id = ? AND id = ? AND revoked_at IS NULL
                      AND state = ?
                    """,
                    (target_state, now, owner_id, row["id"], row["state"]),
                )
                if target_state == "lost":
                    connection.execute(
                        """
                        UPDATE agent_worker_credentials SET revoked_at = ?
                        WHERE owner_id = ? AND worker_id = ? AND revoked_at IS NULL
                        """,
                        (now, owner_id, row["id"]),
                    )
                    connection.execute(
                        "UPDATE agent_workers SET revoked_at = ? "
                        "WHERE owner_id = ? AND id = ?",
                        (now, owner_id, row["id"]),
                    )
                self._event(
                    connection,
                    owner_id=owner_id,
                    worker_id=row["id"],
                    event_type="state_changed",
                    details={
                        "from_state": row["state"],
                        "to_state": target_state,
                        "reason": "database-authoritative liveness detection",
                        "age_seconds": age_seconds,
                    },
                    created_at=now,
                )
                changed.append(self.get(owner_id, row["id"]))
        return changed

    def graceful_shutdown(
        self,
        worker_id: str,
        *,
        credential: str,
        generation: int,
        sequence: int,
        reason: str = "",
    ) -> dict[str, Any]:
        if not isinstance(credential, str) or not credential or len(credential) > 512:
            raise ValueError("Worker credential is invalid")
        if (isinstance(generation, bool) or not isinstance(generation, int)
                or not 1 <= generation <= 2147483647):
            raise ValueError("Worker registration generation is invalid")
        if (isinstance(sequence, bool) or not isinstance(sequence, int)
                or not 1 <= sequence <= 9223372036854775807):
            raise ValueError(
                "Worker heartbeat sequence must be a positive integer within 64-bit bounds"
            )
        if not isinstance(reason, str) or len(reason) > 500:
            raise ValueError("Shutdown reason must not exceed 500 characters")
        dialect = getattr(self.database, "dialect", "sqlite")
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            worker = connection.execute(
                """
                SELECT id, owner_id, state, registration_generation,
                       last_heartbeat_sequence, revoked_at
                FROM agent_workers WHERE id = ?
                """ + lock,
                (worker_id,),
            ).fetchone()
            if worker is None:
                raise LookupError("Worker not found")
            if worker["revoked_at"] is not None or worker["state"] in _TERMINAL_STATES:
                raise PermissionError("Worker registration is revoked or stopped")
            if worker["registration_generation"] != generation:
                raise PermissionError("Stale worker registration generation")
            if sequence <= worker["last_heartbeat_sequence"]:
                raise PermissionError("Replayed or stale worker heartbeat sequence")
            if worker["state"] == "stopping":
                raise PermissionError("Worker is already shutting down")
            credential_row = connection.execute(
                """
                SELECT id, token_hash, expires_at, revoked_at
                FROM agent_worker_credentials
                WHERE worker_id = ? AND owner_id = ? AND generation = ?
                """ + lock,
                (worker_id, worker["owner_id"], generation),
            ).fetchone()
            if credential_row is None or credential_row["revoked_at"] is not None:
                raise PermissionError("Worker credential is revoked")
            expiry_predicate = (
                "CAST(expires_at AS TIMESTAMPTZ) > CURRENT_TIMESTAMP"
                if dialect == "postgresql"
                else "julianday(expires_at) > julianday('now')"
            )
            valid = connection.execute(
                f"SELECT 1 FROM agent_worker_credentials WHERE id = ? AND {expiry_predicate}",
                (credential_row["id"],),
            ).fetchone()
            if valid is None:
                raise PermissionError("Worker credential has expired")
            if not hmac.compare_digest(
                credential_row["token_hash"],
                self._token_hash(credential),
            ):
                raise PermissionError("Worker credential is invalid")
            now = self._database_now(connection, dialect)
            old_state = worker["state"]
            connection.execute(
                """
                UPDATE agent_workers SET state = 'stopping',
                    last_heartbeat_at = ?, last_heartbeat_sequence = ?, updated_at = ?
                WHERE id = ? AND owner_id = ? AND registration_generation = ?
                  AND last_heartbeat_sequence < ? AND revoked_at IS NULL
                """,
                (
                    now, sequence, now, worker_id, worker["owner_id"],
                    generation, sequence,
                ),
            )
            connection.execute(
                "UPDATE agent_worker_credentials SET last_used_at = ? WHERE id = ?",
                (now, credential_row["id"]),
            )
            self._event(
                connection,
                owner_id=worker["owner_id"],
                worker_id=worker_id,
                event_type="state_changed",
                details={
                    "from_state": old_state,
                    "to_state": "stopping",
                    "reason": reason.strip() or "authenticated graceful shutdown",
                },
                created_at=now,
            )
            connection.execute(
                """
                INSERT INTO agent_worker_heartbeat_events (
                    id, owner_id, worker_id, generation, sequence, received_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()), worker["owner_id"], worker_id,
                    generation, sequence, now,
                ),
            )
        return self.get(worker["owner_id"], worker_id)

    def rotate_credential(
        self, owner_id: str, worker_id: str, *,
        credential_ttl_seconds: int = 86400,
    ) -> dict[str, Any]:
        if isinstance(credential_ttl_seconds, bool) or not 300 <= credential_ttl_seconds <= 7776000:
            raise ValueError("Worker credential TTL must be between 300 and 7776000 seconds")
        dialect = getattr(self.database, "dialect", "sqlite")
        raw_token = secrets.token_urlsafe(48)
        token_hash = self._token_hash(raw_token)
        credential_id = str(uuid.uuid4())
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            worker = connection.execute(
                """
                SELECT registration_generation, state, revoked_at
                FROM agent_workers WHERE owner_id = ? AND id = ?
                """ + lock,
                (owner_id, worker_id),
            ).fetchone()
            if worker is None:
                raise LookupError("Worker not found")
            if worker["revoked_at"] is not None or worker["state"] in _TERMINAL_STATES:
                raise PermissionError("Cannot rotate a revoked or stopped worker")
            if int(worker["registration_generation"]) >= 2147483647:
                raise ValueError("Worker registration generation limit reached")
            generation = int(worker["registration_generation"]) + 1
            now = self._database_now(connection, dialect)
            expires_at = (
                datetime.fromisoformat(now.replace("Z", "+00:00"))
                + timedelta(seconds=credential_ttl_seconds)
            ).isoformat()
            connection.execute(
                """
                UPDATE agent_worker_credentials SET revoked_at = ?
                WHERE worker_id = ? AND owner_id = ? AND revoked_at IS NULL
                """,
                (now, worker_id, owner_id),
            )
            connection.execute(
                """
                UPDATE agent_workers SET registration_generation = ?,
                    updated_at = ? WHERE id = ? AND owner_id = ?
                      AND registration_generation = ?
                """,
                (generation, now, worker_id, owner_id, worker["registration_generation"]),
            )
            connection.execute(
                """
                INSERT INTO agent_worker_credentials (
                    id, owner_id, worker_id, generation, token_hash,
                    created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (credential_id, owner_id, worker_id, generation, token_hash, now, expires_at),
            )
            self._event(
                connection, owner_id=owner_id, worker_id=worker_id,
                event_type="credential_rotated",
                details={"generation": generation}, created_at=now,
            )
        result = self.get(owner_id, worker_id)
        result["credential"] = raw_token
        result["credential_expires_at"] = expires_at
        return result

    def revoke(self, owner_id: str, worker_id: str, *, reason: str = "") -> dict[str, Any]:
        if not isinstance(reason, str) or len(reason) > 500:
            raise ValueError("Revocation reason must not exceed 500 characters")
        dialect = getattr(self.database, "dialect", "sqlite")
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            worker = connection.execute(
                """
                SELECT state, revoked_at FROM agent_workers
                WHERE owner_id = ? AND id = ?
                """ + lock,
                (owner_id, worker_id),
            ).fetchone()
            if worker is None:
                raise LookupError("Worker not found")
            if worker["revoked_at"] is not None:
                raise ValueError("Worker registration is already revoked")
            now = self._database_now(connection, dialect)
            revoked_state = "lost" if worker["state"] == "lost" else "stopped"
            connection.execute(
                """
                UPDATE agent_workers SET state = ?, revoked_at = ?, updated_at = ?
                WHERE owner_id = ? AND id = ? AND revoked_at IS NULL
                """,
                (revoked_state, now, now, owner_id, worker_id),
            )
            connection.execute(
                """
                UPDATE agent_worker_credentials SET revoked_at = ?
                WHERE owner_id = ? AND worker_id = ? AND revoked_at IS NULL
                """,
                (now, owner_id, worker_id),
            )
            self._event(
                connection, owner_id=owner_id, worker_id=worker_id,
                event_type="revoked", details={"reason": reason.strip()},
                created_at=now,
            )
        return self.get(owner_id, worker_id)

    def transition(
        self, owner_id: str, worker_id: str, *, target_state: str, reason: str = "",
    ) -> dict[str, Any]:
        if target_state not in _STATES:
            raise ValueError("Unknown worker lifecycle state")
        if not isinstance(reason, str) or len(reason) > 500:
            raise ValueError("Worker transition reason must not exceed 500 characters")
        allowed = {
            "starting": {"healthy", "degraded", "stopping", "stopped", "lost"},
            "healthy": {"degraded", "stopping", "stopped", "lost"},
            "degraded": {"healthy", "stopping", "stopped", "lost"},
            "stopping": {"stopped", "lost"},
            "stopped": set(),
            "lost": set(),
        }
        dialect = getattr(self.database, "dialect", "sqlite")
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            worker = connection.execute(
                "SELECT state, revoked_at FROM agent_workers WHERE owner_id = ? AND id = ?" + lock,
                (owner_id, worker_id),
            ).fetchone()
            if worker is None:
                raise LookupError("Worker not found")
            if worker["revoked_at"] is not None or target_state not in allowed[worker["state"]]:
                raise ValueError("Invalid worker lifecycle transition")
            now = self._database_now(connection, dialect)
            connection.execute(
                "UPDATE agent_workers SET state = ?, updated_at = ? WHERE owner_id = ? AND id = ?",
                (target_state, now, owner_id, worker_id),
            )
            if target_state in _TERMINAL_STATES:
                connection.execute(
                    """
                    UPDATE agent_worker_credentials SET revoked_at = ?
                    WHERE owner_id = ? AND worker_id = ? AND revoked_at IS NULL
                    """,
                    (now, owner_id, worker_id),
                )
            self._event(
                connection, owner_id=owner_id, worker_id=worker_id,
                event_type="state_changed",
                details={"from_state": worker["state"], "to_state": target_state,
                         "reason": reason.strip()},
                created_at=now,
            )
        return self.get(owner_id, worker_id)

    def list_events(
        self, owner_id: str, worker_id: str, *, limit: int = 100,
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("Worker event limit must be between 1 and 100")
        self.get(owner_id, worker_id)
        rows = self.database.connect().execute(
            """
            SELECT id, owner_id, worker_id, event_type, details_json, created_at
            FROM agent_worker_events
            WHERE owner_id = ? AND worker_id = ?
            ORDER BY created_at, id LIMIT ?
            """,
            (owner_id, worker_id, limit),
        ).fetchall()
        events = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            events.append(item)
        return events
