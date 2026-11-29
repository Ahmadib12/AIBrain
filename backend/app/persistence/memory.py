import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.persistence.contracts import DatabaseProtocol
from backend.app.persistence.validation import validate_personal_payload


_TOKEN_PATTERN = re.compile(r"[^\W_]{2,}", re.UNICODE)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_text(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat()


class MemoryRepository:
    """Owner-scoped memory storage gated by an explicit, revocable consent."""

    POLICY_VERSION = 1
    DEFAULT_RETENTION_DAYS = 365
    MAX_RETENTION_DAYS = 3650

    def __init__(self, database: DatabaseProtocol) -> None:
        self.database = database

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

    def _change_event(
        self,
        connection,
        *,
        user_id: str,
        memory_id: str | None,
        stable_identity: str | None,
        device_id: str | None,
        operation: str,
        version: int,
        details: dict[str, Any],
    ) -> None:
        connection.execute(
            """
            INSERT INTO memory_change_events (
                id, user_id, memory_id, stable_identity, device_id,
                operation, version, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                user_id,
                memory_id,
                stable_identity,
                device_id,
                operation,
                version,
                self._json(details),
                _utc_text(),
            ),
        )

    def consent_status(self, user_id: str) -> dict[str, Any]:
        row = self.database.connect().execute(
            """
            SELECT id, purpose, policy_version, retention_days,
                   granted_at, revoked_at
            FROM memory_consents
            WHERE user_id = ? AND purpose = 'personal_memory'
            ORDER BY granted_at DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if row is None:
            return {
                "status": "not_granted",
                "enabled": False,
                "policy_version": self.POLICY_VERSION,
                "retention_days": self.DEFAULT_RETENTION_DAYS,
                "granted_at": None,
                "revoked_at": None,
            }
        enabled = row["revoked_at"] is None
        return {
            "status": "active" if enabled else "revoked",
            "enabled": enabled,
            "policy_version": row["policy_version"],
            "retention_days": row["retention_days"],
            "granted_at": row["granted_at"],
            "revoked_at": row["revoked_at"],
        }

    def grant_consent(
        self,
        user_id: str,
        *,
        retention_days: int | None = DEFAULT_RETENTION_DAYS,
    ) -> dict[str, Any]:
        self._validate_retention_days(retention_days)
        with self.database.transaction(immediate=True):
            connection = self.database.connect()
            active_user = connection.execute(
                "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
            if active_user is None:
                raise sqlite3.IntegrityError("user account is not active")
            existing = connection.execute(
                """
                SELECT id FROM memory_consents
                WHERE user_id = ? AND purpose = 'personal_memory'
                  AND revoked_at IS NULL
                """,
                (user_id,),
            ).fetchone()
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO memory_consents (
                        id, user_id, purpose, policy_version,
                        retention_days, granted_at, revoked_at
                    )
                    VALUES (?, ?, 'personal_memory', ?, ?, ?, NULL)
                    """,
                    (
                        str(uuid.uuid4()),
                        user_id,
                        self.POLICY_VERSION,
                        retention_days,
                        _utc_text(),
                    ),
                )
        return self.consent_status(user_id)

    def revoke_consent(
        self,
        user_id: str,
        *,
        purge_existing: bool = False,
    ) -> dict[str, Any]:
        deleted_count = 0
        with self.database.transaction(immediate=True):
            connection = self.database.connect()
            consent = connection.execute(
                """
                SELECT id FROM memory_consents
                WHERE user_id = ? AND purpose = 'personal_memory'
                  AND revoked_at IS NULL
                """,
                (user_id,),
            ).fetchone()
            if consent is not None:
                connection.execute(
                    "UPDATE memory_consents SET revoked_at = ? WHERE id = ?",
                    (_utc_text(), consent["id"]),
                )
            if purge_existing:
                # Purge every generation, including records locked by an
                # earlier revoked consent and legacy unbound records.
                cursor = connection.execute(
                    "DELETE FROM memory_items WHERE user_id = ?",
                    (user_id,),
                )
                deleted_count = cursor.rowcount
        return {
            **self.consent_status(user_id),
            "revoked": consent is not None,
            "deleted_memories": deleted_count,
        }

    def set_retention_policy(
        self,
        user_id: str,
        *,
        retention_days: int | None,
    ) -> dict[str, Any]:
        self._validate_retention_days(retention_days)
        with self.database.transaction(immediate=True):
            connection = self.database.connect()
            consent = connection.execute(
                """
                SELECT id FROM memory_consents
                WHERE user_id = ? AND purpose = 'personal_memory'
                  AND revoked_at IS NULL
                """,
                (user_id,),
            ).fetchone()
            if consent is None:
                raise PermissionError("Active memory consent is required")
            connection.execute(
                "UPDATE memory_consents SET retention_days = ? WHERE id = ?",
                (retention_days, consent["id"]),
            )
            if retention_days is not None:
                rows = connection.execute(
                    """
                    SELECT id, created_at, expires_at FROM memory_items
                    WHERE user_id = ? AND consent_id = ?
                    """,
                    (user_id, consent["id"]),
                ).fetchall()
                for row in rows:
                    try:
                        created = self._parse_timestamp(row["created_at"])
                    except ValueError:
                        continue
                    policy_expiry = created + timedelta(days=retention_days)
                    current_expiry = row["expires_at"]
                    if current_expiry is not None:
                        try:
                            if self._parse_timestamp(current_expiry) <= policy_expiry:
                                continue
                        except ValueError:
                            pass
                    connection.execute(
                        "UPDATE memory_items SET expires_at = ? "
                        "WHERE id = ? AND user_id = ?",
                        (_utc_text(policy_expiry), row["id"], user_id),
                    )
        return self.consent_status(user_id)

    @classmethod
    def _validate_retention_days(cls, value: int | None) -> None:
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 1 <= value <= cls.MAX_RETENTION_DAYS
        ):
            raise ValueError("Retention must be between 1 and 3650 days or null")

    @staticmethod
    def _parse_timestamp(value: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError) as error:
            raise ValueError("Invalid timestamp") from error
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _is_expired(cls, expires_at: str | None) -> bool:
        if expires_at is None:
            return False
        try:
            return cls._parse_timestamp(expires_at) <= _utc_now()
        except ValueError:
            return True

    def _active_consent(
        self,
        user_id: str,
        *,
        require_active_user: bool = False,
    ):
        connection = self.database.connect()
        user = connection.execute(
            "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL",
            (user_id,),
        ).fetchone()
        if user is None:
            if require_active_user:
                # Preserve the database-level deleted-account boundary for
                # writes that raced with account deletion.
                raise sqlite3.IntegrityError("user account is not active")
            return None
        return connection.execute(
            """
            SELECT id, retention_days FROM memory_consents
            WHERE user_id = ? AND purpose = 'personal_memory'
              AND revoked_at IS NULL
            """,
            (user_id,),
        ).fetchone()

    def create(
        self,
        user_id: str,
        *,
        memory_type: str,
        key: str,
        value: object,
        source: str,
        confidence: float,
        expires_at: str | None = None,
        provenance: dict[str, Any] | None = None,
        fact_status: str = "confirmed",
        importance: float = 0.5,
        stable_identity: str | None = None,
        device_id: str | None = None,
    ) -> dict:
        if memory_type not in {"preference", "goal", "context", "project"}:
            raise ValueError("Unknown memory type")
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise ValueError("Invalid memory key")
        if not isinstance(source, str) or not source.strip() or len(source) > 100:
            raise ValueError("Invalid memory source")
        validate_personal_payload(key)
        validate_personal_payload(source)
        if fact_status not in {"confirmed", "inferred", "candidate", "contradicted"}:
            raise ValueError("Unknown memory fact status")
        if isinstance(importance, bool) or not 0.0 <= importance <= 1.0:
            raise ValueError("Memory importance must be between zero and one")
        if provenance is None:
            provenance = {"origin": "user", "source": source.strip()}
        if not isinstance(provenance, dict):
            raise ValueError("Memory provenance must be an object")
        validate_personal_payload(provenance)
        if stable_identity is not None:
            if not isinstance(stable_identity, str) or not 1 <= len(stable_identity) <= 200:
                raise ValueError("Stable memory identity is invalid")
        if device_id is not None:
            if not isinstance(device_id, str) or not 1 <= len(device_id) <= 100:
                raise ValueError("Memory device identity is invalid")
        if isinstance(confidence, bool) or not 0.0 <= confidence <= 1.0:
            raise ValueError("Confidence must be between zero and one")
        validate_personal_payload(value)

        memory_id = str(uuid.uuid4())
        now = _utc_now()
        with self.database.transaction(immediate=True):
            consent = self._active_consent(
                user_id,
                require_active_user=True,
            )
            if consent is None:
                raise PermissionError("Explicit memory consent is required")
            policy_expiry = (
                now + timedelta(days=consent["retention_days"])
                if consent["retention_days"] is not None
                else None
            )
            if expires_at is not None:
                parsed_expiry = self._parse_timestamp(expires_at)
                if policy_expiry is not None:
                    parsed_expiry = min(parsed_expiry, policy_expiry)
                resolved_expiry = _utc_text(parsed_expiry)
            elif policy_expiry is not None:
                resolved_expiry = _utc_text(policy_expiry)
            else:
                resolved_expiry = None
            self.database.connect().execute(
                """
                INSERT INTO memory_items (
                    id, user_id, memory_type, key, value_json, source,
                    confidence, status, expires_at, created_at, updated_at,
                    consent_id, provenance_json, fact_status, importance,
                    version, stable_identity
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?,
                        ?, ?, ?, 1, ?)
                """,
                (
                    memory_id,
                    user_id,
                    memory_type,
                    key.strip(),
                    json.dumps(value, ensure_ascii=False, allow_nan=False),
                    source.strip(),
                    confidence,
                    resolved_expiry,
                    _utc_text(now),
                    _utc_text(now),
                    consent["id"],
                    self._json(provenance),
                    fact_status,
                    importance,
                    stable_identity,
                ),
            )
            self._change_event(
                self.database.connect(),
                user_id=user_id,
                memory_id=memory_id,
                stable_identity=stable_identity,
                device_id=device_id,
                operation="created",
                version=1,
                details={
                    "memory_type": memory_type,
                    "key": key.strip(),
                    "fact_status": fact_status,
                    "importance": importance,
                },
            )
        row = self.database.connect().execute(
            "SELECT * FROM memory_items WHERE id = ? AND user_id = ?",
            (memory_id, user_id),
        ).fetchone()
        if row is None:
            raise LookupError("Memory not found")
        return self._to_dict(row)

    def get(self, user_id: str, memory_id: str) -> dict:
        """Return an owner's saved record even when consent has been revoked."""
        self._purge_expired_for_user(user_id)
        row = self.database.connect().execute(
            """
            SELECT * FROM memory_items
            WHERE id = ? AND user_id = ? AND status = 'active'
            """,
            (memory_id, user_id),
        ).fetchone()
        if row is None:
            raise LookupError("Memory not found")
        return self._to_dict(row)

    def list(self, user_id: str) -> tuple[dict, ...]:
        """List owner-held records; consent only gates assistant retrieval."""
        self._purge_expired_for_user(user_id)
        rows = self.database.connect().execute(
            """
            SELECT * FROM memory_items
            WHERE user_id = ? AND status = 'active'
            ORDER BY updated_at DESC
            """,
            (user_id,),
        ).fetchall()
        return tuple(self._to_dict(row) for row in rows)

    def approved_digital_twin_records(self, user_id: str) -> dict[str, Any]:
        """Read profile records and active consent in one SQL snapshot.

        Unlike owner-review listing, this method never returns records from a
        revoked consent generation. The single joined query closes the
        consent-check/list race for assistant-facing profile assembly.
        """
        self._purge_expired_for_user(user_id)
        rows = self.database.connect().execute(
            """
            SELECT c.policy_version, m.*
            FROM memory_consents AS c
            JOIN users AS u ON u.id = c.user_id
            LEFT JOIN memory_items AS m
              ON m.user_id = c.user_id
             AND m.consent_id = c.id
             AND m.status = 'active'
            WHERE c.user_id = ?
              AND c.purpose = 'personal_memory'
              AND c.revoked_at IS NULL
              AND u.deleted_at IS NULL
            ORDER BY m.updated_at DESC, m.id
            """,
            (user_id,),
        ).fetchall()
        if not rows:
            raise PermissionError("Active personal-memory consent is required")
        records = [
            self._to_dict(row)
            for row in rows
            if row["id"] is not None
        ]
        return {
            "policy_version": rows[0]["policy_version"],
            "records": records,
        }

    def retrieve(
        self,
        user_id: str,
        *,
        query: str,
        limit: int = 5,
    ) -> tuple[dict[str, Any], ...]:
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ValueError("Memory search query must contain 1 to 500 characters")
        validate_personal_payload(query)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("Memory result limit must be between 1 and 10")
        query_terms = set(_TOKEN_PATTERN.findall(query.casefold()))
        if not query_terms:
            return ()
        self._purge_expired_for_user(user_id)
        rows = self.database.connect().execute(
            """
            SELECT m.* FROM memory_items AS m
            JOIN memory_consents AS c
              ON c.id = m.consent_id AND c.user_id = m.user_id
            JOIN users AS u ON u.id = m.user_id
            WHERE m.user_id = ?
              AND m.status = 'active'
              AND c.purpose = 'personal_memory'
              AND c.revoked_at IS NULL
              AND u.deleted_at IS NULL
            ORDER BY m.updated_at DESC
            """,
            (user_id,),
        ).fetchall()
        ranked: list[tuple[float, str, dict[str, Any]]] = []
        for row in rows:
            memory = self._to_dict(row)
            searchable = " ".join((
                memory["memory_type"],
                memory["key"],
                json.dumps(memory["value"], ensure_ascii=False, sort_keys=True),
            )).casefold()
            terms = set(_TOKEN_PATTERN.findall(searchable))
            overlap = query_terms.intersection(terms)
            if not overlap:
                continue
            score = len(overlap) / len(query_terms)
            ranked.append((score, memory["updated_at"], memory))
        ranked.sort(
            key=lambda item: (
                -item[0],
                -self._parse_timestamp(item[1]).timestamp(),
                item[2]["id"],
            )
        )
        return tuple({
            **memory,
            "relevance_score": round(score, 4),
        } for score, _updated_at, memory in ranked[:limit])

    def update(
        self,
        user_id: str,
        memory_id: str,
        *,
        value: object,
        confidence: float,
        key: str | None = None,
        memory_type: str | None = None,
        provenance: dict[str, Any] | None = None,
        fact_status: str | None = None,
        importance: float | None = None,
        device_id: str | None = None,
    ) -> dict:
        if isinstance(confidence, bool) or not 0.0 <= confidence <= 1.0:
            raise ValueError("Confidence must be between zero and one")
        validate_personal_payload(value)
        if key is not None:
            if not isinstance(key, str) or not key.strip() or len(key) > 200:
                raise ValueError("Invalid memory key")
            validate_personal_payload(key)
        if memory_type is not None and memory_type not in {
            "preference", "goal", "context", "project"
        }:
            raise ValueError("Unknown memory type")
        if fact_status is not None and fact_status not in {
            "confirmed", "inferred", "candidate", "contradicted"
        }:
            raise ValueError("Unknown memory fact status")
        if importance is not None and (
            isinstance(importance, bool) or not 0.0 <= importance <= 1.0
        ):
            raise ValueError("Memory importance must be between zero and one")
        if provenance is not None:
            if not isinstance(provenance, dict):
                raise ValueError("Memory provenance must be an object")
            validate_personal_payload(provenance)
        if device_id is not None and (
            not isinstance(device_id, str) or not 1 <= len(device_id) <= 100
        ):
            raise ValueError("Memory device identity is invalid")
        self._purge_expired_for_user(user_id)
        with self.database.transaction(immediate=True):
            consent = self._active_consent(user_id)
            if consent is None:
                raise LookupError("Memory not found")
            existing = self.database.connect().execute(
                """
                SELECT id, key, memory_type, created_at, expires_at,
                       provenance_json, fact_status, importance, version,
                       stable_identity
                FROM memory_items
                WHERE id = ? AND user_id = ? AND status = 'active'
                """,
                (memory_id, user_id),
            ).fetchone()
            if existing is None:
                raise LookupError("Memory not found")

            # An explicit owner PATCH is the only path that re-adopts a record
            # from an earlier or legacy consent generation.
            resolved_expiry = existing["expires_at"]
            if consent["retention_days"] is not None:
                policy_expiry = (
                    self._parse_timestamp(existing["created_at"])
                    + timedelta(days=consent["retention_days"])
                )
                current_expiry = (
                    self._parse_timestamp(resolved_expiry)
                    if resolved_expiry is not None
                    else None
                )
                if current_expiry is None or current_expiry > policy_expiry:
                    resolved_expiry = _utc_text(policy_expiry)

            cursor = self.database.connect().execute(
                """
                UPDATE memory_items
                SET value_json = ?, confidence = ?, key = ?, memory_type = ?,
                    consent_id = ?, expires_at = ?, updated_at = ?,
                    provenance_json = ?, fact_status = ?, importance = ?,
                    version = ?
                WHERE id = ? AND user_id = ? AND status = 'active'
                """,
                (
                    json.dumps(value, ensure_ascii=False, allow_nan=False),
                    confidence,
                    (key.strip() if key is not None else existing["key"]),
                    memory_type if memory_type is not None else existing["memory_type"],
                    consent["id"],
                    resolved_expiry,
                    _utc_text(),
                    self._json(
                        provenance
                        if provenance is not None
                        else json.loads(existing["provenance_json"])
                        if existing["provenance_json"] is not None
                        else {"origin": "user", "source": "existing"}
                    ),
                    fact_status if fact_status is not None else existing["fact_status"],
                    importance if importance is not None else existing["importance"],
                    int(existing["version"]) + 1,
                    memory_id,
                    user_id,
                ),
            )
            if cursor.rowcount != 1:
                raise LookupError("Memory not found")
            self._change_event(
                self.database.connect(),
                user_id=user_id,
                memory_id=memory_id,
                stable_identity=existing["stable_identity"],
                device_id=device_id,
                operation="updated",
                version=int(existing["version"]) + 1,
                details={
                    "key": key.strip() if key is not None else existing["key"],
                    "memory_type": (
                        memory_type
                        if memory_type is not None
                        else existing["memory_type"]
                    ),
                },
            )
        return self.get(user_id, memory_id)

    def delete(self, user_id: str, memory_id: str) -> bool:
        with self.database.transaction(immediate=True):
            row = self.database.connect().execute(
                "SELECT stable_identity, version FROM memory_items "
                "WHERE id = ? AND user_id = ?",
                (memory_id, user_id),
            ).fetchone()
            cursor = self.database.connect().execute(
                "DELETE FROM memory_items WHERE id = ? AND user_id = ?",
                (memory_id, user_id),
            )
            if cursor.rowcount == 1 and row is not None:
                self._change_event(
                    self.database.connect(),
                    user_id=user_id,
                    memory_id=memory_id,
                    stable_identity=row["stable_identity"],
                    device_id=None,
                    operation="deleted",
                    version=int(row["version"]) + 1,
                    details={"reason": "owner deletion"},
                )
        return cursor.rowcount == 1

    def delete_all(self, user_id: str) -> int:
        with self.database.transaction(immediate=True):
            cursor = self.database.connect().execute(
                "DELETE FROM memory_items WHERE user_id = ?",
                (user_id,),
            )
        return cursor.rowcount

    def purge_expired(self) -> int:
        connection = self.database.connect()
        rows = connection.execute(
            "SELECT id, user_id, expires_at FROM memory_items "
            "WHERE expires_at IS NOT NULL"
        ).fetchall()
        expired = [
            (row["id"], row["user_id"])
            for row in rows
            if self._is_expired(row["expires_at"])
        ]
        if not expired:
            return 0
        with self.database.transaction(immediate=True):
            deleted = 0
            for memory_id, user_id in expired:
                cursor = self.database.connect().execute(
                    "DELETE FROM memory_items WHERE id = ? AND user_id = ?",
                    (memory_id, user_id),
                )
                deleted += cursor.rowcount
        return deleted

    def _purge_expired_for_user(self, user_id: str) -> int:
        rows = self.database.connect().execute(
            """
            SELECT id, expires_at FROM memory_items
            WHERE user_id = ? AND expires_at IS NOT NULL
            """,
            (user_id,),
        ).fetchall()
        expired = [
            row["id"] for row in rows if self._is_expired(row["expires_at"])
        ]
        if not expired:
            return 0
        with self.database.transaction(immediate=True):
            deleted = 0
            for memory_id in expired:
                cursor = self.database.connect().execute(
                    "DELETE FROM memory_items WHERE id = ? AND user_id = ?",
                    (memory_id, user_id),
                )
                deleted += cursor.rowcount
        return deleted

    def export(self, user_id: str) -> dict:
        return {
            "schema_version": 3,
            "user_id": user_id,
            "exported_at": _utc_text(),
            "consent": self.consent_status(user_id),
            "memories": list(self.list(user_id)),
            "change_history": list(self.change_history(user_id)),
        }

    def change_history(self, user_id: str, limit: int = 100) -> tuple[dict[str, Any], ...]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("Memory history limit must be between 1 and 100")
        rows = self.database.connect().execute(
            """
            SELECT id, user_id, memory_id, stable_identity, device_id,
                   operation, version, details_json, created_at
            FROM memory_change_events
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        history = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            history.append(item)
        return tuple(history)

    def propose_candidate(
        self,
        user_id: str,
        *,
        agent_id: str | None,
        memory_type: str,
        key: str,
        value: object,
        source: str,
        confidence: float,
        importance: float = 0.5,
        provenance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if memory_type not in {"preference", "goal", "context", "project"}:
            raise ValueError("Unknown memory type")
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise ValueError("Invalid memory key")
        if not isinstance(source, str) or not source.strip() or len(source) > 100:
            raise ValueError("Invalid memory source")
        if isinstance(confidence, bool) or not 0.0 <= confidence <= 1.0:
            raise ValueError("Confidence must be between zero and one")
        if isinstance(importance, bool) or not 0.0 <= importance <= 1.0:
            raise ValueError("Importance must be between zero and one")
        validate_personal_payload(key)
        validate_personal_payload(source)
        validate_personal_payload(value)
        provenance = {
            **(provenance or {}),
            "origin": "agent" if agent_id is not None else "system",
            "agent_id": agent_id,
        }
        validate_personal_payload(provenance)
        with self.database.transaction(immediate=True):
            consent = self._active_consent(user_id, require_active_user=True)
            if consent is None:
                raise PermissionError("Active memory consent is required")
            if agent_id is not None:
                agent = self.database.connect().execute(
                    "SELECT id FROM agents "
                    "WHERE id = ? AND user_id = ? AND status = 'active'",
                    (agent_id, user_id),
                ).fetchone()
                if agent is None:
                    raise PermissionError("Agent is not active for this owner")
            duplicate = None
            contradiction = None
            rows = self.database.connect().execute(
                """
                SELECT id, memory_type, key, value_json
                FROM memory_items
                WHERE user_id = ? AND status = 'active'
                """,
                (user_id,),
            ).fetchall()
            for row in rows:
                if row["memory_type"] == memory_type and row["key"].casefold() == key.strip().casefold():
                    existing_value = json.loads(row["value_json"])
                    if existing_value == value:
                        duplicate = row["id"]
                        break
                    contradiction = row["id"]

            candidate_id = str(uuid.uuid4())
            now = _utc_text()
            self.database.connect().execute(
                """
                INSERT INTO memory_candidates (
                    id, user_id, candidate_type, key, value_json, source,
                    confidence, importance, provenance_json, status,
                    duplicate_of, contradiction_of, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, NULL)
                """,
                (
                    candidate_id,
                    user_id,
                    memory_type,
                    key.strip(),
                    self._json(value),
                    source.strip(),
                    confidence,
                    importance,
                    self._json(provenance),
                    duplicate,
                    contradiction,
                    now,
                ),
            )
            if duplicate is not None or contradiction is not None:
                self._change_event(
                    self.database.connect(),
                    user_id=user_id,
                    memory_id=duplicate or contradiction,
                    stable_identity=None,
                    device_id=None,
                    operation="synchronized",
                    version=1,
                    details={
                        "candidate_id": candidate_id,
                        "classification": "duplicate" if duplicate else "contradiction",
                    },
                )
        return self.get_candidate(user_id, candidate_id)

    def get_candidate(self, user_id: str, candidate_id: str) -> dict[str, Any]:
        row = self.database.connect().execute(
            """
            SELECT * FROM memory_candidates
            WHERE user_id = ? AND id = ?
            """,
            (user_id, candidate_id),
        ).fetchone()
        if row is None:
            raise LookupError("Memory candidate not found")
        item = dict(row)
        item["value"] = json.loads(item.pop("value_json"))
        item["provenance"] = json.loads(item.pop("provenance_json"))
        return item

    def list_candidates(self, user_id: str) -> tuple[dict[str, Any], ...]:
        rows = self.database.connect().execute(
            """
            SELECT * FROM memory_candidates
            WHERE user_id = ?
            ORDER BY created_at DESC, id
            """,
            (user_id,),
        ).fetchall()
        candidates = []
        for row in rows:
            item = dict(row)
            item["value"] = json.loads(item.pop("value_json"))
            item["provenance"] = json.loads(item.pop("provenance_json"))
            candidates.append(item)
        return tuple(candidates)

    def resolve_candidate(
        self,
        user_id: str,
        candidate_id: str,
        *,
        approved: bool,
    ) -> dict[str, Any]:
        candidate = self.get_candidate(user_id, candidate_id)
        if candidate["status"] != "pending":
            raise ValueError("Memory candidate is already resolved")
        now = _utc_text()
        with self.database.transaction(immediate=True):
            consent = self._active_consent(user_id, require_active_user=True)
            if consent is None:
                raise PermissionError("Active memory consent is required")
            if approved:
                if candidate["duplicate_of"] is not None:
                    status = "approved"
                else:
                    memory_id = str(uuid.uuid4())
                    now_create = _utc_now()
                    policy_expiry = (
                        now_create + timedelta(days=consent["retention_days"])
                        if consent["retention_days"] is not None
                        else None
                    )
                    self.database.connect().execute(
                        """
                        INSERT INTO memory_items (
                            id, user_id, memory_type, key, value_json, source,
                            confidence, status, expires_at, created_at, updated_at,
                            consent_id, provenance_json, fact_status, importance,
                            version, stable_identity
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, 1, NULL)
                        """,
                        (
                            memory_id,
                            user_id,
                            candidate["candidate_type"],
                            candidate["key"],
                            self._json(candidate["value"]),
                            candidate["source"],
                            candidate["confidence"],
                            _utc_text(policy_expiry) if policy_expiry is not None else None,
                            _utc_text(now_create),
                            _utc_text(now_create),
                            consent["id"],
                            self._json(candidate["provenance"]),
                            "candidate",
                            candidate["importance"],
                        ),
                    )
                    status = "approved"
            else:
                status = "rejected"
            cursor = self.database.connect().execute(
                """
                UPDATE memory_candidates SET status = ?, resolved_at = ?
                WHERE id = ? AND user_id = ? AND status = 'pending'
                """,
                (status, now, candidate_id, user_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Memory candidate changed during resolution")
            self._change_event(
                self.database.connect(),
                user_id=user_id,
                memory_id=candidate["duplicate_of"],
                stable_identity=None,
                device_id=None,
                operation="approved" if approved else "rejected",
                version=1,
                details={"candidate_id": candidate_id},
            )
        return self.get_candidate(user_id, candidate_id)

    def submit_sync_change(
        self,
        user_id: str,
        *,
        device_id: str,
        stable_identity: str,
        base_version: int,
        operation: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 100:
            raise ValueError("Device ID is invalid")
        if not isinstance(stable_identity, str) or not 1 <= len(stable_identity) <= 200:
            raise ValueError("Stable memory identity is invalid")
        if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 0:
            raise ValueError("Base memory version is invalid")
        if operation not in {"upsert", "delete"}:
            raise ValueError("Memory sync operation is invalid")
        if not isinstance(payload, dict):
            raise ValueError("Memory sync payload is invalid")
        validate_personal_payload(payload)
        consent = self._active_consent(user_id, require_active_user=True)
        if consent is None:
            raise PermissionError("Active memory consent is required")
        with self.database.transaction(immediate=True):
            existing = self.database.connect().execute(
                """
                SELECT id, version FROM memory_items
                WHERE user_id = ? AND stable_identity = ?
                """,
                (user_id, stable_identity),
            ).fetchone()
            current_version = int(existing["version"]) if existing is not None else 0
            if base_version != current_version:
                raise ValueError("Memory sync version conflict")
            change_id = str(uuid.uuid4())
            version = current_version + 1
            now = _utc_text()
            cursor = self.database.connect().execute(
                """
                INSERT INTO memory_sync_changes (
                    id, user_id, device_id, stable_identity,
                    base_version, version, operation, payload_json,
                    created_at, reconciled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    change_id,
                    user_id,
                    device_id,
                    stable_identity,
                    base_version,
                    version,
                    operation,
                    self._json(payload),
                    now,
                ),
            )
            if operation == "upsert":
                memory_type = payload.get("memory_type")
                key = payload.get("key")
                value = payload.get("value")
                source = payload.get("source", f"device:{device_id}")
                confidence = payload.get("confidence", 1.0)
                fact_status = payload.get("fact_status", "confirmed")
                importance = payload.get("importance", 0.5)
                if existing is None:
                    memory_id = str(uuid.uuid4())
                    now_create = _utc_now()
                    policy_expiry = (
                        now_create + timedelta(days=consent["retention_days"])
                        if consent["retention_days"] is not None
                        else None
                    )
                    self.database.connect().execute(
                        """
                        INSERT INTO memory_items (
                            id, user_id, memory_type, key, value_json, source,
                            confidence, status, expires_at, created_at, updated_at,
                            consent_id, provenance_json, fact_status, importance,
                            version, stable_identity
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, 1, ?)
                        """,
                        (
                            memory_id,
                            user_id,
                            memory_type,
                            key,
                            self._json(value),
                            source,
                            confidence,
                            _utc_text(policy_expiry) if policy_expiry is not None else None,
                            _utc_text(now_create),
                            _utc_text(now_create),
                            consent["id"],
                            self._json({
                            "origin": "device",
                            "device_id": device_id,
                            }),
                            fact_status,
                            importance,
                            stable_identity,
                        ),
                    )
                else:
                    row = self.database.connect().execute(
                        "SELECT key, memory_type, created_at, expires_at, "
                        "provenance_json, fact_status, importance, version "
                        "FROM memory_items WHERE id = ? AND user_id = ?",
                        (existing["id"], user_id),
                    ).fetchone()
                    cursor = self.database.connect().execute(
                        """
                        UPDATE memory_items
                        SET value_json=?, confidence=?, key=?, memory_type=?,
                            expires_at=?, updated_at=?, provenance_json=?,
                            fact_status=?, importance=?, version=?, consent_id=?
                        WHERE id=? AND user_id=? AND status='active'
                        """,
                        (
                            self._json(value),
                            confidence,
                            key if key is not None else row["key"],
                            memory_type if memory_type is not None else row["memory_type"],
                            row["expires_at"],
                            _utc_text(),
                            self._json({
                                "origin": "device",
                                "device_id": device_id,
                            }),
                            fact_status,
                            importance,
                            int(row["version"]) + 1,
                            consent["id"],
                            existing["id"],
                            user_id,
                        ),
                    )
                    memory_id = existing["id"]
            else:
                memory_id = existing["id"] if existing is not None else None
                if memory_id is not None:
                    self.database.connect().execute(
                        "DELETE FROM memory_items WHERE id=? AND user_id=?",
                        (memory_id, user_id),
                    )
            self.database.connect().execute(
                "UPDATE memory_sync_changes SET reconciled_at = ? "
                "WHERE id = ?",
                (_utc_text(), change_id),
            )
            self._change_event(
                self.database.connect(),
                user_id=user_id,
                memory_id=memory_id,
                stable_identity=stable_identity,
                device_id=device_id,
                operation="synchronized",
                version=version,
                details={"operation": operation, "base_version": base_version},
            )
        row = self.database.connect().execute(
            "SELECT * FROM memory_sync_changes WHERE id = ?",
            (change_id,),
        ).fetchone()
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "stable_identity": row["stable_identity"],
            "base_version": row["base_version"],
            "version": row["version"],
            "operation": row["operation"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
            "reconciled_at": row["reconciled_at"],
        }

    def list_sync_changes(
        self,
        user_id: str,
        *,
        limit: int = 100,
    ) -> tuple[dict[str, Any], ...]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("Memory sync limit must be between 1 and 100")
        rows = self.database.connect().execute(
            """
            SELECT * FROM memory_sync_changes
            WHERE user_id = ?
            ORDER BY created_at DESC, id
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return tuple({
            "id": row["id"],
            "device_id": row["device_id"],
            "stable_identity": row["stable_identity"],
            "base_version": row["base_version"],
            "version": row["version"],
            "operation": row["operation"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
            "reconciled_at": row["reconciled_at"],
        } for row in rows)

    @staticmethod
    def _to_dict(row) -> dict:
        return {
            "id": row["id"],
            "memory_type": row["memory_type"],
            "key": row["key"],
            "value": json.loads(row["value_json"]),
            "source": row["source"],
            "confidence": row["confidence"],
            "status": row["status"],
            "expires_at": row["expires_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
