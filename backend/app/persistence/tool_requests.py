import hashlib
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from backend.app.persistence.contracts import DatabaseProtocol
from backend.app.persistence.validation import validate_personal_payload


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()





def _insert_security_operator_audit(
    connection,
    principal: dict,
    *,
    action: str,
    target_type: str,
    target_id: str,
    details: dict | None = None,
) -> None:
    """Insert the audit event inside the caller's business transaction."""
    actor_id = principal.get("id")
    actor_email = principal.get("email")
    if not isinstance(actor_id, str) or not actor_id:
        raise ValueError("Authenticated operator user ID is required for audit")
    if not isinstance(actor_email, str) or not actor_email.strip():
        raise ValueError("Authenticated operator email is required for audit")
    connection.execute(
        """
        INSERT INTO security_operator_audit_events (
            id, actor_user_id, actor_email, action, target_type,
            target_id, outcome, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'succeeded', ?, ?)
        """,
        (
            str(uuid.uuid4()),
            actor_id,
            actor_email.strip().lower(),
            action,
            target_type,
            target_id,
            json.dumps(details or {}, sort_keys=True, separators=(",", ":")),
            _utc_now(),
        ),
    )


def _request_digest(
    tool_id: str,
    arguments: dict,
    contract_fingerprint: str | None,
) -> str:
    canonical = json.dumps(
        {
            "tool_id": tool_id,
            "arguments": arguments,
            "contract_fingerprint": contract_fingerprint,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class ToolRequestRepository:
    def __init__(
        self, database: DatabaseProtocol, *,
        conformance_suite_trust: dict | None = None,
    ) -> None:
        self.database = database
        self.conformance_suite_trust = conformance_suite_trust

    @contextmanager
    def _operator_write_transaction(self):
        """Use a backend-specific transaction for global operator-owned writes."""
        dialect = getattr(self.database, "dialect", None)
        if dialect == "sqlite":
            with self.database.transaction(immediate=True):
                yield self.database.connect()
            return
        if dialect == "postgresql":
            with self.database.transaction():
                yield self.database.connect()
            return
        raise RuntimeError("Unsupported persistence dialect for operator write")

    def _lock_runner_key_and_evidence_package(
        self, connection, key_id: str, package_id: str
    ) -> None:
        """Linearize attestation/certification against key revocation on PostgreSQL."""
        if getattr(self.database, "dialect", None) != "postgresql":
            return
        key = connection.execute(
            "SELECT key_id FROM trusted_runner_keys WHERE key_id = ? FOR UPDATE",
            (key_id,),
        ).fetchone()
        if key is None:
            raise PermissionError("Evidence signer key is no longer registered")
        package = connection.execute(
            "SELECT id FROM external_adapter_evidence_packages WHERE id = ? FOR UPDATE",
            (package_id,),
        ).fetchone()
        if package is None:
            raise LookupError("Verified evidence package not found")

    @contextmanager
    def _owner_write_transaction(self, user_id: str):
        """Serialize creation of owner-scoped records against account erasure."""
        dialect = getattr(self.database, "dialect", None)
        if dialect == "sqlite":
            with self.database.transaction():
                yield self.database.connect()
            return
        if dialect != "postgresql":
            raise RuntimeError("Unsupported persistence dialect for owner write")

        with self.database.transaction():
            connection = self.database.connect()
            owner = connection.execute(
                "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL FOR UPDATE",
                (user_id,),
            ).fetchone()
            if owner is None:
                raise LookupError("User not found")
            yield connection

    @contextmanager
    def _request_transaction(self, user_id: str, request_id: str):
        """Serialize a tool-request transition using backend-specific locking.

        SQLite keeps its existing database-wide writer reservation. PostgreSQL
        locks the account first (the shared identity/WebAuthn lock order), then
        the owner-scoped request row. Conditional UPDATE row-count checks remain
        the final single-winner guard.
        """
        dialect = getattr(self.database, "dialect", None)
        if dialect == "sqlite":
            with self.database.transaction(immediate=True):
                yield self.database.connect()
            return
        if dialect != "postgresql":
            raise RuntimeError("Unsupported persistence dialect for tool execution")

        with self.database.transaction():
            connection = self.database.connect()
            owner = connection.execute(
                "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL FOR UPDATE",
                (user_id,),
            ).fetchone()
            if owner is None:
                raise LookupError("Tool request not found")
            request = connection.execute(
                "SELECT id FROM tool_requests WHERE id = ? AND user_id = ? FOR UPDATE",
                (request_id, user_id),
            ).fetchone()
            if request is None:
                raise LookupError("Tool request not found")
            yield connection

    def _verify_conformance_suite_package(self, package: dict) -> None:
        trust = self.conformance_suite_trust
        if trust is None:
            return
        from backend.app.tools.conformance import verify_signed_suite_artifact

        verify_signed_suite_artifact(
            package["manifest"],
            {name: item["content"] for name, item in package["artifacts"].items()},
            authority_public_key=trust["public_key"],
            authority_key_id=trust["authority_key_id"],
            expected_suite_id=trust["expected_suite_id"],
            expected_suite_version=trust["expected_suite_version"],
        )

    def create(
        self,
        user_id: str,
        *,
        tool_id: str,
        arguments: dict,
        status: str,
        expires_at: str | None = None,
        contract_fingerprint: str | None = None,
        authorization_policy: str = "unknown",
    ) -> dict:
        if authorization_policy not in ("unknown", "read_only", "passkey"):
            raise ValueError("Tool authorization policy is invalid")

        validate_personal_payload(arguments)
        if contract_fingerprint is not None and (
            not isinstance(contract_fingerprint, str)
            or len(contract_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in contract_fingerprint)
        ):
            raise ValueError("Tool contract fingerprint is invalid")

        request_id = str(uuid.uuid4())
        now = _utc_now()
        proposal_digest = _request_digest(
            tool_id,
            arguments,
            contract_fingerprint,
        )
        audit = {
            "proposal": {
                "arguments_sha256": proposal_digest,
                "contract_fingerprint": contract_fingerprint,
            }
        }
        with self._owner_write_transaction(user_id) as connection:
            connection.execute(
                "INSERT INTO tool_requests "
                "(id, user_id, tool_id, arguments_json, status, "
                "result_json, created_at, updated_at, expires_at, "
                "consumed_at, confirmation_id, audit_json, contract_fingerprint, "
                "authorization_policy) "
                "VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, NULL, ?, ?, ?, ?)",
                (
                    request_id,
                    user_id,
                    tool_id,
                    json.dumps(arguments, ensure_ascii=False),
                    status,
                    now,
                    now,
                    expires_at,
                    request_id,
                    json.dumps(audit, ensure_ascii=False),
                    contract_fingerprint,
                    authorization_policy,
                ),
            )
        return self.get(user_id, request_id)

    def get(self, user_id: str, request_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM tool_requests "
            "WHERE id = ? AND user_id = ?",
            (request_id, user_id),
        ).fetchone()
        if row is None:
            raise LookupError("Tool request not found")
        return self._row(row)

    def approve_pending(self, user_id: str, request_id: str) -> dict:
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()

        with self._request_transaction(user_id, request_id) as connection:
            row = connection.execute(
                "SELECT status, consumed_at, expires_at, audit_json, "
                "tool_id, arguments_json, contract_fingerprint, "
                "authorization_policy "
                "FROM tool_requests WHERE id = ? AND user_id = ?",
                (request_id, user_id),
            ).fetchone()

            if row is None:
                raise LookupError("Tool request not found")

            if row["authorization_policy"] != "read_only":
                raise PermissionError(
                    "Generic approval is restricted to read-only requests"
                )

            if row["status"] != "pending" or row["consumed_at"] is not None:
                raise PermissionError("Tool request is not awaiting confirmation")

            expires_at = row["expires_at"]
            if expires_at is not None:
                expiry = datetime.fromisoformat(expires_at)
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                if expiry <= now:
                    raise PermissionError("Tool request has expired")

            audit = json.loads(row["audit_json"] or "{}")
            if not isinstance(audit, dict):
                raise ValueError("Tool request audit data is invalid")

            current_digest = _request_digest(
                row["tool_id"],
                json.loads(row["arguments_json"]),
                row["contract_fingerprint"],
            )
            proposal = audit.get("proposal")
            if (
                not isinstance(proposal, dict)
                or proposal.get("arguments_sha256") != current_digest
            ):
                raise PermissionError(
                    "Tool request arguments changed after proposal"
                )

            audit["confirmation"] = {
                "confirmed_at": now_text,
                "confirmed_by": user_id,
                "arguments_sha256": current_digest,
            }

            cursor = self.database.connect().execute(
                "UPDATE tool_requests "
                "SET status = 'approved', updated_at = ?, audit_json = ? "
                "WHERE id = ? AND user_id = ? "
                "AND status = 'pending' AND consumed_at IS NULL",
                (
                    now_text,
                    json.dumps(audit, ensure_ascii=False),
                    request_id,
                    user_id,
                ),
            )

            if cursor.rowcount != 1:
                raise PermissionError("Tool request is no longer awaiting confirmation")

        return self.get(user_id, request_id)

    def _assert_workflow_execution_fence(
        self, connection, user_id: str, request_id: str, execution_fence: dict | None
    ) -> None:
        """Require the current workflow lease generation for workflow-bound execution."""
        if execution_fence is None:
            return
        if not isinstance(execution_fence, dict) or set(execution_fence) != {
            "run_id", "node_id", "worker_id", "fencing_token"
        }:
            raise PermissionError("Workflow execution fence is invalid")
        run_id = execution_fence["run_id"]
        node_id = execution_fence["node_id"]
        worker_id = execution_fence["worker_id"]
        token = execution_fence["fencing_token"]
        if (
            not isinstance(run_id, str) or not run_id
            or not isinstance(node_id, str) or not node_id
            or not isinstance(worker_id, str) or not worker_id
            or isinstance(token, bool) or not isinstance(token, int) or token < 1
        ):
            raise PermissionError("Workflow execution fence is invalid")
        fence_sql = """
            SELECT s.tool_request_id, r.status AS run_status, l.worker_id,
                   l.fencing_token, l.lease_until
            FROM automation_run_steps AS s
            JOIN automation_runs AS r
              ON r.id = s.run_id AND r.user_id = s.user_id
            JOIN automation_step_execution_leases AS l
              ON l.user_id = s.user_id AND l.run_id = s.run_id
             AND l.node_id = s.node_id
            WHERE s.user_id = ? AND s.run_id = ? AND s.node_id = ?
            """
        if getattr(self.database, "dialect", "sqlite") == "postgresql":
            # Serialize every attempt transition against lease reclamation and
            # workflow cancellation using the same run -> lease lock order.
            fence_sql += " FOR UPDATE OF r, l"
        lease = connection.execute(
            fence_sql, (user_id, run_id, node_id)
        ).fetchone()
        now = _utc_now()
        if (
            lease is None
            or lease["tool_request_id"] != request_id
            or lease["run_status"] != "accepted"
            or lease["worker_id"] != worker_id
            or lease["fencing_token"] != token
            or not lease["lease_until"]
            or lease["lease_until"] <= now
        ):
            raise PermissionError("Workflow execution lease is stale or no longer valid")

    def claim_for_execution(
        self,
        user_id: str,
        request_id: str,
        *,
        expected_contract_fingerprint: str | None = None,
        execution_fence: dict | None = None,
    ) -> dict:
        """Atomically consume an approved request and persist its execution attempt."""
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        attempt_id = str(uuid.uuid4())

        with self._request_transaction(user_id, request_id) as connection:
            self._assert_workflow_execution_fence(
                connection, user_id, request_id, execution_fence
            )
            row = connection.execute(
                "SELECT * FROM tool_requests "
                "WHERE id = ? AND user_id = ?",
                (request_id, user_id),
            ).fetchone()

            if row is None:
                raise LookupError("Tool request not found")
            if row["authorization_policy"] != "read_only":
                raise PermissionError(
                    "Generic execution is restricted to read-only requests"
                )
            if row["status"] != "approved" or row["consumed_at"] is not None:
                raise PermissionError("Tool request is not available for execution")
            if expected_contract_fingerprint is not None and (
                row["contract_fingerprint"] != expected_contract_fingerprint
            ):
                raise PermissionError("Tool contract changed after proposal")

            if row["expires_at"]:
                expires = datetime.fromisoformat(row["expires_at"])
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires <= now:
                    raise PermissionError("Tool request has expired")

            audit = json.loads(row["audit_json"] or "{}")
            if not isinstance(audit, dict):
                raise ValueError("Tool request audit data is invalid")
            current_digest = _request_digest(
                row["tool_id"],
                json.loads(row["arguments_json"]),
                row["contract_fingerprint"],
            )
            proposal = audit.get("proposal")
            if (
                not isinstance(proposal, dict)
                or proposal.get("arguments_sha256") != current_digest
            ):
                raise PermissionError(
                    "Tool request arguments changed after proposal"
                )

            confirmation = audit.get("confirmation")
            if confirmation is not None and (
                not isinstance(confirmation, dict)
                or confirmation.get("arguments_sha256") != current_digest
            ):
                raise PermissionError(
                    "Confirmed tool request arguments have changed"
                )

            claimed = connection.execute(
                "UPDATE tool_requests "
                "SET status = 'executing', consumed_at = ?, updated_at = ? "
                "WHERE id = ? AND user_id = ? "
                "AND status = 'approved' AND consumed_at IS NULL",
                (now_text, now_text, request_id, user_id),
            )
            if claimed.rowcount != 1:
                raise PermissionError("Tool request is not available for execution")

            # The request claim and attempt record share this transaction.
            # The request ID is the stable idempotency key for its single attempt.
            connection.execute(
                """
                INSERT INTO tool_execution_attempts (
                    id, user_id, request_id, idempotency_key,
                    status, claimed_at, updated_at
                ) VALUES (?, ?, ?, ?, 'claimed', ?, ?)
                """,
                (
                    attempt_id,
                    user_id,
                    request_id,
                    request_id,
                    now_text,
                    now_text,
                ),
            )

        return self.get(user_id, request_id)

    def create_execution_binding(
        self,
        user_id: str,
        request_id: str,
        *,
        idempotency_key: str,
        action_digest: str,
        payload: dict,
        tool_contract_fingerprint: str,
        adapter_id: str,
        adapter_version: str,
        provider_id: str,
        provider_scope: str,
        capabilities: dict,
    ) -> dict:
        """Persist the immutable provider/action binding for an already claimed request."""
        identifiers = {
            "idempotency_key": idempotency_key,
            "action_digest": action_digest,
            "tool_contract_fingerprint": tool_contract_fingerprint,
            "adapter_id": adapter_id,
            "adapter_version": adapter_version,
            "provider_id": provider_id,
            "provider_scope": provider_scope,
        }
        for name, value in identifiers.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        for name in ("action_digest", "tool_contract_fingerprint"):
            value = identifiers[name]
            if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")
        if not isinstance(payload, dict) or not isinstance(capabilities, dict):
            raise ValueError("Binding payload and capabilities must be objects")
        allowed_capability_fields = {
            "idempotency_mode",
            "key_scope",
            "idempotency_retention_seconds",
            "rejects_payload_mismatch",
            "concurrent_deduplication",
            "supports_outcome_lookup",
        }
        if set(capabilities) != allowed_capability_fields:
            raise ValueError(
                "Binding capability metadata must contain the complete supported snapshot"
            )
        if capabilities.get("idempotency_mode") not in ("none", "provider_enforced"):
            raise ValueError("Binding idempotency mode is invalid")
        for name, value in capabilities.items():
            if name in {"rejects_payload_mismatch", "concurrent_deduplication", "supports_outcome_lookup"}:
                if not isinstance(value, bool):
                    raise ValueError(f"{name} capability must be a boolean")
            elif name == "idempotency_retention_seconds":
                if value is None and capabilities["idempotency_mode"] == "none":
                    continue
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    raise ValueError("Idempotency retention must be a positive integer")
            elif name == "key_scope":
                if value is None and capabilities["idempotency_mode"] == "none":
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("key_scope capability must be a non-empty string")
            elif not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} capability must be a non-empty string")
        if capabilities["idempotency_mode"] == "provider_enforced":
            if (
                not capabilities.get("key_scope")
                or not capabilities.get("idempotency_retention_seconds")
                or capabilities.get("rejects_payload_mismatch") is not True
                or capabilities.get("concurrent_deduplication") is not True
            ):
                raise ValueError("Provider-enforced idempotency metadata is incomplete")
        elif any(
            capabilities.get(name) is True
            for name in ("rejects_payload_mismatch", "concurrent_deduplication")
        ) or capabilities.get("key_scope") is not None or capabilities.get("idempotency_retention_seconds") is not None:
            raise ValueError("Non-idempotent capability metadata cannot claim deduplication")

        payload_json = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        capabilities_json = json.dumps(
            capabilities, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        now_text = _utc_now()

        with self._request_transaction(user_id, request_id) as connection:
            row = connection.execute(
                """
                SELECT r.tool_id, r.arguments_json, r.contract_fingerprint,
                       r.status, r.consumed_at, a.status AS attempt_status,
                       a.idempotency_key
                FROM tool_requests AS r
                LEFT JOIN tool_execution_attempts AS a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                WHERE r.id = ? AND r.user_id = ?
                """,
                (request_id, user_id),
            ).fetchone()
            if row is None:
                raise LookupError("Claimed tool execution not found")
            if (
                row["status"] != "executing"
                or row["consumed_at"] is None
                or row["attempt_status"] != "claimed"
            ):
                raise PermissionError("Tool execution is not awaiting dispatch binding")
            if idempotency_key != request_id or row["idempotency_key"] != request_id:
                raise PermissionError("Dispatch binding idempotency key does not match request")
            if row["contract_fingerprint"] != tool_contract_fingerprint:
                raise PermissionError("Tool contract fingerprint does not match request")

            persisted_arguments = json.loads(row["arguments_json"])
            persisted_json = json.dumps(
                persisted_arguments, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            if persisted_json != payload_json:
                raise PermissionError("Dispatch payload differs from authorized request")

            digest_input = {
                "user_id": user_id,
                "tool_id": row["tool_id"],
                "contract_fingerprint": tool_contract_fingerprint,
                "adapter_id": adapter_id,
                "adapter_version": adapter_version,
                "provider_id": provider_id,
                "provider_scope": provider_scope,
                "arguments": persisted_arguments,
            }
            expected_digest = hashlib.sha256(
                json.dumps(
                    digest_input, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
            if action_digest != expected_digest:
                raise PermissionError("Dispatch action digest does not match authorized action")

            binding_id = str(uuid.uuid4())
            connection.execute(
                """
                INSERT INTO tool_execution_bindings (
                    id, user_id, request_id, idempotency_key, action_digest,
                    payload_json, tool_contract_fingerprint, adapter_id,
                    adapter_version, provider_id, provider_scope,
                    capabilities_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    binding_id, user_id, request_id, idempotency_key,
                    action_digest, payload_json, tool_contract_fingerprint,
                    adapter_id, adapter_version, provider_id, provider_scope,
                    capabilities_json, now_text,
                ),
            )

        return self.get_execution_binding(user_id, request_id)

    def get_execution_binding(self, user_id: str, request_id: str) -> dict:
        row = self.database.connect().execute(
            """
            SELECT * FROM tool_execution_bindings
            WHERE request_id = ? AND user_id = ?
            """,
            (request_id, user_id),
        ).fetchone()
        if row is None:
            raise LookupError("Tool execution binding not found")
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        result["capabilities"] = json.loads(result.pop("capabilities_json"))
        return result

    def claim_passkey_authorized_for_execution(
        self,
        user_id: str,
        request_id: str,
        *,
        expected_contract_fingerprint: str,
    ) -> dict:
        """Atomically claim a request backed by a matching, active passkey authorization."""
        if (
            not isinstance(expected_contract_fingerprint, str)
            or len(expected_contract_fingerprint) != 64
            or any(
                char not in "0123456789abcdef"
                for char in expected_contract_fingerprint
            )
        ):
            raise ValueError("Tool contract fingerprint is invalid")

        now = datetime.now(timezone.utc)
        now_text = now.isoformat()

        with self._request_transaction(user_id, request_id) as connection:
            row = connection.execute(
                """
                SELECT
                    r.*,
                    a.id AS authorization_id,
                    a.proposal_digest AS authorized_proposal_digest,
                    a.contract_fingerprint AS authorized_contract_fingerprint,
                    a.credential_id AS authorized_credential_id,
                    c.revoked_at AS credential_revoked_at,
                    h.purpose AS challenge_purpose,
                    h.request_id AS challenge_request_id,
                    h.proposal_digest AS challenge_proposal_digest,
                    h.contract_fingerprint AS challenge_contract_fingerprint,
                    h.consumed_at AS challenge_consumed_at,
                    u.deleted_at AS user_deleted_at
                FROM tool_requests AS r
                LEFT JOIN tool_authorizations AS a
                    ON a.request_id = r.id AND a.user_id = r.user_id
                LEFT JOIN webauthn_credentials AS c
                    ON c.id = a.credential_id AND c.user_id = a.user_id
                LEFT JOIN webauthn_challenges AS h
                    ON h.id = a.challenge_id AND h.user_id = a.user_id
                LEFT JOIN users AS u ON u.id = r.user_id
                WHERE r.id = ? AND r.user_id = ?
                """,
                (request_id, user_id),
            ).fetchone()

            if row is None:
                raise LookupError("Tool request not found")
            if row["authorization_policy"] != "passkey":
                raise PermissionError(
                    "Passkey execution is restricted to passkey-authorized requests"
                )
            if row["status"] != "approved" or row["consumed_at"] is not None:
                raise PermissionError("Tool request is not available for execution")
            if row["user_deleted_at"] is not None:
                raise PermissionError("User account is not active")
            if row["authorization_id"] is None or row["authorized_credential_id"] is None:
                raise PermissionError("A valid passkey authorization is required")
            if row["credential_revoked_at"] is not None:
                raise PermissionError("Authorizing passkey has been revoked")
            if (
                row["challenge_purpose"] != "tool_approval"
                or row["challenge_request_id"] != request_id
                or row["challenge_consumed_at"] is None
            ):
                raise PermissionError("Passkey authorization challenge is invalid")

            if (
                row["contract_fingerprint"] != expected_contract_fingerprint
                or row["authorized_contract_fingerprint"]
                != expected_contract_fingerprint
            ):
                raise PermissionError("Tool contract changed after authorization")

            expires_at = row["expires_at"]
            if not isinstance(expires_at, str) or not expires_at.strip():
                raise PermissionError("Tool request expiry is required")
            try:
                expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except (TypeError, ValueError) as exc:
                raise PermissionError("Tool request expiry is invalid") from exc
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                raise PermissionError("Tool request expiry must include a timezone")
            if expiry <= now:
                raise PermissionError("Tool request has expired")

            try:
                arguments = json.loads(row["arguments_json"])
                audit = json.loads(row["audit_json"] or "{}")
                current_digest = _request_digest(
                    row["tool_id"],
                    arguments,
                    row["contract_fingerprint"],
                )
            except (TypeError, ValueError) as exc:
                raise PermissionError("Tool request proposal data is invalid") from exc

            proposal = audit.get("proposal") if isinstance(audit, dict) else None
            if (
                not isinstance(proposal, dict)
                or proposal.get("arguments_sha256") != current_digest
                or proposal.get("contract_fingerprint")
                != expected_contract_fingerprint
            ):
                raise PermissionError("Tool request proposal has changed")
            if (
                row["authorized_proposal_digest"] != current_digest
                or row["challenge_proposal_digest"] != current_digest
                or row["challenge_contract_fingerprint"]
                != expected_contract_fingerprint
            ):
                raise PermissionError("Passkey authorization does not match this proposal")

            claimed = connection.execute(
                """
                UPDATE tool_requests
                SET status = 'executing', consumed_at = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                  AND authorization_policy = 'passkey'
                  AND status = 'approved' AND consumed_at IS NULL
                """,
                (now_text, now_text, request_id, user_id),
            )
            if claimed.rowcount != 1:
                raise PermissionError("Tool request is not available for execution")

            # Persist the execution attempt in the same transaction as the claim.
            connection.execute(
                """
                INSERT INTO tool_execution_attempts (
                    id, user_id, request_id, idempotency_key,
                    status, claimed_at, updated_at
                ) VALUES (?, ?, ?, ?, 'claimed', ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    user_id,
                    request_id,
                    request_id,
                    now_text,
                    now_text,
                ),
            )

        return self.get(user_id, request_id)

    def get_execution_attempt(
        self,
        user_id: str,
        request_id: str,
    ) -> dict:
        row = self.database.connect().execute(
            """
            SELECT id, user_id, request_id, idempotency_key, status,
                   claimed_at, updated_at, finished_at, error_code
            FROM tool_execution_attempts
            WHERE user_id = ? AND request_id = ?
            """,
            (user_id, request_id),
        ).fetchone()
        if row is None:
            raise LookupError("Tool execution attempt not found")
        return dict(row)

    def complete_execution(
        self,
        user_id: str,
        request_id: str,
        *,
        result: dict,
        execution_fence: dict | None = None,
    ) -> dict:
        validate_personal_payload(result)
        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            self._assert_workflow_execution_fence(
                connection, user_id, request_id, execution_fence
            )
            cursor = connection.execute(
                "UPDATE tool_requests "
                "SET status = 'completed', result_json = ?, updated_at = ? "
                "WHERE id = ? AND user_id = ? AND status = 'executing' "
                "AND consumed_at IS NOT NULL",
                (
                    json.dumps(result, ensure_ascii=False),
                    now,
                    request_id,
                    user_id,
                ),
            )
            if cursor.rowcount != 1:
                raise PermissionError("Tool execution is no longer active")

            attempt = connection.execute(
                """
                UPDATE tool_execution_attempts
                SET status = 'succeeded', updated_at = ?, finished_at = ?
                WHERE request_id = ? AND user_id = ? AND status = 'claimed'
                """,
                (now, now, request_id, user_id),
            )
            if attempt.rowcount != 1:
                raise PermissionError("Tool execution attempt is no longer active")
        return self.get(user_id, request_id)

    def fail_execution(
        self,
        user_id: str,
        request_id: str,
        *,
        error_code: str = "execution_failed",
        execution_fence: dict | None = None,
    ) -> dict:
        if (
            not isinstance(error_code, str)
            or not error_code
            or len(error_code) > 64
            or not error_code.replace("_", "").isalnum()
        ):
            raise ValueError("Tool execution error code is invalid")

        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            self._assert_workflow_execution_fence(
                connection, user_id, request_id, execution_fence
            )
            cursor = connection.execute(
                "UPDATE tool_requests "
                "SET status = 'failed', updated_at = ? "
                "WHERE id = ? AND user_id = ? AND status = 'executing' "
                "AND consumed_at IS NOT NULL",
                (now, request_id, user_id),
            )
            if cursor.rowcount != 1:
                raise PermissionError("Tool execution is no longer active")

            attempt = connection.execute(
                """
                UPDATE tool_execution_attempts
                SET status = 'failed', updated_at = ?, finished_at = ?,
                    error_code = ?
                WHERE request_id = ? AND user_id = ? AND status = 'claimed'
                """,
                (now, now, error_code, request_id, user_id),
            )
            if attempt.rowcount != 1:
                raise PermissionError("Tool execution attempt is no longer active")
        return self.get(user_id, request_id)

    def recover_stale_execution_attempts(
        self, *, stale_before: str, limit: int = 100
    ) -> int:
        """Classify a bounded batch of abandoned claims; never retry an operation."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("Recovery batch limit must be between 1 and 500")
        try:
            cutoff = datetime.fromisoformat(stale_before.replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("Stale-attempt cutoff must be a valid timestamp") from exc
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("Stale-attempt cutoff must include a timezone")

        cutoff_text = cutoff.astimezone(timezone.utc).isoformat()
        now = _utc_now()
        # Discover candidates without locking a global queue. Each candidate is
        # then revalidated while holding the same owner -> request locks used by
        # dispatch and all request lifecycle transitions. This prevents a
        # recovery/dispatch race without taking locks in attempt -> owner order.
        candidates = self.database.connect().execute(
            """
            SELECT a.request_id, a.user_id
            FROM tool_execution_attempts AS a
            WHERE a.status = 'claimed' AND a.claimed_at < ?
            ORDER BY a.claimed_at, a.user_id, a.request_id
            LIMIT ?
            """,
            (cutoff_text, limit),
        ).fetchall()

        recovered = 0
        for candidate in candidates:
            user_id = candidate["user_id"]
            request_id = candidate["request_id"]
            with self._request_transaction(user_id, request_id) as connection:
                row = connection.execute(
                    """
                    SELECT a.request_id, a.user_id, a.claimed_at,
                           b.action_digest, b.adapter_id, b.adapter_version,
                           b.provider_id, b.provider_scope,
                           EXISTS (
                               SELECT 1
                               FROM tool_dispatch_audit_events AS s
                               WHERE s.request_id = a.request_id
                                 AND s.user_id = a.user_id
                                 AND s.event_type = 'dispatch_started'
                           ) AS dispatch_started
                    FROM tool_execution_attempts AS a
                    JOIN tool_requests AS r
                      ON r.id = a.request_id AND r.user_id = a.user_id
                    LEFT JOIN tool_execution_bindings AS b
                      ON b.request_id = a.request_id AND b.user_id = a.user_id
                    WHERE a.request_id = ? AND a.user_id = ?
                      AND a.status = 'claimed' AND a.claimed_at < ?
                      AND r.status = 'executing' AND r.consumed_at IS NOT NULL
                    """,
                    (request_id, user_id, cutoff_text),
                ).fetchone()
                # Another worker may have completed, dispatched, or recovered
                # this candidate after the initial unlocked discovery query.
                if row is None:
                    continue

                has_external_binding = row["action_digest"] is not None
                dispatch_started = bool(row["dispatch_started"])

                if has_external_binding and not dispatch_started:
                    # The dispatch-start marker is written under this same
                    # request lock before adapter.execute can be called.
                    details = {
                        "reason": "stale_claim_before_provider_dispatch",
                        "adapter_id": row["adapter_id"],
                        "adapter_version": row["adapter_version"],
                        "provider_id": row["provider_id"],
                        "provider_scope": row["provider_scope"],
                    }
                    connection.execute(
                        """
                        INSERT INTO tool_dispatch_recovery_events
                            (id, user_id, request_id, event_type,
                             action_digest, details_json, created_at)
                        VALUES (?, ?, ?, 'dispatch_not_started', ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()), user_id, request_id,
                            row["action_digest"],
                            json.dumps(
                                details, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False,
                            ),
                            now,
                        ),
                    )
                    terminal_status = "failed"
                    error_code = "recovery_dispatch_not_started"
                else:
                    # A generic execution or a durable dispatch marker means
                    # the external side effect may already have happened.
                    terminal_status = "outcome_unknown"
                    error_code = "recovery_outcome_unknown"

                attempt = connection.execute(
                    """
                    UPDATE tool_execution_attempts
                    SET status = ?, updated_at = ?, finished_at = ?,
                        error_code = ?
                    WHERE request_id = ? AND user_id = ? AND status = 'claimed'
                    """,
                    (
                        terminal_status, now, now, error_code,
                        request_id, user_id,
                    ),
                )
                if attempt.rowcount != 1:
                    raise PermissionError(
                        "Tool execution attempt is no longer awaiting recovery"
                    )

                request_update = connection.execute(
                    """
                    UPDATE tool_requests
                    SET status = ?, updated_at = ?
                    WHERE id = ? AND user_id = ? AND status = 'executing'
                      AND consumed_at IS NOT NULL
                    """,
                    (terminal_status, now, request_id, user_id),
                )
                if request_update.rowcount != 1:
                    raise PermissionError(
                        "Tool request is no longer awaiting recovery"
                    )
                recovered += 1
        return recovered

    def begin_external_dispatch(
        self,
        user_id: str,
        request_id: str,
        *,
        expected_contract_fingerprint: str,
        adapter_id: str,
        adapter_version: str,
        provider_id: str,
        provider_scope: str,
        capabilities: dict,
    ) -> dict:
        """Atomically revalidate a passkey authorization and freeze dispatch start."""
        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            row = connection.execute(
                """
                SELECT r.*, a.status AS attempt_status,
                       a.idempotency_key, a.id AS attempt_id,
                       z.id AS authorization_id, z.proposal_digest,
                       z.contract_fingerprint AS authorized_fingerprint,
                       z.credential_id, z.challenge_id,
                       c.revoked_at, h.purpose, h.request_id AS challenge_request_id,
                       h.consumed_at AS challenge_consumed_at,
                       h.proposal_digest AS challenge_digest,
                       h.contract_fingerprint AS challenge_fingerprint,
                       u.deleted_at
                FROM tool_requests AS r
                JOIN tool_execution_attempts AS a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                LEFT JOIN tool_authorizations AS z
                  ON z.request_id = r.id AND z.user_id = r.user_id
                LEFT JOIN webauthn_credentials AS c
                  ON c.id = z.credential_id AND c.user_id = z.user_id
                LEFT JOIN webauthn_challenges AS h
                  ON h.id = z.challenge_id AND h.user_id = z.user_id
                JOIN users AS u ON u.id = r.user_id
                WHERE r.id = ? AND r.user_id = ?
                """,
                (request_id, user_id),
            ).fetchone()
            if row is None:
                raise LookupError("External tool execution not found")
            if row["deleted_at"] is not None:
                raise PermissionError("User account is not active")
            if (
                row["authorization_policy"] != "passkey"
                or row["status"] != "executing"
                or row["consumed_at"] is None
                or row["attempt_status"] != "claimed"
                or row["idempotency_key"] != request_id
            ):
                raise PermissionError("Execution is not eligible for external dispatch")
            if (
                row["authorization_id"] is None
                or row["credential_id"] is None
                or row["revoked_at"] is not None
                or row["purpose"] != "tool_approval"
                or row["challenge_request_id"] != request_id
                or row["challenge_consumed_at"] is None
            ):
                raise PermissionError("Active passkey authorization is required")
            if (
                row["contract_fingerprint"] != expected_contract_fingerprint
                or row["authorized_fingerprint"] != expected_contract_fingerprint
                or row["challenge_fingerprint"] != expected_contract_fingerprint
            ):
                raise PermissionError("Authorized tool contract has changed")
            arguments = json.loads(row["arguments_json"])
            current_digest = _request_digest(
                row["tool_id"], arguments, expected_contract_fingerprint
            )
            audit = json.loads(row["audit_json"] or "{}")
            proposal = audit.get("proposal") if isinstance(audit, dict) else None
            if (
                not isinstance(proposal, dict)
                or proposal.get("arguments_sha256") != current_digest
                or row["proposal_digest"] != current_digest
                or row["challenge_digest"] != current_digest
            ):
                raise PermissionError("Passkey authorization does not match action")
            expires_at = row["expires_at"]
            if not isinstance(expires_at, str) or not expires_at.strip():
                raise PermissionError("Tool authorization expiry is required")
            try:
                expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise PermissionError("Tool authorization expiry is invalid") from exc
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                raise PermissionError("Tool authorization expiry must include a timezone")
            if expiry <= datetime.now(timezone.utc):
                raise PermissionError("Tool authorization has expired")
            binding = connection.execute(
                """
                SELECT * FROM tool_execution_bindings
                WHERE request_id = ? AND user_id = ?
                """,
                (request_id, user_id),
            ).fetchone()
            if binding is None:
                raise PermissionError("Persisted external dispatch binding is required")
            if (
                binding["tool_contract_fingerprint"] != expected_contract_fingerprint
                or binding["adapter_id"] != adapter_id
                or binding["adapter_version"] != adapter_version
                or binding["provider_id"] != provider_id
                or binding["provider_scope"] != provider_scope
                or binding["capabilities_json"] != json.dumps(
                    capabilities, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                )
                or json.loads(binding["payload_json"]) != arguments
            ):
                raise PermissionError("Registered adapter does not match dispatch binding")
            digest_input = {
                "user_id": user_id,
                "tool_id": row["tool_id"],
                "contract_fingerprint": expected_contract_fingerprint,
                "adapter_id": adapter_id,
                "adapter_version": adapter_version,
                "provider_id": provider_id,
                "provider_scope": provider_scope,
                "arguments": arguments,
            }
            digest = hashlib.sha256(json.dumps(
                digest_input, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")).hexdigest()
            if digest != binding["action_digest"]:
                raise PermissionError("Dispatch action digest verification failed")
            # Revalidate certification, attestation signature and key status
            # inside the same transaction that records dispatch_started.
            certification_rows = connection.execute(
                """
                SELECT c.* FROM external_adapter_certifications AS c
                WHERE c.provider_id = ? AND c.adapter_id = ?
                  AND c.adapter_version = ? AND c.provider_scope = ?
                  AND c.tool_id = ? AND c.tool_contract_fingerprint = ?
                  AND c.capabilities_json = ? AND c.expires_at > ?
                  AND NOT EXISTS (
                    SELECT 1 FROM external_adapter_certification_revocations AS cr
                    WHERE cr.certification_id = c.id
                  )
                ORDER BY c.created_at DESC, c.id DESC
                """,
                (
                    provider_id, adapter_id, adapter_version, provider_scope,
                    row["tool_id"], expected_contract_fingerprint,
                    json.dumps(capabilities, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False),
                    now,
                ),
            ).fetchall()
            trusted_certification = False
            for certification_row in certification_rows:
                try:
                    evidence_refs = json.loads(certification_row["evidence_references_json"])
                    package_id = evidence_refs[0].split(":", 1)[1]
                    package_row = connection.execute(
                        "SELECT * FROM external_adapter_evidence_packages WHERE id = ?",
                        (package_id,),
                    ).fetchone()
                    attestation_row = connection.execute(
                        """
                        SELECT a.*, k.public_key, k.runner_id AS trusted_runner_id,
                               k.provider_id AS trusted_provider_id,
                               k.adapter_id AS trusted_adapter_id,
                               k.adapter_version AS trusted_adapter_version,
                               k.provider_scope AS trusted_provider_scope,
                               k.tool_id AS trusted_tool_id,
                               k.tool_contract_fingerprint AS trusted_tool_contract_fingerprint,
                               k.valid_from, k.valid_until
                        FROM external_adapter_evidence_attestations AS a
                        JOIN trusted_runner_keys AS k ON k.key_id = a.key_id
                        WHERE a.package_id = ?
                          AND NOT EXISTS (
                            SELECT 1 FROM trusted_runner_key_revocations AS kr
                            WHERE kr.key_id = k.key_id
                          )
                        """,
                        (package_id,),
                    ).fetchone()
                    if package_row is None or attestation_row is None:
                        continue
                    attestation_payload = json.loads(attestation_row["payload_json"])
                    from backend.app.tools.attestation import (
                        _parse_timestamp, verify_package_attestation,
                    )
                    attestation_issued = _parse_timestamp(
                        attestation_payload["issued_at"], "issued_at"
                    )
                    attestation_expires = _parse_timestamp(
                        attestation_payload["expires_at"], "expires_at"
                    )
                    runner_key_start = _parse_timestamp(
                        attestation_row["valid_from"], "valid_from"
                    )
                    runner_key_end = _parse_timestamp(
                        attestation_row["valid_until"], "valid_until"
                    )
                    if (
                        attestation_issued > datetime.now(timezone.utc)
                        or attestation_expires <= datetime.now(timezone.utc)
                        or runner_key_start > attestation_issued
                        or attestation_expires > runner_key_end
                        or runner_key_start > datetime.now(timezone.utc)
                        or runner_key_end <= datetime.now(timezone.utc)
                        or attestation_row["runner_id"] != attestation_row["trusted_runner_id"]
                        or attestation_row["nonce"] != attestation_payload.get("nonce")
                        or attestation_row["trusted_provider_id"] != provider_id
                        or attestation_row["trusted_adapter_id"] != adapter_id
                        or attestation_row["trusted_adapter_version"] != adapter_version
                        or attestation_row["trusted_provider_scope"] != provider_scope
                        or attestation_row["trusted_tool_id"] != row["tool_id"]
                        or attestation_row["trusted_tool_contract_fingerprint"] != expected_contract_fingerprint
                    ):
                        continue
                    signed_package = {
                        "id": package_id,
                        "manifest_sha256": package_row["manifest_sha256"],
                        "artifact_hashes": json.loads(package_row["artifact_hashes_json"]),
                        "provider_id": package_row["provider_id"],
                        "adapter_id": package_row["adapter_id"],
                        "adapter_version": package_row["adapter_version"],
                        "provider_scope": package_row["provider_scope"],
                        "sandbox_environment": package_row["sandbox_environment"],
                    }
                    if verify_package_attestation(
                        bytes(attestation_row["public_key"]),
                        attestation_payload, attestation_row["signature"],
                        package=signed_package, runner_id=attestation_row["runner_id"],
                    ) != attestation_row["payload_sha256"]:
                        continue
                    artifact_rows = connection.execute(
                        """
                        SELECT artifact_name, content
                        FROM external_adapter_evidence_artifacts
                        WHERE package_id = ?
                        """,
                        (package_id,),
                    ).fetchall()
                    from backend.app.tools.conformance import verify_evidence_manifest
                    evidence_check = verify_evidence_manifest(
                        json.loads(package_row["manifest_json"]),
                        {item["artifact_name"]: bytes(item["content"])
                         for item in artifact_rows},
                    )
                    if (
                        certification_row["test_report_sha256"] != package_row["manifest_sha256"]
                        or _parse_timestamp(certification_row["expires_at"], "certification_expires_at")
                           > _parse_timestamp(package_row["expires_at"], "package_expires_at")
                        or _parse_timestamp(certification_row["expires_at"], "certification_expires_at")
                           > _parse_timestamp(attestation_payload["expires_at"], "attestation_expires_at")
                        or evidence_check["manifest_sha256"] != package_row["manifest_sha256"]
                        or evidence_check["artifact_sha256"]
                           != json.loads(package_row["artifact_hashes_json"])
                        or attestation_payload["package_id"] != package_id
                        or attestation_payload["manifest_sha256"] != package_row["manifest_sha256"]
                        or package_row["provider_id"] != provider_id
                        or package_row["adapter_id"] != adapter_id
                        or package_row["adapter_version"] != adapter_version
                        or package_row["provider_scope"] != provider_scope
                        or package_row["tool_id"] != row["tool_id"]
                        or package_row["tool_contract_fingerprint"] != expected_contract_fingerprint
                        or package_row["capabilities_json"] != json.dumps(
                            capabilities, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False,
                        )
                    ):
                        continue
                    trusted_certification = True
                    break
                except (
                    IndexError, KeyError, LookupError, TypeError, ValueError,
                    PermissionError,
                ):
                    continue
            if not trusted_certification:
                raise PermissionError(
                    "Active trusted evidence certification is required at dispatch time"
                )

            existing = connection.execute(
                """
                SELECT 1 FROM tool_dispatch_audit_events
                WHERE request_id = ? AND event_type = 'dispatch_started'
                """,
                (request_id,),
            ).fetchone()
            if existing is not None:
                raise PermissionError("External dispatch has already been initiated")
            connection.execute(
                """
                INSERT INTO tool_dispatch_audit_events
                    (id, user_id, request_id, event_type, action_digest,
                     details_json, created_at)
                VALUES (?, ?, ?, 'dispatch_started', ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()), user_id, request_id, digest,
                    json.dumps({
                        "attempt_id": row["attempt_id"],
                        "adapter_id": adapter_id,
                        "adapter_version": adapter_version,
                        "provider_id": provider_id,
                        "provider_scope": provider_scope,
                    }, sort_keys=True, separators=(",", ":")),
                    now,
                ),
            )
        return {
            "request_id": request_id,
            "idempotency_key": row["idempotency_key"],
            "action_digest": digest,
            "payload": arguments,
        }

    def record_external_dispatch_outcome(
        self,
        user_id: str,
        request_id: str,
        *,
        outcome: str,
        action_digest: str,
        result: dict | None = None,
        error_code: str | None = None,
        evidence_reference: str | None = None,
    ) -> dict:
        """Persist one definitive or unknown provider outcome without retrying."""
        if outcome not in ("succeeded", "failed", "unknown"):
            raise ValueError("External dispatch outcome is invalid")
        if not isinstance(action_digest, str) or len(action_digest) != 64:
            raise ValueError("Action digest is invalid")
        if outcome == "succeeded":
            if not isinstance(result, dict) or error_code is not None:
                raise ValueError("Successful outcome requires a result only")
            validate_personal_payload(result)
        else:
            if result is not None:
                raise ValueError("Non-success outcome cannot contain a result")
            if (
                not isinstance(error_code, str)
                or not error_code
                or len(error_code) > 64
                or not error_code.replace("_", "").isalnum()
            ):
                raise ValueError("External dispatch error code is invalid")
        if evidence_reference is not None and (
            not isinstance(evidence_reference, str)
            or not evidence_reference.strip()
            or len(evidence_reference) > 256
        ):
            raise ValueError("Provider evidence reference is invalid")
        now = _utc_now()
        request_status = {
            "succeeded": "completed",
            "failed": "failed",
            "unknown": "outcome_unknown",
        }[outcome]
        attempt_status = {
            "succeeded": "succeeded",
            "failed": "failed",
            "unknown": "outcome_unknown",
        }[outcome]
        event_type = {
            "succeeded": "dispatch_succeeded",
            "failed": "dispatch_failed",
            "unknown": "dispatch_unknown",
        }[outcome]
        with self._request_transaction(user_id, request_id) as connection:
            started = connection.execute(
                """
                SELECT action_digest FROM tool_dispatch_audit_events
                WHERE request_id = ? AND user_id = ?
                  AND event_type = 'dispatch_started'
                """,
                (request_id, user_id),
            ).fetchone()
            if started is None or started["action_digest"] != action_digest:
                raise PermissionError("No matching initiated dispatch exists")
            prior = connection.execute(
                """
                SELECT 1 FROM tool_dispatch_audit_events
                WHERE request_id = ? AND user_id = ?
                  AND event_type IN (
                    'dispatch_succeeded', 'dispatch_failed', 'dispatch_unknown'
                  )
                """,
                (request_id, user_id),
            ).fetchone()
            if prior is not None:
                raise PermissionError("Dispatch outcome has already been recorded")
            connection.execute(
                """
                INSERT INTO tool_dispatch_audit_events
                    (id, user_id, request_id, event_type, action_digest,
                     details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()), user_id, request_id, event_type,
                    action_digest,
                    json.dumps({
                        "error_code": error_code,
                        "evidence_reference": evidence_reference,
                    }, sort_keys=True, separators=(",", ":")),
                    now,
                ),
            )
            request_update = connection.execute(
                """
                UPDATE tool_requests
                SET status = ?, result_json = ?, updated_at = ?
                WHERE id = ? AND user_id = ? AND status = 'executing'
                  AND consumed_at IS NOT NULL
                """,
                (
                    request_status,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    now, request_id, user_id,
                ),
            )
            if request_update.rowcount != 1:
                raise PermissionError("Tool request is no longer dispatchable")
            attempt_update = connection.execute(
                """
                UPDATE tool_execution_attempts
                SET status = ?, updated_at = ?, finished_at = ?, error_code = ?
                WHERE request_id = ? AND user_id = ? AND status = 'claimed'
                """,
                (attempt_status, now, now, error_code, request_id, user_id),
            )
            if attempt_update.rowcount != 1:
                raise PermissionError("Tool execution attempt is no longer active")
        return self.get(user_id, request_id)

    def begin_external_outcome_lookup(
        self,
        user_id: str,
        request_id: str,
        *,
        certification_id: str,
        provider_id: str,
        adapter_id: str,
        adapter_version: str,
        provider_scope: str,
        tool_id: str,
        tool_contract_fingerprint: str,
        capabilities: dict,
        action_digest: str,
    ) -> dict:
        """Atomically authorize a read-only provider lookup against live trust."""
        if not isinstance(action_digest, str) or len(action_digest) != 64:
            raise ValueError("Lookup action digest is invalid")
        lookup_id = str(uuid.uuid4())
        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            execution = connection.execute(
                """
                SELECT r.status AS request_status, r.consumed_at,
                       a.status AS attempt_status, b.action_digest,
                       b.idempotency_key
                FROM tool_requests AS r
                JOIN tool_execution_attempts AS a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                JOIN tool_execution_bindings AS b
                  ON b.request_id = r.id AND b.user_id = r.user_id
                WHERE r.id = ? AND r.user_id = ?
                """,
                (request_id, user_id),
            ).fetchone()
            if (
                execution is None
                or execution["request_status"] != "outcome_unknown"
                or execution["attempt_status"] != "outcome_unknown"
                or execution["consumed_at"] is None
                or execution["idempotency_key"] != request_id
                or execution["action_digest"] != action_digest
            ):
                raise PermissionError(
                    "Execution is no longer eligible for provider outcome lookup"
                )

            certification = self.get_active_external_adapter_certification(
                provider_id=provider_id,
                adapter_id=adapter_id,
                adapter_version=adapter_version,
                provider_scope=provider_scope,
                tool_id=tool_id,
                tool_contract_fingerprint=tool_contract_fingerprint,
                capabilities=capabilities,
            )
            if certification is None or certification["id"] != certification_id:
                raise PermissionError(
                    "Outcome lookup requires an active, matching trusted certification"
                )
            references = certification.get("evidence_references", [])
            if (
                not isinstance(references, list)
                or not references
                or not isinstance(references[0], str)
                or ":" not in references[0]
            ):
                raise PermissionError("Certification evidence reference is invalid")
            # Match the canonical reference parsing used by certification validation.
            package_id = references[0].split(":", 1)[1]
            attestation = self.get_external_adapter_evidence_attestation(package_id)
            if attestation.get("key_revoked"):
                raise PermissionError("Trusted runner key has been revoked")
            key_id = attestation.get("key_id")
            if not isinstance(key_id, str) or not key_id:
                raise PermissionError("Trusted runner attestation key is invalid")

            started = connection.execute(
                """
                SELECT 1 FROM tool_dispatch_audit_events
                WHERE user_id = ? AND request_id = ?
                  AND event_type = 'dispatch_started'
                  AND action_digest = ?
                """,
                (user_id, request_id, action_digest),
            ).fetchone()
            if started is None:
                raise PermissionError("No matching external dispatch exists")
            details = {
                "certification_id": certification_id,
                "evidence_package_id": package_id,
                "runner_key_id": key_id,
                "provider_id": provider_id,
                "adapter_id": adapter_id,
                "adapter_version": adapter_version,
                "provider_scope": provider_scope,
                "tool_id": tool_id,
                "tool_contract_fingerprint": tool_contract_fingerprint,
            }
            connection.execute(
                """
                INSERT INTO tool_dispatch_lookup_authorizations
                    (id, user_id, request_id, certification_id,
                     action_digest, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lookup_id, user_id, request_id, certification_id,
                    action_digest,
                    json.dumps(details, sort_keys=True, separators=(",", ":")),
                    now,
                ),
            )
        return {"id": lookup_id, **details, "created_at": now}

    def record_external_outcome_lookup(
        self,
        user_id: str,
        request_id: str,
        *,
        action_digest: str,
        outcome: str,
        evidence_reference: str | None,
        lookup_authorization_id: str | None = None,
        result: dict | None = None,
    ) -> None:
        if outcome not in ("succeeded", "failed", "unknown"):
            raise ValueError("Lookup outcome is invalid")
        if not isinstance(lookup_authorization_id, str) or not lookup_authorization_id:
            raise ValueError("Lookup authorization ID is required")
        if evidence_reference is not None and (
            not isinstance(evidence_reference, str)
            or not evidence_reference.strip()
            or len(evidence_reference) > 256
        ):
            raise ValueError("Provider evidence reference is invalid")
        if outcome == "succeeded":
            if not isinstance(result, dict):
                raise ValueError("Successful provider lookup requires a result object")
            validate_personal_payload(result)
        elif result is not None:
            raise ValueError("Only a successful provider lookup may include a result")
        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            started = connection.execute(
                """
                SELECT action_digest FROM tool_dispatch_audit_events
                WHERE user_id = ? AND request_id = ?
                  AND event_type = 'dispatch_started'
                """,
                (user_id, request_id),
            ).fetchone()
            if started is None or started["action_digest"] != action_digest:
                raise PermissionError("No matching dispatch exists for lookup")
            authorization = connection.execute(
                """
                SELECT 1 FROM tool_dispatch_lookup_authorizations
                WHERE id = ? AND user_id = ? AND request_id = ?
                  AND action_digest = ?
                """,
                (lookup_authorization_id, user_id, request_id, action_digest),
            ).fetchone()
            if authorization is None:
                raise PermissionError("No matching lookup authorization exists")
            connection.execute(
                """
                INSERT INTO tool_dispatch_audit_events
                    (id, user_id, request_id, event_type, action_digest,
                     details_json, created_at)
                VALUES (?, ?, ?, 'outcome_lookup', ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()), user_id, request_id, action_digest,
                    json.dumps({
                        "observed_outcome": outcome,
                        "evidence_reference": evidence_reference,
                        "lookup_authorization_id": lookup_authorization_id,
                        "result": result,
                    }, sort_keys=True, separators=(",", ":")),
                    now,
                ),
            )

    def confirm_external_outcome_lookup(
        self,
        user_id: str,
        request_id: str,
        *,
        lookup_authorization_id: str,
        owner_confirmed: bool,
    ) -> dict:
        """Apply a provider lookup only after an explicit owner confirmation."""
        if owner_confirmed is not True:
            raise PermissionError("Explicit owner confirmation is required")
        if not isinstance(lookup_authorization_id, str) or not lookup_authorization_id:
            raise ValueError("Lookup authorization ID is required")
        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            request = connection.execute(
                "SELECT status, consumed_at FROM tool_requests WHERE id=? AND user_id=?",
                (request_id, user_id),
            ).fetchone()
            attempt = connection.execute(
                """SELECT status FROM tool_execution_attempts
                   WHERE request_id=? AND user_id=?""",
                (request_id, user_id),
            ).fetchone()
            if (
                request is None or request["status"] != "outcome_unknown"
                or request["consumed_at"] is None
                or attempt is None or attempt["status"] != "outcome_unknown"
            ):
                raise PermissionError("Only an unresolved external attempt can be reconciled")
            lookup = connection.execute(
                """SELECT e.action_digest,e.details_json
                   FROM tool_dispatch_audit_events e
                   JOIN tool_dispatch_lookup_authorizations a
                     ON a.id=? AND a.user_id=e.user_id AND a.request_id=e.request_id
                    AND a.action_digest=e.action_digest
                   WHERE e.user_id=? AND e.request_id=?
                     AND e.event_type='outcome_lookup'
                   ORDER BY e.created_at DESC,e.id DESC LIMIT 1""",
                (lookup_authorization_id, user_id, request_id),
            ).fetchone()
            if lookup is None:
                raise PermissionError("A matching recorded provider lookup is required")
            details = json.loads(lookup["details_json"])
            if details.get("lookup_authorization_id") != lookup_authorization_id:
                raise PermissionError("Provider lookup authorization does not match")
            outcome = details.get("observed_outcome")
            evidence = details.get("evidence_reference")
            if outcome not in {"succeeded", "failed"} or not isinstance(evidence, str) or not evidence.strip():
                raise PermissionError("Provider lookup does not contain a definitive evidenced outcome")
            result = details.get("result")
            if outcome == "succeeded":
                if not isinstance(result, dict):
                    raise PermissionError("Successful lookup result is unavailable for owner review")
                validate_personal_payload(result)
            elif result is not None:
                raise PermissionError("Failed lookup cannot include a success result")
            target = "completed" if outcome == "succeeded" else "failed"
            updated = connection.execute(
                """UPDATE tool_requests SET status=?,result_json=?,updated_at=?
                   WHERE id=? AND user_id=? AND status='outcome_unknown'
                     AND consumed_at IS NOT NULL""",
                (
                    target,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    now, request_id, user_id,
                ),
            )
            if updated.rowcount != 1:
                raise PermissionError("Tool request changed during owner reconciliation")
            attempt_update = connection.execute(
                """UPDATE tool_execution_attempts
                   SET status=?,updated_at=?,finished_at=?,error_code=?
                   WHERE request_id=? AND user_id=? AND status='outcome_unknown'""",
                (
                    "succeeded" if target == "completed" else "failed",
                    now, now,
                    None if target == "completed" else "owner_confirmed_provider_failure",
                    request_id, user_id,
                ),
            )
            if attempt_update.rowcount != 1:
                raise PermissionError("Tool execution attempt changed during owner reconciliation")
            connection.execute(
                """INSERT INTO tool_dispatch_audit_events
                   (id,user_id,request_id,event_type,action_digest,details_json,created_at)
                   VALUES (?,?,?,'outcome_reconciled',?,?,?)""",
                (
                    str(uuid.uuid4()), user_id, request_id, lookup["action_digest"],
                    json.dumps({
                        "lookup_authorization_id": lookup_authorization_id,
                        "observed_outcome": outcome,
                        "owner_confirmed": True,
                        "evidence_reference": evidence,
                    }, sort_keys=True, separators=(",", ":")),
                    now,
                ),
            )
        return {
            "request_id": request_id,
            "status": target,
            "owner_confirmed": True,
            "evidence_reference": evidence,
        }

    def get_dispatch_audit(self, user_id: str, request_id: str) -> list[dict]:
        rows = self.database.connect().execute(
            """
            SELECT event_type, action_digest, details_json, created_at
            FROM tool_dispatch_audit_events
            WHERE user_id = ? AND request_id = ?
            ORDER BY created_at, id
            """,
            (user_id, request_id),
        ).fetchall()
        return [
            {
                "event_type": row["event_type"],
                "action_digest": row["action_digest"],
                "details": json.loads(row["details_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def get_execution_history(
        self,
        user_id: str,
        request_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict]:
        """Return owner-scoped history, optionally bounded to one page."""
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int)
            or not 1 <= limit <= 101
        ):
            raise ValueError("Execution history limit must be between 1 and 101")
        if (
            isinstance(offset, bool) or not isinstance(offset, int)
            or not 0 <= offset <= 100_000
        ):
            raise ValueError("Execution history offset is out of range")
        if limit is None and offset != 0:
            raise ValueError("An execution history offset requires a limit")
        connection = self.database.connect()
        request = connection.execute(
            """
            SELECT 1 FROM tool_requests
            WHERE id = ? AND user_id = ?
            """,
            (request_id, user_id),
        ).fetchone()
        if request is None:
            raise LookupError("Tool request not found")

        query = """
            SELECT id, record_type, event_type, action_digest,
                   details_json, created_at, certification_id,
                   outcome, error_code, note
            FROM (
                SELECT
                    id,
                    'dispatch_audit' AS record_type,
                    event_type,
                    action_digest,
                    details_json,
                    created_at,
                    NULL AS certification_id,
                    NULL AS outcome,
                    NULL AS error_code,
                    NULL AS note
                FROM tool_dispatch_audit_events
                WHERE user_id = ? AND request_id = ?

                UNION ALL

                SELECT
                    id,
                    'dispatch_recovery' AS record_type,
                    event_type,
                    action_digest,
                    details_json,
                    created_at,
                    NULL AS certification_id,
                    NULL AS outcome,
                    NULL AS error_code,
                    NULL AS note
                FROM tool_dispatch_recovery_events
                WHERE user_id = ? AND request_id = ?

                UNION ALL

                SELECT
                    id,
                    'lookup_authorization' AS record_type,
                    'lookup_authorized' AS event_type,
                    action_digest,
                    details_json,
                    created_at,
                    certification_id,
                    NULL AS outcome,
                    NULL AS error_code,
                    NULL AS note
                FROM tool_dispatch_lookup_authorizations
                WHERE user_id = ? AND request_id = ?

                UNION ALL

                SELECT
                    id,
                    'execution_reconciliation' AS record_type,
                    'execution_reconciled' AS event_type,
                    NULL AS action_digest,
                    '{}' AS details_json,
                    created_at,
                    NULL AS certification_id,
                    outcome,
                    error_code,
                    note
                FROM tool_execution_reconciliation_events
                WHERE user_id = ? AND request_id = ?
            )
            ORDER BY created_at ASC, record_type ASC, id ASC
            """
        parameters = (
            user_id, request_id,
            user_id, request_id,
            user_id, request_id,
            user_id, request_id,
        )
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            parameters += (limit, offset)
        rows = connection.execute(query, parameters).fetchall()

        history = []
        for row in rows:
            details = json.loads(row["details_json"])
            if row["record_type"] == "execution_reconciliation":
                details = {
                    "outcome": row["outcome"],
                    "error_code": row["error_code"],
                    "note": row["note"],
                    "reconciled_by": user_id,
                }
            history.append({
                "id": row["id"],
                "record_type": row["record_type"],
                "event_type": row["event_type"],
                "action_digest": row["action_digest"],
                "details": details,
                "created_at": row["created_at"],
                "certification_id": row["certification_id"],
            })
        return history

    def get_execution_history_for_operator(
        self,
        operator: dict,
        request_id: str,
        *,
        reason: str,
        limit: int,
        offset: int = 0,
    ) -> dict:
        """Read a bounded execution history and audit the operator access atomically."""
        if (
            not isinstance(reason, str)
            or not reason.strip()
            or len(reason.strip()) < 8
            or len(reason) > 500
        ):
            raise ValueError("Investigation reason must be 8 to 500 characters")
        if (
            isinstance(limit, bool) or not isinstance(limit, int)
            or not 1 <= limit <= 50
        ):
            raise ValueError("Execution history limit must be between 1 and 50")
        if (
            isinstance(offset, bool) or not isinstance(offset, int)
            or not 0 <= offset <= 100_000
        ):
            raise ValueError("Execution history offset is out of range")

        dialect = getattr(self.database, "dialect", None)
        if dialect == "sqlite":
            transaction = self.database.transaction(immediate=True)
        elif dialect == "postgresql":
            transaction = self.database.transaction()
        else:
            raise RuntimeError("Unsupported persistence dialect for operator history")

        with transaction:
            connection = self.database.connect()
            if dialect == "postgresql":
                owner = connection.execute(
                    "SELECT user_id FROM tool_requests WHERE id = ?",
                    (request_id,),
                ).fetchone()
                if owner is None:
                    raise LookupError("Tool request not found")
                owner_lock = connection.execute(
                    "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL FOR UPDATE",
                    (owner["user_id"],),
                ).fetchone()
                if owner_lock is None:
                    raise LookupError("Tool request not found")
            query = (
                """
                SELECT
                    r.user_id, r.tool_id, r.status, r.created_at,
                    r.consumed_at,
                    a.status AS attempt_status,
                    a.claimed_at,
                    a.finished_at,
                    a.error_code AS attempt_error_code
                FROM tool_requests AS r
                LEFT JOIN tool_execution_attempts AS a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                WHERE r.id = ?
                """
            )
            if dialect == "postgresql":
                query += " FOR UPDATE OF r"
            request = connection.execute(query, (request_id,)).fetchone()
            if request is None:
                raise LookupError("Tool request not found")

            events = self.get_execution_history(
                request["user_id"],
                request_id,
                limit=limit + 1,
                offset=offset,
            )
            _insert_security_operator_audit(
                connection,
                operator,
                action="tool_execution_history.view",
                target_type="tool_request",
                target_id=request_id,
                details={
                    "reason": reason.strip(),
                    "request_owner_id": request["user_id"],
                    "tool_id": request["tool_id"],
                    "limit": limit,
                    "offset": offset,
                },
            )

            return {
                "request": {
                    "request_id": request_id,
                    "owner_user_id": request["user_id"],
                    "tool_id": request["tool_id"],
                    "status": request["status"],
                    "created_at": request["created_at"],
                    "consumed_at": request["consumed_at"],
                    "execution_attempt": (
                        {
                            "status": request["attempt_status"],
                            "claimed_at": request["claimed_at"],
                            "finished_at": request["finished_at"],
                            "error_code": request["attempt_error_code"],
                        }
                        if request["attempt_status"] is not None
                        else None
                    ),
                },
                "events": events,
            }

    def reconcile_execution_attempt(
        self,
        user_id: str,
        request_id: str,
        *,
        outcome: str,
        note: str,
        result: dict | None = None,
        error_code: str | None = None,
    ) -> dict:
        """Record an owner's manual resolution of an uncertain execution.

        This method never dispatches or retries the tool. The caller must have
        independently determined the external outcome before recording it.
        """
        if outcome not in ("succeeded", "failed"):
            raise ValueError("Reconciliation outcome must be succeeded or failed")
        if not isinstance(note, str) or not note.strip() or len(note) > 1000:
            raise ValueError("Reconciliation note must be 1 to 1000 characters")

        if outcome == "succeeded":
            if not isinstance(result, dict) or error_code is not None:
                raise ValueError(
                    "Successful reconciliation requires a result and no error code"
                )
            validate_personal_payload(result)
            result_json = json.dumps(result, ensure_ascii=False)
            final_status = "completed"
            final_error_code = None
        else:
            if result is not None:
                raise ValueError("Failed reconciliation cannot include a result")
            if error_code is None:
                error_code = "reconciled_failure"
            if (
                not isinstance(error_code, str)
                or not error_code
                or len(error_code) > 64
                or not error_code.replace("_", "").isalnum()
            ):
                raise ValueError("Tool execution error code is invalid")
            result_json = None
            final_status = "failed"
            final_error_code = error_code

        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            row = connection.execute(
                """
                SELECT r.status AS request_status, r.consumed_at,
                       a.status AS attempt_status
                FROM tool_requests AS r
                LEFT JOIN tool_execution_attempts AS a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                WHERE r.id = ? AND r.user_id = ?
                """,
                (request_id, user_id),
            ).fetchone()
            if row is None:
                raise LookupError("Tool request not found")
            if (
                row["request_status"] != "outcome_unknown"
                or row["attempt_status"] != "outcome_unknown"
                or row["consumed_at"] is None
            ):
                raise PermissionError("Tool execution is not awaiting reconciliation")

            reconciliation_id = str(uuid.uuid4())
            connection.execute(
                """
                INSERT INTO tool_execution_reconciliation_events (
                    id, user_id, request_id, outcome, note, error_code, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    reconciliation_id,
                    user_id,
                    request_id,
                    outcome,
                    note.strip(),
                    final_error_code,
                    now,
                ),
            )
            request_update = connection.execute(
                """
                UPDATE tool_requests
                SET status = ?, result_json = ?, updated_at = ?
                WHERE id = ? AND user_id = ? AND status = 'outcome_unknown'
                  AND consumed_at IS NOT NULL
                """,
                (
                    final_status,
                    result_json,
                    now,
                    request_id,
                    user_id,
                ),
            )
            if request_update.rowcount != 1:
                raise PermissionError("Tool execution is no longer awaiting reconciliation")

            attempt_update = connection.execute(
                """
                UPDATE tool_execution_attempts
                SET status = ?, updated_at = ?, finished_at = ?, error_code = ?
                WHERE request_id = ? AND user_id = ? AND status = 'outcome_unknown'
                """,
                (
                    outcome,
                    now,
                    now,
                    final_error_code,
                    request_id,
                    user_id,
                ),
            )
            if attempt_update.rowcount != 1:
                raise PermissionError("Tool execution attempt is no longer awaiting reconciliation")

        return self.get(user_id, request_id)

    def verify_external_adapter_evidence(
        self,
        manifest: dict,
        artifacts: dict[str, bytes],
    ) -> dict:
        """Verify and immutably persist evidence bytes before any human approval."""
        from backend.app.tools.conformance import verify_evidence_manifest

        verified = verify_evidence_manifest(manifest, artifacts)
        if self.conformance_suite_trust is not None:
            from backend.app.tools.conformance import verify_signed_suite_artifact
            trust = self.conformance_suite_trust
            verify_signed_suite_artifact(
                manifest, artifacts,
                authority_public_key=trust["public_key"],
                authority_key_id=trust["authority_key_id"],
                expected_suite_id=trust["expected_suite_id"],
                expected_suite_version=trust["expected_suite_version"],
            )
        package_id = str(uuid.uuid4())
        normalized = verified["manifest"]
        now = verified["verified_at"]
        capabilities_json = json.dumps(
            normalized["capabilities"], ensure_ascii=False,
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
        with self._operator_write_transaction() as connection:
            connection.execute(
                """
                INSERT INTO external_adapter_evidence_packages (
                    id, provider_id, adapter_id, adapter_version, provider_scope,
                    tool_id, tool_contract_fingerprint, capabilities_json,
                    test_suite_version, sandbox_environment, manifest_json,
                    manifest_sha256, artifact_hashes_json,
                    conformance_results_json, executed_at, verified_at,
                    expires_at, provenance, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unattested', ?)
                """,
                (
                    package_id, normalized["provider_id"], normalized["adapter_id"],
                    normalized["adapter_version"], normalized["provider_scope"],
                    normalized["tool_id"], normalized["tool_contract_fingerprint"],
                    capabilities_json, normalized["test_suite_version"],
                    normalized["sandbox_environment"],
                    json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False),
                    verified["manifest_sha256"],
                    json.dumps(verified["artifact_sha256"], sort_keys=True,
                               separators=(",", ":")),
                    json.dumps(verified["conformance_results"], sort_keys=True,
                               separators=(",", ":")),
                    normalized["executed_at"], now, verified["expires_at"], now,
                ),
            )
            for name, content in artifacts.items():
                connection.execute(
                    """
                    INSERT INTO external_adapter_evidence_artifacts
                        (id, package_id, artifact_name, sha256, content)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (str(uuid.uuid4()), package_id, name,
                     verified["artifact_sha256"][name], content),
                )
        return self.get_external_adapter_evidence_package(package_id)

    def get_external_adapter_evidence_package(self, package_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM external_adapter_evidence_packages WHERE id = ?",
            (package_id,),
        ).fetchone()
        if row is None:
            raise LookupError("Verified evidence package not found")
        artifacts = self.database.connect().execute(
            """
            SELECT artifact_name, sha256, content
            FROM external_adapter_evidence_artifacts
            WHERE package_id = ? ORDER BY artifact_name
            """,
            (package_id,),
        ).fetchall()
        attestation_state = self.database.connect().execute(
            """
            SELECT EXISTS(
                SELECT 1 FROM external_adapter_evidence_attestations AS a
                WHERE a.package_id = ?
            ) AS attested,
            EXISTS(
                SELECT 1 FROM external_adapter_evidence_attestations AS a
                JOIN trusted_runner_key_revocations AS r ON r.key_id = a.key_id
                WHERE a.package_id = ?
            ) AS revoked
            """,
            (package_id, package_id),
        ).fetchone()
        provenance = (
            "runner_attestation_revoked" if attestation_state["revoked"]
            else "runner_attested" if attestation_state["attested"]
            else row["provenance"]
        )
        return {
            "id": row["id"],
            "provider_id": row["provider_id"],
            "adapter_id": row["adapter_id"],
            "adapter_version": row["adapter_version"],
            "provider_scope": row["provider_scope"],
            "tool_id": row["tool_id"],
            "tool_contract_fingerprint": row["tool_contract_fingerprint"],
            "capabilities": json.loads(row["capabilities_json"]),
            "test_suite_version": row["test_suite_version"],
            "sandbox_environment": row["sandbox_environment"],
            "manifest": json.loads(row["manifest_json"]),
            "manifest_sha256": row["manifest_sha256"],
            "artifact_hashes": json.loads(row["artifact_hashes_json"]),
            "conformance_results": json.loads(row["conformance_results_json"]),
            "artifacts": {
                item["artifact_name"]: {
                    "sha256": item["sha256"], "content": bytes(item["content"])
                } for item in artifacts
            },
            "executed_at": row["executed_at"],
            "verified_at": row["verified_at"],
            "expires_at": row["expires_at"],
            "provenance": provenance,
        }

    def register_trusted_runner_key(
        self, *, key_id: str, runner_id: str, provider_id: str,
        adapter_id: str, adapter_version: str, provider_scope: str,
        tool_id: str, tool_contract_fingerprint: str,
        public_key: bytes, valid_from: str,
        valid_until: str, registered_by: str,
        audit_actor: dict | None = None,
    ) -> dict:
        """Register an externally generated Ed25519 public key; never stores private keys."""
        from backend.app.tools.attestation import _parse_timestamp

        for field, value in (
            ("key_id", key_id), ("runner_id", runner_id),
            ("provider_id", provider_id), ("adapter_id", adapter_id),
            ("adapter_version", adapter_version), ("provider_scope", provider_scope),
            ("tool_id", tool_id),
            ("tool_contract_fingerprint", tool_contract_fingerprint),
            ("registered_by", registered_by),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError(f"{field} must be a non-empty bounded identifier")
        if (
            not isinstance(tool_contract_fingerprint, str)
            or len(tool_contract_fingerprint) != 64
            or any(ch not in "0123456789abcdef" for ch in tool_contract_fingerprint)
        ):
            raise ValueError("Tool contract fingerprint must be lowercase SHA-256")
        if not isinstance(public_key, bytes) or len(public_key) != 32:
            raise ValueError("Ed25519 public key must contain exactly 32 bytes")
        start = _parse_timestamp(valid_from, "valid_from")
        end = _parse_timestamp(valid_until, "valid_until")
        now = datetime.now(timezone.utc)
        if end <= start or end <= now:
            raise ValueError("Trusted runner key validity window is invalid or expired")
        with self._operator_write_transaction() as connection:
            connection.execute(
                """
                INSERT INTO trusted_runner_keys (
                    key_id, runner_id, provider_id, adapter_id,
                    adapter_version, provider_scope, tool_id,
                    tool_contract_fingerprint, algorithm, public_key,
                    valid_from, valid_until, registered_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Ed25519', ?, ?, ?, ?, ?)
                """,
                (
                    key_id, runner_id, provider_id, adapter_id,
                    adapter_version, provider_scope, tool_id,
                    tool_contract_fingerprint, public_key,
                    start.isoformat(), end.isoformat(), registered_by.strip(),
                    now.isoformat(),
                ),
            )
            if audit_actor is not None:
                _insert_security_operator_audit(
                    connection, audit_actor,
                    action="runner_key.register",
                    target_type="trusted_runner_key",
                    target_id=key_id,
                    details={"runner_id": runner_id, "provider_id": provider_id, "adapter_id": adapter_id},
                )
        return self.get_trusted_runner_key(key_id)

    def get_trusted_runner_key(self, key_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM trusted_runner_keys WHERE key_id = ?", (key_id,)
        ).fetchone()
        if row is None:
            raise LookupError("Trusted runner key not found")
        revoked = self.database.connect().execute(
            "SELECT revoked_by, reason, created_at FROM trusted_runner_key_revocations "
            "WHERE key_id = ? ORDER BY created_at DESC LIMIT 1", (key_id,)
        ).fetchone()
        return {
            "key_id": row["key_id"], "runner_id": row["runner_id"],
            "provider_id": row["provider_id"], "adapter_id": row["adapter_id"],
            "adapter_version": row["adapter_version"],
            "provider_scope": row["provider_scope"], "tool_id": row["tool_id"],
            "tool_contract_fingerprint": row["tool_contract_fingerprint"],
            "algorithm": row["algorithm"], "public_key": bytes(row["public_key"]),
            "valid_from": row["valid_from"], "valid_until": row["valid_until"],
            "registered_by": row["registered_by"], "created_at": row["created_at"],
            "revocation": dict(revoked) if revoked else None,
        }

    def revoke_trusted_runner_key(
        self, key_id: str, *, revoked_by: str, reason: str,
        audit_actor: dict | None = None,
    ) -> None:
        if not isinstance(revoked_by, str) or not revoked_by.strip():
            raise ValueError("Revoking operator must be identified")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("Key revocation reason must be 1 to 1000 characters")
        with self._operator_write_transaction() as connection:
            dialect = getattr(self.database, "dialect", None)
            lock_clause = " FOR UPDATE" if dialect == "postgresql" else ""
            exists = connection.execute(
                "SELECT key_id FROM trusted_runner_keys WHERE key_id = ?" + lock_clause,
                (key_id,),
            ).fetchone()
            if exists is None:
                raise LookupError("Trusted runner key not found")
            prior = connection.execute(
                "SELECT 1 FROM trusted_runner_key_revocations WHERE key_id = ?",
                (key_id,),
            ).fetchone()
            if prior:
                raise PermissionError("Trusted runner key is already revoked")
            connection.execute(
                """
                INSERT INTO trusted_runner_key_revocations
                    (id, key_id, revoked_by, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), key_id, revoked_by.strip(),
                 reason.strip(), _utc_now()),
            )
            if audit_actor is not None:
                _insert_security_operator_audit(
                    connection, audit_actor,
                    action="runner_key.revoke",
                    target_type="trusted_runner_key",
                    target_id=key_id,
                    details={"reason": reason.strip()},
                )

    def build_external_adapter_evidence_attestation_payload(
        self, package_id: str, *, key_id: str, runner_id: str,
        nonce: str, issued_at: str, expires_at: str,
    ) -> dict:
        """Build the exact canonical statement for an external runner to sign."""
        from backend.app.tools.attestation import (
            _parse_timestamp, build_attestation_payload,
        )
        package = self.get_external_adapter_evidence_package(package_id)
        self._verify_conformance_suite_package(package)
        key = self.get_trusted_runner_key(key_id)
        now = datetime.now(timezone.utc)
        if key["revocation"] is not None:
            raise PermissionError("Trusted runner key has been revoked")
        if runner_id != key["runner_id"]:
            raise PermissionError("Runner identity does not match trusted key")
        if any(
            key[field] != package[field]
            for field in (
                "provider_id", "adapter_id", "adapter_version",
                "provider_scope", "tool_id", "tool_contract_fingerprint",
            )
        ):
            raise PermissionError("Evidence package is outside the trusted runner key scope")
        start = _parse_timestamp(key["valid_from"], "valid_from")
        end = _parse_timestamp(key["valid_until"], "valid_until")
        issued = _parse_timestamp(issued_at, "issued_at")
        expiry = _parse_timestamp(expires_at, "expires_at")
        if not (start <= issued <= now < expiry <= end):
            raise PermissionError("Attestation is outside the trusted key validity window")
        if expiry > _parse_timestamp(package["expires_at"], "package_expires_at"):
            raise PermissionError("Attestation cannot outlive its evidence package")
        return build_attestation_payload(
            package_id=package_id,
            manifest_sha256=package["manifest_sha256"],
            artifact_hashes=package["artifact_hashes"],
            runner_id=runner_id,
            provider_id=package["provider_id"],
            adapter_id=package["adapter_id"],
            adapter_version=package["adapter_version"],
            provider_scope=package["provider_scope"],
            sandbox_environment=package["sandbox_environment"],
            nonce=nonce, issued_at=issued_at, expires_at=expires_at,
        )

    def attest_external_adapter_evidence(
        self, package_id: str, *, key_id: str, runner_id: str,
        nonce: str, issued_at: str, expires_at: str, signature: str,
    ) -> dict:
        """Verify trusted-runner signature and atomically consume its nonce."""
        from backend.app.tools.attestation import (
            _parse_timestamp, build_attestation_payload,
            verify_ed25519_signature,
        )
        from backend.app.tools.conformance import verify_evidence_manifest

        package = self.get_external_adapter_evidence_package(package_id)
        self._verify_conformance_suite_package(package)
        key = self.get_trusted_runner_key(key_id)
        now = datetime.now(timezone.utc)
        if key["revocation"] is not None:
            raise PermissionError("Trusted runner key has been revoked")
        key_start = _parse_timestamp(key["valid_from"], "valid_from")
        key_end = _parse_timestamp(key["valid_until"], "valid_until")
        issued = _parse_timestamp(issued_at, "issued_at")
        expiry = _parse_timestamp(expires_at, "expires_at")
        if not (key_start <= issued <= now < expiry <= key_end):
            raise PermissionError("Attestation is outside the trusted key validity window")
        if expiry > _parse_timestamp(package["expires_at"], "package_expires_at"):
            raise PermissionError("Attestation cannot outlive its evidence package")
        if issued < _parse_timestamp(package["executed_at"], "executed_at"):
            raise PermissionError("Attestation predates the evidence execution")
        verified = verify_evidence_manifest(
            package["manifest"],
            {name: item["content"] for name, item in package["artifacts"].items()},
        )
        if (
            verified["manifest_sha256"] != package["manifest_sha256"]
            or verified["artifact_sha256"] != package["artifact_hashes"]
        ):
            raise PermissionError("Evidence package integrity verification failed")
        if runner_id != key["runner_id"]:
            raise PermissionError("Attestation runner does not match trusted key")
        if any(
            key[field] != package[field]
            for field in (
                "provider_id", "adapter_id", "adapter_version",
                "provider_scope", "tool_id", "tool_contract_fingerprint",
            )
        ):
            raise PermissionError("Evidence package is outside the trusted runner key scope")
        payload = build_attestation_payload(
            package_id=package_id,
            manifest_sha256=package["manifest_sha256"],
            artifact_hashes=package["artifact_hashes"],
            runner_id=runner_id,
            provider_id=package["provider_id"],
            adapter_id=package["adapter_id"],
            adapter_version=package["adapter_version"],
            provider_scope=package["provider_scope"],
            sandbox_environment=package["sandbox_environment"],
            nonce=nonce, issued_at=issued_at, expires_at=expires_at,
        )
        payload_hash = verify_ed25519_signature(
            key["public_key"], payload, signature
        )
        with self._operator_write_transaction() as connection:
            self._lock_runner_key_and_evidence_package(
                connection, key_id, package_id
            )
            if connection.execute(
                "SELECT 1 FROM trusted_runner_key_revocations WHERE key_id = ?",
                (key_id,),
            ).fetchone():
                raise PermissionError("Trusted runner key was revoked during verification")
            if connection.execute(
                "SELECT 1 FROM external_adapter_evidence_attestations WHERE package_id = ?",
                (package_id,),
            ).fetchone():
                raise PermissionError("Evidence package already has a runner attestation")
            if connection.execute(
                "SELECT 1 FROM external_adapter_evidence_attestations WHERE nonce = ?",
                (nonce,),
            ).fetchone():
                raise PermissionError("Attestation nonce has already been used")
            connection.execute(
                """
                INSERT INTO external_adapter_evidence_attestations (
                    id, package_id, key_id, runner_id, nonce,
                    payload_json, payload_sha256, signature, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), package_id, key_id, runner_id, nonce,
                 json.dumps(payload, sort_keys=True, separators=(",", ":")),
                 payload_hash, signature, now.isoformat()),
            )
        return self.get_external_adapter_evidence_attestation(package_id)

    def get_external_adapter_evidence_attestation(self, package_id: str) -> dict:
        row = self.database.connect().execute(
            """
            SELECT a.*, k.valid_from, k.valid_until,
                   EXISTS(
                     SELECT 1 FROM trusted_runner_key_revocations AS r
                     WHERE r.key_id = k.key_id
                   ) AS key_revoked
            FROM external_adapter_evidence_attestations AS a
            JOIN trusted_runner_keys AS k ON k.key_id = a.key_id
            WHERE a.package_id = ?
            """, (package_id,)
        ).fetchone()
        if row is None:
            raise LookupError("Trusted runner attestation not found")
        return {
            "id": row["id"], "package_id": row["package_id"],
            "key_id": row["key_id"], "runner_id": row["runner_id"],
            "nonce": row["nonce"], "payload": json.loads(row["payload_json"]),
            "payload_sha256": row["payload_sha256"],
            "signature": row["signature"], "verified_at": row["verified_at"],
            "key_valid_from": row["valid_from"], "key_valid_until": row["valid_until"],
            "key_revoked": bool(row["key_revoked"]),
        }

    def certify_external_adapter(
        self,
        *,
        evidence_package_id: str,
        approved_by: str,
        expires_at: str,
        audit_actor: dict | None = None,
    ) -> dict:
        """Human approval of a previously verified, exact-scope evidence package."""
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise ValueError("Approving operator must be identified")
        package = self.get_external_adapter_evidence_package(evidence_package_id)
        self._verify_conformance_suite_package(package)
        try:
            attestation = self.get_external_adapter_evidence_attestation(evidence_package_id)
        except LookupError as exc:
            raise PermissionError("Trusted runner attestation is required for certification") from exc
        if attestation["key_revoked"]:
            raise PermissionError("Evidence signer key has been revoked")
        from backend.app.tools.attestation import (
            _parse_timestamp, verify_package_attestation,
        )
        key = self.get_trusted_runner_key(attestation["key_id"])
        if key["runner_id"] != attestation["runner_id"]:
            raise PermissionError("Evidence attestation runner/key identity mismatch")
        if any(
            key[field] != package[field]
            for field in (
                "provider_id", "adapter_id", "adapter_version",
                "provider_scope", "tool_id", "tool_contract_fingerprint",
            )
        ):
            raise PermissionError("Evidence package is outside the trusted runner key scope")
        if attestation["nonce"] != attestation["payload"].get("nonce"):
            raise PermissionError("Runner attestation nonce binding is invalid")
        attestation_expiry = _parse_timestamp(
            attestation["payload"]["expires_at"], "expires_at"
        )
        now = datetime.now(timezone.utc)
        issued_at = _parse_timestamp(attestation["payload"]["issued_at"], "issued_at")
        key_valid_from = _parse_timestamp(key["valid_from"], "valid_from")
        key_valid_until = _parse_timestamp(key["valid_until"], "valid_until")
        if (
            issued_at > now
            or attestation_expiry <= now
            or key_valid_from > issued_at
            or attestation_expiry > key_valid_until
            or key_valid_from > now
            or key_valid_until <= now
        ):
            raise PermissionError("Runner attestation or signing key has expired")
        from backend.app.tools.conformance import verify_evidence_manifest

        reverified = verify_evidence_manifest(
            package["manifest"],
            {name: item["content"] for name, item in package["artifacts"].items()},
        )
        if (
            reverified["manifest_sha256"] != package["manifest_sha256"]
            or reverified["artifact_sha256"] != package["artifact_hashes"]
            or package["expires_at"] <= _utc_now()
        ):
            raise PermissionError("Evidence package integrity or freshness check failed")
        if verify_package_attestation(
            key["public_key"], attestation["payload"],
            attestation["signature"], package=package,
            runner_id=attestation["runner_id"],
        ) != attestation["payload_sha256"]:
            raise PermissionError("Runner attestation signature or binding is invalid")
        try:
            expiry = datetime.fromisoformat(expires_at)
        except (TypeError, ValueError) as exc:
            raise ValueError("Certification expiry must be an ISO timestamp") from exc
        now = datetime.now(timezone.utc)
        if expiry.tzinfo is None or expiry <= now:
            raise ValueError("Certification expiry must be timezone-aware and in the future")
        if expiry > datetime.fromisoformat(package["expires_at"]):
            raise ValueError("Certification cannot outlive its evidence package")
        if expiry > attestation_expiry:
            raise ValueError("Certification cannot outlive its runner attestation")

        certification_id = str(uuid.uuid4())
        now_text = now.isoformat()
        with self._operator_write_transaction() as connection:
            self._lock_runner_key_and_evidence_package(
                connection, attestation["key_id"], evidence_package_id
            )
            current_attestation = connection.execute(
                """
                SELECT a.key_id FROM external_adapter_evidence_attestations AS a
                WHERE a.package_id = ?
                  AND NOT EXISTS (
                    SELECT 1 FROM trusted_runner_key_revocations AS r
                    WHERE r.key_id = a.key_id
                  )
                """,
                (evidence_package_id,),
            ).fetchone()
            if (
                current_attestation is not None
                and current_attestation["key_id"] != attestation["key_id"]
            ):
                raise PermissionError("Evidence attestation changed during certification")
            if current_attestation is None:
                raise PermissionError("Trusted runner key is revoked or attestation is missing")
            evidence_reference = json.dumps(
                [f"evidence-package:{evidence_package_id}"],
                separators=(",", ":"),
            )
            duplicate_certification = connection.execute(
                """
                SELECT 1 FROM external_adapter_certifications
                WHERE evidence_references_json = ?
                """,
                (evidence_reference,),
            ).fetchone()
            if duplicate_certification is not None:
                raise PermissionError("Evidence package has already been certified")
            connection.execute(
                """
                INSERT INTO external_adapter_certifications (
                    id, provider_id, adapter_id, adapter_version, provider_scope,
                    tool_id, tool_contract_fingerprint, capabilities_json,
                    test_suite_version, conformance_results_json,
                    test_report_sha256, evidence_references_json, verified_at,
                    expires_at, approved_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    certification_id, package["provider_id"], package["adapter_id"],
                    package["adapter_version"], package["provider_scope"],
                    package["tool_id"], package["tool_contract_fingerprint"],
                    json.dumps(package["capabilities"], sort_keys=True, separators=(",", ":")),
                    package["test_suite_version"],
                    json.dumps(package["conformance_results"], sort_keys=True, separators=(",", ":")),
                    package["manifest_sha256"],
                    evidence_reference,
                    package["verified_at"], expiry.astimezone(timezone.utc).isoformat(), approved_by.strip(),
                    now_text,
                ),
            )
            if audit_actor is not None:
                _insert_security_operator_audit(
                    connection, audit_actor,
                    action="evidence.certify",
                    target_type="adapter_certification",
                    target_id=certification_id,
                    details={"evidence_package_id": evidence_package_id},
                )
        return self.get_external_adapter_certification(certification_id)

    def get_external_adapter_certification(self, certification_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM external_adapter_certifications WHERE id = ?",
            (certification_id,),
        ).fetchone()
        if row is None:
            raise LookupError("Adapter certification not found")
        return {
            "id": row["id"],
            "provider_id": row["provider_id"],
            "adapter_id": row["adapter_id"],
            "adapter_version": row["adapter_version"],
            "provider_scope": row["provider_scope"],
            "tool_id": row["tool_id"],
            "tool_contract_fingerprint": row["tool_contract_fingerprint"],
            "capabilities": json.loads(row["capabilities_json"]),
            "test_suite_version": row["test_suite_version"],
            "conformance_results": json.loads(row["conformance_results_json"]),
            "test_report_sha256": row["test_report_sha256"],
            "evidence_references": json.loads(row["evidence_references_json"]),
            "verified_at": row["verified_at"],
            "expires_at": row["expires_at"],
            "approved_by": row["approved_by"],
            "created_at": row["created_at"],
        }

    def get_active_external_adapter_certification(
        self,
        *,
        provider_id: str,
        adapter_id: str,
        adapter_version: str,
        provider_scope: str,
        tool_id: str,
        tool_contract_fingerprint: str,
        capabilities: dict,
    ) -> dict | None:
        now = datetime.now(timezone.utc).isoformat()
        rows = self.database.connect().execute(
            """
            SELECT c.*
            FROM external_adapter_certifications AS c
            WHERE c.provider_id = ? AND c.adapter_id = ?
              AND c.adapter_version = ? AND c.provider_scope = ?
              AND c.tool_id = ? AND c.tool_contract_fingerprint = ?
              AND c.expires_at > ?
              AND NOT EXISTS (
                SELECT 1 FROM external_adapter_certification_revocations AS r
                WHERE r.certification_id = c.id
              )
            ORDER BY c.created_at DESC, c.id DESC
            """,
            (
                provider_id, adapter_id, adapter_version, provider_scope,
                tool_id, tool_contract_fingerprint, now,
            ),
        ).fetchall()
        expected = json.dumps(
            capabilities, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        for row in rows:
            if row["capabilities_json"] != expected:
                continue
            certification = self.get_external_adapter_certification(row["id"])
            try:
                package_id = certification["evidence_references"][0].split(":", 1)[1]
                package = self.get_external_adapter_evidence_package(package_id)
                self._verify_conformance_suite_package(package)
                attestation = self.get_external_adapter_evidence_attestation(package_id)
                from backend.app.tools.attestation import (
                    verify_package_attestation,
                )
                from backend.app.tools.conformance import verify_evidence_manifest

                if attestation["key_revoked"]:
                    continue
                from backend.app.tools.attestation import _parse_timestamp
                if (
                    _parse_timestamp(attestation["payload"]["expires_at"], "expires_at")
                    <= datetime.now(timezone.utc)
                ):
                    continue
                key = self.get_trusted_runner_key(attestation["key_id"])
                issued_at = _parse_timestamp(
                    attestation["payload"]["issued_at"], "issued_at"
                )
                attestation_expiry = _parse_timestamp(
                    attestation["payload"]["expires_at"], "expires_at"
                )
                key_valid_from = _parse_timestamp(key["valid_from"], "valid_from")
                key_valid_until = _parse_timestamp(key["valid_until"], "valid_until")
                if (
                    key["runner_id"] != attestation["runner_id"]
                    or any(
                        key[field] != package[field]
                        for field in (
                            "provider_id", "adapter_id", "adapter_version",
                            "provider_scope", "tool_id", "tool_contract_fingerprint",
                        )
                    )
                    or attestation["nonce"] != attestation["payload"].get("nonce")
                    or issued_at > datetime.now(timezone.utc)
                    or key_valid_from > issued_at
                    or attestation_expiry > key_valid_until
                    or key_valid_until <= datetime.now(timezone.utc)
                ):
                    continue
                if verify_package_attestation(
                    key["public_key"], attestation["payload"],
                    attestation["signature"], package=package,
                    runner_id=attestation["runner_id"],
                ) != attestation["payload_sha256"]:
                    continue
                verified = verify_evidence_manifest(
                    package["manifest"],
                    {name: item["content"] for name, item in package["artifacts"].items()},
                )
            except (IndexError, KeyError, LookupError, TypeError, ValueError, PermissionError):
                continue
            if (
                verified["manifest_sha256"] != certification["test_report_sha256"]
                or verified["manifest_sha256"] != package["manifest_sha256"]
                or verified["artifact_sha256"] != package["artifact_hashes"]
                or package["expires_at"] <= now
                or _parse_timestamp(certification["expires_at"], "certification_expires_at")
                   > _parse_timestamp(package["expires_at"], "package_expires_at")
                or _parse_timestamp(certification["expires_at"], "certification_expires_at")
                   > _parse_timestamp(attestation["payload"]["expires_at"], "attestation_expires_at")
                or package["provider_id"] != provider_id
                or package["adapter_id"] != adapter_id
                or package["adapter_version"] != adapter_version
                or package["provider_scope"] != provider_scope
                or package["tool_id"] != tool_id
                or package["tool_contract_fingerprint"] != tool_contract_fingerprint
                or package["capabilities"] != capabilities
            ):
                continue
            return certification
        return None

    def revoke_external_adapter_certification(
        self, certification_id: str, *, revoked_by: str, reason: str,
        audit_actor: dict | None = None,
    ) -> None:
        if not isinstance(revoked_by, str) or not revoked_by.strip():
            raise ValueError("Revoking operator must be identified")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("Revocation reason must be 1 to 1000 characters")
        with self._operator_write_transaction() as connection:
            if getattr(self.database, "dialect", None) == "postgresql":
                exists = connection.execute(
                    "SELECT id FROM external_adapter_certifications WHERE id = ? FOR UPDATE",
                    (certification_id,),
                ).fetchone()
            else:
                exists = connection.execute(
                    "SELECT 1 FROM external_adapter_certifications WHERE id = ?",
                    (certification_id,),
                ).fetchone()
            if exists is None:
                raise LookupError("Adapter certification not found")
            already = connection.execute(
                "SELECT 1 FROM external_adapter_certification_revocations "
                "WHERE certification_id = ?",
                (certification_id,),
            ).fetchone()
            if already is not None:
                raise PermissionError("Adapter certification is already revoked")
            connection.execute(
                """
                INSERT INTO external_adapter_certification_revocations
                    (id, certification_id, revoked_by, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), certification_id, revoked_by, reason.strip(),
                 _utc_now()),
            )
            if audit_actor is not None:
                _insert_security_operator_audit(
                    connection, audit_actor,
                    action="certification.revoke",
                    target_type="adapter_certification",
                    target_id=certification_id,
                    details={"reason": reason.strip()},
                )

    def cancel_pending(self, user_id: str, request_id: str) -> dict:
        """Cancel a pending or approved request before execution is claimed."""
        now = _utc_now()
        with self._request_transaction(user_id, request_id) as connection:
            cursor = connection.execute(
                "UPDATE tool_requests SET status = 'cancelled', "
                "updated_at = ? "
                "WHERE id = ? AND user_id = ? "
                "AND status IN ('pending', 'approved') "
                "AND consumed_at IS NULL",
                (now, request_id, user_id),
            )
            if cursor.rowcount != 1:
                raise LookupError("Tool request not found or already completed")
        return self.get(user_id, request_id)

    def delete_all(self, user_id: str) -> int:
        with self.database.transaction():
            cursor = self.database.connect().execute(
                "DELETE FROM tool_requests WHERE user_id = ?",
                (user_id,),
            )
        return cursor.rowcount

    @staticmethod
    def _row(row) -> dict:
        return {
            "id": row["id"],
            "tool_id": row["tool_id"],
            "arguments": json.loads(row["arguments_json"]),
            "status": row["status"],
            "result": (
                json.loads(row["result_json"])
                if row["result_json"] is not None
                else None
            ),
            "expires_at": row["expires_at"],
            "consumed_at": row["consumed_at"],
            "confirmation_id": row["confirmation_id"],
            "contract_fingerprint": row["contract_fingerprint"],
            "authorization_policy": row["authorization_policy"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
