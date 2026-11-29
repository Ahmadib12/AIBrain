from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentRole:
    role_id: str
    name: str
    description: str
    required_capabilities: tuple[str, ...]
    preferred_capabilities: tuple[str, ...]


class AgentRoleRegistry:
    def __init__(self) -> None:
        self._roles = {
            "general": AgentRole("general", "General Assistant", "Coordinates general work", ("text_generation",), ("chat_completion",)),
            "research": AgentRole("research", "Research Agent", "Finds and synthesizes sources", ("text_generation", "research.read"), ("chat_completion",)),
            "planning": AgentRole("planning", "Planning Agent", "Decomposes work and dependencies", ("text_generation",), ("chat_completion",)),
            "reasoning": AgentRole("reasoning", "Reasoning Agent", "Analyzes and resolves uncertainty", ("text_generation",), ("chat_completion",)),
            "coding": AgentRole("coding", "Coding Agent", "Implements and reviews software", ("text_generation", "files.read"), ("coding", "chat_completion")),
            "cybersecurity": AgentRole("cybersecurity", "Cybersecurity Agent", "Reviews security risks", ("text_generation",), ("security_analysis", "chat_completion")),
            "communication": AgentRole("communication", "Communication Agent", "Writes and translates communication", ("text_generation",), ("translation", "chat_completion")),
            "productivity": AgentRole("productivity", "Productivity Agent", "Organizes tasks and routines", ("text_generation", "notes.read", "calendar.read"), ("chat_completion",)),
            "memory": AgentRole("memory", "Memory and Context Agent", "Retrieves and manages approved context", ("text_generation", "notes.read"), ("memory", "chat_completion")),
        }

    def get(self, role_id: str) -> AgentRole | None:
        return self._roles.get(role_id)

    def list(self) -> tuple[AgentRole, ...]:
        return tuple(self._roles[key] for key in sorted(self._roles))

    def register(self, role: AgentRole) -> None:
        if not role.role_id or role.role_id in self._roles:
            raise ValueError("Agent role ID is invalid or already registered")
        self._roles[role.role_id] = role

    def infer_role(self, request: str) -> str:
        text = request.lower()
        if any(word in text for word in ("security", "vulnerability", "cyber")):
            return "cybersecurity"
        if any(word in text for word in ("code", "software", "debug", "implement", "python")):
            return "coding"
        if any(word in text for word in ("research", "sources", "investigate")):
            return "research"
        if any(word in text for word in ("plan", "roadmap", "steps", "dependencies")):
            return "planning"
        if any(word in text for word in ("translate", "write", "email", "message")):
            return "communication"
        if any(word in text for word in ("memory", "remember", "context")):
            return "memory"
        if any(word in text for word in ("calendar", "schedule", "productivity")):
            return "productivity"
        if any(word in text for word in ("reason", "analyze", "compare")):
            return "reasoning"
        return "general"
