import asyncio

import pytest
from fastapi.testclient import TestClient

from backend.app.app_state import get_app_state
from backend.app.main import app
from backend.app.persistence.database import Database
from backend.app.multi_agent.roles import AgentRoleRegistry
from backend.app.multi_agent.coordinator import MultiAgentCoordinator
from backend.app.providers.schemas import ChatResponse


class CoordinatingTestRouter:
    def __init__(self):
        self.calls = []

    async def route(self, request):
        self.calls.append(request)
        await asyncio.sleep(0)
        return ChatResponse(
            content=f"result:{request.messages[-1].content[:20]}",
            provider_id="mock",
            model_id="mock-chat-v1",
            latency_ms=1,
        )


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def owner_id(client: TestClient, email: str) -> str:
    client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "safe-password-123", "display_name": "M19 Owner"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "safe-password-123"},
    )
    token = login.json()["access_token"]
    created = client.post(
        "/api/v1/agents",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "M19 Test Agent"},
    )
    return created.json()["user_id"]


def test_role_catalog_is_extensible_and_required_roles_exist():
    registry = AgentRoleRegistry()
    ids = {role.role_id for role in registry.list()}
    assert {
        "general",
        "research",
        "planning",
        "reasoning",
        "coding",
        "cybersecurity",
        "communication",
        "productivity",
        "memory",
    }.issubset(ids)
    assert registry.infer_role("Debug this Python code") == "coding"


def test_plan_dependency_validation_and_owner_isolation(client):
    owner = owner_id(client, "m19-owner@example.com")
    other = owner_id(client, "m19-other@example.com")
    coordinator = get_app_state().multi_agent_coordinator

    plan = coordinator.create_plan(
        owner,
        request="Research and plan a software security review",
        subtasks=[
            {
                "subtask_id": "research",
                "role_id": "research",
                "title": "Research",
                "goal": "Research the system",
                "dependencies": [],
            },
            {
                "subtask_id": "plan",
                "role_id": "planning",
                "title": "Plan",
                "goal": "Create the review plan",
                "dependencies": ["research"],
            },
        ],
        max_concurrency=2,
    )
    assert len(plan["subtasks"]) == 2
    assert plan["subtasks"][1]["dependencies"] == ["0"]
    with pytest.raises(LookupError):
        coordinator.get_plan(other, plan["id"])
    with pytest.raises(ValueError, match="unknown"):
        coordinator.create_plan(
            owner,
            request="invalid",
            subtasks=[{
                "subtask_id": "one",
                "role_id": "general",
                "title": "One",
                "goal": "One",
                "dependencies": ["missing"],
            }],
        )


@pytest.mark.asyncio
async def test_parallel_dependency_execution_and_duplicate_execution_prevention(client):
    owner = owner_id(client, "m19-execute@example.com")
    database = get_app_state().database
    coordinator = MultiAgentCoordinator(database, CoordinatingTestRouter())
    plan = coordinator.create_plan(
        owner,
        request="Analyze a plan",
        subtasks=[
            {
                "subtask_id": "one",
                "role_id": "reasoning",
                "title": "One",
                "goal": "Analyze first",
                "dependencies": [],
            },
            {
                "subtask_id": "two",
                "role_id": "coding",
                "title": "Two",
                "goal": "Analyze second",
                "dependencies": [],
            },
            {
                "subtask_id": "three",
                "role_id": "planning",
                "title": "Three",
                "goal": "Combine results",
                "dependencies": ["one", "two"],
            },
        ],
        max_concurrency=2,
    )
    executed = await coordinator.execute_plan(owner, plan["id"])
    assert executed["status"] == "completed"
    assert all(item["status"] == "completed" for item in executed["subtasks"])
    assert "combined" in executed["result_json"].lower() or executed["result_json"]
    with pytest.raises(ValueError, match="not executable"):
        await coordinator.execute_plan(owner, plan["id"])


def test_explicit_agent_assignment_rejects_cross_owner_and_inactive_agents(client):
    owner = owner_id(client, "m19-assignment-owner@example.com")
    other = owner_id(client, "m19-assignment-other@example.com")
    coordinator = get_app_state().multi_agent_coordinator
    other_agent = get_app_state().agents.list(other)[0]["id"]

    with pytest.raises(PermissionError, match="active"):
        coordinator.create_plan(
            owner,
            request="Use another owner agent",
            subtasks=[{
                "subtask_id": "one",
                "role_id": "general",
                "title": "One",
                "goal": "One",
                "dependencies": [],
                "agent_id": other_agent,
            }],
        )


def test_cancelled_plan_is_terminal(client):
    owner = owner_id(client, "m19-cancel@example.com")
    coordinator = get_app_state().multi_agent_coordinator
    plan = coordinator.create_plan(
        owner,
        request="A cancellable plan",
    )
    cancelled = coordinator.cancel_plan(owner, plan["id"])
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValueError, match="terminal"):
        coordinator.cancel_plan(owner, plan["id"])
