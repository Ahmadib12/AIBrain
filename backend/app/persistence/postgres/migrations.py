"""PostgreSQL-native migration runner.

This runner is intentionally separate from the SQLite Database class. The
PostgreSQL migration stream is incomplete until every SQLite migration and
security invariant has a reviewed PostgreSQL equivalent; it is not selectable
by AppState yet.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


MIGRATION_LOCK_ID = 0x4149425241494E  # Stable advisory-lock namespace.


@dataclass(frozen=True)
class PostgresMigration:
    version: int
    name: str
    sql: str


def _split_sql_statements(sql: str) -> tuple[str, ...]:
    """Split SQL at top-level semicolons, preserving quoted and procedural bodies.

    PostgreSQL's extended query protocol accepts one statement per execute().
    Migration files are intentionally readable multi-statement SQL, so split
    them without breaking semicolons inside strings, comments, or dollar quotes.
    """
    statements: list[str] = []
    start = 0
    index = 0
    length = len(sql)
    state = "normal"
    dollar_tag: str | None = None
    block_depth = 0

    while index < length:
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < length else ""

        if state == "single":
            if char == "'" and next_char == "'":
                index += 2
                continue
            if char == "'":
                state = "normal"
            index += 1
            continue

        if state == "double":
            if char == '"' and next_char == '"':
                index += 2
                continue
            if char == '"':
                state = "normal"
            index += 1
            continue

        if state == "line_comment":
            if char == "\n":
                state = "normal"
            index += 1
            continue

        if state == "block_comment":
            if char == "/" and next_char == "*":
                block_depth += 1
                index += 2
                continue
            if char == "*" and next_char == "/":
                block_depth -= 1
                index += 2
                if block_depth == 0:
                    state = "normal"
                continue
            index += 1
            continue

        if state == "dollar":
            if sql.startswith(dollar_tag or "", index):
                index += len(dollar_tag or "")
                state = "normal"
                dollar_tag = None
            else:
                index += 1
            continue

        if char == "'":
            state = "single"
            index += 1
            continue
        if char == '"':
            state = "double"
            index += 1
            continue
        if char == "-" and next_char == "-":
            state = "line_comment"
            index += 2
            continue
        if char == "/" and next_char == "*":
            state = "block_comment"
            block_depth = 1
            index += 2
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$", sql[index:])
            if match:
                dollar_tag = match.group(0)
                state = "dollar"
                index += len(dollar_tag)
                continue
        if char == ";":
            statement = sql[start:index].strip()
            if statement:
                statements.append(statement)
            start = index + 1
        index += 1

    if state in {"single", "double", "block_comment", "dollar"}:
        raise ValueError(f"unterminated SQL {state.replace('_', ' ')}")
    trailing = sql[start:].strip()
    if trailing:
        statements.append(trailing)
    return tuple(statements)


MIGRATIONS: tuple[PostgresMigration, ...] = (
    PostgresMigration(
        version=1,
        name="core_identity",
        sql="""
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            password_salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            display_name TEXT,
            created_at TEXT NOT NULL,
            deleted_at TEXT
        );
        CREATE TABLE sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sessions_user ON sessions(user_id);
        """,
    ),
    PostgresMigration(
        version=2,
        name="memory_tool_requests_and_passkey_authorization",
        sql="""
        CREATE TABLE memory_items (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            memory_type TEXT NOT NULL,
            key TEXT NOT NULL,
            value_json TEXT NOT NULL,
            source TEXT NOT NULL,
            confidence DOUBLE PRECISION NOT NULL,
            status TEXT NOT NULL,
            expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE observations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            source TEXT NOT NULL,
            observation_json TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE adaptations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            proposal_json TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE audit_events (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE tool_requests (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            tool_id TEXT NOT NULL,
            arguments_json TEXT NOT NULL,
            status TEXT NOT NULL,
            result_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            expires_at TEXT,
            consumed_at TEXT,
            confirmation_id TEXT,
            audit_json TEXT,
            contract_fingerprint TEXT,
            authorization_policy TEXT NOT NULL DEFAULT 'unknown'
                CHECK (authorization_policy IN ('unknown', 'read_only', 'passkey'))
        );
        CREATE INDEX idx_memory_user ON memory_items(user_id);
        CREATE INDEX idx_observation_user ON observations(user_id);
        CREATE INDEX idx_adaptation_user ON adaptations(user_id);
        CREATE INDEX idx_tool_request_user ON tool_requests(user_id);

        CREATE TABLE webauthn_credentials (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            credential_id TEXT NOT NULL UNIQUE,
            public_key BYTEA NOT NULL,
            sign_count BIGINT NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
            transports_json TEXT NOT NULL DEFAULT '[]',
            device_type TEXT,
            backed_up SMALLINT NOT NULL DEFAULT 0 CHECK (backed_up IN (0, 1)),
            name TEXT,
            created_at TEXT NOT NULL,
            last_used_at TEXT,
            revoked_at TEXT
        );
        CREATE INDEX idx_webauthn_credentials_user
            ON webauthn_credentials(user_id);

        CREATE TABLE webauthn_challenges (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            challenge_hash TEXT NOT NULL UNIQUE,
            purpose TEXT NOT NULL CHECK (
                purpose IN ('registration', 'authentication', 'tool_approval', 'recovery')
            ),
            request_id TEXT REFERENCES tool_requests(id),
            proposal_digest TEXT,
            contract_fingerprint TEXT,
            expires_at TEXT NOT NULL,
            consumed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_webauthn_challenges_user
            ON webauthn_challenges(user_id);
        CREATE INDEX idx_webauthn_challenges_expiry
            ON webauthn_challenges(expires_at);

        CREATE TABLE webauthn_recovery_codes (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            code_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            used_at TEXT
        );
        CREATE INDEX idx_webauthn_recovery_codes_user
            ON webauthn_recovery_codes(user_id);

        CREATE TABLE tool_authorizations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            request_id TEXT NOT NULL UNIQUE REFERENCES tool_requests(id),
            challenge_id TEXT NOT NULL UNIQUE REFERENCES webauthn_challenges(id),
            credential_id TEXT NOT NULL REFERENCES webauthn_credentials(id),
            proposal_digest TEXT NOT NULL,
            contract_fingerprint TEXT NOT NULL,
            authorized_at TEXT NOT NULL
        );
        CREATE INDEX idx_tool_authorizations_user
            ON tool_authorizations(user_id);

        CREATE FUNCTION aibrain_require_active_owner()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users
                WHERE id = NEW.user_id AND deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'user account is not active'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER prevent_session_for_deleted_user
            BEFORE INSERT ON sessions
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_memory_for_deleted_user
            BEFORE INSERT ON memory_items
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_observation_for_deleted_user
            BEFORE INSERT ON observations
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_adaptation_for_deleted_user
            BEFORE INSERT ON adaptations
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_tool_request_for_deleted_user
            BEFORE INSERT ON tool_requests
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_webauthn_credential_for_deleted_user
            BEFORE INSERT ON webauthn_credentials
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_webauthn_challenge_for_deleted_user
            BEFORE INSERT ON webauthn_challenges
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_webauthn_recovery_code_for_deleted_user
            BEFORE INSERT ON webauthn_recovery_codes
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        CREATE TRIGGER prevent_tool_authorization_for_deleted_user
            BEFORE INSERT ON tool_authorizations
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();
        """,
    ),

    PostgresMigration(
        version=3,
        name="tool_execution_attempts_bindings_and_dispatch_audit",
        sql="""
        CREATE TABLE tool_execution_attempts (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL UNIQUE REFERENCES tool_requests(id) ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL CHECK (status IN (
                'claimed', 'succeeded', 'failed', 'outcome_unknown'
            )),
            claimed_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT,
            error_code TEXT,
            CHECK (
                (status = 'claimed' AND finished_at IS NULL)
                OR
                (status IN ('succeeded', 'failed', 'outcome_unknown')
                    AND finished_at IS NOT NULL)
            )
        );
        CREATE INDEX idx_tool_execution_attempts_status_claimed
            ON tool_execution_attempts(status, claimed_at);
        CREATE INDEX idx_tool_execution_attempts_user
            ON tool_execution_attempts(user_id);

        CREATE FUNCTION aibrain_validate_execution_attempt()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM tool_requests r
                JOIN users u ON u.id = r.user_id
                WHERE r.id = NEW.request_id
                  AND r.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'tool execution attempt requires an active request owner'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_tool_execution_attempt
            BEFORE INSERT ON tool_execution_attempts
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_execution_attempt();

        CREATE TABLE tool_execution_bindings (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL UNIQUE REFERENCES tool_requests(id) ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL UNIQUE,
            action_digest TEXT NOT NULL CHECK (length(action_digest) = 64),
            payload_json TEXT NOT NULL,
            tool_contract_fingerprint TEXT NOT NULL
                CHECK (length(tool_contract_fingerprint) = 64),
            adapter_id TEXT NOT NULL,
            adapter_version TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            provider_scope TEXT NOT NULL,
            capabilities_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tool_execution_bindings_user
            ON tool_execution_bindings(user_id);

        CREATE FUNCTION aibrain_validate_execution_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM tool_requests r
                JOIN tool_execution_attempts a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                JOIN users u ON u.id = r.user_id
                WHERE r.id = NEW.request_id
                  AND r.user_id = NEW.user_id
                  AND r.status = 'executing'
                  AND r.consumed_at IS NOT NULL
                  AND a.status = 'claimed'
                  AND a.idempotency_key = NEW.idempotency_key
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'dispatch binding requires an active claimed execution'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_tool_execution_binding
            BEFORE INSERT ON tool_execution_bindings
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_execution_binding();

        CREATE FUNCTION aibrain_reject_immutable_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% rows are immutable', TG_TABLE_NAME
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_tool_execution_binding_update
            BEFORE UPDATE ON tool_execution_bindings
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();

        CREATE TABLE tool_dispatch_audit_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL REFERENCES tool_requests(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (event_type IN (
                'dispatch_started', 'dispatch_succeeded', 'dispatch_failed',
                'dispatch_unknown', 'outcome_lookup'
            )),
            action_digest TEXT NOT NULL CHECK (length(action_digest) = 64),
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tool_dispatch_audit_user
            ON tool_dispatch_audit_events(user_id, created_at);

        CREATE FUNCTION aibrain_validate_dispatch_audit_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM tool_requests r
                JOIN tool_execution_attempts a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                JOIN users u ON u.id = r.user_id
                WHERE r.id = NEW.request_id
                  AND r.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
                  AND (
                    (
                      NEW.event_type = 'dispatch_started'
                      AND r.status = 'executing'
                      AND r.consumed_at IS NOT NULL
                      AND a.status = 'claimed'
                      AND NOT EXISTS (
                        SELECT 1 FROM tool_dispatch_audit_events p
                        WHERE p.request_id = r.id AND p.user_id = r.user_id
                          AND p.event_type = 'dispatch_started'
                      )
                      AND EXISTS (
                        SELECT 1 FROM tool_execution_bindings b
                        WHERE b.request_id = r.id AND b.user_id = r.user_id
                          AND b.action_digest = NEW.action_digest
                          AND b.idempotency_key = r.id
                      )
                    )
                    OR
                    (
                      NEW.event_type IN (
                        'dispatch_succeeded', 'dispatch_failed', 'dispatch_unknown'
                      )
                      AND r.status = 'executing'
                      AND r.consumed_at IS NOT NULL
                      AND a.status = 'claimed'
                      AND NOT EXISTS (
                        SELECT 1 FROM tool_dispatch_audit_events p
                        WHERE p.request_id = r.id AND p.user_id = r.user_id
                          AND p.event_type IN (
                            'dispatch_succeeded', 'dispatch_failed', 'dispatch_unknown'
                          )
                      )
                      AND EXISTS (
                        SELECT 1 FROM tool_dispatch_audit_events s
                        WHERE s.request_id = r.id AND s.user_id = r.user_id
                          AND s.event_type = 'dispatch_started'
                          AND s.action_digest = NEW.action_digest
                      )
                    )
                    OR
                    (
                      NEW.event_type = 'outcome_lookup'
                      AND r.status = 'outcome_unknown'
                      AND a.status = 'outcome_unknown'
                      AND EXISTS (
                        SELECT 1 FROM tool_dispatch_audit_events s
                        WHERE s.request_id = r.id AND s.user_id = r.user_id
                          AND s.event_type = 'dispatch_started'
                          AND s.action_digest = NEW.action_digest
                      )
                    )
                  )
            ) THEN
                RAISE EXCEPTION 'dispatch audit event violates execution lifecycle'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_tool_dispatch_audit_event
            BEFORE INSERT ON tool_dispatch_audit_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_dispatch_audit_event();
        CREATE TRIGGER prevent_tool_dispatch_audit_update
            BEFORE UPDATE ON tool_dispatch_audit_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        """,
    ),

    PostgresMigration(
        version=4,
        name="external_adapter_certifications_and_revocations",
        sql="""
        CREATE TABLE external_adapter_certifications (
            id TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            adapter_id TEXT NOT NULL,
            adapter_version TEXT NOT NULL,
            provider_scope TEXT NOT NULL,
            tool_id TEXT NOT NULL,
            tool_contract_fingerprint TEXT NOT NULL
                CHECK (length(tool_contract_fingerprint) = 64),
            capabilities_json TEXT NOT NULL,
            test_suite_version TEXT NOT NULL,
            conformance_results_json TEXT NOT NULL,
            test_report_sha256 TEXT NOT NULL
                CHECK (length(test_report_sha256) = 64),
            evidence_references_json TEXT NOT NULL,
            verified_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            approved_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_external_adapter_certification_lookup
            ON external_adapter_certifications(
                provider_id, adapter_id, adapter_version, provider_scope,
                tool_id, tool_contract_fingerprint, expires_at
            );
        CREATE TABLE external_adapter_certification_revocations (
            id TEXT PRIMARY KEY,
            certification_id TEXT NOT NULL
                REFERENCES external_adapter_certifications(id) ON DELETE CASCADE,
            revoked_by TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_external_adapter_certification_revocations
            ON external_adapter_certification_revocations(certification_id);
        CREATE FUNCTION aibrain_reject_certification_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% records are immutable', TG_TABLE_NAME
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_external_adapter_certification_update
            BEFORE UPDATE ON external_adapter_certifications
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_certification_mutation();
        CREATE TRIGGER prevent_external_adapter_certification_delete
            BEFORE DELETE ON external_adapter_certifications
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_certification_mutation();
        CREATE TRIGGER prevent_external_adapter_revocation_update
            BEFORE UPDATE ON external_adapter_certification_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_certification_mutation();
        CREATE TRIGGER prevent_external_adapter_revocation_delete
            BEFORE DELETE ON external_adapter_certification_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_certification_mutation();
        """,
    ),
    PostgresMigration(
        version=5,
        name="external_adapter_evidence_packages_and_artifacts",
        sql="""
        CREATE TABLE external_adapter_evidence_packages (
            id TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            adapter_id TEXT NOT NULL,
            adapter_version TEXT NOT NULL,
            provider_scope TEXT NOT NULL,
            tool_id TEXT NOT NULL,
            tool_contract_fingerprint TEXT NOT NULL
                CHECK (length(tool_contract_fingerprint) = 64),
            capabilities_json TEXT NOT NULL,
            test_suite_version TEXT NOT NULL,
            sandbox_environment TEXT NOT NULL,
            manifest_json TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL CHECK (length(manifest_sha256) = 64),
            artifact_hashes_json TEXT NOT NULL,
            conformance_results_json TEXT NOT NULL,
            executed_at TEXT NOT NULL,
            verified_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            provenance TEXT NOT NULL DEFAULT 'unattested'
                CHECK (provenance IN ('unattested', 'runner_attested', 'provider_signed')),
            created_at TEXT NOT NULL
        );
        CREATE TABLE external_adapter_evidence_artifacts (
            id TEXT PRIMARY KEY,
            package_id TEXT NOT NULL
                REFERENCES external_adapter_evidence_packages(id) ON DELETE CASCADE,
            artifact_name TEXT NOT NULL,
            sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
            content BYTEA NOT NULL,
            UNIQUE(package_id, artifact_name)
        );
        CREATE INDEX idx_external_adapter_evidence_binding
            ON external_adapter_evidence_packages(
                provider_id, adapter_id, adapter_version, provider_scope,
                tool_id, tool_contract_fingerprint, expires_at
            );
        CREATE FUNCTION aibrain_reject_evidence_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% records are immutable', TG_TABLE_NAME
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_external_adapter_evidence_update
            BEFORE UPDATE ON external_adapter_evidence_packages
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_evidence_mutation();
        CREATE TRIGGER prevent_external_adapter_evidence_delete
            BEFORE DELETE ON external_adapter_evidence_packages
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_evidence_mutation();
        CREATE TRIGGER prevent_external_adapter_evidence_artifact_update
            BEFORE UPDATE ON external_adapter_evidence_artifacts
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_evidence_mutation();
        CREATE TRIGGER prevent_external_adapter_evidence_artifact_delete
            BEFORE DELETE ON external_adapter_evidence_artifacts
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_evidence_mutation();
        """,
    ),
    PostgresMigration(
        version=6,
        name="trusted_runner_keys_and_evidence_attestations",
        sql="""
        CREATE TABLE trusted_runner_keys (
            key_id TEXT PRIMARY KEY,
            runner_id TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            adapter_id TEXT NOT NULL,
            adapter_version TEXT NOT NULL,
            provider_scope TEXT NOT NULL,
            tool_id TEXT NOT NULL,
            tool_contract_fingerprint TEXT NOT NULL
                CHECK (length(tool_contract_fingerprint) = 64),
            algorithm TEXT NOT NULL CHECK (algorithm = 'Ed25519'),
            public_key BYTEA NOT NULL CHECK (octet_length(public_key) = 32),
            valid_from TEXT NOT NULL,
            valid_until TEXT NOT NULL,
            registered_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(public_key),
            CHECK (valid_until > valid_from)
        );
        CREATE INDEX idx_trusted_runner_keys_runner
            ON trusted_runner_keys(runner_id, valid_until);
        CREATE TABLE trusted_runner_key_revocations (
            id TEXT PRIMARY KEY,
            key_id TEXT NOT NULL REFERENCES trusted_runner_keys(key_id),
            revoked_by TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_trusted_runner_key_revocations
            ON trusted_runner_key_revocations(key_id);
        CREATE TABLE external_adapter_evidence_attestations (
            id TEXT PRIMARY KEY,
            package_id TEXT NOT NULL UNIQUE
                REFERENCES external_adapter_evidence_packages(id) ON DELETE CASCADE,
            key_id TEXT NOT NULL REFERENCES trusted_runner_keys(key_id),
            runner_id TEXT NOT NULL,
            nonce TEXT NOT NULL UNIQUE,
            payload_json TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64),
            signature TEXT NOT NULL,
            verified_at TEXT NOT NULL
        );
        CREATE INDEX idx_evidence_attestation_key
            ON external_adapter_evidence_attestations(key_id);
        CREATE FUNCTION aibrain_reject_runner_key_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% records are immutable', TG_TABLE_NAME
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_trusted_runner_key_update
            BEFORE UPDATE ON trusted_runner_keys
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_runner_key_mutation();
        CREATE TRIGGER prevent_trusted_runner_key_delete
            BEFORE DELETE ON trusted_runner_keys
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_runner_key_mutation();
        CREATE TRIGGER prevent_runner_key_revocation_update
            BEFORE UPDATE ON trusted_runner_key_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_runner_key_mutation();
        CREATE TRIGGER prevent_runner_key_revocation_delete
            BEFORE DELETE ON trusted_runner_key_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_runner_key_mutation();
        CREATE TRIGGER prevent_evidence_attestation_update
            BEFORE UPDATE ON external_adapter_evidence_attestations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_runner_key_mutation();
        CREATE TRIGGER prevent_evidence_attestation_delete
            BEFORE DELETE ON external_adapter_evidence_attestations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_runner_key_mutation();
        """,
    ),
    PostgresMigration(
        version=7,
        name="security_operator_audit_events",
        sql="""
        CREATE TABLE security_operator_audit_events (
            id TEXT PRIMARY KEY,
            actor_user_id TEXT NOT NULL REFERENCES users(id),
            actor_email TEXT NOT NULL,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK (outcome IN ('succeeded')),
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_security_operator_audit_actor
            ON security_operator_audit_events(actor_user_id, created_at);
        CREATE INDEX idx_security_operator_audit_target
            ON security_operator_audit_events(target_type, target_id, created_at);
        CREATE FUNCTION aibrain_reject_operator_audit_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'security operator audit events are immutable'
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_security_operator_audit_update
            BEFORE UPDATE ON security_operator_audit_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_operator_audit_mutation();
        CREATE TRIGGER prevent_security_operator_audit_delete
            BEFORE DELETE ON security_operator_audit_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_operator_audit_mutation();
        """,
    ),


    PostgresMigration(
        version=8,
        name="tool_dispatch_recovery_events",
        sql="""
        CREATE TABLE tool_dispatch_recovery_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL UNIQUE REFERENCES tool_requests(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (event_type = 'dispatch_not_started'),
            action_digest TEXT NOT NULL CHECK (length(action_digest) = 64),
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tool_dispatch_recovery_request
            ON tool_dispatch_recovery_events(request_id, created_at);
        CREATE FUNCTION aibrain_validate_dispatch_recovery_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM tool_requests r
                JOIN tool_execution_attempts a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                JOIN tool_execution_bindings b
                  ON b.request_id = r.id AND b.user_id = r.user_id
                JOIN users u ON u.id = r.user_id
                WHERE r.id = NEW.request_id
                  AND r.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
                  AND r.status = 'executing'
                  AND r.consumed_at IS NOT NULL
                  AND a.status = 'claimed'
                  AND b.idempotency_key = r.id
                  AND b.action_digest = NEW.action_digest
                  AND NOT EXISTS (
                      SELECT 1 FROM tool_dispatch_audit_events s
                      WHERE s.request_id = r.id AND s.user_id = r.user_id
                        AND s.event_type = 'dispatch_started'
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM tool_dispatch_recovery_events prior
                      WHERE prior.request_id = r.id AND prior.user_id = r.user_id
                  )
            ) THEN
                RAISE EXCEPTION 'dispatch recovery event violates execution lifecycle'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_tool_dispatch_recovery_event
            BEFORE INSERT ON tool_dispatch_recovery_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_dispatch_recovery_event();
        CREATE FUNCTION aibrain_reject_dispatch_recovery_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'tool dispatch recovery events are immutable'
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_tool_dispatch_recovery_update
            BEFORE UPDATE ON tool_dispatch_recovery_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_dispatch_recovery_mutation();
        """,
    ),
    PostgresMigration(
        version=9,
        name="tool_dispatch_lookup_authorizations",
        sql="""
        CREATE TABLE tool_dispatch_lookup_authorizations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL REFERENCES tool_requests(id) ON DELETE CASCADE,
            certification_id TEXT NOT NULL REFERENCES external_adapter_certifications(id),
            action_digest TEXT NOT NULL CHECK (length(action_digest) = 64),
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tool_dispatch_lookup_authorizations_request
            ON tool_dispatch_lookup_authorizations(user_id, request_id, created_at);
        CREATE FUNCTION aibrain_validate_dispatch_lookup_authorization()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM tool_requests r
                JOIN tool_execution_attempts a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                JOIN tool_execution_bindings b
                  ON b.request_id = r.id AND b.user_id = r.user_id
                JOIN tool_dispatch_audit_events s
                  ON s.request_id = r.id AND s.user_id = r.user_id
                 AND s.event_type = 'dispatch_started'
                JOIN external_adapter_certifications c
                  ON c.id = NEW.certification_id
                JOIN users u ON u.id = r.user_id
                WHERE r.id = NEW.request_id
                  AND r.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
                  AND r.status = 'outcome_unknown'
                  AND r.consumed_at IS NOT NULL
                  AND a.status = 'outcome_unknown'
                  AND b.idempotency_key = r.id
                  AND b.action_digest = NEW.action_digest
                  AND s.action_digest = NEW.action_digest
                  AND c.expires_at > NEW.created_at
                  AND NOT EXISTS (
                      SELECT 1 FROM external_adapter_certification_revocations cr
                      WHERE cr.certification_id = c.id
                  )
            ) THEN
                RAISE EXCEPTION 'lookup authorization violates execution lifecycle'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_tool_dispatch_lookup_authorization
            BEFORE INSERT ON tool_dispatch_lookup_authorizations
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_dispatch_lookup_authorization();
        CREATE FUNCTION aibrain_reject_dispatch_lookup_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'tool dispatch lookup authorizations are immutable'
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_tool_dispatch_lookup_authorization_update
            BEFORE UPDATE ON tool_dispatch_lookup_authorizations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_dispatch_lookup_mutation();
        """,
    ),
    PostgresMigration(
        version=10,
        name="dispatch_audit_recovery_and_lookup_erasure_guards",
        sql="""
        CREATE FUNCTION aibrain_require_deleted_owner_for_dispatch_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users
                WHERE id = OLD.user_id AND deleted_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'dispatch history may only be deleted during account erasure'
                    USING ERRCODE = '23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_tool_dispatch_audit_delete
            BEFORE DELETE ON tool_dispatch_audit_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_dispatch_erasure();
        CREATE TRIGGER prevent_tool_dispatch_recovery_delete
            BEFORE DELETE ON tool_dispatch_recovery_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_dispatch_erasure();
        CREATE TRIGGER prevent_tool_dispatch_lookup_authorization_delete
            BEFORE DELETE ON tool_dispatch_lookup_authorizations
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_dispatch_erasure();
        """,
    ),
    PostgresMigration(
        version=11,
        name="tool_execution_reconciliation_events",
        sql="""
        CREATE TABLE tool_execution_reconciliation_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL REFERENCES tool_requests(id) ON DELETE CASCADE,
            outcome TEXT NOT NULL CHECK (outcome IN ('succeeded', 'failed')),
            note TEXT NOT NULL CHECK (length(btrim(note)) BETWEEN 1 AND 1000),
            error_code TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, request_id)
        );
        CREATE INDEX idx_tool_execution_reconciliation_request
            ON tool_execution_reconciliation_events(user_id, request_id, created_at);

        -- Preserve legacy reconciliation records before removing the JSON field.
        INSERT INTO tool_execution_reconciliation_events (
            id, user_id, request_id, outcome, note, error_code, created_at
        )
        SELECT
            md5(random()::text || clock_timestamp()::text || r.id),
            r.user_id,
            r.id,
            j.data -> 'execution_reconciliation' ->> 'outcome',
            j.data -> 'execution_reconciliation' ->> 'note',
            j.data -> 'execution_reconciliation' ->> 'error_code',
            COALESCE(
                j.data -> 'execution_reconciliation' ->> 'reconciled_at',
                r.updated_at
            )
        FROM tool_requests r
        JOIN users u ON u.id = r.user_id
        CROSS JOIN LATERAL (
            SELECT CASE
                WHEN pg_input_is_valid(COALESCE(r.audit_json, '{}'), 'jsonb')
                THEN COALESCE(r.audit_json, '{}')::jsonb
                ELSE '{}'::jsonb
            END AS data
        ) j
        WHERE u.deleted_at IS NULL
          AND jsonb_typeof(j.data -> 'execution_reconciliation') = 'object'
          AND j.data -> 'execution_reconciliation' ->> 'outcome'
              IN ('succeeded', 'failed')
          AND length(btrim(COALESCE(
              j.data -> 'execution_reconciliation' ->> 'note', ''
          ))) BETWEEN 1 AND 1000
        ON CONFLICT (user_id, request_id) DO NOTHING;

        UPDATE tool_requests r
        SET audit_json = (
            CASE
                WHEN pg_input_is_valid(COALESCE(r.audit_json, '{}'), 'jsonb')
                THEN COALESCE(r.audit_json, '{}')::jsonb
                ELSE '{}'::jsonb
            END #- '{execution_reconciliation}'
        )::text
        WHERE EXISTS (
            SELECT 1 FROM tool_execution_reconciliation_events e
            WHERE e.user_id = r.user_id AND e.request_id = r.id
        );

        CREATE FUNCTION aibrain_validate_execution_reconciliation_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM tool_requests r
                JOIN tool_execution_attempts a
                  ON a.request_id = r.id AND a.user_id = r.user_id
                JOIN users u ON u.id = r.user_id
                WHERE r.id = NEW.request_id
                  AND r.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
                  AND r.status = 'outcome_unknown'
                  AND r.consumed_at IS NOT NULL
                  AND a.status = 'outcome_unknown'
                  AND NOT EXISTS (
                      SELECT 1 FROM tool_execution_reconciliation_events prior
                      WHERE prior.user_id = r.user_id AND prior.request_id = r.id
                  )
            ) THEN
                RAISE EXCEPTION 'reconciliation event violates execution lifecycle'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_tool_execution_reconciliation_event
            BEFORE INSERT ON tool_execution_reconciliation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_execution_reconciliation_event();

        CREATE FUNCTION aibrain_reject_reconciliation_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'tool execution reconciliation events are immutable'
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_tool_execution_reconciliation_update
            BEFORE UPDATE ON tool_execution_reconciliation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_reconciliation_update();
        CREATE TRIGGER prevent_tool_execution_reconciliation_delete
            BEFORE DELETE ON tool_execution_reconciliation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_dispatch_erasure();
        """,
    ),

    PostgresMigration(
        version=12,
        name="memory_consent_lifecycle_and_memory_binding",
        sql="""
        CREATE TABLE memory_consents (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            purpose TEXT NOT NULL CHECK (purpose = 'personal_memory'),
            policy_version INTEGER NOT NULL CHECK (policy_version = 1),
            retention_days INTEGER CHECK (
                retention_days IS NULL OR retention_days BETWEEN 1 AND 3650
            ),
            granted_at TEXT NOT NULL,
            revoked_at TEXT
        );
        CREATE UNIQUE INDEX idx_memory_active_consent
            ON memory_consents(user_id, purpose)
            WHERE revoked_at IS NULL;
        CREATE INDEX idx_memory_consent_user_history
            ON memory_consents(user_id, granted_at);

        ALTER TABLE memory_items
            ADD COLUMN consent_id TEXT REFERENCES memory_consents(id);
        CREATE INDEX idx_memory_items_consent
            ON memory_items(user_id, consent_id, status, expires_at);

        CREATE TRIGGER prevent_memory_consent_for_deleted_user
            BEFORE INSERT ON memory_consents
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_owner();

        CREATE FUNCTION aibrain_reject_memory_consent_identity_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'memory consent identity is immutable'
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_memory_consent_identity_update
            BEFORE UPDATE OF id, user_id, purpose, policy_version, granted_at
            ON memory_consents
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_memory_consent_identity_mutation();

        CREATE FUNCTION aibrain_validate_memory_consent_revocation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL THEN
                RAISE EXCEPTION 'memory consent revocation is immutable'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_memory_consent_reactivation
            BEFORE UPDATE OF revoked_at ON memory_consents
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_memory_consent_revocation();

        CREATE FUNCTION aibrain_validate_memory_consent_retention()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.revoked_at IS NOT NULL THEN
                RAISE EXCEPTION 'revoked memory consent policy is immutable'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_memory_consent_policy_update_after_revoke
            BEFORE UPDATE OF retention_days ON memory_consents
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_memory_consent_retention();

        CREATE FUNCTION aibrain_require_deleted_owner_for_memory_consent_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users
                WHERE id = OLD.user_id AND deleted_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'memory consent history may only be deleted during account erasure'
                    USING ERRCODE = '23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_memory_consent_delete
            BEFORE DELETE ON memory_consents
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_memory_consent_erasure();

        CREATE FUNCTION aibrain_validate_memory_item_consent()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM memory_consents c
                JOIN users u ON u.id = c.user_id
                WHERE c.id = NEW.consent_id
                  AND c.user_id = NEW.user_id
                  AND c.purpose = 'personal_memory'
                  AND c.revoked_at IS NULL
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'memory creation or update requires active owner consent'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_memory_consent_insert
            BEFORE INSERT ON memory_items
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_memory_item_consent();
        CREATE TRIGGER validate_memory_consent_update
            BEFORE UPDATE ON memory_items
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_memory_item_consent();
        """,
    ),
    PostgresMigration(
        version=13,
        name="learning_adaptation_events_and_evaluations",
        sql="""
        ALTER TABLE adaptations ADD COLUMN expires_at TEXT;

        CREATE TABLE learning_adaptation_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            adaptation_id TEXT NOT NULL REFERENCES adaptations(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (event_type IN (
                'proposed', 'approved', 'rejected', 'suspended',
                'revoked', 'expired', 'evaluated'
            )),
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_learning_adaptation_events_owner
            ON learning_adaptation_events(user_id, adaptation_id, created_at);

        CREATE TABLE learning_evaluations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            adaptation_id TEXT NOT NULL REFERENCES adaptations(id) ON DELETE CASCADE,
            outcome TEXT NOT NULL CHECK (
                outcome IN ('improved', 'no_change', 'regressed', 'inconclusive')
            ),
            metric TEXT NOT NULL CHECK (length(btrim(metric)) BETWEEN 1 AND 120),
            baseline_value DOUBLE PRECISION NOT NULL,
            observed_value DOUBLE PRECISION NOT NULL,
            confidence DOUBLE PRECISION NOT NULL CHECK (
                confidence >= 0.0 AND confidence <= 1.0
            ),
            evidence_json TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source = 'user_reported'),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_learning_evaluations_owner
            ON learning_evaluations(user_id, adaptation_id, created_at);

        CREATE FUNCTION aibrain_reject_learning_history_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% records are immutable', TG_TABLE_NAME
                USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_learning_adaptation_event_update
            BEFORE UPDATE ON learning_adaptation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_learning_history_mutation();
        CREATE TRIGGER prevent_learning_evaluation_update
            BEFORE UPDATE ON learning_evaluations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_learning_history_mutation();

        CREATE FUNCTION aibrain_require_deleted_owner_for_learning_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users
                WHERE id = OLD.user_id AND deleted_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'learning history may only be deleted during account erasure'
                    USING ERRCODE = '23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_learning_adaptation_event_delete
            BEFORE DELETE ON learning_adaptation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_learning_erasure();
        CREATE TRIGGER prevent_learning_evaluation_delete
            BEFORE DELETE ON learning_evaluations
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_learning_erasure();

        CREATE FUNCTION aibrain_validate_learning_adaptation_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT (
                OLD.status = NEW.status
                OR (OLD.status = 'pending' AND NEW.status IN (
                    'approved', 'rejected', 'expired'
                ))
                OR (OLD.status = 'approved' AND NEW.status IN (
                    'suspended', 'revoked', 'expired'
                ))
                OR (OLD.status = 'suspended' AND NEW.status IN (
                    'approved', 'revoked', 'expired'
                ))
            ) THEN
                RAISE EXCEPTION 'invalid learning adaptation transition'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_learning_adaptation_transition
            BEFORE UPDATE OF status ON adaptations
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_learning_adaptation_transition();

        CREATE FUNCTION aibrain_validate_learning_adaptation_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM adaptations a
                JOIN users u ON u.id = a.user_id
                WHERE a.id = NEW.adaptation_id
                  AND a.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'learning event owner mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_learning_adaptation_event
            BEFORE INSERT ON learning_adaptation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_learning_adaptation_event();

        CREATE FUNCTION aibrain_validate_learning_evaluation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM adaptations a
                JOIN users u ON u.id = a.user_id
                WHERE a.id = NEW.adaptation_id
                  AND a.user_id = NEW.user_id
                  AND a.status = 'approved'
                  AND (a.expires_at IS NULL OR a.expires_at > NEW.created_at)
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'evaluation requires an approved owner adaptation'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_learning_evaluation
            BEFORE INSERT ON learning_evaluations
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_learning_evaluation();
        """,
    ),

    PostgresMigration(
        version=14,
        name="agent_identity_and_registration_events",
        sql="""
        CREATE FUNCTION aibrain_require_deleted_owner_for_agent_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users WHERE id=OLD.user_id AND deleted_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'agent records may only be deleted during account erasure'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;

        CREATE TABLE agents (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
            description TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 1000),
            metadata_json TEXT NOT NULL DEFAULT '{}'
                CHECK (metadata_json::jsonb IS NOT NULL),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'suspended', 'terminated')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_agents_owner_created ON agents(user_id, created_at, id);
        CREATE TABLE agent_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            actor_user_id TEXT NOT NULL REFERENCES users(id),
            event_type TEXT NOT NULL CHECK (event_type IN ('registered')),
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_events_owner_agent
            ON agent_events(user_id, agent_id, created_at, id);
        CREATE FUNCTION aibrain_validate_agent_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users WHERE id = NEW.user_id AND deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'agent owner account is not active'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_insert BEFORE INSERT ON agents
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_insert();
        CREATE FUNCTION aibrain_reject_agent_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'agent identity is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_identity_update BEFORE UPDATE ON agents
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_identity_update();
        CREATE FUNCTION aibrain_validate_agent_event_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.actor_user_id <> NEW.user_id OR NOT EXISTS (
                SELECT 1 FROM agents a JOIN users u ON u.id = a.user_id
                WHERE a.id = NEW.agent_id AND a.user_id = NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'agent event owner mismatch' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_event_insert BEFORE INSERT ON agent_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_event_insert();
        CREATE FUNCTION aibrain_reject_agent_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'agent events are immutable' USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER prevent_agent_event_update BEFORE UPDATE ON agent_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_event_mutation();
        CREATE TRIGGER prevent_agent_event_delete BEFORE DELETE ON agent_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        """,
    ),
    PostgresMigration(
        version=15,
        name="agent_lifecycle_event_guards",
        sql="""
        CREATE OR REPLACE FUNCTION aibrain_validate_agent_event_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            current_status TEXT;
            initial_status TEXT;
            from_status TEXT;
            to_status TEXT;
            event_valid BOOLEAN := FALSE;
        BEGIN
            SELECT status INTO current_status FROM agents
            WHERE id = NEW.agent_id AND user_id = NEW.user_id;
            IF NEW.actor_user_id <> NEW.user_id OR current_status IS NULL
               OR NOT EXISTS (SELECT 1 FROM users
                              WHERE id = NEW.user_id AND deleted_at IS NULL) THEN
                RAISE EXCEPTION 'agent event owner mismatch'
                    USING ERRCODE = '23514';
            END IF;
            initial_status := NEW.details_json::jsonb ->> 'initial_status';
            from_status := NEW.details_json::jsonb ->> 'from_status';
            to_status := NEW.details_json::jsonb ->> 'to_status';
            event_valid := CASE NEW.event_type
                WHEN 'registered' THEN current_status = 'draft'
                    AND initial_status = 'draft'
                    AND NOT EXISTS (SELECT 1 FROM agent_events WHERE agent_id = NEW.agent_id)
                WHEN 'activated' THEN current_status = 'draft'
                    AND from_status = 'draft' AND to_status = 'active'
                WHEN 'suspended' THEN current_status = 'active'
                    AND from_status = 'active' AND to_status = 'suspended'
                WHEN 'resumed' THEN current_status = 'suspended'
                    AND from_status = 'suspended' AND to_status = 'active'
                WHEN 'terminated' THEN current_status IN ('draft','active','suspended')
                    AND from_status = current_status AND to_status = 'terminated'
                ELSE FALSE
            END;
            IF NOT event_valid THEN
                RAISE EXCEPTION 'agent event owner or transition mismatch'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        ALTER TABLE agent_events DROP CONSTRAINT IF EXISTS agent_events_event_type_check;
        ALTER TABLE agent_events ADD CONSTRAINT agent_events_event_type_check
            CHECK (event_type IN ('registered','activated','suspended','resumed','terminated'));
        CREATE FUNCTION aibrain_validate_agent_status_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status THEN
                IF OLD.status = 'terminated' OR NOT EXISTS (
                    SELECT 1 FROM agent_events e
                    WHERE e.agent_id = OLD.id AND e.user_id = OLD.user_id
                      AND e.details_json::jsonb ->> 'from_status' = OLD.status
                      AND e.details_json::jsonb ->> 'to_status' = NEW.status
                      AND ( (e.event_type='activated' AND OLD.status='draft' AND NEW.status='active')
                         OR (e.event_type='suspended' AND OLD.status='active' AND NEW.status='suspended')
                         OR (e.event_type='resumed' AND OLD.status='suspended' AND NEW.status='active')
                         OR (e.event_type='terminated' AND OLD.status IN ('draft','active','suspended')
                             AND NEW.status='terminated') )
                ) THEN
                    RAISE EXCEPTION 'agent status change requires a matching lifecycle event'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_status_transition BEFORE UPDATE OF status ON agents
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_status_transition();
        """,
    ),
    PostgresMigration(
        version=16,
        name="agent_capability_grants_tasks_messages_and_controls",
        sql="""
        CREATE TABLE agent_capability_grants (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            capability TEXT NOT NULL CHECK (capability IN (
                'research.read','notes.read','notes.write','calendar.read',
                'calendar.write','web.search','files.read'
            )),
            expires_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_grants_owner_agent
            ON agent_capability_grants(user_id, agent_id, created_at);
        CREATE TABLE agent_capability_revocations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            grant_id TEXT NOT NULL UNIQUE
                REFERENCES agent_capability_grants(id) ON DELETE CASCADE,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE agent_tasks (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            title TEXT NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 160),
            goal TEXT NOT NULL CHECK (length(goal) <= 4000),
            context_json TEXT NOT NULL CHECK (context_json::jsonb IS NOT NULL),
            capability_ceiling_json TEXT NOT NULL
                CHECK (jsonb_typeof(capability_ceiling_json::jsonb) = 'array'),
            status TEXT NOT NULL CHECK (status IN
                ('assigned','in_progress','completed','failed','cancelled','expired')),
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_tasks_owner_agent
            ON agent_tasks(user_id, agent_id, status, expires_at);
        CREATE TABLE agent_task_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            actor_user_id TEXT NOT NULL REFERENCES users(id),
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_task_events_owner_task
            ON agent_task_events(user_id, task_id, created_at, id);
        CREATE TABLE agent_messages (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            sender_agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            recipient_agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            task_id TEXT REFERENCES agent_tasks(id) ON DELETE CASCADE,
            payload_json TEXT NOT NULL CHECK (payload_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_messages_owner_recipient
            ON agent_messages(user_id, recipient_agent_id, created_at, id);
        CREATE TABLE agent_control_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_control_events_owner_agent
            ON agent_control_events(user_id, agent_id, created_at, id);

        CREATE OR REPLACE FUNCTION aibrain_require_deleted_owner_for_agent_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users WHERE id=OLD.user_id AND deleted_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'agent records may only be deleted during account erasure'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_agent_delete BEFORE DELETE ON agents
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();

        CREATE FUNCTION aibrain_validate_agent_grant()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agents a JOIN users u ON u.id=a.user_id
                WHERE a.id=NEW.agent_id AND a.user_id=NEW.user_id
                  AND a.status='active' AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'grant requires active owned agent' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_grant_insert BEFORE INSERT ON agent_capability_grants
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_grant();
        CREATE TRIGGER prevent_agent_grant_update BEFORE UPDATE ON agent_capability_grants
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_grant_delete BEFORE DELETE ON agent_capability_grants
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        CREATE FUNCTION aibrain_validate_agent_revocation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agent_capability_grants g
                JOIN users u ON u.id=g.user_id
                WHERE g.id=NEW.grant_id AND g.user_id=NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'grant revocation owner mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_revocation_insert BEFORE INSERT ON agent_capability_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_revocation();
        CREATE TRIGGER prevent_agent_revocation_update BEFORE UPDATE ON agent_capability_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_revocation_delete BEFORE DELETE ON agent_capability_revocations
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();

        CREATE FUNCTION aibrain_validate_agent_task_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE item JSONB;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agents a JOIN users u ON u.id=a.user_id
                WHERE a.id=NEW.agent_id AND a.user_id=NEW.user_id
                  AND a.status='active' AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'task requires active owned agent'
                    USING ERRCODE='23514';
            END IF;
            FOR item IN SELECT value FROM jsonb_array_elements(NEW.capability_ceiling_json::jsonb)
            LOOP
                IF jsonb_typeof(item) <> 'string' OR NOT EXISTS (
                    SELECT 1 FROM agent_capability_grants g
                    WHERE g.user_id=NEW.user_id AND g.agent_id=NEW.agent_id
                      AND g.capability=item #>> '{}'
                      AND (g.expires_at IS NULL OR g.expires_at > NEW.created_at)
                      AND NOT EXISTS (SELECT 1 FROM agent_capability_revocations r
                                      WHERE r.grant_id=g.id)
                ) THEN
                    RAISE EXCEPTION 'task capability ceiling exceeds active grants'
                        USING ERRCODE='23514';
                END IF;
            END LOOP;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_task_insert BEFORE INSERT ON agent_tasks
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_task_insert();
        CREATE FUNCTION aibrain_reject_agent_task_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.agent_id IS DISTINCT FROM OLD.agent_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'task identity is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_task_identity_update BEFORE UPDATE ON agent_tasks
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_task_identity_update();
        CREATE TRIGGER prevent_agent_task_delete BEFORE DELETE ON agent_tasks
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        CREATE TRIGGER prevent_agent_task_update BEFORE UPDATE ON agent_tasks
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE FUNCTION aibrain_validate_agent_task_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.actor_user_id <> NEW.user_id OR NOT EXISTS (
                SELECT 1 FROM agent_tasks t JOIN users u ON u.id=t.user_id
                WHERE t.id=NEW.task_id AND t.user_id=NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'task event owner mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_task_event_insert BEFORE INSERT ON agent_task_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_task_event();
        CREATE TRIGGER prevent_agent_task_event_update BEFORE UPDATE ON agent_task_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_task_event_delete BEFORE DELETE ON agent_task_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        CREATE FUNCTION aibrain_validate_agent_task_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
                SELECT 1 FROM agent_task_events e
                WHERE e.task_id=OLD.id AND e.user_id=OLD.user_id
                  AND e.details_json::jsonb ->> 'from_status'=OLD.status
                  AND e.details_json::jsonb ->> 'to_status'=NEW.status
            ) THEN
                RAISE EXCEPTION 'task status change requires matching event'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_task_transition BEFORE UPDATE OF status ON agent_tasks
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_task_transition();

        CREATE FUNCTION aibrain_validate_agent_message()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agents s JOIN agents r ON r.id=NEW.recipient_agent_id
                JOIN users u ON u.id=s.user_id
                WHERE s.id=NEW.sender_agent_id AND s.user_id=NEW.user_id
                  AND r.user_id=NEW.user_id AND s.status='active'
                  AND r.status='active' AND u.deleted_at IS NULL
            ) OR (NEW.task_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM agent_tasks t WHERE t.id=NEW.task_id
                  AND t.user_id=NEW.user_id AND t.agent_id=NEW.recipient_agent_id
            )) THEN
                RAISE EXCEPTION 'message requires same-owner active agents and matching task'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_message_insert BEFORE INSERT ON agent_messages
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_message();
        CREATE TRIGGER prevent_agent_message_update BEFORE UPDATE ON agent_messages
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_message_delete BEFORE DELETE ON agent_messages
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();

        CREATE FUNCTION aibrain_validate_agent_control_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agents a JOIN users u ON u.id=a.user_id
                WHERE a.id=NEW.agent_id AND a.user_id=NEW.user_id AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'agent control event owner mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_control_event_insert BEFORE INSERT ON agent_control_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_control_event();
        CREATE TRIGGER prevent_agent_control_event_update BEFORE UPDATE ON agent_control_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_control_event_delete BEFORE DELETE ON agent_control_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        """,
    ),
    PostgresMigration(
        version=17,
        name="agent_task_transition_and_definition_guards",
        sql="""
        CREATE OR REPLACE FUNCTION aibrain_validate_agent_task_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE current_status TEXT;
            from_status TEXT;
            to_status TEXT;
        BEGIN
            SELECT status INTO current_status FROM agent_tasks
            WHERE id=NEW.task_id AND user_id=NEW.user_id;
            from_status := NEW.details_json::jsonb ->> 'from_status';
            to_status := NEW.details_json::jsonb ->> 'to_status';
            IF NEW.actor_user_id <> NEW.user_id OR current_status IS NULL
               OR NOT EXISTS (SELECT 1 FROM users WHERE id=NEW.user_id AND deleted_at IS NULL)
               OR NOT (
                    (NEW.event_type='assigned' AND current_status='assigned'
                     AND from_status IS NULL AND to_status='assigned')
                    OR (from_status=current_status AND to_status=NEW.event_type
                        AND ((current_status='assigned' AND NEW.event_type IN
                              ('in_progress','completed','failed','cancelled','expired'))
                          OR (current_status='in_progress' AND NEW.event_type IN
                              ('completed','failed','cancelled','expired'))))
               ) THEN
                RAISE EXCEPTION 'task event transition mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE FUNCTION aibrain_reject_agent_task_definition_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.title IS DISTINCT FROM OLD.title OR NEW.goal IS DISTINCT FROM OLD.goal
               OR NEW.context_json IS DISTINCT FROM OLD.context_json
               OR NEW.capability_ceiling_json IS DISTINCT FROM OLD.capability_ceiling_json
               OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
               OR NEW.agent_id IS DISTINCT FROM OLD.agent_id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'task definition is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        DROP TRIGGER prevent_agent_task_update ON agent_tasks;
        CREATE TRIGGER prevent_agent_task_content_update BEFORE UPDATE ON agent_tasks
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_task_definition_update();
        """,
    ),
    PostgresMigration(
        version=18,
        name="agent_runs_steps_and_event_history",
        sql="""
        CREATE TABLE agent_runs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            actions_json TEXT NOT NULL CHECK (actions_json::jsonb IS NOT NULL),
            plan_digest TEXT NOT NULL CHECK (length(plan_digest)=64),
            status TEXT NOT NULL CHECK (status IN
                ('proposed','authorized','running','completed','failed','cancelled','expired')),
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            authorized_at TEXT,
            started_at TEXT,
            finished_at TEXT
        );
        CREATE INDEX idx_agent_runs_owner_task ON agent_runs(user_id,task_id,created_at,id);
        CREATE INDEX idx_agent_runs_status_expiry ON agent_runs(status,expires_at);
        CREATE TABLE agent_run_steps (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL CHECK (ordinal BETWEEN 0 AND 9),
            tool_id TEXT NOT NULL,
            arguments_json TEXT NOT NULL CHECK (arguments_json::jsonb IS NOT NULL),
            contract_fingerprint TEXT NOT NULL CHECK (length(contract_fingerprint)=64),
            required_capability TEXT,
            status TEXT NOT NULL CHECK (status IN ('pending','running','completed','failed','skipped')),
            tool_request_id TEXT,
            result_json TEXT CHECK (result_json IS NULL OR result_json::jsonb IS NOT NULL),
            error_code TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(run_id,ordinal)
        );
        CREATE INDEX idx_agent_run_steps_owner_run ON agent_run_steps(user_id,run_id,ordinal);
        CREATE TABLE agent_run_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            actor_user_id TEXT NOT NULL REFERENCES users(id),
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_agent_run_events_owner_run
            ON agent_run_events(user_id,run_id,created_at,id);
        CREATE FUNCTION aibrain_validate_agent_run_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agents a
                JOIN agent_tasks t ON t.agent_id=a.id AND t.user_id=a.user_id
                JOIN users u ON u.id=a.user_id
                WHERE a.id=NEW.agent_id AND a.user_id=NEW.user_id
                  AND a.status='active' AND u.deleted_at IS NULL
                  AND t.id=NEW.task_id AND t.user_id=NEW.user_id
                  AND t.status IN ('assigned','in_progress')
                  AND t.expires_at > NEW.created_at
            ) THEN
                RAISE EXCEPTION 'agent run requires active owned agent and live task'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_insert BEFORE INSERT ON agent_runs
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_insert();
        CREATE FUNCTION aibrain_reject_agent_run_definition_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.agent_id IS DISTINCT FROM OLD.agent_id OR NEW.task_id IS DISTINCT FROM OLD.task_id
               OR NEW.actions_json IS DISTINCT FROM OLD.actions_json
               OR NEW.plan_digest IS DISTINCT FROM OLD.plan_digest
               OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'agent run definition is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_run_definition_update BEFORE UPDATE ON agent_runs
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_run_definition_update();
        CREATE TRIGGER prevent_agent_run_delete BEFORE DELETE ON agent_runs
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        CREATE FUNCTION aibrain_validate_agent_run_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.actor_user_id <> NEW.user_id OR NOT EXISTS (
                SELECT 1 FROM agent_runs r JOIN users u ON u.id=r.user_id
                WHERE r.id=NEW.run_id AND r.user_id=NEW.user_id AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'agent run event owner mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_event_insert BEFORE INSERT ON agent_run_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_event();
        CREATE TRIGGER prevent_agent_run_event_update BEFORE UPDATE ON agent_run_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_run_event_delete BEFORE DELETE ON agent_run_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        CREATE FUNCTION aibrain_validate_agent_run_status_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
                SELECT 1 FROM agent_run_events e
                WHERE e.run_id=OLD.id AND e.user_id=OLD.user_id
                  AND e.details_json::jsonb ->> 'from_status'=OLD.status
                  AND e.details_json::jsonb ->> 'to_status'=NEW.status
            ) THEN
                RAISE EXCEPTION 'agent run status change requires matching event'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_status_transition BEFORE UPDATE OF status ON agent_runs
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_status_transition();
        CREATE FUNCTION aibrain_validate_agent_run_step_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agent_runs r JOIN users u ON u.id=r.user_id
                WHERE r.id=NEW.run_id AND r.user_id=NEW.user_id AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'agent run step owner mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_step_insert BEFORE INSERT ON agent_run_steps
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_step_insert();
        CREATE FUNCTION aibrain_reject_agent_run_step_definition_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.run_id IS DISTINCT FROM OLD.run_id OR NEW.ordinal IS DISTINCT FROM OLD.ordinal
               OR NEW.tool_id IS DISTINCT FROM OLD.tool_id
               OR NEW.arguments_json IS DISTINCT FROM OLD.arguments_json
               OR NEW.contract_fingerprint IS DISTINCT FROM OLD.contract_fingerprint
               OR NEW.required_capability IS DISTINCT FROM OLD.required_capability
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'agent run step definition is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_run_step_definition_update BEFORE UPDATE ON agent_run_steps
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_run_step_definition_update();
        CREATE TRIGGER prevent_agent_run_step_delete BEFORE DELETE ON agent_run_steps
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        CREATE FUNCTION aibrain_validate_agent_run_step_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
                SELECT 1 FROM agent_run_events e
                WHERE e.run_id=OLD.run_id AND e.user_id=OLD.user_id
                  AND e.details_json::jsonb ->> 'step_id'=OLD.id
                  AND ((OLD.status='pending' AND
                       ((NEW.status='running' AND e.event_type='step_started')
                        OR (NEW.status='failed' AND e.event_type='step_failed')
                        OR (NEW.status='skipped' AND e.event_type='step_skipped')))
                    OR (OLD.status='running' AND
                       ((NEW.status='completed' AND e.event_type='step_completed')
                        OR (NEW.status='failed' AND e.event_type='step_failed')))
                  )
            ) THEN
                RAISE EXCEPTION 'agent run step status change requires matching event'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_step_status_transition
            BEFORE UPDATE OF status ON agent_run_steps
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_step_transition();
        """,
    ),

    PostgresMigration(
        version=19,
        name="integration_connections_grants_and_events",
        sql="""
        CREATE OR REPLACE FUNCTION aibrain_require_deleted_owner_for_agent_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('aibrain.account_erasure_user_id', true)
                    IS DISTINCT FROM OLD.user_id
               AND NOT EXISTS (
                    SELECT 1 FROM users
                    WHERE id=OLD.user_id AND deleted_at IS NOT NULL
               ) THEN
                RAISE EXCEPTION 'owned records may only be deleted during account erasure'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE FUNCTION aibrain_mark_account_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.deleted_at IS NULL THEN
                RAISE EXCEPTION 'account must be soft-deleted before erasure'
                    USING ERRCODE='23514';
            END IF;
            PERFORM set_config('aibrain.account_erasure_user_id', OLD.id, true);
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER mark_account_erasure_before_user_delete
            BEFORE DELETE ON users
            FOR EACH ROW EXECUTE FUNCTION aibrain_mark_account_erasure();

        CREATE TABLE integration_connections (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            integration_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN
                ('pending_verification','active','revoked','expired','disconnected')),
            consent_version TEXT NOT NULL,
            consented_at TEXT NOT NULL,
            verified_at TEXT,
            expires_at TEXT,
            secret_ref TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(id,user_id)
        );
        CREATE INDEX idx_integration_connections_owner
            ON integration_connections(user_id,status,created_at);
        CREATE TABLE integration_connection_grants (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            connection_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending','active','revoked','expired')),
            expires_at TEXT,
            revoked_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(connection_id,user_id)
                REFERENCES integration_connections(id,user_id) ON DELETE CASCADE,
            UNIQUE(connection_id,scope)
        );
        CREATE INDEX idx_integration_grants_owner
            ON integration_connection_grants(user_id,connection_id,status,scope);
        CREATE TABLE integration_connection_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            connection_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL CHECK (jsonb_typeof(details_json::jsonb)='object'),
            created_at TEXT NOT NULL,
            FOREIGN KEY(connection_id,user_id)
                REFERENCES integration_connections(id,user_id) ON DELETE CASCADE
        );
        CREATE INDEX idx_integration_connection_events_owner
            ON integration_connection_events(user_id,connection_id,created_at,id);
        CREATE FUNCTION aibrain_validate_integration_connection_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users u WHERE u.id=NEW.user_id AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'integration connection requires active owner'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_integration_connection_insert
            BEFORE INSERT ON integration_connections
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_integration_connection_insert();
        CREATE FUNCTION aibrain_require_verified_integration_activation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status='active' AND
               (NEW.verified_at IS NULL OR NEW.secret_ref IS NULL
                OR length(btrim(NEW.secret_ref))=0) THEN
                RAISE EXCEPTION 'integration activation requires trusted verification and secret reference'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER require_verified_integration_activation
            BEFORE UPDATE OF status ON integration_connections
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_verified_integration_activation();
        CREATE FUNCTION aibrain_validate_integration_grant_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM integration_connections c
                JOIN users u ON u.id=c.user_id
                WHERE c.id=NEW.connection_id AND c.user_id=NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'integration grant owner mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_integration_grant_insert
            BEFORE INSERT ON integration_connection_grants
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_integration_grant_insert();
        CREATE FUNCTION aibrain_require_active_connection_for_active_grant()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status='active' AND NOT EXISTS (
                SELECT 1 FROM integration_connections c
                WHERE c.id=NEW.connection_id AND c.user_id=NEW.user_id
                  AND c.status='active'
            ) THEN
                RAISE EXCEPTION 'active integration grant requires active connection'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER require_active_connection_for_active_grant
            BEFORE UPDATE OF status ON integration_connection_grants
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_active_connection_for_active_grant();
        CREATE FUNCTION aibrain_reject_integration_grant_scope_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.connection_id IS DISTINCT FROM OLD.connection_id
               OR NEW.scope IS DISTINCT FROM OLD.scope
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'integration grant definition is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_integration_grant_scope_update
            BEFORE UPDATE ON integration_connection_grants
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_integration_grant_scope_update();
        CREATE FUNCTION aibrain_validate_integration_connection_event_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM integration_connections c
                JOIN users u ON u.id=c.user_id
                WHERE c.id=NEW.connection_id AND c.user_id=NEW.user_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'integration connection event owner mismatch'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_integration_connection_event_insert
            BEFORE INSERT ON integration_connection_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_integration_connection_event_insert();
        CREATE TRIGGER prevent_integration_connection_event_update
            BEFORE UPDATE ON integration_connection_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_integration_connection_event_delete
            BEFORE DELETE ON integration_connection_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        """,
    ),
    PostgresMigration(
        version=20,
        name="integration_secret_vault_and_terminal_erasure",
        sql="""
        CREATE TABLE integration_secrets (
            secret_ref TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            connection_id TEXT NOT NULL,
            integration_id TEXT NOT NULL,
            nonce BYTEA NOT NULL CHECK (octet_length(nonce)=12),
            ciphertext BYTEA NOT NULL CHECK (octet_length(ciphertext)>=16),
            key_version INTEGER NOT NULL CHECK (key_version>=1),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(connection_id,user_id)
                REFERENCES integration_connections(id,user_id) ON DELETE CASCADE,
            UNIQUE(connection_id)
        );
        CREATE INDEX idx_integration_secrets_owner
            ON integration_secrets(user_id,connection_id);
        CREATE OR REPLACE FUNCTION aibrain_require_verified_integration_activation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status='active' AND (
                NEW.verified_at IS NULL OR NEW.secret_ref IS NULL
                OR NOT EXISTS (
                    SELECT 1 FROM integration_secrets s
                    WHERE s.secret_ref=NEW.secret_ref
                      AND s.user_id=NEW.user_id
                      AND s.connection_id=NEW.id
                      AND s.integration_id=NEW.integration_id
                )
            ) THEN
                RAISE EXCEPTION 'integration activation requires verified vault credentials'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE OR REPLACE FUNCTION aibrain_validate_integration_secret_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM integration_connections c
                JOIN users u ON u.id=c.user_id
                WHERE c.id=NEW.connection_id AND c.user_id=NEW.user_id
                  AND c.integration_id=NEW.integration_id
                  AND c.status='pending_verification' AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'vault secret requires matching pending owner connection'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_integration_secret_insert
            BEFORE INSERT ON integration_secrets
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_integration_secret_insert();
        CREATE FUNCTION aibrain_reject_integration_secret_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.secret_ref IS DISTINCT FROM OLD.secret_ref
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.connection_id IS DISTINCT FROM OLD.connection_id
               OR NEW.integration_id IS DISTINCT FROM OLD.integration_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'vault secret identity is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_integration_secret_identity_update
            BEFORE UPDATE ON integration_secrets
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_integration_secret_identity_update();
        CREATE FUNCTION aibrain_validate_integration_secret_delete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('aibrain.account_erasure_user_id', true)
                    IS DISTINCT FROM OLD.user_id
               AND NOT EXISTS (
                    SELECT 1 FROM users WHERE id=OLD.user_id AND deleted_at IS NOT NULL
               ) AND NOT EXISTS (
                    SELECT 1 FROM integration_connections c
                    WHERE c.id=OLD.connection_id AND c.user_id=OLD.user_id
                      AND c.status IN ('revoked','disconnected','expired')
               ) THEN
                RAISE EXCEPTION 'vault secrets may only be deleted during revocation or account erasure'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_integration_secret_delete
            BEFORE DELETE ON integration_secrets
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_integration_secret_delete();
        CREATE FUNCTION aibrain_erase_integration_secret_on_terminal_connection()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IN ('revoked','disconnected','expired')
               AND OLD.status IS DISTINCT FROM NEW.status THEN
                DELETE FROM integration_secrets
                WHERE connection_id=NEW.id AND user_id=NEW.user_id;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER erase_integration_secret_on_terminal_connection
            AFTER UPDATE OF status ON integration_connections
            FOR EACH ROW EXECUTE FUNCTION aibrain_erase_integration_secret_on_terminal_connection();
        """,
    ),
    PostgresMigration(
        version=21,
        name="agent_run_integration_bindings",
        sql="""
        CREATE TABLE agent_run_integration_bindings (
            step_id TEXT PRIMARY KEY REFERENCES agent_run_steps(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            connection_id TEXT NOT NULL,
            integration_id TEXT NOT NULL,
            manifest_version TEXT NOT NULL,
            tool_id TEXT NOT NULL,
            contract_fingerprint TEXT NOT NULL CHECK (length(contract_fingerprint)=64),
            required_scopes_json TEXT NOT NULL
                CHECK (jsonb_typeof(required_scopes_json::jsonb)='array'),
            created_at TEXT NOT NULL,
            FOREIGN KEY(connection_id,user_id)
                REFERENCES integration_connections(id,user_id) ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_run_integration_bindings_owner
            ON agent_run_integration_bindings(user_id,run_id,step_id);
        CREATE FUNCTION aibrain_validate_agent_run_integration_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE requested_scope TEXT;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agent_run_steps s
                JOIN agent_runs r ON r.id=s.run_id AND r.user_id=s.user_id
                JOIN integration_connections c
                  ON c.id=NEW.connection_id AND c.user_id=NEW.user_id
                JOIN users u ON u.id=NEW.user_id
                WHERE s.id=NEW.step_id AND s.user_id=NEW.user_id
                  AND s.run_id=NEW.run_id AND r.status='proposed'
                  AND s.status='pending' AND u.deleted_at IS NULL
                  AND c.integration_id=NEW.integration_id AND c.status='active'
                  AND (c.expires_at IS NULL OR c.expires_at>NEW.created_at)
                  AND s.tool_id=NEW.tool_id
                  AND s.contract_fingerprint=NEW.contract_fingerprint
            ) THEN
                RAISE EXCEPTION 'integration binding requires matching proposed run, step, and active owner connection'
                    USING ERRCODE='23514';
            END IF;
            IF jsonb_typeof(NEW.required_scopes_json::jsonb) <> 'array'
               OR jsonb_array_length(NEW.required_scopes_json::jsonb)=0 THEN
                RAISE EXCEPTION 'integration binding requires exact active owner-granted scopes'
                    USING ERRCODE='23514';
            END IF;
            FOR requested_scope IN
                SELECT jsonb_array_elements_text(NEW.required_scopes_json::jsonb)
            LOOP
                IF NOT EXISTS (
                    SELECT 1 FROM integration_connection_grants g
                    WHERE g.user_id=NEW.user_id AND g.connection_id=NEW.connection_id
                      AND g.scope=requested_scope AND g.status='active'
                      AND g.revoked_at IS NULL
                      AND (g.expires_at IS NULL OR g.expires_at>NEW.created_at)
                ) THEN
                    RAISE EXCEPTION 'integration binding requires exact active owner-granted scopes'
                        USING ERRCODE='23514';
                END IF;
            END LOOP;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_integration_binding_insert
            BEFORE INSERT ON agent_run_integration_bindings
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_integration_binding();
        CREATE TRIGGER prevent_agent_run_integration_binding_update
            BEFORE UPDATE ON agent_run_integration_bindings
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();
        CREATE TRIGGER prevent_agent_run_integration_binding_delete
            BEFORE DELETE ON agent_run_integration_bindings
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        """,
    ),
    PostgresMigration(
        version=22,
        name="agent_run_integration_dispatch_lifecycle",
        sql="""
        CREATE TABLE agent_run_integration_dispatches (
            step_id TEXT PRIMARY KEY REFERENCES agent_run_steps(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            connection_id TEXT NOT NULL,
            integration_id TEXT NOT NULL,
            tool_id TEXT NOT NULL,
            contract_fingerprint TEXT NOT NULL CHECK (length(contract_fingerprint)=64),
            status TEXT NOT NULL CHECK (status IN
                ('prepared','dispatch_started','succeeded','failed','outcome_unknown')),
            dispatch_started_at TEXT,
            finished_at TEXT,
            outcome_json TEXT CHECK (outcome_json IS NULL OR jsonb_typeof(outcome_json::jsonb) IS NOT NULL),
            error_code TEXT CHECK (error_code IS NULL OR
                (length(error_code) BETWEEN 1 AND 64 AND error_code !~ '[^A-Z0-9_]')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(connection_id,user_id)
                REFERENCES integration_connections(id,user_id) ON DELETE CASCADE,
            CHECK (
                (status='prepared' AND dispatch_started_at IS NULL
                    AND finished_at IS NULL AND outcome_json IS NULL AND error_code IS NULL)
                OR
                (status='dispatch_started' AND dispatch_started_at IS NOT NULL
                    AND finished_at IS NULL AND outcome_json IS NULL AND error_code IS NULL)
                OR
                (status='succeeded' AND dispatch_started_at IS NOT NULL
                    AND finished_at IS NOT NULL AND outcome_json IS NOT NULL AND error_code IS NULL)
                OR
                (status IN ('failed','outcome_unknown') AND dispatch_started_at IS NOT NULL
                    AND finished_at IS NOT NULL AND outcome_json IS NULL AND error_code IS NOT NULL)
            )
        );
        CREATE INDEX idx_agent_run_integration_dispatches_owner
            ON agent_run_integration_dispatches(user_id,run_id,status);
        CREATE FUNCTION aibrain_validate_agent_run_integration_dispatch_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status <> 'prepared' OR NOT EXISTS (
                SELECT 1 FROM agent_run_integration_bindings b
                JOIN agent_run_steps s ON s.id=b.step_id AND s.user_id=b.user_id
                JOIN agent_runs r ON r.id=b.run_id AND r.user_id=b.user_id
                JOIN integration_connections c ON c.id=b.connection_id AND c.user_id=b.user_id
                JOIN users u ON u.id=b.user_id
                WHERE b.step_id=NEW.step_id AND b.user_id=NEW.user_id
                  AND b.run_id=NEW.run_id AND b.connection_id=NEW.connection_id
                  AND b.integration_id=NEW.integration_id AND b.tool_id=NEW.tool_id
                  AND b.contract_fingerprint=NEW.contract_fingerprint
                  AND s.status='running' AND r.status='running' AND u.deleted_at IS NULL
                  AND c.integration_id=b.integration_id AND c.status='active'
                  AND (c.expires_at IS NULL OR c.expires_at>NEW.created_at)
                  AND NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements_text(b.required_scopes_json::jsonb) requested(scope)
                    WHERE NOT EXISTS (
                        SELECT 1 FROM integration_connection_grants g
                        WHERE g.user_id=b.user_id AND g.connection_id=b.connection_id
                          AND g.scope=requested.scope AND g.status='active'
                          AND g.revoked_at IS NULL
                          AND (g.expires_at IS NULL OR g.expires_at>NEW.created_at)
                    )
                  )
            ) THEN
                RAISE EXCEPTION 'integration dispatch requires a running bound step and live owner authority'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_integration_dispatch_insert
            BEFORE INSERT ON agent_run_integration_dispatches
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_integration_dispatch_insert();
        CREATE FUNCTION aibrain_validate_agent_run_integration_dispatch_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE expected_event TEXT;
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                OLD.status='prepared' AND NEW.status='dispatch_started'
                AND NEW.dispatch_started_at IS NOT NULL
                AND NEW.finished_at IS NULL AND NEW.outcome_json IS NULL AND NEW.error_code IS NULL
                AND EXISTS (
                    SELECT 1 FROM agent_run_integration_bindings b
                    JOIN agent_run_steps s ON s.id=b.step_id AND s.user_id=b.user_id
                    JOIN agent_runs r ON r.id=b.run_id AND r.user_id=b.user_id
                    JOIN integration_connections c ON c.id=b.connection_id AND c.user_id=b.user_id
                    JOIN users u ON u.id=b.user_id
                    WHERE b.step_id=OLD.step_id AND b.user_id=OLD.user_id
                      AND b.run_id=OLD.run_id AND b.connection_id=OLD.connection_id
                      AND b.integration_id=OLD.integration_id AND b.tool_id=OLD.tool_id
                      AND b.contract_fingerprint=OLD.contract_fingerprint
                      AND s.status='running' AND r.status='running'
                      AND c.integration_id=OLD.integration_id AND c.status='active'
                      AND (c.expires_at IS NULL OR c.expires_at>NEW.dispatch_started_at)
                      AND u.deleted_at IS NULL
                      AND NOT EXISTS (
                        SELECT 1 FROM jsonb_array_elements_text(b.required_scopes_json::jsonb) requested(scope)
                        WHERE NOT EXISTS (
                            SELECT 1 FROM integration_connection_grants g
                            WHERE g.user_id=b.user_id AND g.connection_id=b.connection_id
                              AND g.scope=requested.scope AND g.status='active'
                              AND g.revoked_at IS NULL
                              AND (g.expires_at IS NULL OR g.expires_at>NEW.dispatch_started_at)
                        )
                      )
                )
                AND EXISTS (
                    SELECT 1 FROM agent_run_events e
                    WHERE e.run_id=OLD.run_id AND e.user_id=OLD.user_id
                      AND e.event_type='integration_dispatch_started'
                      AND e.details_json::jsonb ->> 'step_id'=OLD.step_id
                )
            ) AND NOT (
                OLD.status='dispatch_started'
                AND NEW.status IN ('succeeded','failed','outcome_unknown')
                AND NEW.dispatch_started_at=OLD.dispatch_started_at
                AND NEW.finished_at IS NOT NULL
                AND NEW.finished_at>=OLD.dispatch_started_at
                AND EXISTS (
                    SELECT 1 FROM agent_run_events e
                    WHERE e.run_id=OLD.run_id AND e.user_id=OLD.user_id
                      AND e.details_json::jsonb ->> 'step_id'=OLD.step_id
                      AND e.event_type=CASE NEW.status
                          WHEN 'succeeded' THEN 'integration_dispatch_succeeded'
                          WHEN 'failed' THEN 'integration_dispatch_failed'
                          ELSE 'integration_dispatch_outcome_unknown' END
                )
            ) THEN
                RAISE EXCEPTION 'invalid integration dispatch lifecycle transition'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_run_integration_dispatch_transition
            BEFORE UPDATE OF status ON agent_run_integration_dispatches
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_agent_run_integration_dispatch_transition();
        CREATE FUNCTION aibrain_reject_agent_run_integration_dispatch_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.step_id IS DISTINCT FROM OLD.step_id OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.run_id IS DISTINCT FROM OLD.run_id OR NEW.connection_id IS DISTINCT FROM OLD.connection_id
               OR NEW.integration_id IS DISTINCT FROM OLD.integration_id OR NEW.tool_id IS DISTINCT FROM OLD.tool_id
               OR NEW.contract_fingerprint IS DISTINCT FROM OLD.contract_fingerprint
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'integration dispatch identity is immutable' USING ERRCODE='23514';
            END IF;
            IF OLD.status IN ('succeeded','failed','outcome_unknown') THEN
                RAISE EXCEPTION 'terminal integration dispatches are immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_run_integration_dispatch_identity_update
            BEFORE UPDATE ON agent_run_integration_dispatches
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_agent_run_integration_dispatch_identity_update();
        CREATE TRIGGER prevent_agent_run_integration_dispatch_delete
            BEFORE DELETE ON agent_run_integration_dispatches
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_agent_erasure();
        """,
    ),


    PostgresMigration(
        version=23,
        name="agent_capability_text_generation",
        sql="""
        ALTER TABLE agent_capability_grants
            DROP CONSTRAINT IF EXISTS agent_capability_grants_capability_check;
        ALTER TABLE agent_capability_grants
            ADD CONSTRAINT agent_capability_grants_capability_check
            CHECK (capability IN (
                'text_generation','research.read','notes.read','notes.write',
                'calendar.read','calendar.write','web.search','files.read'
            ));
        """,
    ),
    PostgresMigration(
        version=24,
        name="device_registry",
        sql="""
        CREATE TABLE devices (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            platform TEXT NOT NULL CHECK (platform IN ('android','windows','macos','linux')),
            app_version TEXT NOT NULL CHECK (length(app_version) BETWEEN 1 AND 50),
            display_name TEXT,
            public_key_fingerprint TEXT NOT NULL CHECK (length(public_key_fingerprint)=64),
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','active','revoked')),
            enrolled_at TEXT NOT NULL,
            last_seen_at TEXT,
            revoked_at TEXT,
            capability_report_json TEXT NOT NULL DEFAULT '[]',
            capability_reported_at TEXT,
            UNIQUE(user_id,public_key_fingerprint)
        );
        CREATE INDEX idx_devices_owner_status
            ON devices(user_id,status,enrolled_at);
        CREATE FUNCTION aibrain_validate_device_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM users WHERE id=NEW.user_id AND deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'device requires an active owner' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_device_for_inactive_user
            BEFORE INSERT ON devices
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_device_insert();
        """,
    ),
    PostgresMigration(
        version=25,
        name="device_public_keys_and_auth_challenges",
        sql="""
        ALTER TABLE devices ADD COLUMN public_key_b64 TEXT;
        CREATE TABLE device_auth_challenges (
            id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            nonce_hash TEXT NOT NULL CHECK (length(nonce_hash)=64),
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_device_auth_challenges_expiry
            ON device_auth_challenges(expires_at,used_at);
        CREATE FUNCTION aibrain_validate_device_challenge_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id
                WHERE d.id=NEW.device_id AND d.user_id=NEW.user_id
                  AND d.status='pending' AND d.public_key_b64 IS NOT NULL
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'device challenge requires pending keyed device'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_device_challenge_insert
            BEFORE INSERT ON device_auth_challenges
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_device_challenge_insert();
        """,
    ),
    PostgresMigration(
        version=26,
        name="device_session_binding_schema",
        sql="""
        ALTER TABLE sessions
            ADD COLUMN device_id TEXT REFERENCES devices(id) ON DELETE CASCADE;
        CREATE INDEX idx_sessions_device_active
            ON sessions(device_id,revoked_at,expires_at);
        ALTER TABLE sessions
            ADD COLUMN auth_method TEXT NOT NULL DEFAULT 'account'
            CHECK (auth_method IN ('account','device_proof','device_login'));
        ALTER TABLE device_auth_challenges
            ADD COLUMN purpose TEXT NOT NULL DEFAULT 'enrollment'
            CHECK (purpose IN ('enrollment','session'));
        CREATE OR REPLACE FUNCTION aibrain_validate_device_challenge_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id
                WHERE d.id=NEW.device_id AND d.user_id=NEW.user_id
                  AND d.public_key_b64 IS NOT NULL AND u.deleted_at IS NULL
                  AND (
                    (NEW.purpose='enrollment' AND d.status='pending')
                    OR (NEW.purpose='session' AND d.status='active')
                  )
            ) THEN
                RAISE EXCEPTION 'device challenge purpose does not match device state'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        """,
    ),

    PostgresMigration(
        version=27,
        name="device_security_events_initial",
        sql="""
        CREATE TABLE device_security_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (event_type IN (
                'device.enrolled','device.key_registered','device.activated',
                'device.revoked','device.session_authenticated',
                'device.login_authenticated'
            )),
            occurred_at TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}'
                CHECK (jsonb_typeof(details_json::jsonb)='object')
        );
        CREATE INDEX idx_device_security_events_owner_time
            ON device_security_events(user_id,occurred_at DESC,id DESC);
        CREATE FUNCTION aibrain_reject_device_security_event_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'device security events are immutable'
                USING ERRCODE='23514';
        END;
        $$;
        CREATE TRIGGER prevent_device_security_event_update
            BEFORE UPDATE ON device_security_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_device_security_event_update();
        """,
    ),
    PostgresMigration(
        version=28,
        name="device_security_event_history_and_atomic_audit",
        sql="""
        -- Preserve audit history when a device is deleted. Only account erasure
        -- may remove a user's retained device-security events.
        DROP TRIGGER prevent_device_security_event_update ON device_security_events;
        DROP INDEX idx_device_security_events_owner_time;
        ALTER TABLE device_security_events
            DROP CONSTRAINT device_security_events_device_id_fkey;
        CREATE FUNCTION aibrain_require_deleted_owner_for_device_event_erasure()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('aibrain.account_erasure_user_id', true)
                    IS DISTINCT FROM OLD.user_id
               AND NOT EXISTS (
                    SELECT 1 FROM users
                    WHERE id=OLD.user_id AND deleted_at IS NOT NULL
               ) THEN
                RAISE EXCEPTION 'device security events may only be erased with the account'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_device_security_event_update
            BEFORE UPDATE ON device_security_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_device_security_event_update();
        CREATE TRIGGER prevent_device_security_event_delete
            BEFORE DELETE ON device_security_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_require_deleted_owner_for_device_event_erasure();
        CREATE INDEX idx_device_security_events_owner_time
            ON device_security_events(user_id,occurred_at DESC,id DESC);

        CREATE FUNCTION aibrain_audit_device_security_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE event_kind TEXT;
        DECLARE event_time TEXT;
        BEGIN
            IF TG_TABLE_NAME='devices' THEN
                IF TG_OP='INSERT' THEN
                    event_kind := 'device.enrolled';
                    event_time := NEW.enrolled_at;
                ELSIF TG_OP='UPDATE' AND TG_ARGV[0]='key' THEN
                    IF OLD.public_key_b64 IS NULL AND NEW.public_key_b64 IS NOT NULL THEN
                        event_kind := 'device.key_registered';
                    END IF;
                ELSIF TG_OP='UPDATE' AND TG_ARGV[0]='status' THEN
                    IF OLD.status <> 'active' AND NEW.status='active' THEN
                        event_kind := 'device.activated';
                    ELSIF OLD.status <> 'revoked' AND NEW.status='revoked' THEN
                        event_kind := 'device.revoked';
                    END IF;
                END IF;
                IF event_kind IS NOT NULL THEN
                    event_time := COALESCE(event_time, to_char(clock_timestamp() AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'));
                    INSERT INTO device_security_events
                        (id,user_id,device_id,event_type,occurred_at,details_json)
                    VALUES (gen_random_uuid()::text,NEW.user_id,NEW.id,event_kind,event_time,'{}');
                END IF;
                RETURN NEW;
            END IF;
            IF TG_TABLE_NAME='sessions' AND NEW.device_id IS NOT NULL THEN
                INSERT INTO device_security_events
                    (id,user_id,device_id,event_type,occurred_at,details_json)
                SELECT gen_random_uuid()::text,NEW.user_id,NEW.device_id,
                    CASE NEW.auth_method WHEN 'device_login'
                        THEN 'device.login_authenticated'
                        ELSE 'device.session_authenticated' END,
                    NEW.created_at,'{}'
                WHERE EXISTS (
                    SELECT 1 FROM devices d
                    WHERE d.id=NEW.device_id AND d.user_id=NEW.user_id AND d.status='active'
                );
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER audit_device_enrollment
            AFTER INSERT ON devices FOR EACH ROW
            EXECUTE FUNCTION aibrain_audit_device_security_event();
        CREATE TRIGGER audit_device_key_registration
            AFTER UPDATE OF public_key_b64 ON devices FOR EACH ROW
            WHEN (OLD.public_key_b64 IS NULL AND NEW.public_key_b64 IS NOT NULL)
            EXECUTE FUNCTION aibrain_audit_device_security_event('key');
        CREATE TRIGGER audit_device_activation
            AFTER UPDATE OF status ON devices FOR EACH ROW
            WHEN (OLD.status <> 'active' AND NEW.status='active')
            EXECUTE FUNCTION aibrain_audit_device_security_event('status');
        CREATE TRIGGER audit_device_revocation
            AFTER UPDATE OF status ON devices FOR EACH ROW
            WHEN (OLD.status <> 'revoked' AND NEW.status='revoked')
            EXECUTE FUNCTION aibrain_audit_device_security_event('status');
        CREATE TRIGGER audit_device_session
            AFTER INSERT ON sessions FOR EACH ROW
            WHEN (NEW.device_id IS NOT NULL)
            EXECUTE FUNCTION aibrain_audit_device_security_event();
        """,
    ),
    PostgresMigration(
        version=29,
        name="device_identity_and_lifecycle_guards",
        sql="""
        CREATE FUNCTION aibrain_validate_device_identity_and_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.public_key_fingerprint IS DISTINCT FROM OLD.public_key_fingerprint THEN
                RAISE EXCEPTION 'device identity fields are immutable'
                    USING ERRCODE='23514';
            END IF;
            IF OLD.public_key_b64 IS NOT NULL
               AND NEW.public_key_b64 IS DISTINCT FROM OLD.public_key_b64 THEN
                RAISE EXCEPTION 'registered device public keys are immutable'
                    USING ERRCODE='23514';
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                (OLD.status='pending' AND NEW.status IN ('active','revoked'))
                OR (OLD.status='active' AND NEW.status='revoked')
            ) THEN
                RAISE EXCEPTION 'invalid device lifecycle transition'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_device_identity_mutation
            BEFORE UPDATE ON devices FOR EACH ROW
            EXECUTE FUNCTION aibrain_validate_device_identity_and_transition();
        """,
    ),
    PostgresMigration(
        version=30,
        name="session_device_binding_and_revocation_guards",
        sql="""
        CREATE FUNCTION aibrain_validate_session_device_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.device_id IS NULL AND NEW.auth_method <> 'account')
               OR (NEW.device_id IS NOT NULL AND (
                    NEW.auth_method='account'
                    OR NOT EXISTS (
                        SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id
                        WHERE d.id=NEW.device_id AND d.user_id=NEW.user_id
                          AND d.status='active' AND u.deleted_at IS NULL
                    )
               )) THEN
                RAISE EXCEPTION 'session authentication method and device binding are inconsistent'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_session_device_binding
            BEFORE INSERT ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_validate_session_device_binding();

        CREATE FUNCTION aibrain_protect_session_identity_and_revocation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.token_hash IS DISTINCT FROM OLD.token_hash
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR NEW.device_id IS DISTINCT FROM OLD.device_id
               OR NEW.auth_method IS DISTINCT FROM OLD.auth_method THEN
                RAISE EXCEPTION 'session identity and authentication binding are immutable'
                    USING ERRCODE='23514';
            END IF;
            IF OLD.revoked_at IS NOT NULL
               AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
                RAISE EXCEPTION 'session revocation is irreversible'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_session_identity_mutation
            BEFORE UPDATE ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_protect_session_identity_and_revocation();
        """,
    ),

    PostgresMigration(
        version=31,
        name="session_security_audit_history",
        sql="""
        ALTER TABLE sessions ADD COLUMN audit_ref TEXT;
        UPDATE sessions SET audit_ref=gen_random_uuid()::text WHERE audit_ref IS NULL;
        CREATE UNIQUE INDEX idx_sessions_audit_ref ON sessions(audit_ref);

        CREATE TABLE session_security_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            session_ref TEXT NOT NULL,
            device_id TEXT,
            auth_method TEXT NOT NULL CHECK (auth_method IN ('account','device_proof','device_login')),
            event_type TEXT NOT NULL CHECK (event_type IN ('session.created','session.revoked','session.expired')),
            occurred_at TEXT NOT NULL,
            UNIQUE(session_ref,event_type)
        );
        CREATE INDEX idx_session_security_events_owner_time
            ON session_security_events(user_id,occurred_at DESC,id DESC);
        CREATE INDEX idx_session_security_events_session
            ON session_security_events(user_id,session_ref,occurred_at);

        CREATE FUNCTION aibrain_guard_session_security_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='UPDATE' THEN
                RAISE EXCEPTION 'session security events are immutable' USING ERRCODE='23514';
            END IF;
            IF current_setting('aibrain.account_erasure_user_id',true) IS DISTINCT FROM OLD.user_id THEN
                RAISE EXCEPTION 'session security events may only be erased with the account'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_session_security_event_update
            BEFORE UPDATE ON session_security_events FOR EACH ROW
            EXECUTE FUNCTION aibrain_guard_session_security_event();
        CREATE TRIGGER prevent_session_security_event_delete
            BEFORE DELETE ON session_security_events FOR EACH ROW
            EXECUTE FUNCTION aibrain_guard_session_security_event();

        CREATE FUNCTION aibrain_protect_session_audit_ref()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='INSERT' AND NEW.audit_ref IS NOT NULL THEN
                RAISE EXCEPTION 'session audit reference is server generated' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' AND OLD.audit_ref IS NOT NULL
               AND NEW.audit_ref IS DISTINCT FROM OLD.audit_ref THEN
                RAISE EXCEPTION 'session audit reference is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_client_session_audit_ref
            BEFORE INSERT ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_protect_session_audit_ref();
        CREATE TRIGGER prevent_session_audit_ref_replacement
            BEFORE UPDATE OF audit_ref ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_protect_session_audit_ref();

        CREATE FUNCTION aibrain_audit_session_lifecycle()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            session_reference TEXT;
            event_time TEXT;
            event_kind TEXT;
            owner_id TEXT;
            device_reference TEXT;
            method TEXT;
        BEGIN
            IF TG_OP='INSERT' THEN
                session_reference := COALESCE(NEW.audit_ref,gen_random_uuid()::text);
                IF NEW.audit_ref IS NULL THEN
                    UPDATE sessions SET audit_ref=session_reference WHERE token_hash=NEW.token_hash;
                END IF;
                INSERT INTO session_security_events
                    (id,user_id,session_ref,device_id,auth_method,event_type,occurred_at)
                VALUES (gen_random_uuid()::text,NEW.user_id,session_reference,NEW.device_id,
                        NEW.auth_method,'session.created',NEW.created_at);
                RETURN NEW;
            ELSIF TG_OP='UPDATE' AND OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL THEN
                INSERT INTO session_security_events
                    (id,user_id,session_ref,device_id,auth_method,event_type,occurred_at)
                VALUES (gen_random_uuid()::text,NEW.user_id,NEW.audit_ref,NEW.device_id,
                        NEW.auth_method,'session.revoked',NEW.revoked_at);
                RETURN NEW;
            ELSIF TG_OP='DELETE' AND OLD.expires_at::timestamptz <= CURRENT_TIMESTAMP THEN
                INSERT INTO session_security_events
                    (id,user_id,session_ref,device_id,auth_method,event_type,occurred_at)
                VALUES (gen_random_uuid()::text,OLD.user_id,OLD.audit_ref,OLD.device_id,
                        OLD.auth_method,'session.expired',OLD.expires_at);
                RETURN OLD;
            END IF;
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER audit_session_created
            AFTER INSERT ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_audit_session_lifecycle();
        CREATE TRIGGER audit_session_revoked
            AFTER UPDATE OF revoked_at ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_audit_session_lifecycle();
        CREATE TRIGGER audit_session_expired
            BEFORE DELETE ON sessions FOR EACH ROW
            EXECUTE FUNCTION aibrain_audit_session_lifecycle();
        """,
    ),
    PostgresMigration(
        version=32,
        name="device_key_rotation_challenges",
        sql="""
        ALTER TABLE device_security_events
            DROP CONSTRAINT device_security_events_event_type_check;
        ALTER TABLE device_security_events
            ADD CONSTRAINT device_security_events_event_type_check
            CHECK (event_type IN (
                'device.enrolled','device.key_registered','device.activated',
                'device.revoked','device.session_authenticated',
                'device.login_authenticated','device.key_rotated'
            ));
        CREATE TABLE device_key_rotation_challenges (
            id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            nonce_hash TEXT NOT NULL CHECK(length(nonce_hash)=64),
            previous_fingerprint TEXT NOT NULL CHECK(length(previous_fingerprint)=64),
            proposed_public_key_b64 TEXT NOT NULL,
            proposed_fingerprint TEXT NOT NULL CHECK(length(proposed_fingerprint)=64),
            expires_at TEXT NOT NULL,
            used_at TEXT,
            applied_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_device_key_rotation_expiry
            ON device_key_rotation_challenges(expires_at,used_at);

        DROP TRIGGER prevent_device_identity_mutation ON devices;
        CREATE FUNCTION aibrain_validate_device_rotation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id THEN
                RAISE EXCEPTION 'device identity fields are immutable' USING ERRCODE='23514';
            END IF;
            IF NEW.public_key_fingerprint IS DISTINCT FROM OLD.public_key_fingerprint
               OR (OLD.public_key_b64 IS NOT NULL AND NEW.public_key_b64 IS DISTINCT FROM OLD.public_key_b64) THEN
                IF NOT EXISTS (
                    SELECT 1 FROM device_key_rotation_challenges c
                    WHERE c.device_id=OLD.id AND c.user_id=OLD.user_id
                      AND c.used_at IS NOT NULL AND c.applied_at IS NULL
                      AND c.previous_fingerprint=OLD.public_key_fingerprint
                      AND c.proposed_public_key_b64=NEW.public_key_b64
                      AND c.proposed_fingerprint=NEW.public_key_fingerprint
                ) THEN
                    RAISE EXCEPTION 'device key replacement requires verified rotation'
                        USING ERRCODE='23514';
                END IF;
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                (OLD.status='pending' AND NEW.status IN ('active','revoked'))
                OR (OLD.status='active' AND NEW.status='revoked')
            ) THEN
                RAISE EXCEPTION 'invalid device lifecycle transition' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_device_identity_mutation
            BEFORE UPDATE ON devices FOR EACH ROW
            EXECUTE FUNCTION aibrain_validate_device_rotation();
        """,
    ),
    PostgresMigration(
        version=33,
        name="recovery_code_authorized_device_rotation",
        sql="""
        ALTER TABLE device_key_rotation_challenges
            ADD COLUMN recovery_code_id TEXT REFERENCES webauthn_recovery_codes(id) ON DELETE CASCADE;
        CREATE INDEX idx_device_key_rotation_recovery_code
            ON device_key_rotation_challenges(recovery_code_id);
        CREATE OR REPLACE FUNCTION aibrain_validate_device_rotation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id THEN
                RAISE EXCEPTION 'device identity fields are immutable' USING ERRCODE='23514';
            END IF;
            IF NEW.public_key_fingerprint IS DISTINCT FROM OLD.public_key_fingerprint
               OR (OLD.public_key_b64 IS NOT NULL AND NEW.public_key_b64 IS DISTINCT FROM OLD.public_key_b64) THEN
                IF NOT EXISTS (
                    SELECT 1 FROM device_key_rotation_challenges c
                    WHERE c.device_id=OLD.id AND c.user_id=OLD.user_id
                      AND c.used_at IS NOT NULL AND c.applied_at IS NULL
                      AND c.previous_fingerprint=OLD.public_key_fingerprint
                      AND c.proposed_public_key_b64=NEW.public_key_b64
                      AND c.proposed_fingerprint=NEW.public_key_fingerprint
                      AND (c.recovery_code_id IS NULL OR EXISTS (
                          SELECT 1 FROM webauthn_recovery_codes r
                          WHERE r.id=c.recovery_code_id AND r.user_id=c.user_id AND r.used_at IS NOT NULL
                      ))
                ) THEN
                    RAISE EXCEPTION 'device key replacement requires verified rotation'
                        USING ERRCODE='23514';
                END IF;
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                (OLD.status='pending' AND NEW.status IN ('active','revoked'))
                OR (OLD.status='active' AND NEW.status='revoked')
            ) THEN
                RAISE EXCEPTION 'invalid device lifecycle transition' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        """,
    ),
    PostgresMigration(
        version=34,
        name="recovery_security_notification_outbox",
        sql="""
        CREATE TABLE security_notification_outbox (
            id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE REFERENCES device_security_events(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            recipient_email TEXT NOT NULL,
            notification_type TEXT NOT NULL CHECK(notification_type IN ('device.recovery.completed')),
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','delivered')),
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
            available_at TEXT NOT NULL,
            claimed_at TEXT,
            delivered_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_security_notification_outbox_ready
            ON security_notification_outbox(status,available_at,created_at);
        CREATE FUNCTION aibrain_enqueue_device_recovery_notification()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE details JSONB;
        BEGIN
            IF NEW.event_type <> 'device.key_rotated' OR NOT pg_input_is_valid(NEW.details_json,'jsonb') THEN
                RETURN NEW;
            END IF;
            details := NEW.details_json::jsonb;
            IF details ->> 'recovery' = 'true' THEN
                INSERT INTO security_notification_outbox (
                    id,event_id,user_id,recipient_email,notification_type,payload_json,
                    status,attempts,available_at,created_at
                )
                SELECT gen_random_uuid()::text,NEW.id,NEW.user_id,u.email,
                       'device.recovery.completed',
                       jsonb_build_object('device_id',NEW.device_id,'occurred_at',NEW.occurred_at)::text,
                       'pending',0,NEW.occurred_at,NEW.occurred_at
                FROM users u WHERE u.id=NEW.user_id AND u.deleted_at IS NULL;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER enqueue_device_recovery_notification
            AFTER INSERT ON device_security_events FOR EACH ROW
            EXECUTE FUNCTION aibrain_enqueue_device_recovery_notification();
        """,
    ),
    PostgresMigration(
        version=35,
        name="security_notification_dead_letter_state",
        sql="""
        ALTER TABLE security_notification_outbox
            DROP CONSTRAINT security_notification_outbox_status_check;
        ALTER TABLE security_notification_outbox
            ADD CONSTRAINT security_notification_outbox_status_check
            CHECK(status IN ('pending','processing','delivered','failed'));
        ALTER TABLE security_notification_outbox ADD COLUMN failed_at TEXT;
        ALTER TABLE security_notification_outbox ADD COLUMN failure_code TEXT;
        """,
    ),

    PostgresMigration(
        version=36,
        name="security_notification_operations_and_recovery_abuse_windows",
        sql="""
        ALTER TABLE security_notification_outbox
            ADD COLUMN redrive_count INTEGER NOT NULL DEFAULT 0
            CHECK (redrive_count >= 0);
        ALTER TABLE security_notification_outbox
            ADD COLUMN claim_token TEXT;
        CREATE UNIQUE INDEX idx_security_notification_claim_token
            ON security_notification_outbox(claim_token)
            WHERE claim_token IS NOT NULL;

        CREATE TABLE security_notification_operator_events (
            id TEXT PRIMARY KEY,
            notification_id TEXT NOT NULL
                REFERENCES security_notification_outbox(id) ON DELETE CASCADE,
            operator_user_id TEXT NOT NULL
                REFERENCES users(id) ON DELETE CASCADE,
            action TEXT NOT NULL CHECK (action IN ('redrive')),
            reason TEXT NOT NULL CHECK (length(reason) BETWEEN 10 AND 500),
            attempts_before INTEGER NOT NULL CHECK (attempts_before >= 0),
            failure_code_before TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_security_notification_operator_events_notification
            ON security_notification_operator_events(notification_id, created_at);
        CREATE TRIGGER prevent_security_notification_operator_event_update
            BEFORE UPDATE ON security_notification_operator_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_immutable_update();

        CREATE TABLE security_recovery_abuse_windows (
            scope_hash TEXT NOT NULL CHECK (length(scope_hash) = 64),
            window_start BIGINT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            blocked_attempts INTEGER NOT NULL DEFAULT 0
                CHECK (blocked_attempts >= 0),
            updated_at TEXT NOT NULL,
            PRIMARY KEY(scope_hash, window_start)
        );
        CREATE INDEX idx_security_recovery_abuse_window
            ON security_recovery_abuse_windows(window_start);
        """,
    ),
    PostgresMigration(
        version=37,
        name="agent_task_worker_leases",
        sql="""
        ALTER TABLE agent_tasks ADD COLUMN claimed_by TEXT;
        ALTER TABLE agent_tasks ADD COLUMN claimed_at TEXT;
        ALTER TABLE agent_tasks ADD COLUMN lease_expires_at TEXT;
        ALTER TABLE agent_tasks ADD COLUMN heartbeat_at TEXT;
        CREATE INDEX idx_agent_tasks_worker_lease
            ON agent_tasks(status, lease_expires_at);

        CREATE OR REPLACE FUNCTION aibrain_validate_agent_task_event()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE current_status TEXT;
            from_status TEXT;
            to_status TEXT;
        BEGIN
            SELECT status INTO current_status FROM agent_tasks
            WHERE id=NEW.task_id AND user_id=NEW.user_id;
            from_status := NEW.details_json::jsonb ->> 'from_status';
            to_status := NEW.details_json::jsonb ->> 'to_status';
            IF NEW.actor_user_id <> NEW.user_id OR current_status IS NULL
               OR NOT EXISTS (SELECT 1 FROM users WHERE id=NEW.user_id AND deleted_at IS NULL)
               OR NOT (
                    (NEW.event_type='assigned' AND current_status='assigned'
                     AND from_status IS NULL AND to_status='assigned')
                    OR (from_status=current_status AND to_status=NEW.event_type
                        AND ((current_status='assigned' AND NEW.event_type IN
                              ('in_progress','completed','failed','cancelled','expired'))
                          OR (current_status='in_progress' AND NEW.event_type IN
                              ('completed','failed','cancelled','expired','requeued'))))
                    OR (current_status='in_progress' AND NEW.event_type='requeued'
                        AND from_status='in_progress' AND to_status='assigned')
               ) THEN
                RAISE EXCEPTION 'task event transition mismatch' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        """,
    ),
    PostgresMigration(
        version=38,
        name="agent_task_lease_fencing",
        sql="""
        ALTER TABLE agent_tasks ADD COLUMN lease_token TEXT;
        ALTER TABLE agent_tasks ADD COLUMN lease_generation INTEGER NOT NULL DEFAULT 0
            CHECK (lease_generation >= 0);
        CREATE UNIQUE INDEX idx_agent_tasks_live_lease_token
            ON agent_tasks(lease_token) WHERE lease_token IS NOT NULL;
        """,
    ),
    PostgresMigration(
        version=39,
        name="agent_run_execution_fencing",
        sql="""
        ALTER TABLE agent_runs ADD COLUMN executor_id TEXT;
        ALTER TABLE agent_runs ADD COLUMN execution_token TEXT;
        ALTER TABLE agent_runs ADD COLUMN execution_generation INTEGER NOT NULL DEFAULT 0
            CHECK (execution_generation >= 0);
        ALTER TABLE agent_runs ADD COLUMN execution_lease_expires_at TEXT;
        CREATE UNIQUE INDEX idx_agent_runs_live_execution_token
            ON agent_runs(execution_token) WHERE execution_token IS NOT NULL;
        """,
    ),
    PostgresMigration(
        version=40,
        name="authenticated_agent_worker_registry",
        sql="""
        CREATE TABLE agent_workers (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            deployment_id TEXT NOT NULL CHECK (length(deployment_id) BETWEEN 1 AND 128),
            display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
            worker_kind TEXT NOT NULL CHECK (length(worker_kind) BETWEEN 1 AND 64),
            labels_json TEXT NOT NULL CHECK (labels_json::jsonb IS NOT NULL),
            state TEXT NOT NULL CHECK (state IN
                ('starting','healthy','degraded','stopping','stopped','lost')),
            registration_generation INTEGER NOT NULL DEFAULT 1
                CHECK (registration_generation >= 1),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_heartbeat_at TEXT,
            revoked_at TEXT,
            UNIQUE(id, owner_id)
        );
        CREATE INDEX idx_agent_workers_owner_deployment
            ON agent_workers(owner_id, deployment_id, created_at, id);
        CREATE INDEX idx_agent_workers_state_heartbeat
            ON agent_workers(state, last_heartbeat_at);
        CREATE TABLE agent_worker_credentials (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            worker_id TEXT NOT NULL,
            generation INTEGER NOT NULL CHECK (generation >= 1),
            token_hash TEXT NOT NULL UNIQUE CHECK (length(token_hash) = 64),
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            last_used_at TEXT,
            UNIQUE(worker_id, generation),
            FOREIGN KEY(worker_id, owner_id)
                REFERENCES agent_workers(id, owner_id) ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_worker_credentials_live
            ON agent_worker_credentials(worker_id, generation, expires_at)
            WHERE revoked_at IS NULL;
        CREATE TABLE agent_worker_events (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            worker_id TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (event_type IN
                ('registered','credential_rotated','revoked','state_changed')),
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL,
            FOREIGN KEY(worker_id, owner_id)
                REFERENCES agent_workers(id, owner_id) ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_worker_events_owner_worker
            ON agent_worker_events(owner_id, worker_id, created_at, id);
        CREATE FUNCTION aibrain_reject_worker_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.deployment_id IS DISTINCT FROM OLD.deployment_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'worker identity fields are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_worker_identity_update
            BEFORE UPDATE ON agent_workers
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_identity_update();
        CREATE FUNCTION aibrain_validate_worker_event_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agent_workers w JOIN users u ON u.id=w.owner_id
                WHERE w.id=NEW.worker_id AND w.owner_id=NEW.owner_id
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'worker event owner mismatch'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_worker_event_insert
            BEFORE INSERT ON agent_worker_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_worker_event_insert();
        CREATE FUNCTION aibrain_reject_worker_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.owner_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'worker events are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_agent_worker_event_update
            BEFORE UPDATE ON agent_worker_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_event_mutation();
        CREATE TRIGGER prevent_agent_worker_event_delete
            BEFORE DELETE ON agent_worker_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_event_mutation();
        """,
    ),
    PostgresMigration(
        version=41,
        name="worker_heartbeat_sequence_fencing",
        sql="""
        ALTER TABLE agent_workers ADD COLUMN last_heartbeat_sequence
            BIGINT NOT NULL DEFAULT 0 CHECK (last_heartbeat_sequence >= 0);
        """,
    ),
    PostgresMigration(
        version=42,
        name="worker_registry_database_invariants",
        sql="""
        CREATE FUNCTION aibrain_validate_worker_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM users
                           WHERE id=NEW.owner_id AND deleted_at IS NULL) THEN
                RAISE EXCEPTION 'worker owner account is not active'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_worker_insert
            BEFORE INSERT ON agent_workers
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_worker_insert();
        CREATE FUNCTION aibrain_validate_worker_credential_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agent_workers w JOIN users u ON u.id=w.owner_id
                WHERE w.id=NEW.worker_id AND w.owner_id=NEW.owner_id
                  AND w.registration_generation=NEW.generation
                  AND w.revoked_at IS NULL AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'worker credential generation or owner mismatch'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_worker_credential_insert
            BEFORE INSERT ON agent_worker_credentials
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_worker_credential_insert();
        CREATE FUNCTION aibrain_reject_worker_credential_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.worker_id IS DISTINCT FROM OLD.worker_id
               OR NEW.generation IS DISTINCT FROM OLD.generation
               OR NEW.token_hash IS DISTINCT FROM OLD.token_hash
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
               OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NULL) THEN
                RAISE EXCEPTION 'worker credential identity is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_worker_credential_identity_update
            BEFORE UPDATE ON agent_worker_credentials
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_credential_identity_update();
        CREATE FUNCTION aibrain_validate_worker_state_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
                (OLD.state='starting' AND NEW.state IN
                    ('healthy','degraded','stopping','stopped','lost'))
                OR (OLD.state='healthy' AND NEW.state IN
                    ('degraded','stopping','stopped','lost'))
                OR (OLD.state='degraded' AND NEW.state IN
                    ('healthy','stopping','stopped','lost'))
                OR (OLD.state='stopping' AND NEW.state IN ('stopped','lost'))
            ) THEN
                RAISE EXCEPTION 'invalid worker lifecycle transition'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_worker_state_transition
            BEFORE UPDATE OF state ON agent_workers
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_worker_state_transition();
        CREATE FUNCTION aibrain_validate_worker_heartbeat_sequence()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.last_heartbeat_sequence < OLD.last_heartbeat_sequence
               OR (NEW.last_heartbeat_at IS DISTINCT FROM OLD.last_heartbeat_at
                   AND NEW.last_heartbeat_sequence <= OLD.last_heartbeat_sequence) THEN
                RAISE EXCEPTION 'worker heartbeat sequence must increase'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_worker_heartbeat_sequence
            BEFORE UPDATE ON agent_workers
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_worker_heartbeat_sequence();
        """,
    ),
    PostgresMigration(
        version=43,
        name="worker_instance_identity_uniqueness",
        sql="""
        ALTER TABLE agent_workers ADD COLUMN instance_key TEXT NOT NULL DEFAULT '';
        UPDATE agent_workers SET instance_key = id WHERE instance_key = '';
        ALTER TABLE agent_workers ALTER COLUMN instance_key DROP DEFAULT;
        ALTER TABLE agent_workers ADD CONSTRAINT agent_workers_instance_key_check
            CHECK (length(btrim(instance_key)) BETWEEN 1 AND 128);
        CREATE OR REPLACE FUNCTION aibrain_reject_worker_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.deployment_id IS DISTINCT FROM OLD.deployment_id
               OR NEW.instance_key IS DISTINCT FROM OLD.instance_key
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'worker identity fields are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE UNIQUE INDEX idx_agent_workers_active_instance
            ON agent_workers(deployment_id, instance_key)
            WHERE revoked_at IS NULL AND state NOT IN ('stopped','lost');
        """,
    ),
    PostgresMigration(
        version=44,
        name="append_only_worker_heartbeat_evidence",
        sql="""
        CREATE TABLE agent_worker_heartbeat_events (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            worker_id TEXT NOT NULL,
            generation BIGINT NOT NULL CHECK (generation >= 1),
            sequence BIGINT NOT NULL CHECK (sequence >= 1),
            received_at TEXT NOT NULL,
            UNIQUE(worker_id, generation, sequence),
            FOREIGN KEY(worker_id, owner_id)
                REFERENCES agent_workers(id, owner_id) ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_worker_heartbeats_owner_worker
            ON agent_worker_heartbeat_events(owner_id, worker_id, received_at, id);
        CREATE FUNCTION aibrain_validate_worker_heartbeat_event_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM agent_workers w JOIN users u ON u.id=w.owner_id
                WHERE w.id=NEW.worker_id AND w.owner_id=NEW.owner_id
                  AND w.registration_generation=NEW.generation
                  AND w.last_heartbeat_sequence=NEW.sequence
                  AND w.revoked_at IS NULL
                  AND w.state NOT IN ('stopped','lost')
                  AND u.deleted_at IS NULL
            ) THEN
                RAISE EXCEPTION 'worker heartbeat audit binding mismatch'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_agent_worker_heartbeat_event_insert
            BEFORE INSERT ON agent_worker_heartbeat_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_worker_heartbeat_event_insert();
        CREATE FUNCTION aibrain_reject_worker_heartbeat_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.owner_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'worker heartbeat events are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_agent_worker_heartbeat_event_update
            BEFORE UPDATE ON agent_worker_heartbeat_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_heartbeat_event_mutation();
        CREATE TRIGGER prevent_agent_worker_heartbeat_event_delete
            BEFORE DELETE ON agent_worker_heartbeat_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_heartbeat_event_mutation();
        """,
    ),
    PostgresMigration(
        version=45,
        name="worker_liveness_configuration",
        sql="""
        ALTER TABLE agent_workers ADD COLUMN heartbeat_interval_seconds
            INTEGER NOT NULL DEFAULT 30
            CHECK (heartbeat_interval_seconds BETWEEN 1 AND 3600);
        ALTER TABLE agent_workers ADD COLUMN degraded_after_seconds
            INTEGER NOT NULL DEFAULT 90
            CHECK (degraded_after_seconds >= 1);
        ALTER TABLE agent_workers ADD COLUMN lost_after_seconds
            INTEGER NOT NULL DEFAULT 300
            CHECK (lost_after_seconds >= 1);
        ALTER TABLE agent_workers ADD CONSTRAINT agent_workers_liveness_order_check
            CHECK (
                degraded_after_seconds >= heartbeat_interval_seconds
                AND lost_after_seconds > degraded_after_seconds
            );
        """,
    ),
    PostgresMigration(
        version=46,
        name="durable_supervisor_lease_and_fencing",
        sql="""
        CREATE TABLE agent_supervisor_leases (
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            deployment_id TEXT NOT NULL CHECK (length(deployment_id) BETWEEN 1 AND 128),
            supervisor_id TEXT NOT NULL CHECK (length(supervisor_id) BETWEEN 1 AND 128),
            generation INTEGER NOT NULL DEFAULT 1 CHECK (generation >= 1),
            fencing_token TEXT NOT NULL UNIQUE CHECK (length(fencing_token) >= 32),
            expires_at TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            renewed_at TEXT NOT NULL,
            released_at TEXT,
            PRIMARY KEY(owner_id, deployment_id)
        );
        CREATE INDEX idx_agent_supervisor_leases_expiry
            ON agent_supervisor_leases(owner_id, deployment_id, expires_at);
        CREATE TABLE agent_supervisor_lease_events (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            deployment_id TEXT NOT NULL,
            supervisor_id TEXT NOT NULL,
            generation INTEGER NOT NULL CHECK (generation >= 1),
            fencing_token TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (event_type IN
                ('acquired','renewed','taken_over','released','rejected')),
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL,
            FOREIGN KEY(owner_id, deployment_id)
                REFERENCES agent_supervisor_leases(owner_id, deployment_id)
                ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_supervisor_lease_events_owner_scope
            ON agent_supervisor_lease_events(owner_id, deployment_id, created_at, id);
        CREATE FUNCTION aibrain_reject_supervisor_lease_identity_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.deployment_id IS DISTINCT FROM OLD.deployment_id THEN
                RAISE EXCEPTION 'supervisor lease scope is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_supervisor_lease_identity_update
            BEFORE UPDATE ON agent_supervisor_leases
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_supervisor_lease_identity_update();
        CREATE FUNCTION aibrain_reject_supervisor_lease_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.owner_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'supervisor lease events are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_agent_supervisor_lease_event_update
            BEFORE UPDATE ON agent_supervisor_lease_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_supervisor_lease_event_mutation();
        CREATE TRIGGER prevent_agent_supervisor_lease_event_delete
            BEFORE DELETE ON agent_supervisor_lease_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_supervisor_lease_event_mutation();
        """,
    ),
    PostgresMigration(
        version=47,
        name="safe_worker_reconciliation_evidence",
        sql="""
        CREATE TABLE agent_worker_reconciliation_events (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            worker_id TEXT NOT NULL,
            deployment_id TEXT NOT NULL,
            supervisor_generation INTEGER NOT NULL CHECK (supervisor_generation >= 1),
            supervisor_fencing_token TEXT NOT NULL,
            task_id TEXT,
            run_id TEXT,
            outcome TEXT NOT NULL CHECK (outcome IN
                ('requeued','outcome_unknown','already_reconciled','no_action')),
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL,
            FOREIGN KEY(owner_id, worker_id)
                REFERENCES agent_workers(owner_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_worker_reconciliation_owner_worker
            ON agent_worker_reconciliation_events(owner_id, worker_id, created_at, id);
        CREATE FUNCTION aibrain_reject_worker_reconciliation_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.owner_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'worker reconciliation events are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_agent_worker_reconciliation_update
            BEFORE UPDATE ON agent_worker_reconciliation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_reconciliation_mutation();
        CREATE TRIGGER prevent_agent_worker_reconciliation_delete
            BEFORE DELETE ON agent_worker_reconciliation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_worker_reconciliation_mutation();
        """,
    ),
    PostgresMigration(
        version=48,
        name="m19_multi_agent_coordination",
        sql="""
        CREATE TABLE agent_coordination_plans (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_json TEXT NOT NULL CHECK (request_json::jsonb IS NOT NULL),
            status TEXT NOT NULL CHECK (status IN
                ('proposed','running','completed','failed','cancelled','conflicted')),
            result_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
            ,UNIQUE(id, owner_id)
        );
        CREATE INDEX idx_agent_coordination_plans_owner
            ON agent_coordination_plans(owner_id, created_at, id);
        CREATE TABLE agent_coordination_subtasks (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plan_id TEXT NOT NULL,
            agent_id TEXT,
            role_id TEXT NOT NULL,
            title TEXT NOT NULL,
            goal TEXT NOT NULL,
            ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
            dependencies_json TEXT NOT NULL CHECK (dependencies_json::jsonb IS NOT NULL),
            status TEXT NOT NULL CHECK (status IN
                ('pending','delegated','running','completed','failed','cancelled')),
            result_json TEXT,
            task_id TEXT,
            attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
            max_attempts INTEGER NOT NULL DEFAULT 2 CHECK (max_attempts BETWEEN 1 AND 5),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(owner_id, plan_id)
                REFERENCES agent_coordination_plans(owner_id, id) ON DELETE CASCADE,
            UNIQUE(plan_id, ordinal)
        );
        CREATE INDEX idx_agent_coordination_subtasks_plan
            ON agent_coordination_subtasks(plan_id, ordinal);
        CREATE TABLE agent_coordination_events (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plan_id TEXT NOT NULL,
            subtask_id TEXT,
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL,
            FOREIGN KEY(owner_id, plan_id)
                REFERENCES agent_coordination_plans(owner_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_agent_coordination_events_plan
            ON agent_coordination_events(owner_id, plan_id, created_at, id);
        CREATE FUNCTION aibrain_reject_coordination_plan_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'coordination plan identity is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_agent_coordination_plan_mutation
            BEFORE UPDATE ON agent_coordination_plans
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_coordination_plan_mutation();
        CREATE FUNCTION aibrain_reject_coordination_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.owner_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'coordination events are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_agent_coordination_event_update
            BEFORE UPDATE ON agent_coordination_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_coordination_event_mutation();
        CREATE TRIGGER prevent_agent_coordination_event_delete
            BEFORE DELETE ON agent_coordination_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_coordination_event_mutation();
        """,
    ),
    PostgresMigration(
        version=49,
        name="m20_memory_intelligence_and_sync",
        sql="""
        ALTER TABLE memory_items ADD COLUMN provenance_json TEXT;
        ALTER TABLE memory_items ADD COLUMN fact_status TEXT NOT NULL DEFAULT 'confirmed'
            CHECK (fact_status IN ('confirmed','inferred','candidate','contradicted'));
        ALTER TABLE memory_items ADD COLUMN importance REAL NOT NULL DEFAULT 0.5
            CHECK (importance BETWEEN 0.0 AND 1.0);
        ALTER TABLE memory_items ADD COLUMN version INTEGER NOT NULL DEFAULT 1
            CHECK (version >= 1);
        ALTER TABLE memory_items ADD COLUMN stable_identity TEXT;
        CREATE UNIQUE INDEX idx_memory_items_stable_identity
            ON memory_items(user_id, stable_identity)
            WHERE stable_identity IS NOT NULL;
        CREATE TABLE memory_candidates (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            candidate_type TEXT NOT NULL CHECK (candidate_type IN
                ('preference','goal','context','project')),
            key TEXT NOT NULL CHECK (length(key) BETWEEN 1 AND 200),
            value_json TEXT NOT NULL CHECK (value_json::jsonb IS NOT NULL),
            source TEXT NOT NULL,
            confidence REAL NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
            importance REAL NOT NULL CHECK (importance BETWEEN 0.0 AND 1.0),
            provenance_json TEXT NOT NULL CHECK (provenance_json::jsonb IS NOT NULL),
            status TEXT NOT NULL CHECK (status IN
                ('pending','approved','rejected','superseded')),
            duplicate_of TEXT,
            contradiction_of TEXT,
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            FOREIGN KEY(duplicate_of) REFERENCES memory_items(id),
            FOREIGN KEY(contradiction_of) REFERENCES memory_items(id)
        );
        CREATE INDEX idx_memory_candidates_owner_status
            ON memory_candidates(user_id, status, created_at);
        CREATE TABLE memory_change_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            memory_id TEXT,
            stable_identity TEXT,
            device_id TEXT,
            operation TEXT NOT NULL CHECK (operation IN
                ('created','updated','deleted','approved','rejected','synchronized')),
            version INTEGER NOT NULL CHECK (version >= 1),
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_memory_change_events_owner
            ON memory_change_events(user_id, created_at, id);
        CREATE FUNCTION aibrain_reject_memory_change_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.user_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'memory change events are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_memory_change_event_update
            BEFORE UPDATE ON memory_change_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_memory_change_mutation();
        CREATE TRIGGER prevent_memory_change_event_delete
            BEFORE DELETE ON memory_change_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_memory_change_mutation();
        CREATE TABLE memory_sync_changes (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            device_id TEXT NOT NULL,
            stable_identity TEXT NOT NULL,
            base_version INTEGER NOT NULL CHECK (base_version >= 0),
            version INTEGER NOT NULL CHECK (version >= 1),
            operation TEXT NOT NULL CHECK (operation IN ('upsert','delete')),
            payload_json TEXT NOT NULL CHECK (payload_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL,
            reconciled_at TEXT,
            UNIQUE(user_id, device_id, stable_identity, base_version)
        );
        CREATE INDEX idx_memory_sync_changes_owner
            ON memory_sync_changes(user_id, stable_identity, version);
        """,
    ),
    PostgresMigration(
        version=50,
        name="m26_workflow_core_and_execution_leases",
        sql="""
        CREATE TABLE automation_workflows (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
            description TEXT NOT NULL DEFAULT '',
            trigger_type TEXT NOT NULL CHECK (trigger_type IN ('interval','once')),
            trigger_json TEXT NOT NULL CHECK (trigger_json::jsonb IS NOT NULL),
            steps_json TEXT NOT NULL CHECK (steps_json::jsonb IS NOT NULL),
            status TEXT NOT NULL CHECK (status IN ('draft','active','paused','archived')),
            next_run_at TEXT,
            last_run_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id,id)
        );
        CREATE INDEX idx_automation_workflows_due
            ON automation_workflows(status,next_run_at);
        CREATE INDEX idx_automation_workflows_owner
            ON automation_workflows(user_id,created_at,id);

        CREATE TABLE automation_runs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            workflow_id TEXT NOT NULL,
            scheduled_for TEXT NOT NULL,
            steps_snapshot_json TEXT NOT NULL
                CHECK (steps_snapshot_json::jsonb IS NOT NULL),
            status TEXT NOT NULL CHECK (status IN
                ('pending_review','accepted','rejected','cancelled')),
            review_reason TEXT,
            created_at TEXT NOT NULL,
            reviewed_at TEXT,
            FOREIGN KEY(user_id,workflow_id)
                REFERENCES automation_workflows(user_id,id) ON DELETE CASCADE,
            UNIQUE(user_id,id),
            UNIQUE(workflow_id,scheduled_for)
        );
        CREATE INDEX idx_automation_runs_owner
            ON automation_runs(user_id,status,created_at,id);

        CREATE TABLE automation_events (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            workflow_id TEXT NOT NULL,
            run_id TEXT,
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL CHECK (details_json::jsonb IS NOT NULL),
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id,workflow_id)
                REFERENCES automation_workflows(user_id,id) ON DELETE CASCADE,
            FOREIGN KEY(run_id) REFERENCES automation_runs(id) ON DELETE CASCADE
        );
        CREATE INDEX idx_automation_events_owner
            ON automation_events(user_id,workflow_id,created_at,id);

        CREATE FUNCTION aibrain_validate_automation_workflow_immutable_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.name IS DISTINCT FROM OLD.name
               OR NEW.description IS DISTINCT FROM OLD.description
               OR NEW.trigger_type IS DISTINCT FROM OLD.trigger_type
               OR NEW.trigger_json IS DISTINCT FROM OLD.trigger_json
               OR NEW.steps_json IS DISTINCT FROM OLD.steps_json
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'automation workflow definition is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_automation_workflow_definition_mutation
            BEFORE UPDATE ON automation_workflows
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_automation_workflow_immutable_fields();

        CREATE FUNCTION aibrain_validate_automation_run_immutable_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.workflow_id IS DISTINCT FROM OLD.workflow_id
               OR NEW.scheduled_for IS DISTINCT FROM OLD.scheduled_for
               OR NEW.steps_snapshot_json IS DISTINCT FROM OLD.steps_snapshot_json
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'automation run snapshot is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_automation_run_snapshot_mutation
            BEFORE UPDATE ON automation_runs
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_automation_run_immutable_fields();

        CREATE FUNCTION aibrain_reject_automation_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM users u
                           WHERE u.id=OLD.user_id AND u.deleted_at IS NULL) THEN
                    RAISE EXCEPTION 'automation events may only be erased with account deletion'
                        USING ERRCODE='23514';
                END IF;
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'automation events are immutable'
                USING ERRCODE='23514';
        END;
        $$;
        CREATE TRIGGER prevent_automation_event_update
            BEFORE UPDATE ON automation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_event_mutation();
        CREATE TRIGGER prevent_automation_event_delete
            BEFORE DELETE ON automation_events
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_event_mutation();

        CREATE TABLE automation_workflow_graphs (
            workflow_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            graph_json TEXT NOT NULL CHECK (graph_json::jsonb IS NOT NULL),
            graph_digest TEXT NOT NULL CHECK (length(graph_digest)=64),
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id,workflow_id)
                REFERENCES automation_workflows(user_id,id) ON DELETE CASCADE
        );
        CREATE FUNCTION aibrain_reject_automation_graph_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM users u
                           WHERE u.id=OLD.user_id AND u.deleted_at IS NULL) THEN
                    RAISE EXCEPTION 'automation graphs may only be erased with account deletion'
                        USING ERRCODE='23514';
                END IF;
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'automation action graphs are immutable'
                USING ERRCODE='23514';
        END;
        $$;
        CREATE TRIGGER prevent_automation_graph_update
            BEFORE UPDATE ON automation_workflow_graphs
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_graph_mutation();
        CREATE TRIGGER prevent_automation_graph_delete
            BEFORE DELETE ON automation_workflow_graphs
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_graph_mutation();

        CREATE TABLE automation_run_steps (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            tool_id TEXT NOT NULL,
            arguments_json TEXT NOT NULL CHECK (arguments_json::jsonb IS NOT NULL),
            dependencies_json TEXT NOT NULL CHECK (dependencies_json::jsonb IS NOT NULL),
            idempotency_key TEXT NOT NULL UNIQUE,
            timeout_seconds INTEGER NOT NULL CHECK (timeout_seconds BETWEEN 1 AND 3600),
            deadline_at TEXT,
            compensation_json TEXT
                CHECK (compensation_json IS NULL OR compensation_json::jsonb IS NOT NULL),
            status TEXT NOT NULL CHECK (status IN
                ('awaiting_authorization','ready','running','outcome_unknown',
                 'completed','failed','cancelled','blocked')),
            tool_request_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(user_id,run_id)
                REFERENCES automation_runs(user_id,id) ON DELETE CASCADE,
            UNIQUE(run_id,node_id)
        );
        CREATE INDEX idx_automation_run_steps_owner_run
            ON automation_run_steps(user_id,run_id,created_at);

        CREATE FUNCTION aibrain_validate_automation_run_step_definition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.run_id IS DISTINCT FROM OLD.run_id
               OR NEW.node_id IS DISTINCT FROM OLD.node_id
               OR NEW.tool_id IS DISTINCT FROM OLD.tool_id
               OR NEW.arguments_json IS DISTINCT FROM OLD.arguments_json
               OR NEW.dependencies_json IS DISTINCT FROM OLD.dependencies_json
               OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
               OR NEW.timeout_seconds IS DISTINCT FROM OLD.timeout_seconds
               OR NEW.deadline_at IS DISTINCT FROM OLD.deadline_at
               OR NEW.compensation_json IS DISTINCT FROM OLD.compensation_json
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'automation run step definitions are immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_automation_run_step_definition_mutation
            BEFORE UPDATE ON automation_run_steps
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_automation_run_step_definition();
        CREATE FUNCTION aibrain_reject_automation_run_step_delete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.user_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'automation run steps may only be erased with account deletion'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_automation_run_step_delete
            BEFORE DELETE ON automation_run_steps
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_run_step_delete();

        CREATE TABLE automation_step_execution_leases (
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            worker_id TEXT,
            fencing_token BIGINT NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
            lease_until TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(user_id,run_id,node_id),
            FOREIGN KEY(run_id,node_id)
                REFERENCES automation_run_steps(run_id,node_id) ON DELETE CASCADE,
            CHECK ((worker_id IS NULL AND lease_until IS NULL)
                OR (worker_id IS NOT NULL AND lease_until IS NOT NULL))
        );
        CREATE INDEX idx_automation_step_leases_expiry
            ON automation_step_execution_leases(lease_until);
        CREATE FUNCTION aibrain_validate_automation_step_lease_owner()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM automation_run_steps s
                WHERE s.user_id=NEW.user_id AND s.run_id=NEW.run_id
                  AND s.node_id=NEW.node_id
            ) THEN
                RAISE EXCEPTION 'automation step lease owner does not match step owner'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_automation_step_lease_owner
            BEFORE INSERT ON automation_step_execution_leases
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_automation_step_lease_owner();
        CREATE FUNCTION aibrain_reject_automation_step_lease_identity_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.run_id IS DISTINCT FROM OLD.run_id
               OR NEW.node_id IS DISTINCT FROM OLD.node_id THEN
                RAISE EXCEPTION 'automation execution lease identity is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER prevent_automation_step_lease_identity_mutation
            BEFORE UPDATE ON automation_step_execution_leases
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_step_lease_identity_mutation();
        """,
    ),
    PostgresMigration(
        version=51,
        name="m26_workflow_execution_attempt_recovery",
        sql="""
        CREATE TABLE automation_execution_attempts (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            tool_request_id TEXT NOT NULL,
            worker_id TEXT NOT NULL,
            fencing_token INTEGER NOT NULL CHECK (fencing_token >= 1),
            status TEXT NOT NULL CHECK (status IN
                ('running','completed','failed','outcome_unknown','cancelled')),
            idempotency_key TEXT NOT NULL,
            claimed_at TEXT NOT NULL,
            finished_at TEXT,
            error_code TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(run_id,node_id,worker_id,fencing_token),
            UNIQUE(tool_request_id),
            FOREIGN KEY(user_id,run_id) REFERENCES automation_runs(user_id,id) ON DELETE CASCADE,
            FOREIGN KEY(run_id,node_id) REFERENCES automation_run_steps(run_id,node_id) ON DELETE CASCADE,
            CHECK (
                (status IN ('completed','failed','outcome_unknown','cancelled')
                    AND finished_at IS NOT NULL)
                OR (status='running' AND finished_at IS NULL)
            )
        );
        CREATE INDEX idx_automation_execution_attempt_status
            ON automation_execution_attempts(status, claimed_at);
        CREATE INDEX idx_automation_execution_attempt_owner_run
            ON automation_execution_attempts(user_id, run_id, claimed_at);
        CREATE FUNCTION aibrain_validate_automation_execution_attempt()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM automation_run_steps s
                JOIN automation_step_execution_leases l
                  ON l.user_id=s.user_id AND l.run_id=s.run_id AND l.node_id=s.node_id
                JOIN tool_requests r ON r.id=NEW.tool_request_id AND r.user_id=s.user_id
                WHERE s.user_id=NEW.user_id AND s.run_id=NEW.run_id
                  AND s.node_id=NEW.node_id
                  AND l.worker_id=NEW.worker_id
                  AND l.fencing_token=NEW.fencing_token
                  AND l.lease_until IS NOT NULL
                  AND s.tool_request_id=NEW.tool_request_id
                  AND r.status IN ('approved','executing','completed','failed','outcome_unknown')
            ) THEN
                RAISE EXCEPTION 'workflow execution attempt violates lease or authorization'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER validate_automation_execution_attempt
            BEFORE INSERT ON automation_execution_attempts
            FOR EACH ROW EXECUTE FUNCTION aibrain_validate_automation_execution_attempt();
        CREATE FUNCTION aibrain_reject_automation_execution_attempt_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users u
                       WHERE u.id=OLD.user_id AND u.deleted_at IS NULL) THEN
                RAISE EXCEPTION 'workflow execution attempt identity is immutable'
                    USING ERRCODE='23514';
            END IF;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER prevent_automation_execution_attempt_update
            BEFORE UPDATE OF id,user_id,run_id,node_id,tool_request_id,worker_id,
                fencing_token,idempotency_key,claimed_at
            ON automation_execution_attempts
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_execution_attempt_mutation();
        CREATE TRIGGER prevent_automation_execution_attempt_delete
            BEFORE DELETE ON automation_execution_attempts
            FOR EACH ROW EXECUTE FUNCTION aibrain_reject_automation_execution_attempt_mutation();
        """,
    ),

)


def _validate_migrations(migrations: tuple[PostgresMigration, ...]) -> None:
    versions = [migration.version for migration in migrations]
    if versions != sorted(set(versions)) or any(version < 1 for version in versions):
        raise ValueError("PostgreSQL migration versions must be unique and increasing")
    for migration in migrations:
        if not migration.name.strip() or not migration.sql.strip():
            raise ValueError("PostgreSQL migrations require a name and SQL")


class PostgresMigrationRunner:
    """Apply ordered PostgreSQL migrations under a session advisory lock."""

    def __init__(self, database_url: str, *, connect: Any = None) -> None:
        if not isinstance(database_url, str) or not database_url.startswith(
            ("postgresql://", "postgres://")
        ):
            raise ValueError("PostgreSQL migration runner requires a PostgreSQL URL")
        self.database_url = database_url
        self._connect = connect

    def _connection_factory(self):
        if self._connect is not None:
            return self._connect
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL support requires the optional 'postgres' dependency"
            ) from exc
        return psycopg.connect

    def migrate(
        self,
        migrations: tuple[PostgresMigration, ...] = MIGRATIONS,
    ) -> int:
        _validate_migrations(migrations)
        connection = self._connection_factory()(self.database_url)
        locked = False
        try:
            connection.execute(
                "SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,)
            )
            connection.commit()
            locked = True
            with connection.transaction():
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        name TEXT NOT NULL,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
            applied = {
                int(row[0])
                for row in connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
            }
            # End the read transaction before applying migrations so each
            # migration's transaction context is a top-level commit boundary.
            connection.commit()
            known = {migration.version for migration in migrations}
            unknown = applied - known
            if unknown:
                raise RuntimeError(
                    "Database contains PostgreSQL migration versions unknown "
                    f"to this application: {sorted(unknown)}"
                )
            for migration in migrations:
                if migration.version in applied:
                    continue
                with connection.transaction():
                    for statement in _split_sql_statements(migration.sql):
                        connection.execute(statement)
                    connection.execute(
                        "INSERT INTO schema_migrations(version, name) VALUES (%s, %s)",
                        (migration.version, migration.name),
                    )
            row = connection.execute(
                "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
            ).fetchone()
            return int(row[0])
        finally:
            if locked:
                try:
                    connection.execute(
                        "SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,)
                    )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
            connection.close()
