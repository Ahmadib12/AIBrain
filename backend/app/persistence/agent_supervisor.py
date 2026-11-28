from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.persistence.contracts import DatabaseProtocol


def _write_transaction(database):
    dialect = getattr(database, "dialect", "sqlite")
    if dialect not in {"sqlite", "postgresql"}:
        raise RuntimeError("Unsupported persistence dialect")
    return database.transaction(immediate=dialect == "sqlite")


class SupervisorLeaseRepository:
    """Database-backed exclusive authority for M17 supervisors."""

    def __init__(self, database: DatabaseProtocol) -> None:
        self.database = database

    @staticmethod
    def _validate_scope(owner_id: str, deployment_id: str, supervisor_id: str) -> None:
        if not isinstance(owner_id, str) or not owner_id:
            raise ValueError("Owner ID is required")
        if not isinstance(deployment_id, str) or not 1 <= len(deployment_id.strip()) <= 128:
            raise ValueError("Deployment ID must contain 1 to 128 characters")
        if not isinstance(supervisor_id, str) or not 1 <= len(supervisor_id.strip()) <= 128:
            raise ValueError("Supervisor ID must contain 1 to 128 characters")

    @staticmethod
    def _database_now(connection, dialect: str) -> datetime:
        if dialect == "postgresql":
            row = connection.execute(
                "SELECT CURRENT_TIMESTAMP AS current_time"
            ).fetchone()
            value = row["current_time"]
            if isinstance(value, datetime):
                return value.astimezone(timezone.utc)
            parsed = datetime.fromisoformat(str(value))
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        row = connection.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now') AS current_time"
        ).fetchone()
        parsed = datetime.fromisoformat(row["current_time"])
        return parsed.replace(tzinfo=timezone.utc)

    def _event(
        self,
        connection,
        *,
        owner_id: str,
        deployment_id: str,
        supervisor_id: str,
        generation: int,
        fencing_token: str,
        event_type: str,
        details: dict[str, Any],
        created_at: datetime,
    ) -> None:
        connection.execute(
            """
            INSERT INTO agent_supervisor_lease_events (
                id, owner_id, deployment_id, supervisor_id, generation,
                fencing_token, event_type, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                owner_id,
                deployment_id,
                supervisor_id,
                generation,
                fencing_token,
                event_type,
                json.dumps(details, sort_keys=True, separators=(",", ":"), allow_nan=False),
                created_at.isoformat(),
            ),
        )

    @staticmethod
    def _lease_from_row(row) -> dict[str, Any]:
        return dict(row)

    def acquire(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        supervisor_id: str,
        lease_seconds: int = 30,
    ) -> dict[str, Any]:
        self._validate_scope(owner_id, deployment_id, supervisor_id)
        if isinstance(lease_seconds, bool) or not 5 <= lease_seconds <= 3600:
            raise ValueError("Supervisor lease seconds must be between 5 and 3600")
        deployment_id = deployment_id.strip()
        supervisor_id = supervisor_id.strip()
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
            now = self._database_now(connection, dialect)
            lease = connection.execute(
                """
                SELECT * FROM agent_supervisor_leases
                WHERE owner_id = ? AND deployment_id = ?
                """ + lock,
                (owner_id, deployment_id),
            ).fetchone()

            if lease is not None:
                expires = datetime.fromisoformat(str(lease["expires_at"]).replace("Z", "+00:00"))
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                active = lease["released_at"] is None and expires > now
                if active:
                    if (
                        lease["supervisor_id"] == supervisor_id
                        and lease["fencing_token"] is not None
                    ):
                        expires_at = now + timedelta(seconds=lease_seconds)
                        cursor = connection.execute(
                            """
                            UPDATE agent_supervisor_leases
                            SET expires_at = ?, renewed_at = ?
                            WHERE owner_id = ? AND deployment_id = ?
                              AND supervisor_id = ? AND generation = ?
                              AND fencing_token = ? AND released_at IS NULL
                              AND expires_at > ?
                            """,
                            (
                                expires_at.isoformat(), now.isoformat(),
                                owner_id, deployment_id, supervisor_id,
                                lease["generation"], lease["fencing_token"],
                                now.isoformat(),
                            ),
                        )
                        if cursor.rowcount != 1:
                            raise PermissionError("Supervisor lease changed during renewal")
                        self._event(
                            connection,
                            owner_id=owner_id,
                            deployment_id=deployment_id,
                            supervisor_id=supervisor_id,
                            generation=int(lease["generation"]),
                            fencing_token=lease["fencing_token"],
                            event_type="renewed",
                            details={
                                "lease_seconds": lease_seconds,
                                "expires_at": expires_at.isoformat(),
                                "via": "acquire",
                            },
                            created_at=now,
                        )
                        row = connection.execute(
                            "SELECT * FROM agent_supervisor_leases "
                            "WHERE owner_id = ? AND deployment_id = ?",
                            (owner_id, deployment_id),
                        ).fetchone()
                        return self._lease_from_row(row)
                    raise PermissionError("Deployment supervisor lease is already held")

            if lease is None:
                generation = 1
                event_type = "acquired"
            else:
                generation = int(lease["generation"]) + 1
                event_type = "taken_over"

            token = secrets.token_urlsafe(48)
            expires_at = now + timedelta(seconds=lease_seconds)
            expires_text = expires_at.isoformat()

            if lease is None:
                connection.execute(
                    """
                    INSERT INTO agent_supervisor_leases (
                        owner_id, deployment_id, supervisor_id, generation,
                        fencing_token, expires_at, acquired_at, renewed_at, released_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        owner_id, deployment_id, supervisor_id, generation,
                        token, expires_text, now.isoformat(), now.isoformat(),
                    ),
                )
            else:
                cursor = connection.execute(
                    """
                    UPDATE agent_supervisor_leases
                    SET supervisor_id = ?, generation = ?, fencing_token = ?,
                        expires_at = ?, acquired_at = ?, renewed_at = ?, released_at = NULL
                    WHERE owner_id = ? AND deployment_id = ?
                      AND generation = ? AND (
                        released_at IS NOT NULL OR expires_at <= ?
                      )
                    """,
                    (
                        supervisor_id, generation, token, expires_text,
                        now.isoformat(), now.isoformat(),
                        owner_id, deployment_id, lease["generation"], now.isoformat(),
                    ),
                )
                if cursor.rowcount != 1:
                    raise PermissionError("Supervisor lease changed during acquisition")

            self._event(
                connection,
                owner_id=owner_id,
                deployment_id=deployment_id,
                supervisor_id=supervisor_id,
                generation=generation,
                fencing_token=token,
                event_type=event_type,
                details={"lease_seconds": lease_seconds, "expires_at": expires_text},
                created_at=now,
            )
            row = connection.execute(
                "SELECT * FROM agent_supervisor_leases "
                "WHERE owner_id = ? AND deployment_id = ?",
                (owner_id, deployment_id),
            ).fetchone()
        return self._lease_from_row(row)

    def require_authority(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        supervisor_id: str,
        generation: int,
        fencing_token: str,
    ) -> dict[str, Any]:
        self._validate_scope(owner_id, deployment_id, supervisor_id)
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
            raise PermissionError("Supervisor generation is invalid")
        if not isinstance(fencing_token, str) or len(fencing_token) < 32:
            raise PermissionError("Supervisor fencing token is invalid")
        dialect = getattr(self.database, "dialect", "sqlite")
        connection = self.database.connect()
        now = self._database_now(connection, dialect)
        row = connection.execute(
            """
            SELECT * FROM agent_supervisor_leases
            WHERE owner_id = ? AND deployment_id = ?
              AND supervisor_id = ? AND generation = ? AND fencing_token = ?
              AND released_at IS NULL
            """,
            (owner_id, deployment_id.strip(), supervisor_id.strip(), generation, fencing_token),
        ).fetchone()
        if row is None:
            raise PermissionError("Supervisor is no longer current")
        expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= now:
            raise PermissionError("Supervisor lease has expired")
        return self._lease_from_row(row)

    def renew(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        supervisor_id: str,
        generation: int,
        fencing_token: str,
        lease_seconds: int = 30,
    ) -> dict[str, Any]:
        if isinstance(lease_seconds, bool) or not 5 <= lease_seconds <= 3600:
            raise ValueError("Supervisor lease seconds must be between 5 and 3600")
        dialect = getattr(self.database, "dialect", "sqlite")
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            lease = connection.execute(
                """
                SELECT * FROM agent_supervisor_leases
                WHERE owner_id = ? AND deployment_id = ?
                """ + lock,
                (owner_id, deployment_id.strip()),
            ).fetchone()
            if lease is None:
                raise LookupError("Supervisor lease not found")
            now = self._database_now(connection, dialect)
            if (
                lease["released_at"] is not None
                or lease["supervisor_id"] != supervisor_id
                or int(lease["generation"]) != generation
                or lease["fencing_token"] != fencing_token
            ):
                raise PermissionError("Supervisor is no longer current")
            expires = datetime.fromisoformat(str(lease["expires_at"]).replace("Z", "+00:00"))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= now:
                raise PermissionError("Supervisor lease has expired")
            expires_at = now + timedelta(seconds=lease_seconds)
            cursor = connection.execute(
                """
                UPDATE agent_supervisor_leases
                SET expires_at = ?, renewed_at = ?
                WHERE owner_id = ? AND deployment_id = ?
                  AND supervisor_id = ? AND generation = ? AND fencing_token = ?
                  AND released_at IS NULL AND expires_at > ?
                """,
                (
                    expires_at.isoformat(), now.isoformat(),
                    owner_id, deployment_id.strip(),
                    supervisor_id, generation, fencing_token, now.isoformat(),
                ),
            )
            if cursor.rowcount != 1:
                raise PermissionError("Supervisor lease changed before renewal")
            self._event(
                connection,
                owner_id=owner_id,
                deployment_id=deployment_id.strip(),
                supervisor_id=supervisor_id,
                generation=generation,
                fencing_token=fencing_token,
                event_type="renewed",
                details={"lease_seconds": lease_seconds, "expires_at": expires_at.isoformat()},
                created_at=now,
            )
            row = connection.execute(
                "SELECT * FROM agent_supervisor_leases "
                "WHERE owner_id = ? AND deployment_id = ?",
                (owner_id, deployment_id.strip()),
            ).fetchone()
        return self._lease_from_row(row)

    def release(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        supervisor_id: str,
        generation: int,
        fencing_token: str,
    ) -> dict[str, Any]:
        dialect = getattr(self.database, "dialect", "sqlite")
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            lease = connection.execute(
                """
                SELECT * FROM agent_supervisor_leases
                WHERE owner_id = ? AND deployment_id = ?
                """ + lock,
                (owner_id, deployment_id.strip()),
            ).fetchone()
            if lease is None:
                raise LookupError("Supervisor lease not found")
            if (
                lease["released_at"] is not None
                or lease["supervisor_id"] != supervisor_id
                or int(lease["generation"]) != generation
                or lease["fencing_token"] != fencing_token
            ):
                raise PermissionError("Supervisor is no longer current")
            now = self._database_now(connection, dialect)
            expires = datetime.fromisoformat(str(lease["expires_at"]).replace("Z", "+00:00"))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= now:
                raise PermissionError("Supervisor lease has expired")
            cursor = connection.execute(
                """
                UPDATE agent_supervisor_leases SET released_at = ?, renewed_at = ?
                WHERE owner_id = ? AND deployment_id = ?
                  AND supervisor_id = ? AND generation = ? AND fencing_token = ?
                  AND released_at IS NULL AND expires_at > ?
                """,
                (
                    now.isoformat(), now.isoformat(),
                    owner_id, deployment_id.strip(),
                    supervisor_id, generation, fencing_token, now.isoformat(),
                ),
            )
            if cursor.rowcount != 1:
                raise PermissionError("Supervisor lease changed before release")
            self._event(
                connection,
                owner_id=owner_id,
                deployment_id=deployment_id.strip(),
                supervisor_id=supervisor_id,
                generation=generation,
                fencing_token=fencing_token,
                event_type="released",
                details={"released_at": now.isoformat()},
                created_at=now,
            )
            row = connection.execute(
                "SELECT * FROM agent_supervisor_leases "
                "WHERE owner_id = ? AND deployment_id = ?",
                (owner_id, deployment_id.strip()),
            ).fetchone()
        return self._lease_from_row(row)

    def get(
        self,
        owner_id: str,
        *,
        deployment_id: str,
    ) -> dict[str, Any]:
        row = self.database.connect().execute(
            "SELECT * FROM agent_supervisor_leases "
            "WHERE owner_id = ? AND deployment_id = ?",
            (owner_id, deployment_id.strip()),
        ).fetchone()
        if row is None:
            raise LookupError("Supervisor lease not found")
        return self._lease_from_row(row)

    def list_events(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("Lease event limit must be between 1 and 100")
        rows = self.database.connect().execute(
            """
            SELECT id, owner_id, deployment_id, supervisor_id, generation,
                   fencing_token, event_type, details_json, created_at
            FROM agent_supervisor_lease_events
            WHERE owner_id = ? AND deployment_id = ?
            ORDER BY created_at, id LIMIT ?
            """,
            (owner_id, deployment_id.strip(), limit),
        ).fetchall()
        events = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            events.append(item)
        return events

    def reconcile_lost_worker(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        worker_id: str,
        supervisor_id: str,
        generation: int,
        fencing_token: str,
    ) -> dict[str, Any]:
        """Reconcile a lost worker without repeating uncertain side effects."""
        authority = self.require_authority(
            owner_id,
            deployment_id=deployment_id,
            supervisor_id=supervisor_id,
            generation=generation,
            fencing_token=fencing_token,
        )
        dialect = getattr(self.database, "dialect", "sqlite")
        requeued = 0
        unknown = 0
        already_reconciled = 0

        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if dialect == "postgresql" else ""
            worker = connection.execute(
                """
                SELECT id, owner_id, deployment_id, state, revoked_at
                FROM agent_workers
                WHERE owner_id = ? AND id = ?
                """ + lock,
                (owner_id, worker_id),
            ).fetchone()
            if worker is None:
                raise LookupError("Worker not found")
            if worker["deployment_id"] != deployment_id.strip():
                raise PermissionError("Worker is outside supervisor deployment scope")
            if worker["state"] != "lost" or worker["revoked_at"] is None:
                raise PermissionError("Worker is not confirmed lost")

            now = self._database_now(connection, dialect)
            tasks = connection.execute(
                """
                SELECT id, agent_id, status, claimed_by, lease_token,
                       lease_generation, lease_expires_at
                FROM agent_tasks
                WHERE user_id = ? AND claimed_by = ? AND status = 'in_progress'
                """ + lock,
                (owner_id, worker_id),
            ).fetchall()

            for task in tasks:
                if (
                    task["lease_expires_at"] is None
                    or datetime.fromisoformat(
                        str(task["lease_expires_at"]).replace("Z", "+00:00")
                    ) > now
                ):
                    already_reconciled += 1
                    connection.execute(
                        """
                        INSERT INTO agent_worker_reconciliation_events (
                            id, owner_id, worker_id, deployment_id,
                            supervisor_generation, supervisor_fencing_token,
                            task_id, run_id, outcome, details_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'already_reconciled', ?, ?)
                        """,
                        (
                            str(uuid.uuid4()), owner_id, worker_id,
                            deployment_id.strip(), authority["generation"],
                            fencing_token, task["id"],
                            json.dumps(
                                {"reason": "task lease not expired"},
                                sort_keys=True,
                                separators=(",", ":"),
                                allow_nan=False,
                            ),
                            now.isoformat(),
                        ),
                    )
                    continue

                runs = connection.execute(
                    """
                    SELECT id, status FROM agent_runs
                    WHERE user_id = ? AND task_id = ?
                    """,
                    (owner_id, task["id"]),
                ).fetchall()
                uncertain = False
                run_id = None
                for run in runs:
                    run_id = run["id"]
                    if run["status"] in {"running", "failed"}:
                        uncertain = True
                    steps = connection.execute(
                        """
                        SELECT status, tool_request_id
                        FROM agent_run_steps
                        WHERE user_id = ? AND run_id = ?
                        """,
                        (owner_id, run["id"]),
                    ).fetchall()
                    if any(
                        step["status"] == "running"
                        or step["tool_request_id"] is not None
                        for step in steps
                    ):
                        uncertain = True
                    dispatches = connection.execute(
                        """
                        SELECT status
                        FROM agent_run_integration_dispatches
                        WHERE user_id = ? AND run_id = ?
                        """,
                        (owner_id, run["id"]),
                    ).fetchall()
                    if any(
                        dispatch["status"] in {
                            "dispatch_started",
                            "outcome_unknown",
                        }
                        for dispatch in dispatches
                    ):
                        uncertain = True

                if uncertain:
                    unknown += 1
                    connection.execute(
                        """
                        INSERT INTO agent_worker_reconciliation_events (
                            id, owner_id, worker_id, deployment_id,
                            supervisor_generation, supervisor_fencing_token,
                            task_id, run_id, outcome, details_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'outcome_unknown', ?, ?)
                        """,
                        (
                            str(uuid.uuid4()), owner_id, worker_id,
                            deployment_id.strip(), authority["generation"],
                            fencing_token, task["id"], run_id,
                            json.dumps(
                                {
                                    "automatic_retry": False,
                                    "reason": "external_or_inflight_evidence_requires_reconciliation",
                                },
                                sort_keys=True,
                                separators=(",", ":"),
                                allow_nan=False,
                            ),
                            now.isoformat(),
                        ),
                    )
                    continue

                details = {
                    "from_status": "in_progress",
                    "to_status": "assigned",
                    "reason": "lost_worker_reconciled_before_dispatch",
                    "previous_worker_id": worker_id,
                    "previous_lease_generation": task["lease_generation"],
                    "automatic_retry": False,
                }
                connection.execute(
                    """
                    INSERT INTO agent_task_events (
                        id, user_id, task_id, actor_user_id, event_type,
                        details_json, created_at
                    ) VALUES (?, ?, ?, ?, 'requeued', ?, ?)
                    """,
                    (
                        str(uuid.uuid4()), owner_id, task["id"], owner_id,
                        json.dumps(details, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        now.isoformat(),
                    ),
                )
                cursor = connection.execute(
                    """
                    UPDATE agent_tasks SET status = 'assigned', updated_at = ?,
                        claimed_by = NULL, claimed_at = NULL, lease_token = NULL,
                        lease_expires_at = NULL, heartbeat_at = NULL
                    WHERE id = ? AND user_id = ? AND status = 'in_progress'
                      AND claimed_by = ? AND lease_token = ?
                    """,
                    (
                        now.isoformat(), task["id"], owner_id,
                        worker_id, task["lease_token"],
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                connection.execute(
                    """
                    INSERT INTO agent_worker_reconciliation_events (
                        id, owner_id, worker_id, deployment_id,
                        supervisor_generation, supervisor_fencing_token,
                        task_id, run_id, outcome, details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'requeued', ?, ?)
                    """,
                    (
                        str(uuid.uuid4()), owner_id, worker_id,
                        deployment_id.strip(), authority["generation"],
                        fencing_token, task["id"],
                        json.dumps(
                            {"automatic_retry": False, "reason": "never_dispatched"},
                            sort_keys=True,
                            separators=(",", ":"),
                            allow_nan=False,
                        ),
                        now.isoformat(),
                    ),
                )
                requeued += 1

        return {
            "worker_id": worker_id,
            "supervisor_generation": authority["generation"],
            "requeued": requeued,
            "outcome_unknown": unknown,
            "already_reconciled": already_reconciled,
        }

    def status(
        self,
        owner_id: str,
        *,
        deployment_id: str,
    ) -> dict[str, Any]:
        connection = self.database.connect()
        lease = connection.execute(
            "SELECT * FROM agent_supervisor_leases "
            "WHERE owner_id = ? AND deployment_id = ?",
            (owner_id, deployment_id.strip()),
        ).fetchone()
        workers = connection.execute(
            """
            SELECT state, COUNT(*) AS count
            FROM agent_workers
            WHERE owner_id = ? AND deployment_id = ?
            GROUP BY state
            """,
            (owner_id, deployment_id.strip()),
        ).fetchall()
        counts = {str(row["state"]): int(row["count"]) for row in workers}
        recovery = connection.execute(
            """
            SELECT outcome, COUNT(*) AS count
            FROM agent_worker_reconciliation_events
            WHERE owner_id = ? AND deployment_id = ?
            GROUP BY outcome
            """,
            (owner_id, deployment_id.strip()),
        ).fetchall()
        recovery_counts = {
            str(row["outcome"]): int(row["count"])
            for row in recovery
        }
        now = self._database_now(connection, getattr(self.database, "dialect", "sqlite"))
        lease_status = "none"
        if lease is not None:
            expires = datetime.fromisoformat(
                str(lease["expires_at"]).replace("Z", "+00:00")
            )
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if lease["released_at"] is not None:
                lease_status = "released"
            elif expires <= now:
                lease_status = "expired"
            else:
                lease_status = "active"
        return {
            "deployment_id": deployment_id.strip(),
            "lease_status": lease_status,
            "lease_generation": int(lease["generation"]) if lease is not None else None,
            "lease_expires_at": lease["expires_at"] if lease is not None else None,
            "worker_counts": counts,
            "recovery_counts": recovery_counts,
        }

    def operator_reconcile_lost_worker(
        self,
        owner_id: str,
        *,
        deployment_id: str,
        worker_id: str,
        operator_id: str,
    ) -> dict[str, Any]:
        lease = self.acquire(
            owner_id,
            deployment_id=deployment_id,
            supervisor_id=f"operator-{operator_id}",
            lease_seconds=30,
        )
        return self.reconcile_lost_worker(
            owner_id,
            deployment_id=deployment_id,
            worker_id=worker_id,
            supervisor_id=lease["supervisor_id"],
            generation=lease["generation"],
            fencing_token=lease["fencing_token"],
        )
