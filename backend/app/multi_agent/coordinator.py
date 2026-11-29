from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from backend.app.multi_agent.roles import AgentRoleRegistry
from backend.app.persistence.contracts import DatabaseProtocol
from backend.app.providers.router import ModelRouter
from backend.app.providers.schemas import ChatMessage, ChatRequest


def _write_transaction(database):
    return database.transaction(immediate=getattr(database, "dialect", "sqlite") == "sqlite")


class MultiAgentCoordinator:
    def __init__(
        self,
        database: DatabaseProtocol,
        provider_router: ModelRouter,
        role_registry: AgentRoleRegistry | None = None,
    ) -> None:
        self.database = database
        self.provider_router = provider_router
        self.roles = role_registry or AgentRoleRegistry()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _event(
        self,
        connection,
        owner_id: str,
        plan_id: str,
        event_type: str,
        details: dict[str, Any],
        subtask_id: str | None = None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO agent_coordination_events (
                id, owner_id, plan_id, subtask_id, event_type, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                owner_id,
                plan_id,
                subtask_id,
                event_type,
                json.dumps(details, sort_keys=True, separators=(",", ":"), allow_nan=False),
                self._now(),
            ),
        )

    def create_plan(
        self,
        owner_id: str,
        *,
        request: str,
        subtasks: list[dict[str, Any]] | None = None,
        max_concurrency: int = 4,
    ) -> dict[str, Any]:
        if not isinstance(request, str) or not 1 <= len(request.strip()) <= 4000:
            raise ValueError("Multi-agent request is invalid")
        if isinstance(max_concurrency, bool) or not 1 <= max_concurrency <= 16:
            raise ValueError("Max concurrency must be between 1 and 16")

        if subtasks is None:
            role_id = self.roles.infer_role(request)
            subtasks = [{
                "role_id": role_id,
                "title": "Complete user request",
                "goal": request.strip(),
                "dependencies": [],
                "agent_id": None,
            }]

        if len(subtasks) > 32:
            raise ValueError("A plan cannot contain more than 32 subtasks")

        normalized = []
        seen_ids: set[str] = set()
        for index, item in enumerate(subtasks):
            role_id = item.get("role_id")
            role = self.roles.get(role_id)
            if role is None:
                raise ValueError("Unknown agent role")
            title = item.get("title")
            goal = item.get("goal")
            dependencies = item.get("dependencies", [])
            agent_id = item.get("agent_id")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
                raise ValueError("Subtask title is invalid")
            if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 4000:
                raise ValueError("Subtask goal is invalid")
            if not isinstance(dependencies, list) or len(dependencies) > 32:
                raise ValueError("Subtask dependencies are invalid")
            if agent_id is not None and (not isinstance(agent_id, str) or len(agent_id) > 100):
                raise ValueError("Subtask agent ID is invalid")
            if agent_id is not None:
                if not isinstance(item.get("subtask_id"), str):
                    raise ValueError("Explicit agent assignment requires subtask_id")
            subtask_id = item.get("subtask_id") or str(index)
            if subtask_id in seen_ids:
                raise ValueError("Subtask IDs must be unique")
            seen_ids.add(subtask_id)
            normalized.append({
                "subtask_id": subtask_id,
                "role_id": role_id,
                "title": title.strip(),
                "goal": goal.strip(),
                "dependencies": dependencies,
                "agent_id": agent_id,
            })

        by_id = {item["subtask_id"]: item for item in normalized}
        for item in normalized:
            for dependency in item["dependencies"]:
                if dependency not in by_id:
                    raise ValueError("Subtask dependency is unknown")
                if dependency == item["subtask_id"]:
                    raise ValueError("A subtask cannot depend on itself")
        external_to_ordinal = {
            item["subtask_id"]: str(ordinal)
            for ordinal, item in enumerate(normalized)
        }
        for item in normalized:
            item["dependencies"] = [
                external_to_ordinal[dependency]
                for dependency in item["dependencies"]
            ]

        plan_id = str(uuid.uuid4())
        now = self._now()
        with _write_transaction(self.database):
            connection = self.database.connect()
            owner = connection.execute(
                "SELECT id FROM users WHERE id = ? AND deleted_at IS NULL",
                (owner_id,),
            ).fetchone()
            if owner is None:
                raise LookupError("Owner account not found")
            for item in normalized:
                if item["agent_id"] is not None:
                    agent = connection.execute(
                        "SELECT id FROM agents "
                        "WHERE id = ? AND user_id = ? AND status = 'active'",
                        (item["agent_id"], owner_id),
                    ).fetchone()
                    if agent is None:
                        raise PermissionError("Assigned agent is not active for this owner")
            connection.execute(
                """
                INSERT INTO agent_coordination_plans (
                    id, owner_id, request_json, status, result_json, created_at, updated_at
                ) VALUES (?, ?, ?, 'proposed', NULL, ?, ?)
                """,
                (
                    plan_id,
                    owner_id,
                    json.dumps({"request": request.strip(), "max_concurrency": max_concurrency}),
                    now,
                    now,
                ),
            )
            for ordinal, item in enumerate(normalized):
                subtask_id = str(uuid.uuid4())
                connection.execute(
                    """
                    INSERT INTO agent_coordination_subtasks (
                        id, owner_id, plan_id, agent_id, role_id, title, goal,
                        ordinal, dependencies_json, status, result_json, task_id,
                        attempt_count, max_attempts, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL,
                              0, 2, ?, ?)
                    """,
                    (
                        subtask_id,
                        owner_id,
                        plan_id,
                        item["agent_id"],
                        item["role_id"],
                        item["title"],
                        item["goal"],
                        ordinal,
                        json.dumps(item["dependencies"]),
                        now,
                        now,
                    ),
                )
                item["_subtask_id"] = subtask_id
            self._event(
                connection,
                owner_id,
                plan_id,
                "plan.created",
                {"subtask_count": len(normalized), "max_concurrency": max_concurrency},
            )
        return self.get_plan(owner_id, plan_id)

    def get_plan(self, owner_id: str, plan_id: str) -> dict[str, Any]:
        connection = self.database.connect()
        plan = connection.execute(
            """
            SELECT id, owner_id, request_json, status, result_json, created_at, updated_at
            FROM agent_coordination_plans
            WHERE owner_id = ? AND id = ?
            """,
            (owner_id, plan_id),
        ).fetchone()
        if plan is None:
            raise LookupError("Coordination plan not found")
        rows = connection.execute(
            """
            SELECT id, agent_id, role_id, title, goal, ordinal, dependencies_json,
                   status, result_json, task_id, attempt_count, max_attempts,
                   created_at, updated_at
            FROM agent_coordination_subtasks
            WHERE owner_id = ? AND plan_id = ?
            ORDER BY ordinal, id
            """,
            (owner_id, plan_id),
        ).fetchall()
        result = dict(plan)
        result["request"] = json.loads(result.pop("request_json"))
        result["subtasks"] = []
        for row in rows:
            item = dict(row)
            item["dependencies"] = json.loads(item.pop("dependencies_json"))
            raw_result = item.pop("result_json")
            item["result"] = json.loads(raw_result) if raw_result is not None else None
            result["subtasks"].append(item)
        return result

    def list_plans(self, owner_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("Plan limit must be between 1 and 100")
        rows = self.database.connect().execute(
            """
            SELECT id FROM agent_coordination_plans
            WHERE owner_id = ?
            ORDER BY created_at DESC, id LIMIT ?
            """,
            (owner_id, limit),
        ).fetchall()
        return [self.get_plan(owner_id, row["id"]) for row in rows]

    def cancel_plan(self, owner_id: str, plan_id: str) -> dict[str, Any]:
        now = self._now()
        with _write_transaction(self.database):
            connection = self.database.connect()
            lock = " FOR UPDATE" if getattr(self.database, "dialect", "sqlite") == "postgresql" else ""
            plan = connection.execute(
                "SELECT status FROM agent_coordination_plans "
                "WHERE owner_id = ? AND id = ?" + lock,
                (owner_id, plan_id),
            ).fetchone()
            if plan is None:
                raise LookupError("Coordination plan not found")
            if plan["status"] in {"completed", "failed", "cancelled"}:
                raise ValueError("Plan is already terminal")
            connection.execute(
                """
                UPDATE agent_coordination_plans
                SET status = 'cancelled', updated_at = ?
                WHERE owner_id = ? AND id = ?
                """,
                (now, owner_id, plan_id),
            )
            connection.execute(
                """
                UPDATE agent_coordination_subtasks
                SET status = 'cancelled', updated_at = ?
                WHERE owner_id = ? AND plan_id = ? AND status NOT IN ('completed','failed')
                """,
                (now, owner_id, plan_id),
            )
            self._event(
                connection,
                owner_id,
                plan_id,
                "plan.cancelled",
                {"reason": "owner cancellation"},
            )
        return self.get_plan(owner_id, plan_id)

    async def execute_plan(self, owner_id: str, plan_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_plan_sync, owner_id, plan_id)

    def _execute_plan_sync(self, owner_id: str, plan_id: str) -> dict[str, Any]:
        plan = self.get_plan(owner_id, plan_id)
        if plan["status"] != "proposed":
            raise ValueError("Plan is not executable")
        now = self._now()
        with _write_transaction(self.database):
            connection = self.database.connect()
            cursor = connection.execute(
                "UPDATE agent_coordination_plans SET status='running', updated_at=? "
                "WHERE owner_id=? AND id=? AND status='proposed'",
                (now, owner_id, plan_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Plan execution already started")
            self._event(connection, owner_id, plan_id, "plan.started", {})

        subtasks = plan["subtasks"]
        dependency_status = {str(item["ordinal"]): item["status"] for item in subtasks}
        completed_results: dict[str, str] = {}
        max_concurrency = int(plan["request"].get("max_concurrency", 4))

        while True:
            ready = []
            all_done = True
            for item in subtasks:
                current_status = dependency_status.get(
                    str(item["ordinal"]),
                    item["status"],
                )
                if current_status in {"completed", "failed", "cancelled"}:
                    continue
                all_done = False
                deps = item["dependencies"]
                if all(dependency_status.get(dep) == "completed" for dep in deps):
                    ready.append(item)
            if all_done:
                break
            if not ready:
                break

            batch = ready[:max_concurrency]
            with _write_transaction(self.database):
                connection = self.database.connect()
                for item in batch:
                    connection.execute(
                        "UPDATE agent_coordination_subtasks SET status='running', "
                        "attempt_count=attempt_count+1, updated_at=? "
                        "WHERE owner_id=? AND plan_id=? AND id=?",
                        (self._now(), owner_id, plan_id, item["id"]),
                    )
                    self._event(
                        connection,
                        owner_id,
                        plan_id,
                        "subtask.started",
                        {"role_id": item["role_id"]},
                        item["id"],
                    )

            def run_subtask(item):
                context = "\n\n".join(
                    f"Dependency {dependency}: {completed_results.get(dependency, '')}"
                    for dependency in item["dependencies"]
                )
                role = self.roles.get(item["role_id"])
                request = ChatRequest(
                    messages=[
                        ChatMessage(
                            role="system",
                            content=(
                                f"You are the {role.name if role else item['role_id']} agent. "
                                "Return a concise, factual result. Do not claim tool or permission use."
                            ),
                        ),
                        ChatMessage(
                            role="user",
                            content=item["goal"] + ("\n\n" + context if context else ""),
                        ),
                    ],
                    task_type=item["role_id"],
                    allow_fallback=True,
                )
                return asyncio.run(
                    self.provider_router.route(request)
                )

            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_concurrency) as pool:
                futures = {pool.submit(run_subtask, item): item for item in batch}
                for future in concurrent.futures.as_completed(futures):
                    item = futures[future]
                    with _write_transaction(self.database):
                        connection = self.database.connect()
                        cancelled = connection.execute(
                            """
                            SELECT 1 FROM agent_coordination_subtasks
                            WHERE owner_id=? AND plan_id=? AND id=? AND status='cancelled'
                            """,
                            (owner_id, plan_id, item["id"]),
                        ).fetchone()
                    if cancelled is not None:
                        dependency_status[str(item["ordinal"])] = "cancelled"
                        continue
                    try:
                        response = future.result()
                        result = {
                            "content": response.content,
                            "provider_id": response.provider_id,
                            "model_id": response.model_id,
                            "metadata": response.metadata,
                        }
                        status = "completed"
                    except Exception as exc:
                        result = {"error_code": type(exc).__name__}
                        status = "failed"
                    with _write_transaction(self.database):
                        connection = self.database.connect()
                        connection.execute(
                            "UPDATE agent_coordination_subtasks "
                            "SET status=?, result_json=?, updated_at=? "
                            "WHERE owner_id=? AND plan_id=? AND id=?",
                            (
                                status,
                                json.dumps(result, sort_keys=True, separators=(",", ":")),
                                self._now(),
                                owner_id,
                                plan_id,
                                item["id"],
                            ),
                        )
                        self._event(
                            connection,
                            owner_id,
                            plan_id,
                            "subtask.completed" if status == "completed" else "subtask.failed",
                            result,
                            item["id"],
                        )
                    dependency_status[str(item["ordinal"])] = status
                    if status == "completed":
                        completed_results[str(item["ordinal"])] = result["content"]

        updated = self.get_plan(owner_id, plan_id)
        statuses = [item["status"] for item in updated["subtasks"]]
        terminal = "completed" if all(status == "completed" for status in statuses) else "failed"
        if terminal == "completed":
            combined = "\n\n".join(
                f"{item['title']}: {item['result']['content']}"
                for item in updated["subtasks"]
                if item["result"] is not None
            )
            result_json = json.dumps({"summary": combined}, separators=(",", ":"))
        else:
            result_json = json.dumps(
                {"summary": "One or more subtasks failed", "statuses": statuses},
                separators=(",", ":"),
            )
        with _write_transaction(self.database):
            connection = self.database.connect()
            connection.execute(
                "UPDATE agent_coordination_plans SET status=?, result_json=?, updated_at=? "
                "WHERE owner_id=? AND id=?",
                (terminal, result_json, self._now(), owner_id, plan_id),
            )
            self._event(
                connection,
                owner_id,
                plan_id,
                "plan.completed" if terminal == "completed" else "plan.failed",
                {"summary": terminal},
            )
        return self.get_plan(owner_id, plan_id)
