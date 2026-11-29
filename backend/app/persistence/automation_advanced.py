from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.persistence.contracts import DatabaseProtocol
from backend.app.persistence.validation import validate_personal_payload

_TOOL_ID = re.compile(r"^[a-z][a-z0-9_.:-]{1,95}$")
_NODE_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_SOURCES = {"device", "calendar", "memory", "integration", "internal"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def validate_action_graph(graph: dict[str, Any]) -> dict[str, Any]:
    """Validate a bounded DAG. Nodes describe tool requests; they are not code."""
    if not isinstance(graph, dict) or set(graph) != {"version", "nodes"}:
        raise ValueError("Action graph must contain only version and nodes")
    if graph["version"] != 1 or not isinstance(graph["nodes"], list):
        raise ValueError("Unsupported action graph version")
    if not 1 <= len(graph["nodes"]) <= 20:
        raise ValueError("Action graph must contain 1 to 20 nodes")
    nodes: dict[str, dict[str, Any]] = {}
    normalized = []
    for raw in graph["nodes"]:
        if not isinstance(raw, dict):
            raise ValueError("Each action node must be an object")
        allowed = {"id", "tool_id", "arguments", "depends_on", "timeout_seconds",
                   "deadline_at", "compensation"}
        if set(raw) - allowed or not {"id", "tool_id", "arguments"} <= set(raw):
            raise ValueError("Action node contains missing or unsupported fields")
        node_id, tool_id, arguments = raw["id"], raw["tool_id"], raw["arguments"]
        if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id) or node_id in nodes:
            raise ValueError("Action node IDs must be unique bounded identifiers")
        if not isinstance(tool_id, str) or not _TOOL_ID.fullmatch(tool_id):
            raise ValueError("Tool ID is invalid")
        if not isinstance(arguments, dict) or len(_json(arguments).encode("utf-8")) > 16384:
            raise ValueError("Tool arguments must be a bounded JSON object")
        timeout = raw.get("timeout_seconds", 300)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise ValueError("Step timeout must be between 1 and 3600 seconds")
        deps = raw.get("depends_on", [])
        if not isinstance(deps, list) or len(deps) > 19 or any(
            not isinstance(dep, str) or not _NODE_ID.fullmatch(dep) for dep in deps
        ) or len(deps) != len(set(deps)):
            raise ValueError("Step dependencies are invalid")
        deadline = raw.get("deadline_at")
        if deadline is not None:
            try:
                parsed = datetime.fromisoformat(deadline)
                if parsed.tzinfo is None:
                    raise ValueError
                deadline = parsed.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError):
                raise ValueError("Step deadline must be a timezone-aware ISO timestamp") from None
        compensation = raw.get("compensation")
        if compensation is not None:
            if not isinstance(compensation, dict) or set(compensation) != {"tool_id", "arguments"}:
                raise ValueError("Compensation must be a typed tool request descriptor")
            if not isinstance(compensation["tool_id"], str) or not _TOOL_ID.fullmatch(compensation["tool_id"]):
                raise ValueError("Compensation tool ID is invalid")
            if not isinstance(compensation["arguments"], dict) or len(_json(compensation["arguments"]).encode("utf-8")) > 16384:
                raise ValueError("Compensation arguments are invalid")
        item = {"id": node_id, "tool_id": tool_id, "arguments": arguments,
                "depends_on": deps, "timeout_seconds": timeout,
                "deadline_at": deadline, "compensation": compensation}
        nodes[node_id] = item
        normalized.append(item)
    for item in normalized:
        if item["id"] in item["depends_on"] or any(dep not in nodes for dep in item["depends_on"]):
            raise ValueError("Action graph contains an invalid dependency")
    # Kahn topological traversal rejects cycles before persistence.
    remaining = {key: set(value["depends_on"]) for key, value in nodes.items()}
    ready = [key for key, deps in remaining.items() if not deps]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for key, deps in remaining.items():
            if current in deps:
                deps.remove(current)
                if not deps:
                    ready.append(key)
    if visited != len(nodes):
        raise ValueError("Action graph must be acyclic")
    return {"version": 1, "nodes": normalized}


