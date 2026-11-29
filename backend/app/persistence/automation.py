from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.persistence.contracts import DatabaseProtocol
from backend.app.persistence.validation import validate_personal_payload


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).astimezone(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


class AutomationRepository:
    """Owner-scoped workflow definitions and review-only scheduled run proposals.

    This repository never executes tools or external actions. A due schedule
    creates an immutable step snapshot awaiting owner review.
    """

    def __init__(self, database: DatabaseProtocol) -> None:
        self.database = database

    def _event(self, user_id: str, workflow_id: str, event_type: str,
               details: dict[str, Any], run_id: str | None = None) -> None:
        self.database.connect().execute(
            """INSERT INTO automation_events
               (id,user_id,workflow_id,run_id,event_type,details_json,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), user_id, workflow_id, run_id, event_type,
             _json(details), _stamp()),
        )

    @staticmethod
    def _workflow(row) -> dict[str, Any]:
        item = dict(row)
        item["trigger"] = json.loads(item.pop("trigger_json"))
        item["steps"] = json.loads(item.pop("steps_json"))
        return item

    @staticmethod
    def _run(row) -> dict[str, Any]:
        item = dict(row)
        item["steps"] = json.loads(item.pop("steps_snapshot_json"))
        return item

    def create(self, user_id: str, *, name: str, description: str,
               trigger_type: str, trigger: dict, steps: list[str]) -> dict:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise ValueError("Workflow name must contain 1 to 120 characters")
        if not isinstance(description, str) or len(description) > 1000:
            raise ValueError("Workflow description must not exceed 1000 characters")
        validate_personal_payload({"name": name, "description": description})
        if trigger_type not in {"interval", "once"} or not isinstance(trigger, dict):
            raise ValueError("Unsupported automation trigger")
        if trigger_type == "interval":
            seconds = trigger.get("interval_seconds")
            if isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 2_592_000:
                raise ValueError("Interval must be between 60 seconds and 30 days")
            normalized_trigger = {"interval_seconds": seconds}
        else:
            run_at = trigger.get("run_at")
            try:
                parsed = datetime.fromisoformat(run_at)
                if parsed.tzinfo is None or parsed <= _now():
                    raise ValueError
                normalized_trigger = {"run_at": parsed.astimezone(timezone.utc).isoformat()}
            except (TypeError, ValueError):
                raise ValueError("One-time run_at must be a future timezone-aware ISO timestamp") from None
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            raise ValueError("A workflow must contain 1 to 20 steps")
        normalized_steps = []
        for step in steps:
            if not isinstance(step, str) or not 1 <= len(step.strip()) <= 500:
                raise ValueError("Each workflow step must contain 1 to 500 characters")
            validate_personal_payload(step)
            normalized_steps.append(step.strip())
        workflow_id = str(uuid.uuid4())
        now = _stamp()
        with self.database.transaction(immediate=True):
            owner = self.database.connect().execute(
                "SELECT id FROM users WHERE id=? AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
            if owner is None:
                raise LookupError("Owner account not found")
            count = self.database.connect().execute(
                "SELECT COUNT(*) AS count FROM automation_workflows WHERE user_id=?",
                (user_id,),
            ).fetchone()["count"]
            if count >= 50:
                raise ValueError("Workflow limit reached for this account")
            self.database.connect().execute(
                """INSERT INTO automation_workflows
                   (id,user_id,name,description,trigger_type,trigger_json,steps_json,
                    status,next_run_at,last_run_at,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,'draft',NULL,NULL,?,?)""",
                (workflow_id,user_id,name.strip(),description.strip(),trigger_type,
                 _json(normalized_trigger),_json(normalized_steps),now,now),
            )
            self._event(user_id, workflow_id, "workflow.created",
                        {"trigger_type": trigger_type, "step_count": len(normalized_steps)})
        return self.get(user_id, workflow_id)

    def get(self, user_id: str, workflow_id: str) -> dict:
        row = self.database.connect().execute(
            "SELECT * FROM automation_workflows WHERE user_id=? AND id=?",
            (user_id, workflow_id),
        ).fetchone()
        if row is None:
            raise LookupError("Automation workflow not found")
        return self._workflow(row)

    def list(self, user_id: str, *, limit: int = 100) -> list[dict]:
        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100")
        rows = self.database.connect().execute(
            """SELECT * FROM automation_workflows WHERE user_id=?
               ORDER BY created_at DESC,id LIMIT ?""", (user_id, limit)
        ).fetchall()
        return [self._workflow(row) for row in rows]

    def activate(self, user_id: str, workflow_id: str, *, confirmed: bool) -> dict:
        if confirmed is not True:
            raise PermissionError("Explicit owner confirmation is required")
        now = _now()
        with self.database.transaction(immediate=True):
            workflow = self.get(user_id, workflow_id)
            if workflow["status"] not in {"draft", "paused"}:
                raise ValueError("Only draft or paused workflows can be activated")
            active_count = self.database.connect().execute(
                """SELECT COUNT(*) AS count FROM automation_workflows
                   WHERE user_id=? AND status='active'""",
                (user_id,),
            ).fetchone()["count"]
            if active_count >= 20:
                raise ValueError("Active workflow limit reached for this account")
            if workflow["trigger_type"] == "interval":
                next_run = _stamp(now + timedelta(seconds=workflow["trigger"]["interval_seconds"]))
            else:
                next_run = workflow["trigger"]["run_at"]
                if datetime.fromisoformat(next_run) <= now:
                    raise ValueError("One-time schedule has expired; create a new workflow")
            self.database.connect().execute(
                """UPDATE automation_workflows SET status='active',next_run_at=?,updated_at=?
                   WHERE user_id=? AND id=?""",
                (next_run,_stamp(now),user_id,workflow_id),
            )
            self._event(user_id, workflow_id, "workflow.activated",
                        {"next_run_at": next_run, "review_required": True})
        return self.get(user_id, workflow_id)

    def pause(self, user_id: str, workflow_id: str) -> dict:
        with self.database.transaction(immediate=True):
            workflow = self.get(user_id, workflow_id)
            if workflow["status"] != "active":
                raise ValueError("Only active workflows can be paused")
            self.database.connect().execute(
                """UPDATE automation_workflows SET status='paused',next_run_at=NULL,updated_at=?
                   WHERE user_id=? AND id=?""",
                (_stamp(),user_id,workflow_id),
            )
            self._event(user_id, workflow_id, "workflow.paused", {})
        return self.get(user_id, workflow_id)

    def archive(self, user_id: str, workflow_id: str) -> dict:
        with self.database.transaction(immediate=True):
            workflow = self.get(user_id, workflow_id)
            if workflow["status"] == "archived":
                raise ValueError("Workflow is already archived")
            self.database.connect().execute(
                """UPDATE automation_workflows SET status='archived',next_run_at=NULL,updated_at=?
                   WHERE user_id=? AND id=?""",
                (_stamp(),user_id,workflow_id),
            )
            self.database.connect().execute(
                """UPDATE automation_runs SET status='cancelled',review_reason='workflow_archived'
                   WHERE user_id=? AND workflow_id=? AND status='pending_review'""",
                (user_id,workflow_id),
            )
            self._event(user_id, workflow_id, "workflow.archived", {})
        return self.get(user_id, workflow_id)

    def enqueue_due(self, *, now: datetime | None = None, limit: int = 50) -> int:
        """Create review proposals for due schedules; never executes their steps."""
        instant = now or _now()
        if (
            instant.tzinfo is None
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 100
        ):
            raise ValueError("A timezone-aware clock and bounded integer limit are required")
        created = 0
        with self.database.transaction(immediate=True):
            claim_sql = """SELECT * FROM automation_workflows
                WHERE status='active' AND next_run_at IS NOT NULL AND next_run_at<=?
                ORDER BY next_run_at,id LIMIT ?"""
            # SQLite's immediate transaction already serializes this scan.
            # PostgreSQL workers must lock distinct due rows so multiple API
            # replicas cannot race the same schedule cursor.
            if getattr(self.database, "dialect", "sqlite") == "postgresql":
                claim_sql += " FOR UPDATE SKIP LOCKED"
            rows = self.database.connect().execute(
                claim_sql, (_stamp(instant), limit),
            ).fetchall()
            for row in rows:
                workflow = self._workflow(row)
                pending_count = self.database.connect().execute(
                    """SELECT COUNT(*) AS count FROM automation_runs
                       WHERE user_id=? AND status='pending_review'""",
                    (workflow["user_id"],),
                ).fetchone()["count"]
                if pending_count >= 100:
                    # Leave the due cursor untouched. Once the owner reviews
                    # proposals, the next scheduler scan can safely enqueue it.
                    continue
                scheduled_for = workflow["next_run_at"]
                run_id = str(uuid.uuid4())
                cursor = self.database.connect().execute(
                    """INSERT INTO automation_runs
                       (id,user_id,workflow_id,scheduled_for,steps_snapshot_json,status,
                        review_reason,created_at,reviewed_at)
                       VALUES (?,?,?,?,?,'pending_review',NULL,?,NULL)
                       ON CONFLICT(workflow_id,scheduled_for) DO NOTHING""",
                    (run_id,workflow["user_id"],workflow["id"],scheduled_for,
                     _json(workflow["steps"]),_stamp(instant)),
                )
                if cursor.rowcount == 1:
                    created += 1
                    self._event(workflow["user_id"],workflow["id"],"run.proposed",
                                {"scheduled_for": scheduled_for, "step_count": len(workflow["steps"])},
                                run_id)
                if workflow["trigger_type"] == "once":
                    self.database.connect().execute(
                        """UPDATE automation_workflows SET status='paused',next_run_at=NULL,
                           last_run_at=?,updated_at=? WHERE id=? AND user_id=?""",
                        (scheduled_for,_stamp(instant),workflow["id"],workflow["user_id"]),
                    )
                else:
                    interval = workflow["trigger"]["interval_seconds"]
                    self.database.connect().execute(
                        """UPDATE automation_workflows SET next_run_at=?,last_run_at=?,updated_at=?
                           WHERE id=? AND user_id=?""",
                        (_stamp(instant + timedelta(seconds=interval)),scheduled_for,
                         _stamp(instant),workflow["id"],workflow["user_id"]),
                    )
        return created

    def list_runs(self, user_id: str, *, status: str | None = None,
                  limit: int = 100) -> list[dict]:
        if not 1 <= limit <= 100 or status not in {None,"pending_review","accepted","rejected","cancelled"}:
            raise ValueError("Invalid run query")
        query = "SELECT * FROM automation_runs WHERE user_id=?"
        params: list[Any] = [user_id]
        if status is not None:
            query += " AND status=?"
            params.append(status)
        query += " ORDER BY created_at DESC,id LIMIT ?"
        params.append(limit)
        return [self._run(row) for row in self.database.connect().execute(query,params).fetchall()]

    def review_run(self, user_id: str, run_id: str, *, decision: str,
                   reason: str = "") -> dict:
        if decision not in {"accept","reject"} or not isinstance(reason,str) or len(reason)>500:
            raise ValueError("Invalid automation review")
        validate_personal_payload(reason)
        target = "accepted" if decision == "accept" else "rejected"
        with self.database.transaction(immediate=True):
            row = self.database.connect().execute(
                "SELECT * FROM automation_runs WHERE user_id=? AND id=?",
                (user_id,run_id),
            ).fetchone()
            if row is None:
                raise LookupError("Automation run not found")
            if row["status"] != "pending_review":
                raise ValueError("Automation run has already been reviewed or cancelled")
            workflow = self.get(user_id,row["workflow_id"])
            if workflow["status"] == "archived":
                raise ValueError("Archived workflow runs cannot be reviewed")
            self.database.connect().execute(
                """UPDATE automation_runs SET status=?,review_reason=?,reviewed_at=?
                   WHERE user_id=? AND id=? AND status='pending_review'""",
                (target,reason.strip() or None,_stamp(),user_id,run_id),
            )
            self._event(user_id,row["workflow_id"],f"run.{target}",
                        {"reason": reason.strip(), "execution_started": False},run_id)
        result = self.database.connect().execute(
            "SELECT * FROM automation_runs WHERE user_id=? AND id=?",(user_id,run_id)
        ).fetchone()
        return self._run(result)

    def list_events(self, user_id: str, workflow_id: str, *, limit: int = 100) -> list[dict]:
        self.get(user_id, workflow_id)
        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100")
        rows = self.database.connect().execute(
            """SELECT id,event_type,details_json,created_at FROM automation_events
               WHERE user_id=? AND workflow_id=? ORDER BY created_at,id LIMIT ?""",
            (user_id,workflow_id,limit),
        ).fetchall()
        return [{"id":r["id"],"event_type":r["event_type"],
                 "details":json.loads(r["details_json"]),"created_at":r["created_at"]}
                for r in rows]
