"""Bounded, process-local voice-session lifecycle; metadata only."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event, RLock
from time import monotonic
from uuid import UUID, uuid4

from backend.app.voice.contracts import VoiceSessionCreate, VoiceSessionMode, VoiceSessionSnapshot, VoiceSessionStatus


class VoiceSessionError(ValueError):
    """Safe domain error for invalid, expired, or inaccessible sessions."""


@dataclass
class _Session:
    session_id: UUID
    owner_id: str
    mode: VoiceSessionMode
    language_code: str
    use_memory: bool
    created_at: datetime
    expires_at: datetime
    deadline: float
    status: VoiceSessionStatus
    cancellation: Event


class VoiceSessionManager:
    """Thread-safe session registry with strict capacity and monotonic TTL."""

    def __init__(
        self,
        *,
        ttl_seconds: int = 900,
        max_sessions: int = 1_000,
        max_sessions_per_owner: int = 4,
        clock=monotonic,
    ) -> None:
        if not 30 <= ttl_seconds <= 3_600:
            raise ValueError("Voice session TTL must be between 30 and 3600 seconds")
        if not 1 <= max_sessions <= 100_000:
            raise ValueError("Voice session capacity is outside supported bounds")
        if not 1 <= max_sessions_per_owner <= 100:
            raise ValueError("Per-owner voice session capacity is outside supported bounds")
        self._ttl_seconds = ttl_seconds
        self._max_sessions = max_sessions
        self._max_sessions_per_owner = max_sessions_per_owner
        self._clock = clock
        self._sessions: dict[UUID, _Session] = {}
        self._lock = RLock()

    def create(self, owner_id: str, request: VoiceSessionCreate) -> VoiceSessionSnapshot:
        owner = owner_id.strip()
        if not owner or len(owner) > 200:
            raise VoiceSessionError("A valid authenticated owner is required")
        if not request.explicit_audio_consent:
            raise VoiceSessionError("Explicit audio consent is required")
        if request.mode != VoiceSessionMode.PUSH_TO_TALK:
            raise VoiceSessionError("Continuous voice sessions are not available")
        now = datetime.now(timezone.utc)
        with self._lock:
            self._expire_locked()
            # Closed/expired entries are no longer addressable; reclaim their metadata
            # before enforcing capacity so the registry cannot fill permanently.
            self._sessions = {
                session_id: session
                for session_id, session in self._sessions.items()
                if session.status == VoiceSessionStatus.ACTIVE
            }
            if len(self._sessions) >= self._max_sessions:
                raise VoiceSessionError("Voice session capacity is exhausted")
            owner_sessions = sum(
                session.owner_id == owner
                for session in self._sessions.values()
            )
            if owner_sessions >= self._max_sessions_per_owner:
                raise VoiceSessionError("Per-owner voice session capacity is exhausted")
            session = _Session(
                session_id=uuid4(), owner_id=owner, mode=request.mode,
                language_code=request.language_code, use_memory=request.use_memory,
                created_at=now, expires_at=now + timedelta(seconds=self._ttl_seconds),
                deadline=self._clock() + self._ttl_seconds,
                status=VoiceSessionStatus.ACTIVE,
                cancellation=Event(),
            )
            self._sessions[session.session_id] = session
            return self._snapshot(session)

    def get(self, owner_id: str, session_id: UUID) -> VoiceSessionSnapshot:
        with self._lock:
            session = self._owned_session(owner_id, session_id)
            self._expire_one_locked(session)
            if session.status != VoiceSessionStatus.ACTIVE:
                raise VoiceSessionError("Voice session is not active")
            return self._snapshot(session)

    def close(self, owner_id: str, session_id: UUID) -> VoiceSessionSnapshot:
        with self._lock:
            session = self._owned_session(owner_id, session_id)
            self._expire_one_locked(session)
            if session.status == VoiceSessionStatus.ACTIVE:
                session.status = VoiceSessionStatus.CLOSED
                session.cancellation.set()
            return self._snapshot(session)

    def revoke_owner(self, owner_id: str) -> int:
        """Close active sessions when the owning account session is revoked."""
        closed = 0
        with self._lock:
            for session in self._sessions.values():
                if session.owner_id == owner_id and session.status == VoiceSessionStatus.ACTIVE:
                    session.status = VoiceSessionStatus.CLOSED
                    session.cancellation.set()
                    closed += 1
        return closed

    def cancellation_event(self, owner_id: str, session_id: UUID) -> Event:
        """Return the cancellation signal for an active owner-scoped session."""
        with self._lock:
            session = self._owned_session(owner_id, session_id)
            self._expire_one_locked(session)
            if session.status != VoiceSessionStatus.ACTIVE:
                raise VoiceSessionError("Voice session is not active")
            return session.cancellation

    def _owned_session(self, owner_id: str, session_id: UUID) -> _Session:
        session = self._sessions.get(session_id)
        if session is None or session.owner_id != owner_id:
            raise VoiceSessionError("Voice session was not found")
        return session

    def _expire_locked(self) -> None:
        for session in self._sessions.values():
            self._expire_one_locked(session)

    def _expire_one_locked(self, session: _Session) -> None:
        if session.status == VoiceSessionStatus.ACTIVE and self._clock() >= session.deadline:
            session.status = VoiceSessionStatus.EXPIRED
            session.cancellation.set()

    @staticmethod
    def _snapshot(session: _Session) -> VoiceSessionSnapshot:
        return VoiceSessionSnapshot(
            session_id=session.session_id, status=session.status, mode=session.mode,
            language_code=session.language_code, use_memory=session.use_memory,
            created_at=session.created_at, expires_at=session.expires_at,
        )