class AdvancedAutomationRepository:
    """M26B-E persistence. This layer never dispatches a tool or trusts a trigger payload."""

    def __init__(self, database: DatabaseProtocol, automations, *, trigger_event_verifier=None) -> None:
        self.database = database
        self.automations = automations
        self.trigger_event_verifier = trigger_event_verifier

    def _event(self, owner_id: str, workflow_id: str, event_type: str,
               details: dict[str, Any], run_id: str | None = None) -> None:
        self.database.connect().execute(
            """INSERT INTO automation_events
               (id,user_id,workflow_id,run_id,event_type,details_json,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), owner_id, workflow_id, run_id, event_type, _json(details), _now()),
        )

    def create_graph_workflow(self, owner_id: str, *, name: str, description: str,
                              trigger_type: str, trigger: dict,
                              graph: dict[str, Any]) -> dict:
        normalized = validate_action_graph(graph)
        workflow = self.automations.create(
            owner_id, name=name, description=description, trigger_type=trigger_type,
            trigger=trigger, steps=[f"{n['id']}: {n['tool_id']}" for n in normalized["nodes"]],
        )
        try:
            with self.database.transaction(immediate=True):
                self.database.connect().execute(
                    """INSERT INTO automation_workflow_graphs
                       (workflow_id,user_id,graph_json,graph_digest,created_at)
                       VALUES (?,?,?,?,?)""",
                    (workflow["id"], owner_id, _json(normalized),
                     hashlib.sha256(_json(normalized).encode()).hexdigest(), _now()),
                )
                self._event(owner_id, workflow["id"], "workflow.graph_created",
                            {"node_count": len(normalized["nodes"])})
        except BaseException:
            # The workflow remains a harmless draft without executable graph data.
            raise
        return self.get_graph(owner_id, workflow["id"])

    def get_graph(self, owner_id: str, workflow_id: str) -> dict:
        workflow = self.automations.get(owner_id, workflow_id)
        row = self.database.connect().execute(
            "SELECT graph_json,graph_digest,created_at FROM automation_workflow_graphs WHERE workflow_id=? AND user_id=?",
            (workflow_id, owner_id),
        ).fetchone()
        if row is None:
            raise LookupError("Typed action graph not found")
        graph = json.loads(row["graph_json"])
        digest = hashlib.sha256(_json(graph).encode()).hexdigest()
        if digest != row["graph_digest"]:
            raise RuntimeError("Stored action graph integrity check failed")
        return {"workflow": workflow, "graph": graph, "graph_digest": digest,
                "graph_created_at": row["created_at"]}

    def prepare_run(self, owner_id: str, run_id: str) -> dict:
        """Materialize immutable step intents after review; never dispatches them."""
        with self.database.transaction(immediate=True):
            run = self.database.connect().execute(
                "SELECT * FROM automation_runs WHERE id=? AND user_id=?",
                (run_id, owner_id),
            ).fetchone()
            if run is None:
                raise LookupError("Automation run not found")
            if run["status"] != "accepted":
                raise PermissionError("Owner review must be accepted before preparation")
            graph_row = self.database.connect().execute(
                """SELECT g.graph_json,g.graph_digest FROM automation_workflow_graphs g
                   WHERE g.workflow_id=? AND g.user_id=?""",
                (run["workflow_id"], owner_id),
            ).fetchone()
            if graph_row is None:
                raise LookupError("Typed action graph not found")
            graph = json.loads(graph_row["graph_json"])
            if hashlib.sha256(_json(graph).encode()).hexdigest() != graph_row["graph_digest"]:
                raise RuntimeError("Stored action graph integrity check failed")
            existing = self.database.connect().execute(
                "SELECT COUNT(*) AS count FROM automation_run_steps WHERE run_id=? AND user_id=?",
                (run_id, owner_id),
            ).fetchone()["count"]
            if existing:
                return self.get_run_steps(owner_id, run_id)
            now = _now()
            for node in graph["nodes"]:
                key = hashlib.sha256(f"{owner_id}:{run_id}:{node['id']}".encode()).hexdigest()
                deadline_expired = (
                    node["deadline_at"] is not None
                    and datetime.fromisoformat(node["deadline_at"]) <= datetime.now(timezone.utc)
                )
                step_status = "blocked" if deadline_expired else "awaiting_authorization"
                self.database.connect().execute(
                    """INSERT INTO automation_run_steps
                       (id,user_id,run_id,node_id,tool_id,arguments_json,dependencies_json,
                        idempotency_key,timeout_seconds,deadline_at,compensation_json,
                        status,tool_request_id,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?)""",
                    (str(uuid.uuid4()), owner_id, run_id, node["id"], node["tool_id"],
                     _json(node["arguments"]), _json(node["depends_on"]), key,
                     node["timeout_seconds"], node["deadline_at"],
                     _json(node["compensation"]) if node["compensation"] is not None else None,
                     step_status, now, now),
                )
            self._event(owner_id, run["workflow_id"], "run.execution_prepared",
                        {"step_count": len(graph["nodes"]),
                         "dispatch_enabled": False, "authorization_per_step": True}, run_id)
        return self.get_run_steps(owner_id, run_id)

    def get_run_steps(self, owner_id: str, run_id: str) -> dict:
        run = self.database.connect().execute(
            "SELECT id,workflow_id,status FROM automation_runs WHERE id=? AND user_id=?",
            (run_id, owner_id),
        ).fetchone()
        if run is None:
            raise LookupError("Automation run not found")
        rows = self.database.connect().execute(
            """SELECT node_id,tool_id,arguments_json,dependencies_json,idempotency_key,
                      timeout_seconds,deadline_at,compensation_json,status,tool_request_id
               FROM automation_run_steps WHERE run_id=? AND user_id=? ORDER BY rowid""",
            (run_id, owner_id),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            for key in ("arguments_json", "dependencies_json", "compensation_json"):
                value = item.pop(key)
                item[key.removesuffix("_json")] = json.loads(value) if value else None
            items.append(item)
        return {"run_id": run_id, "run_status": run["status"], "dispatch_enabled": False,
                "items": items}


    def bind_step_tool_request(self, owner_id: str, run_id: str, node_id: str,
                               tool_request_id: str) -> dict:
        """Bind one gateway-created request to an immutable workflow step intent."""
        if not isinstance(tool_request_id, str) or not tool_request_id:
            raise ValueError("Tool request ID is invalid")
        with self.database.transaction(immediate=True):
            row = self.database.connect().execute(
                """SELECT status,tool_request_id FROM automation_run_steps
                   WHERE user_id=? AND run_id=? AND node_id=?""",
                (owner_id, run_id, node_id),
            ).fetchone()
            if row is None:
                raise LookupError("Automation step not found")
            if row["status"] not in {"awaiting_authorization", "ready"}:
                raise PermissionError("Step is not eligible for authorization binding")
            if row["tool_request_id"] is not None:
                if row["tool_request_id"] == tool_request_id:
                    return self.get_run_steps(owner_id, run_id)
                raise PermissionError("Step already has a bound tool request")
            self.database.connect().execute(
                """UPDATE automation_run_steps
                   SET tool_request_id=?,status='awaiting_authorization',updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=?
                     AND status IN ('awaiting_authorization','ready')
                     AND tool_request_id IS NULL""",
                (tool_request_id, _now(), owner_id, run_id, node_id),
            )
            run = self.database.connect().execute(
                "SELECT workflow_id FROM automation_runs WHERE id=? AND user_id=?",
                (run_id, owner_id),
            ).fetchone()
            if run is None:
                raise LookupError("Automation run not found")
            self._event(owner_id, run["workflow_id"], "step.tool_request_bound",
                        {"node_id": node_id, "tool_request_id": tool_request_id}, run_id)
        return self.get_run_steps(owner_id, run_id)

    def refresh_run_progress(self, owner_id: str, run_id: str, tool_requests) -> dict:
        """Project authoritative gateway outcomes onto workflow steps.

        This is reconciliation only: it never dispatches, retries, or resolves
        an unknown provider outcome. Dependencies advance only on completed.
        """
        with self.database.transaction(immediate=True):
            run_sql = "SELECT workflow_id,status FROM automation_runs WHERE id=? AND user_id=?"
            if getattr(self.database, "dialect", "sqlite") == "postgresql":
                run_sql += " FOR UPDATE"
            run = self.database.connect().execute(
                run_sql, (run_id, owner_id),
            ).fetchone()
            if run is None:
                raise LookupError("Automation run not found")
            if run["status"] != "accepted":
                return self.get_run_steps(owner_id, run_id)
            rows = self.database.connect().execute(
                """SELECT node_id,dependencies_json,deadline_at,status,tool_request_id
                   FROM automation_run_steps WHERE run_id=? AND user_id=? ORDER BY rowid""",
                (run_id, owner_id),
            ).fetchall()
            states = {row["node_id"]: row["status"] for row in rows}
            now = _now()
            changed = []
            # First import only definitive/uncertain states from the normal gateway.
            for row in rows:
                current = row["status"]
                request_id = row["tool_request_id"]
                if not request_id or current in {"cancelled", "blocked"}:
                    continue
                try:
                    request = tool_requests.get(owner_id, request_id)
                except LookupError:
                    target = "blocked"
                else:
                    target = {
                        "pending": "awaiting_authorization",
                        "approved": "ready",
                        "executing": "running",
                        "outcome_unknown": "outcome_unknown",
                        "completed": "completed",
                        "failed": "failed",
                    }.get(request["status"], "blocked")
                if target != current:
                    self.database.connect().execute(
                        """UPDATE automation_run_steps SET status=?,updated_at=?
                           WHERE user_id=? AND run_id=? AND node_id=?""",
                        (target, now, owner_id, run_id, row["node_id"]),
                    )
                    states[row["node_id"]] = target
                    changed.append((row["node_id"], current, target))
            # Then advance dependency gates. A dependent step is ready only
            # after every dependency is definitively completed.
            for row in rows:
                node_id = row["node_id"]
                current = states[node_id]
                if current in {"completed", "failed", "running", "outcome_unknown", "cancelled"}:
                    continue
                # A blocked step with an already-bound request is a real
                # terminal authorization/ledger failure. An unbound blocked
                # step may have been blocked by an earlier implementation
                # while a dependency was merely pending; re-evaluate it.
                if current == "blocked" and row["tool_request_id"] is not None:
                    continue
                if row["deadline_at"] is not None:
                    try:
                        deadline_expired = (
                            datetime.fromisoformat(row["deadline_at"])
                            <= datetime.now(timezone.utc)
                        )
                    except ValueError:
                        deadline_expired = True
                else:
                    deadline_expired = False
                if deadline_expired:
                    target = "blocked"
                else:
                    deps = json.loads(row["dependencies_json"])
                    dep_states = [states.get(dep, "blocked") for dep in deps]
                    if any(value in {"failed", "cancelled", "blocked"} for value in dep_states):
                        target = "blocked"
                    elif all(value == "completed" for value in dep_states):
                        target = "ready" if row["tool_request_id"] is None else current
                    else:
                        # Waiting is not failure. Keep an unbound step in its
                        # non-dispatchable authorization state until all
                        # dependencies are definitively completed. The API
                        # independently enforces the same dependency gate.
                        target = "awaiting_authorization" if current == "blocked" else None
                if target is not None and target != current:
                    self.database.connect().execute(
                        """UPDATE automation_run_steps SET status=?,updated_at=?
                           WHERE user_id=? AND run_id=? AND node_id=?""",
                        (target, now, owner_id, run_id, node_id),
                    )
                    states[node_id] = target
                    changed.append((node_id, current, target))
            if changed:
                self._event(
                    owner_id, run["workflow_id"], "run.progress_reconciled",
                    {"transitions": [
                        {"node_id": node, "from": before, "to": after}
                        for node, before, after in changed
                    ], "unknown_outcomes_block_dependents": True},
                    run_id,
                )
        return self.get_run_steps(owner_id, run_id)

    def acquire_step_execution_lease(
        self, owner_id: str, run_id: str, node_id: str, worker_id: str, *,
        lease_seconds: int = 60, now: datetime | None = None,
    ) -> dict:
        """Claim an already-authorized ready step without dispatching it.

        Every successful ownership change increments a monotonic fencing token.
        Callers must present that token to renew/release; stale workers cannot
        mutate a lease after another worker has reclaimed it.
        """
        if not isinstance(worker_id, str) or not 1 <= len(worker_id) <= 128:
            raise ValueError("Worker identity must contain 1 to 128 characters")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 10 <= lease_seconds <= 900:
            raise ValueError("Lease duration must be between 10 and 900 seconds")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Lease clock must be timezone-aware")
        instant = instant.astimezone(timezone.utc)
        now_text = instant.isoformat()
        until_text = (instant + timedelta(seconds=lease_seconds)).isoformat()

        with self.database.transaction(immediate=True):
            run_sql = "SELECT status FROM automation_runs WHERE id=? AND user_id=?"
            if getattr(self.database, "dialect", "sqlite") == "postgresql":
                run_sql += " FOR UPDATE"
            locked_run = self.database.connect().execute(
                run_sql, (run_id, owner_id),
            ).fetchone()
            if locked_run is None:
                raise LookupError("Automation run not found")
            if locked_run["status"] != "accepted":
                raise PermissionError("Only an accepted run can acquire an execution lease")
            step = self.database.connect().execute(
                """SELECT s.status,s.tool_request_id,s.deadline_at,r.workflow_id,r.status AS run_status
                   FROM automation_run_steps s JOIN automation_runs r
                     ON r.id=s.run_id AND r.user_id=s.user_id
                   WHERE s.user_id=? AND s.run_id=? AND s.node_id=?""",
                (owner_id, run_id, node_id),
            ).fetchone()
            if step is None:
                raise LookupError("Automation step not found")
            if step["run_status"] != "accepted" or step["status"] != "ready" or not step["tool_request_id"]:
                raise PermissionError("Only an accepted, gateway-approved ready step can be leased")
            if step["deadline_at"] is not None:
                deadline = datetime.fromisoformat(step["deadline_at"])
                if deadline.tzinfo is None or deadline <= instant:
                    raise PermissionError("Step deadline has expired")

            self.database.connect().execute(
                """INSERT INTO automation_step_execution_leases
                   (user_id,run_id,node_id,worker_id,fencing_token,lease_until,updated_at)
                   VALUES (?,?,?,NULL,0,NULL,?)
                   ON CONFLICT(user_id,run_id,node_id) DO NOTHING""",
                (owner_id, run_id, node_id, now_text),
            )
            lease_sql = """SELECT worker_id,fencing_token,lease_until
                           FROM automation_step_execution_leases
                           WHERE user_id=? AND run_id=? AND node_id=?"""
            if getattr(self.database, "dialect", "sqlite") == "postgresql":
                lease_sql += " FOR UPDATE"
            lease = self.database.connect().execute(
                lease_sql, (owner_id, run_id, node_id),
            ).fetchone()
            if lease["lease_until"] is not None:
                current_until = datetime.fromisoformat(lease["lease_until"])
                if current_until > instant:
                    if lease["worker_id"] != worker_id:
                        return {
                            "acquired": False, "reason": "lease_held",
                            "fencing_token": lease["fencing_token"],
                            "lease_until": lease["lease_until"],
                        }
                    self.database.connect().execute(
                        """UPDATE automation_step_execution_leases
                           SET lease_until=?,updated_at=?
                           WHERE user_id=? AND run_id=? AND node_id=?
                             AND worker_id=? AND fencing_token=?""",
                        (until_text, now_text, owner_id, run_id, node_id,
                         worker_id, lease["fencing_token"]),
                    )
                    return {
                        "acquired": True, "renewed": True,
                        "fencing_token": lease["fencing_token"],
                        "lease_until": until_text,
                    }

            token = lease["fencing_token"] + 1
            self.database.connect().execute(
                """UPDATE automation_step_execution_leases
                   SET worker_id=?,fencing_token=?,lease_until=?,updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=?""",
                (worker_id, token, until_text, now_text, owner_id, run_id, node_id),
            )
            self._event(owner_id, step["workflow_id"], "step.execution_lease_acquired",
                        {"node_id": node_id, "worker_id": worker_id,
                         "fencing_token": token, "lease_until": until_text}, run_id)
        return {"acquired": True, "renewed": False,
                "fencing_token": token, "lease_until": until_text}

    def renew_step_execution_lease(
        self, owner_id: str, run_id: str, node_id: str, worker_id: str,
        fencing_token: int, *, lease_seconds: int = 60,
        now: datetime | None = None,
    ) -> dict:
        if not isinstance(worker_id, str) or not worker_id:
            raise ValueError("Worker identity is required")
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("A positive fencing token is required")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 10 <= lease_seconds <= 900:
            raise ValueError("Lease duration must be between 10 and 900 seconds")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Lease clock must be timezone-aware")
        instant = instant.astimezone(timezone.utc)
        now_text = instant.isoformat()
        until_text = (instant + timedelta(seconds=lease_seconds)).isoformat()
        with self.database.transaction(immediate=True):
            cursor = self.database.connect().execute(
                """UPDATE automation_step_execution_leases
                   SET lease_until=?,updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=? AND worker_id=?
                     AND fencing_token=? AND lease_until>?""",
                (until_text, now_text, owner_id, run_id, node_id, worker_id,
                 fencing_token, now_text),
            )
            if cursor.rowcount != 1:
                raise PermissionError("Execution lease is expired or owned by another fencing generation")
        return {"renewed": True, "fencing_token": fencing_token, "lease_until": until_text}

    def release_step_execution_lease(
        self, owner_id: str, run_id: str, node_id: str, worker_id: str,
        fencing_token: int, *, now: datetime | None = None,
    ) -> dict:
        if not isinstance(worker_id, str) or not worker_id:
            raise ValueError("Worker identity is required")
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("A positive fencing token is required")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Lease clock must be timezone-aware")
        now_text = instant.astimezone(timezone.utc).isoformat()
        with self.database.transaction(immediate=True):
            cursor = self.database.connect().execute(
                """UPDATE automation_step_execution_leases
                   SET worker_id=NULL,lease_until=NULL,updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=? AND worker_id=?
                     AND fencing_token=? AND lease_until>?""",
                (now_text, owner_id, run_id, node_id, worker_id, fencing_token, now_text),
            )
            if cursor.rowcount != 1:
                raise PermissionError("Execution lease is expired or owned by another fencing generation")
            run = self.database.connect().execute(
                "SELECT workflow_id FROM automation_runs WHERE id=? AND user_id=?",
                (run_id, owner_id),
            ).fetchone()
            if run is not None:
                self._event(owner_id, run["workflow_id"], "step.execution_lease_released",
                            {"node_id": node_id, "worker_id": worker_id,
                             "fencing_token": fencing_token}, run_id)
        return {"released": True, "fencing_token": fencing_token}

    def _validate_execution_attempt_context(
        self, owner_id: str, run_id: str, node_id: str,
        worker_id: str, fencing_token: int, *,
        now: datetime | None = None,
        tool_requests=None,
    ) -> dict:
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("A positive fencing token is required")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Execution clock must be timezone-aware")
        instant = instant.astimezone(timezone.utc)
        row = self.database.connect().execute(
            """SELECT s.status AS step_status,s.tool_request_id,s.idempotency_key,
                      r.status AS run_status,r.workflow_id,l.worker_id,l.fencing_token,l.lease_until
               FROM automation_run_steps s
               JOIN automation_runs r ON r.id=s.run_id AND r.user_id=s.user_id
               JOIN automation_step_execution_leases l
                 ON l.user_id=s.user_id AND l.run_id=s.run_id AND l.node_id=s.node_id
               WHERE s.user_id=? AND s.run_id=? AND s.node_id=?""",
            (owner_id, run_id, node_id),
        ).fetchone()
        if row is None:
            raise LookupError("Automation execution context not found")
        if row["run_status"] != "accepted":
            raise PermissionError("Workflow run is no longer accepted")
        if row["worker_id"] != worker_id or row["fencing_token"] != fencing_token:
            raise PermissionError("Execution worker or fencing token is stale")
        lease_until = row["lease_until"]
        if lease_until is None or datetime.fromisoformat(lease_until) <= instant:
            raise PermissionError("Execution lease is expired")
        if not row["tool_request_id"]:
            raise PermissionError("Workflow step has no authorized tool request")
        request = tool_requests.get(owner_id, row["tool_request_id"]) if tool_requests is not None else None
        return {**dict(row), "lease_now": instant, "tool_request": request}

    def begin_workflow_execution_attempt(
        self, owner_id: str, run_id: str, node_id: str,
        tool_request_id: str, worker_id: str, fencing_token: int,
        *, now: datetime | None = None,
    ) -> dict:
        """Create a workflow-attempt record atomically under an active lease."""
        context = self._validate_execution_attempt_context(
            owner_id, run_id, node_id, worker_id, fencing_token, now=now,
        )
        if context["tool_request_id"] != tool_request_id:
            raise PermissionError("Tool request does not match the workflow step")
        if context["step_status"] != "ready":
            raise PermissionError("Workflow step is not ready")
        with self.database.transaction(immediate=True):
            request = self.database.connect().execute(
                "SELECT id,status FROM tool_requests WHERE id=? AND user_id=?",
                (tool_request_id, owner_id),
            ).fetchone()
            if request is None:
                raise LookupError("Authorized tool request not found")
            if request["status"] not in {"approved", "executing"}:
                raise PermissionError("Tool request is not authorized for execution")
            existing = self.database.connect().execute(
                """SELECT id,status,worker_id,fencing_token,claimed_at,finished_at,
                          error_code,updated_at
                   FROM automation_execution_attempts
                   WHERE user_id=? AND run_id=? AND node_id=?""",
                (owner_id, run_id, node_id),
            ).fetchone()
            if existing is not None:
                if (existing["status"] == "running"
                        and existing["worker_id"] == worker_id
                        and existing["fencing_token"] == fencing_token):
                    return dict(existing)
                raise PermissionError("A workflow execution attempt already exists")
            now_text = context["lease_now"].isoformat()
            attempt_id = str(uuid.uuid4())
            self.database.connect().execute(
                """INSERT INTO automation_execution_attempts
                   (id,user_id,run_id,node_id,tool_request_id,worker_id,
                    fencing_token,status,idempotency_key,claimed_at,finished_at,
                    error_code,updated_at)
                   VALUES (?,?,?,?,?,?,?, 'running',?,?,NULL,NULL,?)""",
                (attempt_id, owner_id, run_id, node_id, tool_request_id,
                 worker_id, fencing_token, context["idempotency_key"],
                 now_text, now_text),
            )
            self.database.connect().execute(
                """UPDATE automation_run_steps SET status='running',updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=? AND status='ready'""",
                (now_text, owner_id, run_id, node_id),
            )
            self._event(
                owner_id, context["workflow_id"], "step.execution_attempt_started",
                {"node_id": node_id, "attempt_id": attempt_id,
                 "worker_id": worker_id, "fencing_token": fencing_token,
                 "tool_request_id": tool_request_id,
                 "idempotency_key": context["idempotency_key"]},
                run_id,
            )
        row = self.database.connect().execute(
            "SELECT * FROM automation_execution_attempts WHERE id=? AND user_id=?",
            (attempt_id, owner_id),
        ).fetchone()
        return dict(row)

    def complete_workflow_execution_attempt(
        self, owner_id: str, run_id: str, node_id: str,
        attempt_id: str, worker_id: str, fencing_token: int,
        *, now: datetime | None = None, tool_requests=None,
    ) -> dict:
        context = self._validate_execution_attempt_context(
            owner_id, run_id, node_id, worker_id, fencing_token,
            now=now, tool_requests=tool_requests,
        )
        with self.database.transaction(immediate=True):
            attempt = self.database.connect().execute(
                """SELECT id,status,tool_request_id FROM automation_execution_attempts
                   WHERE id=? AND user_id=? AND run_id=? AND node_id=?""",
                (attempt_id, owner_id, run_id, node_id),
            ).fetchone()
            if attempt is None:
                raise LookupError("Workflow execution attempt not found")
            if attempt["status"] != "running":
                raise PermissionError("Workflow execution attempt is not running")
            request = self.database.connect().execute(
                "SELECT status FROM tool_requests WHERE id=? AND user_id=?",
                (attempt["tool_request_id"], owner_id),
            ).fetchone()
            if request is None or request["status"] != "completed":
                raise PermissionError("Authoritative tool request is not completed")
            now_text = context["lease_now"].isoformat()
            updated = self.database.connect().execute(
                """UPDATE automation_execution_attempts SET status='completed',
                   finished_at=?,updated_at=?,error_code=NULL
                   WHERE id=? AND user_id=? AND run_id=? AND node_id=? AND status='running'
                     AND worker_id=? AND fencing_token=?""",
                (now_text, now_text, attempt_id, owner_id, run_id, node_id,
                 worker_id, fencing_token),
            )
            if updated.rowcount != 1:
                raise PermissionError("Workflow execution attempt fencing rejected completion")
            self.database.connect().execute(
                """UPDATE automation_run_steps SET status='completed',updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=? AND status='running'""",
                (now_text, owner_id, run_id, node_id),
            )
            self._event(
                owner_id, context["workflow_id"], "step.execution_attempt_completed",
                {"node_id": node_id, "attempt_id": attempt_id,
                 "worker_id": worker_id, "fencing_token": fencing_token},
                run_id,
            )
        return dict(self.database.connect().execute(
            "SELECT * FROM automation_execution_attempts WHERE id=?",
            (attempt_id,),
        ).fetchone())

    def fail_workflow_execution_attempt(
        self, owner_id: str, run_id: str, node_id: str,
        attempt_id: str, worker_id: str, fencing_token: int,
        *, outcome: str = "outcome_unknown", error_code: str | None = None,
        now: datetime | None = None,
    ) -> dict:
        if outcome not in {"failed", "outcome_unknown", "cancelled"}:
            raise ValueError("Unsupported workflow attempt outcome")
        if error_code is not None and (
            not isinstance(error_code, str) or not error_code
            or len(error_code) > 64
        ):
            raise ValueError("Execution attempt error code is invalid")
        context = self._validate_execution_attempt_context(
            owner_id, run_id, node_id, worker_id, fencing_token, now=now,
        )
        with self.database.transaction(immediate=True):
            attempt = self.database.connect().execute(
                """SELECT id,status,tool_request_id FROM automation_execution_attempts
                   WHERE id=? AND user_id=? AND run_id=? AND node_id=? AND status='running'
                     AND worker_id=? AND fencing_token=?""",
                (attempt_id, owner_id, run_id, node_id, worker_id, fencing_token),
            ).fetchone()
            if attempt is None:
                raise PermissionError("Workflow execution attempt is no longer active")
            request = self.database.connect().execute(
                "SELECT status FROM tool_requests WHERE id=? AND user_id=?",
                (attempt["tool_request_id"], owner_id),
            ).fetchone()
            if request is None:
                raise LookupError("Authorized tool request not found")
            if outcome == "cancelled" and context["run_status"] == "accepted":
                raise PermissionError("Cancelled attempts require a cancelled workflow run")
            if outcome == "failed" and request["status"] not in {"failed", "outcome_unknown"}:
                raise PermissionError("Authoritative tool request is not failed")
            if outcome == "outcome_unknown" and request["status"] != "outcome_unknown":
                raise PermissionError("Authoritative tool request is not outcome-unknown")
            now_text = context["lease_now"].isoformat()
            step_status = "cancelled" if outcome == "cancelled" else (
                "failed" if outcome == "failed" else "outcome_unknown"
            )
            updated = self.database.connect().execute(
                """UPDATE automation_execution_attempts
                   SET status=?,finished_at=?,updated_at=?,error_code=?
                   WHERE id=? AND user_id=? AND run_id=? AND node_id=? AND status='running'
                     AND worker_id=? AND fencing_token=?""",
                (outcome, now_text, now_text,
                 error_code or f"workflow_attempt_{outcome}",
                 attempt_id, owner_id, run_id, node_id,
                 worker_id, fencing_token),
            )
            if updated.rowcount != 1:
                raise PermissionError("Workflow execution attempt fencing rejected transition")
            self.database.connect().execute(
                """UPDATE automation_run_steps SET status=?,updated_at=?
                   WHERE user_id=? AND run_id=? AND node_id=? AND status='running'""",
                (step_status, now_text, owner_id, run_id, node_id),
            )
            self._event(
                owner_id, context["workflow_id"], "step.execution_attempt_recovered",
                {"node_id": node_id, "attempt_id": attempt_id,
                 "outcome": outcome, "error_code": error_code,
                 "worker_id": worker_id, "fencing_token": fencing_token},
                run_id,
            )
        return dict(self.database.connect().execute(
            "SELECT * FROM automation_execution_attempts WHERE id=?",
            (attempt_id,),
        ).fetchone())

    def reconcile_workflow_execution_attempts(
        self, tool_requests, *, limit: int = 100,
        now: datetime | None = None,
    ) -> int:
        """Reconcile running workflow attempts from expired leases and ledger state."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("Workflow recovery limit must be between 1 and 500")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Recovery clock must be timezone-aware")
        now_text = instant.astimezone(timezone.utc).isoformat()
        rows = self.database.connect().execute(
            """SELECT a.id,a.user_id,a.run_id,a.node_id,a.tool_request_id,
                      a.worker_id,a.fencing_token,r.status AS run_status,
                      w.status AS tool_status,l.lease_until
               FROM automation_execution_attempts a
               JOIN automation_runs r ON r.id=a.run_id AND r.user_id=a.user_id
               JOIN tool_requests w ON w.id=a.tool_request_id AND w.user_id=a.user_id
               LEFT JOIN automation_step_execution_leases l
                 ON l.user_id=a.user_id AND l.run_id=a.run_id AND l.node_id=a.node_id
               WHERE a.status='running'
               ORDER BY a.claimed_at,a.id LIMIT ?""",
            (limit,),
        ).fetchall()
        recovered = 0
        for row in rows:
            try:
                lease_expired = (
                    row["lease_until"] is None
                    or datetime.fromisoformat(row["lease_until"]) <= instant
                )
                if row["run_status"] == "cancelled":
                    outcome = "cancelled"
                    error_code = "workflow_run_cancelled"
                elif row["tool_status"] == "completed":
                    outcome = "completed"
                    error_code = None
                elif row["tool_status"] == "failed":
                    outcome = "failed"
                    error_code = "tool_request_failed"
                elif row["tool_status"] in {"outcome_unknown", "executing", "approved"}:
                    if not lease_expired:
                        continue
                    outcome = "outcome_unknown"
                    error_code = "recovery_outcome_unknown"
                else:
                    continue
                with self.database.transaction(immediate=True):
                    lease = self.database.connect().execute(
                        """SELECT worker_id,fencing_token,lease_until
                           FROM automation_step_execution_leases
                           WHERE user_id=? AND run_id=? AND node_id=?""",
                        (row["user_id"], row["run_id"], row["node_id"]),
                    ).fetchone()
                    if lease is None:
                        continue
                    if (lease["worker_id"] != row["worker_id"]
                            or lease["fencing_token"] != row["fencing_token"]):
                        continue
                    if row["run_status"] == "cancelled":
                        pass
                    elif outcome == "completed":
                        pass
                    elif not lease_expired:
                        continue
                    attempt = self.database.connect().execute(
                        """UPDATE automation_execution_attempts
                           SET status=?,finished_at=?,updated_at=?,error_code=?
                           WHERE id=? AND user_id=? AND run_id=? AND node_id=? AND status='running'
                             AND worker_id=? AND fencing_token=?""",
                        (outcome, now_text, now_text, error_code,
                         row["id"], row["user_id"], row["run_id"], row["node_id"],
                         row["worker_id"], row["fencing_token"]),
                    )
                    if attempt.rowcount != 1:
                        continue
                    step_status = {
                        "completed": "completed",
                        "failed": "failed",
                        "outcome_unknown": "outcome_unknown",
                        "cancelled": "cancelled",
                    }[outcome]
                    self.database.connect().execute(
                        """UPDATE automation_run_steps SET status=?,updated_at=?
                           WHERE user_id=? AND run_id=? AND node_id=? AND status='running'""",
                        (step_status, now_text, row["user_id"], row["run_id"], row["node_id"]),
                    )
                    run = self.database.connect().execute(
                        "SELECT workflow_id FROM automation_runs WHERE id=? AND user_id=?",
                        (row["run_id"], row["user_id"]),
                    ).fetchone()
                    if run is not None:
                        self._event(
                            row["user_id"], run["workflow_id"],
                            "step.execution_attempt_recovered",
                            {"node_id": row["node_id"], "attempt_id": row["id"],
                             "outcome": outcome, "error_code": error_code,
                             "worker_id": row["worker_id"],
                             "fencing_token": row["fencing_token"],
                             "lease_expired": lease_expired,
                             "tool_request_status": row["tool_status"]},
                            row["run_id"],
                        )
                    recovered += 1
            except (LookupError, PermissionError, ValueError):
                continue
        return recovered

    def reconcile_expired_step_execution_leases(self, *, limit: int = 100,
                                                now: datetime | None = None) -> int:
        """Clear expired step leases without dispatching or changing outcomes."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("Lease reconciliation limit must be between 1 and 500")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Lease clock must be timezone-aware")
        now_text = instant.astimezone(timezone.utc).isoformat()
        rows = self.database.connect().execute(
            """SELECT user_id,run_id,node_id,worker_id,fencing_token,lease_until
               FROM automation_step_execution_leases
               WHERE worker_id IS NOT NULL AND lease_until <= ?
               ORDER BY lease_until,rowid LIMIT ?""",
            (now_text, limit),
        ).fetchall()
        reclaimed = 0
        for row in rows:
            with self.database.transaction(immediate=True):
                lease_sql = """SELECT worker_id,fencing_token,lease_until
                               FROM automation_step_execution_leases
                               WHERE user_id=? AND run_id=? AND node_id=?"""
                if getattr(self.database, "dialect", "sqlite") == "postgresql":
                    lease_sql += " FOR UPDATE"
                lease = self.database.connect().execute(
                    lease_sql,
                    (row["user_id"], row["run_id"], row["node_id"]),
                ).fetchone()
                if lease is None:
                    continue
                lease_until = lease["lease_until"]
                if lease_until is None or datetime.fromisoformat(lease_until) > instant:
                    continue
                cursor = self.database.connect().execute(
                    """UPDATE automation_step_execution_leases
                       SET worker_id=NULL,lease_until=NULL,updated_at=?
                       WHERE user_id=? AND run_id=? AND node_id=? AND worker_id=?
                         AND fencing_token=?""",
                    (now_text, row["user_id"], row["run_id"], row["node_id"],
                     lease["worker_id"], lease["fencing_token"]),
                )
                if cursor.rowcount != 1:
                    continue
                run = self.database.connect().execute(
                    "SELECT workflow_id FROM automation_runs WHERE id=? AND user_id=?",
                    (row["run_id"], row["user_id"]),
                ).fetchone()
                if run is not None:
                    self._event(
                        row["user_id"], run["workflow_id"],
                        "step.execution_lease_expired",
                        {"node_id": row["node_id"],
                         "worker_id": lease["worker_id"],
                         "fencing_token": lease["fencing_token"]},
                        row["run_id"],
                    )
                reclaimed += 1
        return reclaimed

    def reconcile_accepted_runs(self, tool_requests, *, limit: int = 100) -> int:
        """Refresh accepted prepared runs from the authoritative tool ledger.

        This worker is deliberately reconciliation-only. It cannot create
        authorization requests, approve tools, dispatch providers, or retry an
        unknown outcome. Owner actions remain required for each step.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("Reconciliation limit must be between 1 and 500")
        rows = self.database.connect().execute(
            """SELECT r.user_id,r.id
               FROM automation_runs r
               WHERE r.status='accepted'
                 AND EXISTS (
                     SELECT 1 FROM automation_run_steps s
                     WHERE s.user_id=r.user_id AND s.run_id=r.id
                       AND (
                           s.status NOT IN ('completed','failed','cancelled')
                           OR (s.status='blocked' AND s.tool_request_id IS NULL
                               AND s.deadline_at IS NULL)
                       )
                 )
               ORDER BY r.created_at,r.id LIMIT ?""",
            (limit,),
        ).fetchall()
        reconciled = 0
        for row in rows:
            self.refresh_run_progress(row["user_id"], row["id"], tool_requests)
            reconciled += 1
        return reconciled

    def cancel_run(self, owner_id: str, run_id: str) -> dict:
        """Cancel unstarted workflow intents; never conceal a possibly-running action."""
        with self.database.transaction(immediate=True):
            run = self.database.connect().execute(
                "SELECT workflow_id,status FROM automation_runs WHERE id=? AND user_id=?",
                (run_id, owner_id),
            ).fetchone()
            if run is None:
                raise LookupError("Automation run not found")
            if run["status"] == "cancelled":
                return self.get_run_steps(owner_id, run_id)
            if run["status"] != "accepted":
                raise ValueError("Only an accepted run can be cancelled here")
            running = self.database.connect().execute(
                """SELECT COUNT(*) AS count FROM automation_run_steps
                   WHERE run_id=? AND user_id=? AND status IN ('running','outcome_unknown')""",
                (run_id, owner_id),
            ).fetchone()["count"]
            if running:
                raise PermissionError("A running or uncertain step must be reconciled before cancellation")
            active_lease = self.database.connect().execute(
                """SELECT COUNT(*) AS count FROM automation_step_execution_leases
                   WHERE user_id=? AND run_id=? AND worker_id IS NOT NULL
                     AND lease_until>?""",
                (owner_id, run_id, _now()),
            ).fetchone()["count"]
            if active_lease:
                raise PermissionError(
                    "An execution lease is active; reconcile the step before cancellation"
                )
            now = _now()
            self.database.connect().execute(
                """UPDATE automation_run_steps SET status='cancelled',updated_at=?
                   WHERE run_id=? AND user_id=?
                     AND status IN ('awaiting_authorization','ready','blocked')""",
                (now, run_id, owner_id),
            )
            self.database.connect().execute(
                """UPDATE automation_runs SET status='cancelled',
                   review_reason='owner_cancelled',reviewed_at=? WHERE id=? AND user_id=?""",
                (now, run_id, owner_id),
            )
            self._event(owner_id, run["workflow_id"], "run.cancelled",
                        {"actor": "owner", "dispatch_enabled": False}, run_id)
        return self.get_run_steps(owner_id, run_id)

    def create_agent_proposal(self, owner_id: str, *, name: str, description: str,
                              trigger_type: str, trigger: dict, graph: dict[str, Any],
                              planner_label: str,
                              source_provenance: dict[str, Any] | None = None) -> dict:
        normalized = validate_action_graph(graph)
        if not isinstance(planner_label, str) or not 1 <= len(planner_label) <= 128:
            raise ValueError("Planner label is invalid")
        proposal_id = str(uuid.uuid4())
        now = _now()
        if source_provenance is not None:
            if not isinstance(source_provenance, dict) or len(_json(source_provenance).encode("utf-8")) > 8192:
                raise ValueError("Planner provenance is invalid or too large")
        payload = {"name": name, "description": description, "trigger_type": trigger_type,
                   "trigger": trigger, "graph": normalized, "planner_label": planner_label,
                   "source_provenance": source_provenance}
        # Validate and normalize schedule data before the proposal can be reviewed.
        if trigger_type not in {"interval", "once"} or not isinstance(trigger, dict):
            raise ValueError("Unsupported proposal trigger")
        if trigger_type == "interval":
            seconds = trigger.get("interval_seconds")
            if set(trigger) != {"interval_seconds"} or isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 2_592_000:
                raise ValueError("Interval must be between 60 seconds and 30 days")
            trigger = {"interval_seconds": seconds}
        else:
            run_at = trigger.get("run_at")
            try:
                parsed = datetime.fromisoformat(run_at)
                if set(trigger) != {"run_at"} or parsed.tzinfo is None or parsed <= datetime.now(timezone.utc):
                    raise ValueError
                trigger = {"run_at": parsed.astimezone(timezone.utc).isoformat()}
            except (TypeError, ValueError):
                raise ValueError("One-time run_at must be a future timezone-aware ISO timestamp") from None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise ValueError("Workflow name must contain 1 to 120 characters")
        if not isinstance(description, str) or len(description) > 1000:
            raise ValueError("Workflow description is too long")
        with self.database.transaction(immediate=True):
            self.database.connect().execute(
                """INSERT INTO automation_agent_proposals
                   (id,user_id,proposal_json,status,created_at,reviewed_at)
                   VALUES (?,?,?,'pending_owner_review',?,NULL)""",
                (proposal_id, owner_id, _json(payload), now),
            )
        return self.get_agent_proposal(owner_id, proposal_id)

    def create_coordinator_proposal(self, owner_id: str, coordinator, *,
                                    plan_id: str, name: str, description: str,
                                    trigger_type: str, trigger: dict,
                                    graph: dict[str, Any]) -> dict:
        """Convert an owner-owned coordinator plan into a review-only proposal.

        The coordinator plan is fetched server-side under the authenticated owner.
        The supplied graph is a bounded mapping into tool contracts, not executable
        coordinator output; it still requires independent owner review.
        """
        if not isinstance(plan_id, str) or not 1 <= len(plan_id) <= 128:
            raise ValueError("Coordinator plan ID is invalid")
        plan = coordinator.get_plan(owner_id, plan_id)
        if plan.get("status") not in {"proposed", "completed"}:
            raise ValueError("Coordinator plan is not eligible for proposal conversion")
        canonical_plan = _json(plan)
        provenance = {
            "source": "aibrain.multi_agent_coordinator",
            "plan_id": plan_id,
            "plan_status": plan["status"],
            "plan_sha256": hashlib.sha256(canonical_plan.encode("utf-8")).hexdigest(),
            "subtask_ids": [item["id"] for item in plan.get("subtasks", [])],
            "authenticated_owner_scope": True,
        }
        return self.create_agent_proposal(
            owner_id, name=name, description=description,
            trigger_type=trigger_type, trigger=trigger, graph=graph,
            planner_label="aibrain-multi-agent-coordinator",
            source_provenance=provenance,
        )

    def list_agent_proposals(self, owner_id: str, *, status: str | None = None,
                             limit: int = 100) -> dict:
        if status not in {None, "pending_owner_review", "approved", "rejected"}:
            raise ValueError("Unsupported agent proposal status")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Proposal limit must be between 1 and 100")
        if status is None:
            rows = self.database.connect().execute(
                """SELECT * FROM automation_agent_proposals
                   WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT ?""",
                (owner_id, limit),
            ).fetchall()
        else:
            rows = self.database.connect().execute(
                """SELECT * FROM automation_agent_proposals
                   WHERE user_id=? AND status=? ORDER BY created_at DESC,id DESC LIMIT ?""",
                (owner_id, status, limit),
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["proposal"] = json.loads(item.pop("proposal_json"))
            items.append(item)
        return {"items": items, "count": len(items)}

    def get_agent_proposal(self, owner_id: str, proposal_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM automation_agent_proposals WHERE id=? AND user_id=?",
            (proposal_id, owner_id),
        ).fetchone()
        if row is None:
            raise LookupError("Agent workflow proposal not found")
        item = dict(row)
        item["proposal"] = json.loads(item.pop("proposal_json"))
        return item

    def review_agent_proposal(self, owner_id: str, proposal_id: str, *,
                              decision: str, confirmed: bool) -> dict:
        """Atomically review a proposal and, on approval, create exactly one draft.

        The proposal row is the serialization point. BEGIN IMMEDIATE prevents
        concurrent reviewers from creating competing workflows. The unique,
        immutable workflow_id binding makes successful approval retries return
        the same draft rather than creating another one.
        """
        if decision not in {"approve", "reject"}:
            raise ValueError("Unsupported proposal decision")
        if decision == "approve" and confirmed is not True:
            raise PermissionError("Explicit owner confirmation is required")

        with self.database.transaction(immediate=True):
            row = self.database.connect().execute(
                "SELECT * FROM automation_agent_proposals WHERE id=? AND user_id=?",
                (proposal_id, owner_id),
            ).fetchone()
            if row is None:
                raise LookupError("Agent workflow proposal not found")

            # A repeated approval is safe and returns the already-bound draft.
            if row["status"] == "approved" and row["workflow_id"] and decision == "approve":
                workflow_id = row["workflow_id"]
            else:
                if row["status"] != "pending_owner_review":
                    raise ValueError("Proposal has already been reviewed")
                if decision == "reject":
                    self.database.connect().execute(
                        """UPDATE automation_agent_proposals
                           SET status='rejected',reviewed_at=?
                           WHERE id=? AND user_id=? AND status='pending_owner_review'""",
                        (_now(), proposal_id, owner_id),
                    )
                    workflow_id = None
                else:
                    proposal = json.loads(row["proposal_json"])
                    normalized = validate_action_graph(proposal["graph"])
                    validate_personal_payload({
                        "name": proposal["name"],
                        "description": proposal["description"],
                    })
                    validate_personal_payload(proposal["name"])
                    validate_personal_payload(proposal["description"])
                    trigger_type = proposal["trigger_type"]
                    trigger = proposal["trigger"]
                    steps = [f"{node['id']}: {node['tool_id']}" for node in normalized["nodes"]]
                    if len(steps) < 1 or len(steps) > 20:
                        raise ValueError("Workflow step count is invalid")

                    owner = self.database.connect().execute(
                        "SELECT id FROM users WHERE id=? AND deleted_at IS NULL",
                        (owner_id,),
                    ).fetchone()
                    if owner is None:
                        raise LookupError("Owner account not found")
                    count = self.database.connect().execute(
                        "SELECT COUNT(*) AS count FROM automation_workflows WHERE user_id=?",
                        (owner_id,),
                    ).fetchone()["count"]
                    if count >= 50:
                        raise ValueError("Workflow limit reached for this account")

                    workflow_id = str(uuid.uuid4())
                    now = _now()
                    self.database.connect().execute(
                        """INSERT INTO automation_workflows
                           (id,user_id,name,description,trigger_type,trigger_json,steps_json,
                            status,next_run_at,last_run_at,created_at,updated_at)
                           VALUES (?,?,?,?,?,?,?,'draft',NULL,NULL,?,?)""",
                        (workflow_id, owner_id, proposal["name"].strip(),
                         proposal["description"].strip(), trigger_type, _json(trigger),
                         _json(steps), now, now),
                    )
                    graph_json = _json(normalized)
                    self.database.connect().execute(
                        """INSERT INTO automation_workflow_graphs
                           (workflow_id,user_id,graph_json,graph_digest,created_at)
                           VALUES (?,?,?,?,?)""",
                        (workflow_id, owner_id, graph_json,
                         hashlib.sha256(graph_json.encode("utf-8")).hexdigest(), now),
                    )
                    self.automations._event(
                        owner_id, workflow_id, "workflow.created",
                        {"trigger_type": trigger_type, "step_count": len(steps)},
                    )
                    self._event(
                        owner_id, workflow_id, "workflow.graph_created",
                        {"node_count": len(normalized["nodes"])},
                    )
                    updated = self.database.connect().execute(
                        """UPDATE automation_agent_proposals
                           SET status='approved',reviewed_at=?,workflow_id=?
                           WHERE id=? AND user_id=? AND status='pending_owner_review'
                             AND workflow_id IS NULL""",
                        (now, workflow_id, proposal_id, owner_id),
                    )
                    if updated.rowcount != 1:
                        raise ValueError("Proposal review changed while approval was being committed")

        approved = self.get_agent_proposal(owner_id, proposal_id)
        workflow = self.get_graph(owner_id, workflow_id)["workflow"] if workflow_id else None
        return {"proposal": approved, "workflow": workflow}
    def grant_trigger_consent(self, owner_id: str, *, source_type: str,
                              source_id: str, scopes: list[str], consent_version: str,
                              workflow_id: str | None = None) -> dict:
        if source_type not in _SOURCES or source_type == "internal":
            raise ValueError("External trigger source type is unsupported")
        if not isinstance(source_id, str) or not 1 <= len(source_id) <= 128:
            raise ValueError("Trigger source ID is invalid")
        if not isinstance(scopes, list) or not 1 <= len(scopes) <= 20:
            raise ValueError("At least one explicit trigger scope is required")
        if any(not isinstance(x, str) or not re.fullmatch(r"[a-z][a-z0-9_.:-]{1,95}", x) for x in scopes) or len(set(scopes)) != len(scopes):
            raise ValueError("Trigger scopes are invalid or duplicated")
        if not isinstance(consent_version, str) or not 1 <= len(consent_version) <= 64:
            raise ValueError("Consent version is invalid")
        if workflow_id is not None:
            workflow = self.automations.get(owner_id, workflow_id)
            if workflow["status"] != "active":
                raise ValueError("A trigger can only be bound to an owner-activated workflow")
        consent_id, now = str(uuid.uuid4()), _now()
        with self.database.transaction(immediate=True):
            self.database.connect().execute(
                """INSERT INTO automation_trigger_consents
                   (id,user_id,source_type,source_id,scopes_json,consent_version,status,
                    consented_at,revoked_at,workflow_id)
                   VALUES (?,?,?,?,?,?,'active',?,NULL,?)""",
                (consent_id, owner_id, source_type, source_id, _json(sorted(scopes)),
                 consent_version, now, workflow_id),
            )
        return self.get_trigger_consent(owner_id, consent_id)

    def list_trigger_consents(self, owner_id: str, *, status: str | None = None,
                              limit: int = 100) -> dict:
        if status not in {None, "active", "revoked"}:
            raise ValueError("Unsupported trigger consent status")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Consent limit must be between 1 and 100")
        query = "SELECT * FROM automation_trigger_consents WHERE user_id=?"
        args: tuple = (owner_id,)
        if status is not None:
            query += " AND status=?"
            args += (status,)
        query += " ORDER BY created_at DESC,id DESC LIMIT ?"
        args += (limit,)
        rows = self.database.connect().execute(query, args).fetchall()
        return {
            "items": [
                {**dict(row), "scopes": json.loads(row["scopes_json"])}
                for row in rows
            ],
            "count": len(rows),
        }

    def get_trigger_consent(self, owner_id: str, consent_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM automation_trigger_consents WHERE id=? AND user_id=?",
            (consent_id, owner_id),
        ).fetchone()
        if row is None:
            raise LookupError("Trigger consent not found")
        item = dict(row)
        item["scopes"] = json.loads(item.pop("scopes_json"))
        return item

    def revoke_trigger_consent(self, owner_id: str, consent_id: str) -> dict:
        with self.database.transaction(immediate=True):
            row = self.database.connect().execute(
                "SELECT id FROM automation_trigger_consents WHERE id=? AND user_id=?",
                (consent_id, owner_id),
            ).fetchone()
            if row is None:
                raise LookupError("Trigger consent not found")
            self.database.connect().execute(
                """UPDATE automation_trigger_consents SET status='revoked',
                   revoked_at=COALESCE(revoked_at,?) WHERE id=? AND user_id=?""",
                (_now(), consent_id, owner_id),
            )
        return self.get_trigger_consent(owner_id, consent_id)

    def record_verified_trigger_event(self, owner_id: str, consent_id: str, *,
                                      scope: str, source_event_id: str,
                                      provenance: dict, signed_event: dict) -> dict:
        """Internal adapter hook; requires a configured cryptographic source verifier."""
        if not isinstance(provenance, dict) or len(_json(provenance).encode()) > 4096:
            raise ValueError("Trigger provenance is invalid")
        if not isinstance(source_event_id, str) or not 20 <= len(source_event_id) <= 128:
            raise ValueError("Source event ID is invalid")
        if self.trigger_event_verifier is None:
            raise PermissionError("No trusted trigger-source verifier is configured")
        if not self.trigger_event_verifier(
            owner_id=owner_id, consent_id=consent_id, scope=scope,
            source_event_id=source_event_id, provenance=provenance,
            signed_event=signed_event,
        ):
            raise PermissionError("Trigger source authenticity verification failed")
        now = _now()
        with self.database.transaction(immediate=True):
            consent = self.database.connect().execute(
                "SELECT scopes_json,status,workflow_id FROM automation_trigger_consents WHERE id=? AND user_id=?",
                (consent_id, owner_id),
            ).fetchone()
            if consent is None or consent["status"] != "active" or scope not in json.loads(consent["scopes_json"]):
                raise PermissionError("Trigger consent is absent, revoked, or out of scope")
            event_id = str(uuid.uuid4())
            self.database.connect().execute(
                """INSERT INTO automation_trigger_events
                   (id,user_id,consent_id,scope,source_event_id,provenance_json,status,created_at)
                   VALUES (?,?,?,?,?,?,'accepted',?)""",
                (event_id, owner_id, consent_id, scope, source_event_id, _json(provenance), now),
            )
            proposal_run_id = None
            workflow_id = consent["workflow_id"] if "workflow_id" in consent.keys() else None
            if workflow_id is not None:
                workflow = self.automations.get(owner_id, workflow_id)
                if workflow["status"] == "active":
                    pending = self.database.connect().execute(
                        """SELECT COUNT(*) AS count FROM automation_runs
                           WHERE user_id=? AND status='pending_review'""",
                        (owner_id,),
                    ).fetchone()["count"]
                    if pending >= 100:
                        raise ValueError("Automation review queue is full; retry the source event later")
                    proposal_run_id = str(uuid.uuid4())
                    scheduled_for = now
                    while self.database.connect().execute(
                        "SELECT 1 FROM automation_runs WHERE workflow_id=? AND scheduled_for=?",
                        (workflow_id, scheduled_for),
                    ).fetchone() is not None:
                        scheduled_for = (
                            datetime.fromisoformat(scheduled_for) + timedelta(microseconds=1)
                        ).isoformat()
                    self.database.connect().execute(
                        """INSERT INTO automation_runs
                           (id,user_id,workflow_id,scheduled_for,steps_snapshot_json,status,
                            review_reason,created_at,reviewed_at)
                           VALUES (?,?,?,?,?,'pending_review',?,?,NULL)""",
                        (proposal_run_id, owner_id, workflow_id, scheduled_for,
                         _json(workflow["steps"]), f"Trigger event {event_id}", now),
                    )
                    self.database.connect().execute(
                        """INSERT INTO automation_trigger_run_links
                           (id,user_id,trigger_event_id,workflow_id,run_id,created_at)
                           VALUES (?,?,?,?,?,?)""",
                        (str(uuid.uuid4()), owner_id, event_id, workflow_id, proposal_run_id, now),
                    )
                    self.automations._event(
                        owner_id, workflow_id, "trigger.run_proposed",
                        {"trigger_event_id": event_id, "scope": scope}, proposal_run_id,
                    )
        return {
            "id": event_id,
            "status": "accepted",
            "review_proposal_id": proposal_run_id,
            "dispatch_enabled": False,
        }


    def register_device_encryption_key(self, owner_id: str, *, device_id: str,
                                       public_key_b64: str, signature_b64: str) -> dict:
        """Register an X25519 public key attested by the device's enrolled Ed25519 key."""
        import base64, binascii
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        if not isinstance(public_key_b64, str) or not isinstance(signature_b64, str):
            raise ValueError("Encryption key attestation is invalid")
        try:
            public_key = base64.b64decode(public_key_b64, validate=True)
            signature = base64.b64decode(signature_b64, validate=True)
            if len(public_key) != 32 or len(signature) != 64:
                raise ValueError
        except (ValueError, binascii.Error):
            raise ValueError("Encryption public key or signature encoding is invalid") from None
        digest = hashlib.sha256(public_key).hexdigest()
        with self.database.transaction(immediate=True):
            row = self.database.connect().execute(
                """SELECT public_key_b64,status FROM devices WHERE id=? AND user_id=?""",
                (device_id, owner_id),
            ).fetchone()
            if row is None or row["status"] != "active" or not row["public_key_b64"]:
                raise PermissionError("An active enrolled device is required")
            payload = _json({
                "version": 1, "purpose": "aibrain.automation.sync.encryption-key",
                "owner_id": owner_id, "device_id": device_id,
                "x25519_public_key_b64": public_key_b64,
            }).encode()
            try:
                signing_key = base64.b64decode(row["public_key_b64"], validate=True)
                Ed25519PublicKey.from_public_bytes(signing_key).verify(signature, payload)
            except (InvalidSignature, ValueError, TypeError, binascii.Error):
                raise PermissionError("Device encryption-key attestation failed") from None
            current = self.database.connect().execute(
                "SELECT key_version,public_key_sha256 FROM automation_device_encryption_keys WHERE device_id=? AND user_id=?",
                (device_id, owner_id),
            ).fetchone()
            if current and current["public_key_sha256"] == digest:
                return {"device_id": device_id, "key_version": current["key_version"],
                        "public_key_sha256": digest, "reused": True}
            version = current["key_version"] + 1 if current else 1
            self.database.connect().execute(
                """INSERT INTO automation_device_encryption_keys
                   (device_id,user_id,public_key_b64,public_key_sha256,key_version,registered_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(device_id) DO UPDATE SET
                     public_key_b64=excluded.public_key_b64,
                     public_key_sha256=excluded.public_key_sha256,
                     key_version=excluded.key_version,registered_at=excluded.registered_at""",
                (device_id, owner_id, public_key_b64, digest, version, _now()),
            )
            return {"device_id": device_id, "key_version": version,
                    "public_key_sha256": digest, "reused": False}

    def list_device_encryption_keys(self, owner_id: str) -> dict:
        rows = self.database.connect().execute(
            """SELECT k.device_id,k.public_key_b64,k.public_key_sha256,k.key_version,k.registered_at
               FROM automation_device_encryption_keys k
               JOIN devices d ON d.id=k.device_id AND d.user_id=k.user_id
               WHERE k.user_id=? AND d.status='active' ORDER BY k.device_id""",
            (owner_id,),
        ).fetchall()
        return {"items": [dict(row) for row in rows],
                "note": "Public keys only; private keys never leave their devices."}

    def put_key_envelope(self, owner_id: str, *, sender_device_id: str,
                         recipient_device_id: str, collection: str, epoch: int,
                         envelope_b64: str, envelope_sha256: str) -> dict:
        import base64, binascii
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", collection):
            raise ValueError("Collection name is invalid")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
            raise ValueError("Key epoch must be positive")
        if not isinstance(envelope_b64, str) or not 32 <= len(envelope_b64) <= 12000:
            raise ValueError("Encrypted key envelope size is invalid")
        if not isinstance(envelope_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", envelope_sha256):
            raise ValueError("Envelope digest is invalid")
        try:
            raw = base64.b64decode(envelope_b64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Envelope must be base64 ciphertext") from None
        if hashlib.sha256(raw).hexdigest() != envelope_sha256 or len(raw) > 8192:
            raise ValueError("Envelope digest or size check failed")
        with self.database.transaction(immediate=True):
            recipient_key = None
            for device_id in (sender_device_id, recipient_device_id):
                active = self.database.connect().execute(
                    "SELECT 1 FROM devices WHERE id=? AND user_id=? AND status='active'",
                    (device_id, owner_id),
                ).fetchone()
                key = self.database.connect().execute(
                    "SELECT key_version FROM automation_device_encryption_keys WHERE device_id=? AND user_id=?",
                    (device_id, owner_id),
                ).fetchone()
                if active is None or key is None:
                    raise PermissionError("Both devices must be active and have registered encryption keys")
                if device_id == recipient_device_id:
                    recipient_key = key
            existing = self.database.connect().execute(
                """SELECT envelope_sha256 FROM automation_key_envelope_versions
                   WHERE user_id=? AND collection=? AND epoch=? AND recipient_device_id=?
                     AND recipient_key_version=?""",
                (owner_id, collection, epoch, recipient_device_id, recipient_key["key_version"]),
            ).fetchone()
            if existing:
                if existing["envelope_sha256"] == envelope_sha256:
                    return {"status": "already_stored", "epoch": epoch,
                            "recipient_device_id": recipient_device_id}
                raise PermissionError("Key envelopes are immutable; use a new epoch for rotation")
            self.database.connect().execute(
                """INSERT INTO automation_key_envelope_versions
                   (user_id,collection,epoch,recipient_device_id,recipient_key_version,
                    envelope_b64,envelope_sha256,created_by_device_id,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (owner_id, collection, epoch, recipient_device_id,
                 recipient_key["key_version"], envelope_b64, envelope_sha256,
                 sender_device_id, _now()),
            )
        return {"status": "stored", "epoch": epoch,
                "recipient_device_id": recipient_device_id,
                "server_can_decrypt": False}

    def get_key_envelopes(self, owner_id: str, *, device_id: str,
                          collection: str, after_epoch: int = 0) -> dict:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", collection):
            raise ValueError("Collection name is invalid")
        if isinstance(after_epoch, bool) or not isinstance(after_epoch, int) or after_epoch < 0:
            raise ValueError("Epoch cursor is invalid")
        active = self.database.connect().execute(
            "SELECT status FROM devices WHERE id=? AND user_id=?", (device_id, owner_id)
        ).fetchone()
        if active is None or active["status"] != "active":
            raise PermissionError("An active owner device is required")
        rows = self.database.connect().execute(
            """SELECT e.epoch,e.envelope_b64,e.envelope_sha256,
                      e.recipient_key_version,e.created_by_device_id,e.created_at
               FROM automation_key_envelope_versions e
               JOIN automation_device_encryption_keys k
                 ON k.device_id=e.recipient_device_id AND k.user_id=e.user_id
               WHERE e.user_id=? AND e.collection=? AND e.recipient_device_id=?
                 AND e.epoch>? AND e.recipient_key_version=k.key_version
               ORDER BY e.epoch""",
            (owner_id, collection, device_id, after_epoch),
        ).fetchall()
        return {"items": [dict(row) for row in rows],
                "server_can_decrypt": False}

    def key_rotation_status(self, owner_id: str, *, collection: str,
                            epoch: int) -> dict:
        """Report whether every active registered device has the requested epoch."""
        if not isinstance(collection, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", collection):
            raise ValueError("Collection name is invalid")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
            raise ValueError("Key epoch must be positive")
        rows = self.database.connect().execute(
            """SELECT d.id AS device_id,k.key_version,
                      e.epoch AS envelope_epoch,e.envelope_sha256
               FROM devices d
               JOIN automation_device_encryption_keys k
                 ON k.device_id=d.id AND k.user_id=d.user_id
               LEFT JOIN automation_key_envelope_versions e
                 ON e.user_id=d.user_id AND e.collection=? AND e.epoch=?
                AND e.recipient_device_id=d.id AND e.recipient_key_version=k.key_version
               WHERE d.user_id=? AND d.status='active'
               ORDER BY d.id""",
            (collection, epoch, owner_id),
        ).fetchall()
        missing = [row["device_id"] for row in rows if row["envelope_epoch"] is None]
        return {
            "collection": collection,
            "epoch": epoch,
            "registered_active_device_count": len(rows),
            "ready_device_count": len(rows) - len(missing),
            "missing_device_ids": missing,
            "ready": bool(rows) and not missing,
            "server_can_decrypt": False,
        }

    def create_key_rotation_intent(self, owner_id: str, *, device_id: str,
                                   collection: str, from_epoch: int) -> dict:
        """Create one resumable, serialized rotation intent for a collection."""
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", collection):
            raise ValueError("Collection name is invalid")
        if isinstance(from_epoch, bool) or not isinstance(from_epoch, int) or from_epoch < 0:
            raise ValueError("Current epoch is invalid")
        with self.database.transaction(immediate=True):
            device = self.database.connect().execute(
                """SELECT 1 FROM devices d JOIN automation_device_encryption_keys k
                   ON k.device_id=d.id AND k.user_id=d.user_id
                   WHERE d.id=? AND d.user_id=? AND d.status='active'""",
                (device_id, owner_id),
            ).fetchone()
            if device is None:
                raise PermissionError("An active registered device is required")
            state = self.database.connect().execute(
                "SELECT encryption_epoch FROM automation_sync_state WHERE user_id=? AND collection=?",
                (owner_id, collection),
            ).fetchone()
            actual_epoch = state["encryption_epoch"] if state else 0
            if actual_epoch != from_epoch:
                raise ValueError("Collection epoch changed; refresh before starting rotation")
            existing = self.database.connect().execute(
                """SELECT * FROM automation_key_rotation_intents
                   WHERE user_id=? AND collection=? AND state='prepared'""",
                (owner_id, collection),
            ).fetchone()
            if existing:
                if existing["from_epoch"] != from_epoch:
                    raise PermissionError("A different rotation is already in progress")
                return self._rotation_record(existing)
            devices = self.database.connect().execute(
                """SELECT d.id,k.key_version,k.public_key_sha256
                   FROM devices d JOIN automation_device_encryption_keys k
                    ON k.device_id=d.id AND k.user_id=d.user_id
                   WHERE d.user_id=? AND d.status='active' ORDER BY d.id""",
                (owner_id,),
            ).fetchall()
            if not devices:
                raise PermissionError("No active registered encryption devices")
            now = _now()
            rotation_id = str(uuid.uuid4())
            snapshot = [{"device_id": row["id"], "key_version": row["key_version"],
                         "public_key_sha256": row["public_key_sha256"]} for row in devices]
            self.database.connect().execute(
                """INSERT INTO automation_key_rotation_intents
                   (id,user_id,collection,from_epoch,to_epoch,started_by_device_id,
                    device_snapshot_json,state,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,'prepared',?,?)""",
                (rotation_id, owner_id, collection, from_epoch, from_epoch + 1,
                 device_id, _json(snapshot), now, now),
            )
            row = self.database.connect().execute(
                "SELECT * FROM automation_key_rotation_intents WHERE id=?", (rotation_id,)
            ).fetchone()
            return self._rotation_record(row)

    @staticmethod
    def _rotation_record(row) -> dict:
        item = dict(row)
        item["device_snapshot"] = json.loads(item.pop("device_snapshot_json"))
        return item

    def get_key_rotation_intent(self, owner_id: str, *, collection: str) -> dict:
        row = self.database.connect().execute(
            """SELECT * FROM automation_key_rotation_intents
               WHERE user_id=? AND collection=? ORDER BY created_at DESC LIMIT 1""",
            (owner_id, collection),
        ).fetchone()
        if row is None:
            raise LookupError("Key rotation intent not found")
        return self._rotation_record(row)

    def store_key_recovery_backup(self, owner_id: str, *, device_id: str,
                                  kdf_id: str, salt_b64: str, nonce_b64: str,
                                  ciphertext_b64: str, ciphertext_sha256: str) -> dict:
        import base64, binascii
        if kdf_id != "argon2id-v1":
            raise ValueError("Unsupported recovery backup KDF")
        if not (16 <= len(salt_b64) <= 64 and 16 <= len(nonce_b64) <= 32
                and 32 <= len(ciphertext_b64) <= 350000):
            raise ValueError("Recovery backup parameters are outside permitted bounds")
        if not re.fullmatch(r"[a-f0-9]{64}", ciphertext_sha256):
            raise ValueError("Recovery backup digest is invalid")
        try:
            salt, nonce = base64.b64decode(salt_b64, validate=True), base64.b64decode(nonce_b64, validate=True)
            ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Recovery backup fields must be valid base64") from None
        if len(salt) != 16 or len(nonce) != 12 or len(ciphertext) > 262144:
            raise ValueError("Recovery backup cryptographic parameters are invalid")
        if hashlib.sha256(ciphertext).hexdigest() != ciphertext_sha256:
            raise ValueError("Recovery backup digest check failed")
        with self.database.transaction(immediate=True):
            active = self.database.connect().execute(
                """SELECT 1 FROM devices d JOIN automation_device_encryption_keys k
                   ON k.device_id=d.id AND k.user_id=d.user_id
                   WHERE d.id=? AND d.user_id=? AND d.status='active'""",
                (device_id, owner_id),
            ).fetchone()
            if active is None:
                raise PermissionError("An active registered device is required")
            version = self.database.connect().execute(
                "SELECT COALESCE(MAX(backup_version),0)+1 AS v FROM automation_key_recovery_backups WHERE user_id=?",
                (owner_id,),
            ).fetchone()["v"]
            now = _now()
            self.database.connect().execute(
                """INSERT INTO automation_key_recovery_backups
                   (user_id,backup_version,kdf_id,salt_b64,nonce_b64,ciphertext_b64,
                    ciphertext_sha256,created_at) VALUES (?,?,?,?,?,?,?,?)""",
                (owner_id, version, kdf_id, salt_b64, nonce_b64, ciphertext_b64,
                 ciphertext_sha256, now),
            )
        return {"backup_version": version, "created_at": now,
                "ciphertext_sha256": ciphertext_sha256, "server_can_decrypt": False}

    def list_key_recovery_backups(self, owner_id: str) -> dict:
        rows = self.database.connect().execute(
            """SELECT backup_version,kdf_id,ciphertext_sha256,created_at
               FROM automation_key_recovery_backups WHERE user_id=?
               ORDER BY backup_version DESC LIMIT 20""",
            (owner_id,),
        ).fetchall()
        return {"items": [dict(row) for row in rows], "server_can_decrypt": False}

    def get_key_recovery_backup(self, owner_id: str, *, backup_version: int) -> dict:
        row = self.database.connect().execute(
            """SELECT backup_version,kdf_id,salt_b64,nonce_b64,ciphertext_b64,
                      ciphertext_sha256,created_at
               FROM automation_key_recovery_backups
               WHERE user_id=? AND backup_version=?""",
            (owner_id, backup_version),
        ).fetchone()
        if row is None:
            raise LookupError("Recovery backup not found")
        return dict(row) | {"server_can_decrypt": False}

    def sync_encrypted_state(self, owner_id: str, *, device_id: str,
                             collection: str, base_version: int, encryption_epoch: int,
                             ciphertext_b64: str, ciphertext_sha256: str) -> dict:
        """Store opaque ciphertext bound to a recipient-provisioned key epoch."""
        if not isinstance(collection, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", collection):
            raise ValueError("Sync collection name is invalid")
        if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 0:
            raise ValueError("Base version is invalid")
        if isinstance(encryption_epoch, bool) or not isinstance(encryption_epoch, int) or encryption_epoch < 1:
            raise ValueError("A positive encryption epoch is required")
        if not isinstance(ciphertext_b64, str) or not 32 <= len(ciphertext_b64) <= 350000:
            raise ValueError("Encrypted sync payload is outside the permitted size")
        if not isinstance(ciphertext_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", ciphertext_sha256):
            raise ValueError("Ciphertext digest is invalid")
        import base64
        import binascii
        try:
            raw = base64.b64decode(ciphertext_b64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Sync payload must be base64 ciphertext") from None
        if len(raw) > 262144 or hashlib.sha256(raw).hexdigest() != ciphertext_sha256:
            raise ValueError("Ciphertext size or digest check failed")
        now = _now()
        with self.database.transaction(immediate=True):
            device = self.database.connect().execute(
                "SELECT status FROM devices WHERE id=? AND user_id=?",
                (device_id, owner_id),
            ).fetchone()
            if device is None or device["status"] != "active":
                raise PermissionError("An active owner device is required")
            key = self.database.connect().execute(
                "SELECT key_version FROM automation_device_encryption_keys WHERE device_id=? AND user_id=?",
                (device_id, owner_id),
            ).fetchone()
            if key is None:
                raise PermissionError("Device encryption identity is not registered")
            envelope = self.database.connect().execute(
                """SELECT 1 FROM automation_key_envelope_versions
                   WHERE user_id=? AND collection=? AND epoch=? AND recipient_device_id=?
                     AND recipient_key_version=?""",
                (owner_id, collection, encryption_epoch, device_id, key["key_version"]),
            ).fetchone()
            if envelope is None:
                raise PermissionError("The active device has no key envelope for this collection epoch")
            row = self.database.connect().execute(
                "SELECT version,encryption_epoch FROM automation_sync_state WHERE user_id=? AND collection=?",
                (owner_id, collection),
            ).fetchone()
            current = row["version"] if row else 0
            current_epoch = row["encryption_epoch"] if row else 0
            if encryption_epoch not in {max(1, current_epoch), current_epoch + 1}:
                raise PermissionError("Sync epoch must remain current or advance exactly one generation")
            rotation = self.key_rotation_status(owner_id, collection=collection, epoch=encryption_epoch)
            if not rotation["ready"]:
                raise PermissionError("Every active registered device must receive this collection epoch before sync can advance")
            if encryption_epoch == current_epoch + 1 and row is not None:
                intent = self.database.connect().execute(
                    """SELECT 1 FROM automation_key_rotation_intents
                       WHERE user_id=? AND collection=? AND from_epoch=?
                         AND to_epoch=? AND state='prepared'""",
                    (owner_id, collection, current_epoch, encryption_epoch),
                ).fetchone()
                if intent is None:
                    raise PermissionError("A prepared owner rotation intent is required to advance an existing collection epoch")
            if current != base_version:
                return {"status": "conflict", "current_version": current,
                        "current_encryption_epoch": row["encryption_epoch"] if row else None,
                        "incoming_base_version": base_version, "merge": "owner_resolution_required"}
            if row is not None and encryption_epoch < row["encryption_epoch"]:
                raise PermissionError("Sync encryption epoch cannot move backwards")
            version = current + 1
            self.database.connect().execute(
                """INSERT INTO automation_sync_state
                   (user_id,device_id,collection,version,ciphertext_b64,ciphertext_sha256,
                    updated_at,encryption_epoch)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(user_id,collection) DO UPDATE SET
                     device_id=excluded.device_id,version=excluded.version,
                     ciphertext_b64=excluded.ciphertext_b64,
                     ciphertext_sha256=excluded.ciphertext_sha256,
                     updated_at=excluded.updated_at,encryption_epoch=excluded.encryption_epoch""",
                (owner_id, device_id, collection, version, ciphertext_b64,
                 ciphertext_sha256, now, encryption_epoch),
            )
            self.database.connect().execute(
                """INSERT INTO automation_sync_events
                   (id,user_id,device_id,collection,version,ciphertext_sha256,
                    created_at,encryption_epoch)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (str(uuid.uuid4()), owner_id, device_id, collection, version,
                 ciphertext_sha256, now, encryption_epoch),
            )
            if encryption_epoch == current_epoch + 1:
                self.database.connect().execute(
                    """UPDATE automation_key_rotation_intents
                       SET state='committed',updated_at=?
                       WHERE user_id=? AND collection=? AND from_epoch=?
                         AND to_epoch=? AND state='prepared'""",
                    (now, owner_id, collection, current_epoch, encryption_epoch),
                )
        return {"status": "synchronized", "version": version,
                "encryption_epoch": encryption_epoch,
                "ciphertext_sha256": ciphertext_sha256, "server_can_decrypt": False}

    def read_encrypted_state(self, owner_id: str, *, device_id: str, collection: str) -> dict:
        device = self.database.connect().execute(
            "SELECT status FROM devices WHERE id=? AND user_id=?", (device_id, owner_id)
        ).fetchone()
        if device is None or device["status"] != "active":
            raise PermissionError("An active owner device is required")
        if not isinstance(collection, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", collection):
            raise ValueError("Sync collection name is invalid")
        row = self.database.connect().execute(
            """SELECT version,device_id,ciphertext_b64,ciphertext_sha256,updated_at,encryption_epoch
               FROM automation_sync_state WHERE user_id=? AND collection=?""",
            (owner_id, collection),
        ).fetchone()
        if row is None:
            return {"version": 0, "ciphertext_b64": None}
        key = self.database.connect().execute(
            "SELECT key_version FROM automation_device_encryption_keys WHERE device_id=? AND user_id=?",
            (device_id, owner_id),
        ).fetchone()
        if key is None:
            raise PermissionError("Device encryption identity is not registered")
        envelope = self.database.connect().execute(
            """SELECT 1 FROM automation_key_envelope_versions
               WHERE user_id=? AND collection=? AND epoch=? AND recipient_device_id=?
                 AND recipient_key_version=?""",
            (owner_id, collection, row["encryption_epoch"], device_id, key["key_version"]),
        ).fetchone()
        if envelope is None:
            raise PermissionError("Device has no current key envelope for this sync epoch")
        return dict(row)
