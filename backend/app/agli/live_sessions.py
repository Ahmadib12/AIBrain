"""Bounded, owner-scoped AGLI live-translation session lifecycle.

Session state and participant queues are process-local. Multi-worker deployments
must use sticky routing or a shared coordination backend before enabling this
transport across workers.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from threading import RLock
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.agli.contracts import DataClassification, ProcessingPreference


class LiveTranslationStatus(str, Enum):
    ACTIVE = "active"
    CLOSED = "closed"
    EXPIRED = "expired"


class LiveParticipantRole(str, Enum):
    SOURCE = "source"
    TARGET = "target"


class LiveTranslationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_language: str = Field(min_length=2, max_length=35)
    target_language: str = Field(min_length=2, max_length=35)
    translation_engine_id: str = Field(min_length=1, max_length=100)
    source_speech_provider_id: str = Field(min_length=1, max_length=100)
    target_speech_provider_id: str = Field(min_length=1, max_length=100)
    source_synthesis_provider_id: str = Field(min_length=1, max_length=100)
    target_synthesis_provider_id: str = Field(min_length=1, max_length=100)
    explicit_audio_consent: bool
    max_duration_seconds: int = Field(default=300, ge=30, le=900)
    data_classification: DataClassification = DataClassification.CONFIDENTIAL
    processing_preference: ProcessingPreference = ProcessingPreference.LOCAL_ONLY
    explicit_cloud_processing_consent: bool = False

    @field_validator("source_language", "target_language")
    @classmethod
    def normalize_language(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not all(part and part.isalnum() for part in normalized.split("-")):
            raise ValueError("Language code must use BCP 47-style segments")
        return normalized

    @field_validator(
        "translation_engine_id", "source_speech_provider_id",
        "target_speech_provider_id", "source_synthesis_provider_id",
        "target_synthesis_provider_id",
    )
    @classmethod
    def normalize_identity(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not normalized or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-_." for ch in normalized):
            raise ValueError("Invalid engine or provider identifier")
        return normalized

    @model_validator(mode="after")
    def validate_pair_and_processing_consent(self):
        if self.source_language == self.target_language:
            raise ValueError("Source and target languages must differ")
        if (
            self.processing_preference == ProcessingPreference.CLOUD_ALLOWED
            and not self.explicit_cloud_processing_consent
        ):
            raise ValueError(
                "Cloud-allowed processing requires the creator's separate explicit cloud consent"
            )
        return self


class LiveTranslationJoin(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    invitation_token: str = Field(min_length=32, max_length=128)
    explicit_audio_consent: bool
    explicit_cloud_processing_consent: bool = False


class LiveTranslationSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: UUID
    status: LiveTranslationStatus
    source_language: str
    target_language: str
    source_participant_connected: bool
    target_participant_connected: bool
    created_at: datetime
    expires_at: datetime


class LiveTranslationError(ValueError):
    """Sanitized session lifecycle or participant error."""


@dataclass(frozen=True)
class LiveTranslationRuntime:
    role: LiveParticipantRole
    source_language: str
    target_language: str
    translation_engine_id: str
    speech_provider_id: str
    synthesis_provider_id: str
    data_classification: DataClassification
    processing_preference: ProcessingPreference


@dataclass
class _Participant:
    user_id: str
    role: LiveParticipantRole
    audio_consent: bool
    audio_consent_at: datetime
    cloud_processing_consent: bool
    cloud_processing_consent_at: datetime | None
    outbound: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=16))
    connected: bool = False
    connection_token: str | None = None
    utterances: int = 0
    last_client_sequence: int = 0
    last_server_sequence: int = 0


@dataclass
class _LiveSession:
    session_id: UUID
    owner_id: str
    source_language: str
    target_language: str
    translation_engine_id: str
    source_speech_provider_id: str
    target_speech_provider_id: str
    source_synthesis_provider_id: str
    target_synthesis_provider_id: str
    data_classification: DataClassification
    processing_preference: ProcessingPreference
    requires_cloud_consent: bool
    invitation_digest: bytes
    created_at: datetime
    expires_at: datetime
    deadline: float
    status: LiveTranslationStatus
    participants: dict[str, _Participant]


class LiveTranslationLifecycleStore(Protocol):
    """Authoritative lifecycle boundary for AGLI live sessions.

    Implementations own creation, invitation redemption, participant consent,
    session status, expiry, and owner revocation. Transport queues, connection
    handles, and asyncio provider tasks deliberately remain outside this
    interface: they are worker-local resources and require a separate
    cross-worker transport coordinator.
    """

    def create(
        self, owner_id: str, request: LiveTranslationCreate
    ) -> tuple[LiveTranslationSnapshot, str]: ...

    def join(
        self, user_id: str, session_id: UUID, request: LiveTranslationJoin
    ) -> LiveTranslationSnapshot: ...

    def get(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot: ...

    def runtime(
        self, user_id: str, session_id: UUID
    ) -> LiveTranslationRuntime: ...

    def close(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot: ...

    def leave(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot: ...

    def revoke_owner(self, owner_id: str) -> int: ...



@dataclass(frozen=True)
class LiveTransportAttachment:
    """Opaque lease metadata; deliberately excludes worker-local queue handles."""

    user_id: str
    session_id: UUID
    connection_token: str
    peer_connected: bool
    next_client_sequence: int
    next_server_event_sequence: int


class LiveTranslationTransportCoordinator(Protocol):
    """WebSocket transport contract, independent of the lifecycle store."""

    def attach_transport(self, user_id: str, session_id: UUID) -> LiveTransportAttachment: ...

    def detach_transport(self, user_id: str, session_id: UUID, connection_token: str) -> None: ...

    def accept_client_sequence(
        self, user_id: str, session_id: UUID, sequence: int, connection_token: str
    ) -> int: ...

    def begin_utterance(self, user_id: str, session_id: UUID, connection_token: str) -> None: ...

    def register_pipeline_task(
        self, user_id: str, session_id: UUID, connection_token: str
    ) -> asyncio.Task: ...

    def unregister_pipeline_task(
        self, user_id: str, session_id: UUID, task: asyncio.Task
    ) -> None: ...

    async def publish_to_peer(
        self, user_id: str, session_id: UUID, event: dict, connection_token: str
    ) -> None: ...

    def next_server_sequence(
        self, user_id: str, session_id: UUID, connection_token: str
    ) -> int: ...

    async def receive_event(
        self, user_id: str, session_id: UUID, connection_token: str, timeout: float
    ) -> dict: ...


class AsyncLiveTranslationTransportCoordinator(Protocol):
    """Awaitable transport boundary for local and distributed WebSocket adapters."""

    async def attach_transport(self, user_id: str, session_id: UUID) -> LiveTransportAttachment: ...
    async def detach_transport(self, user_id: str, session_id: UUID, connection_token: str) -> None: ...
    async def accept_client_sequence(self, user_id: str, session_id: UUID, sequence: int, connection_token: str) -> int: ...
    async def begin_utterance(self, user_id: str, session_id: UUID, connection_token: str) -> None: ...
    async def register_pipeline_task(self, user_id: str, session_id: UUID, connection_token: str) -> asyncio.Task: ...
    async def unregister_pipeline_task(self, user_id: str, session_id: UUID, task: asyncio.Task) -> None: ...
    async def publish_to_peer(self, user_id: str, session_id: UUID, event: dict, connection_token: str) -> None: ...
    async def next_server_sequence(self, user_id: str, session_id: UUID, connection_token: str) -> int: ...
    async def receive_event(self, user_id: str, session_id: UUID, connection_token: str, timeout: float) -> dict: ...
    async def acknowledge_event(self, user_id: str, session_id: UUID, connection_token: str, event_id: str) -> None: ...
    async def wait_for_failure(self, user_id: str, session_id: UUID, connection_token: str) -> None: ...


class InMemoryAsyncLiveTranslationTransportAdapter:
    """Async facade preserving the in-memory manager's existing semantics."""

    def __init__(self, manager: LiveTranslationTransportCoordinator) -> None:
        self._manager = manager

    async def attach_transport(self, user_id: str, session_id: UUID) -> LiveTransportAttachment:
        return self._manager.attach_transport(user_id, session_id)

    async def detach_transport(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        self._manager.detach_transport(user_id, session_id, connection_token)

    async def accept_client_sequence(self, user_id: str, session_id: UUID, sequence: int, connection_token: str) -> int:
        return self._manager.accept_client_sequence(user_id, session_id, sequence, connection_token)

    async def begin_utterance(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        self._manager.begin_utterance(user_id, session_id, connection_token)

    async def register_pipeline_task(self, user_id: str, session_id: UUID, connection_token: str) -> asyncio.Task:
        return self._manager.register_pipeline_task(user_id, session_id, connection_token)

    async def unregister_pipeline_task(self, user_id: str, session_id: UUID, task: asyncio.Task) -> None:
        self._manager.unregister_pipeline_task(user_id, session_id, task)

    async def publish_to_peer(self, user_id: str, session_id: UUID, event: dict, connection_token: str) -> None:
        await self._manager.publish_to_peer(user_id, session_id, event, connection_token)

    async def next_server_sequence(self, user_id: str, session_id: UUID, connection_token: str) -> int:
        return self._manager.next_server_sequence(user_id, session_id, connection_token)

    async def receive_event(self, user_id: str, session_id: UUID, connection_token: str, timeout: float) -> dict:
        return await self._manager.receive_event(user_id, session_id, connection_token, timeout)

    async def acknowledge_event(self, user_id: str, session_id: UUID, connection_token: str, event_id: str) -> None:
        # Local queues do not require an acknowledgement handshake.
        return None

    async def wait_for_failure(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        # The process-local adapter has no background lease-renewal failure mode.
        await asyncio.Future()


class AsyncLiveTranslationLifecycleStore(Protocol):
    """Async lifecycle API shared by local and remote persistence adapters."""

    async def create(self, owner_id: str, request: LiveTranslationCreate) -> tuple[LiveTranslationSnapshot, str]: ...
    async def join(self, user_id: str, session_id: UUID, request: LiveTranslationJoin) -> LiveTranslationSnapshot: ...
    async def get(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot: ...
    async def runtime(self, user_id: str, session_id: UUID) -> LiveTranslationRuntime: ...
    async def close(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot: ...
    async def leave(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot: ...
    async def revoke_owner(self, owner_id: str) -> int: ...


class InMemoryAsyncLiveTranslationLifecycleAdapter:
    """Async facade over the existing process-local lifecycle manager."""

    def __init__(self, manager: "LiveTranslationSessionManager") -> None:
        self._manager = manager

    async def create(self, owner_id: str, request: LiveTranslationCreate):
        return self._manager.create(owner_id, request)

    async def join(self, user_id: str, session_id: UUID, request: LiveTranslationJoin):
        return self._manager.join(user_id, session_id, request)

    async def get(self, user_id: str, session_id: UUID):
        return self._manager.get(user_id, session_id)

    async def runtime(self, user_id: str, session_id: UUID):
        return self._manager.runtime(user_id, session_id)

    async def close(self, user_id: str, session_id: UUID):
        return self._manager.close(user_id, session_id)

    async def leave(self, user_id: str, session_id: UUID):
        return self._manager.leave(user_id, session_id)

    async def revoke_owner(self, owner_id: str):
        return self._manager.revoke_owner(owner_id)


class LiveTranslationSessionManager:
    """Two-party, invitation-based session registry with bounded resources."""

    def __init__(
        self,
        *,
        max_sessions: int = 500,
        max_sessions_per_owner: int = 3,
        clock=monotonic,
    ) -> None:
        if not 1 <= max_sessions <= 10_000:
            raise ValueError("Live translation capacity is outside supported bounds")
        if not 1 <= max_sessions_per_owner <= 20:
            raise ValueError("Per-owner live translation capacity is outside supported bounds")
        self._max_sessions = max_sessions
        self._max_sessions_per_owner = max_sessions_per_owner
        self._clock = clock
        self._sessions: dict[UUID, _LiveSession] = {}
        self._pipeline_tasks: dict[tuple[UUID, str], set[asyncio.Task]] = {}
        self._lock = RLock()

    def create(self, owner_id: str, request: LiveTranslationCreate) -> tuple[LiveTranslationSnapshot, str]:
        owner = owner_id.strip()
        if not owner or len(owner) > 200:
            raise LiveTranslationError("An authenticated owner is required")
        if not request.explicit_audio_consent:
            raise LiveTranslationError("Explicit audio consent is required")
        now = datetime.now(timezone.utc)
        invitation = secrets.token_urlsafe(32)
        with self._lock:
            self._expire_locked()
            self._prune_locked()
            if len(self._sessions) >= self._max_sessions:
                raise LiveTranslationError("Live translation capacity is exhausted")
            owned = sum(
                session.owner_id == owner and session.status == LiveTranslationStatus.ACTIVE
                for session in self._sessions.values()
            )
            if owned >= self._max_sessions_per_owner:
                raise LiveTranslationError("Per-owner live translation capacity is exhausted")
            session_id = uuid4()
            session = _LiveSession(
                session_id=session_id,
                owner_id=owner,
                source_language=request.source_language,
                target_language=request.target_language,
                translation_engine_id=request.translation_engine_id,
                source_speech_provider_id=request.source_speech_provider_id,
                target_speech_provider_id=request.target_speech_provider_id,
                source_synthesis_provider_id=request.source_synthesis_provider_id,
                target_synthesis_provider_id=request.target_synthesis_provider_id,
                data_classification=request.data_classification,
                processing_preference=request.processing_preference,
                requires_cloud_consent=(request.processing_preference == ProcessingPreference.CLOUD_ALLOWED),
                invitation_digest=hashlib.sha256(invitation.encode("utf-8")).digest(),
                created_at=now,
                expires_at=now + timedelta(seconds=request.max_duration_seconds),
                deadline=self._clock() + request.max_duration_seconds,
                status=LiveTranslationStatus.ACTIVE,
                participants={
                    owner: _Participant(
                        user_id=owner,
                        role=LiveParticipantRole.SOURCE,
                        audio_consent=True,
                        audio_consent_at=now,
                        cloud_processing_consent=request.explicit_cloud_processing_consent,
                        cloud_processing_consent_at=now if request.explicit_cloud_processing_consent else None,
                    )
                },
            )
            self._sessions[session_id] = session
            return self._snapshot(session), invitation

    def join(self, user_id: str, session_id: UUID, request: LiveTranslationJoin) -> LiveTranslationSnapshot:
        user = user_id.strip()
        if not user or len(user) > 200:
            raise LiveTranslationError("An authenticated participant is required")
        if not request.explicit_audio_consent:
            raise LiveTranslationError("Each participant must explicitly consent to audio processing")
        digest = hashlib.sha256(request.invitation_token.encode("utf-8")).digest()
        with self._lock:
            session = self._active(session_id)
            if user == session.owner_id:
                raise LiveTranslationError("Session owner is already a participant")
            if user in session.participants:
                raise LiveTranslationError("Participant has already joined")
            if len(session.participants) >= 2:
                raise LiveTranslationError("Live translation session is full")
            if not hmac.compare_digest(digest, session.invitation_digest):
                raise LiveTranslationError("Invitation is invalid")
            if session.requires_cloud_consent and not request.explicit_cloud_processing_consent:
                raise LiveTranslationError("Each participant must explicitly consent to cloud processing")
            session.invitation_digest = b""
            consented_at = datetime.now(timezone.utc)
            session.participants[user] = _Participant(
                user_id=user,
                role=LiveParticipantRole.TARGET,
                audio_consent=True,
                audio_consent_at=consented_at,
                cloud_processing_consent=request.explicit_cloud_processing_consent,
                cloud_processing_consent_at=(
                    consented_at if request.explicit_cloud_processing_consent else None
                ),
            )
            return self._snapshot(session)

    def get(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot:
        with self._lock:
            session = self._active(session_id)
            if user_id not in session.participants:
                raise LiveTranslationError("Live translation session was not found")
            return self._snapshot(session)

    def runtime(self, user_id: str, session_id: UUID) -> LiveTranslationRuntime:
        """Return the exact server-selected pipeline for one authenticated participant."""
        with self._lock:
            session = self._active(session_id)
            participant = session.participants.get(user_id)
            if participant is None or not participant.audio_consent:
                raise LiveTranslationError("Participant audio consent is required")
            if session.requires_cloud_consent and not participant.cloud_processing_consent:
                raise LiveTranslationError("Participant cloud-processing consent is required")
            if participant.role == LiveParticipantRole.SOURCE:
                return LiveTranslationRuntime(
                    role=participant.role,
                    source_language=session.source_language,
                    target_language=session.target_language,
                    translation_engine_id=session.translation_engine_id,
                    speech_provider_id=session.source_speech_provider_id,
                    synthesis_provider_id=session.target_synthesis_provider_id,
                    data_classification=session.data_classification,
                    processing_preference=session.processing_preference,
                )
            return LiveTranslationRuntime(
                role=participant.role,
                source_language=session.target_language,
                target_language=session.source_language,
                translation_engine_id=session.translation_engine_id,
                speech_provider_id=session.target_speech_provider_id,
                synthesis_provider_id=session.source_synthesis_provider_id,
                data_classification=session.data_classification,
                processing_preference=session.processing_preference,
            )

    def attach(self, user_id: str, session_id: UUID) -> tuple[_Participant, _Participant]:
        with self._lock:
            session = self._active(session_id)
            participant = session.participants.get(user_id)
            if participant is None:
                raise LiveTranslationError("Live translation session was not found")
            peer = next((p for uid, p in session.participants.items() if uid != user_id), None)
            if peer is None:
                raise LiveTranslationError("The other participant has not joined")
            if participant.connected:
                raise LiveTranslationError("Participant already has an active transport")
            participant.connected = True
            participant.connection_token = secrets.token_urlsafe(32)
            if peer.connected:
                try:
                    peer.outbound.put_nowait({
                        "type": "participant.connected",
                        "next_client_sequence": peer.last_client_sequence + 1,
                    })
                except asyncio.QueueFull:
                    participant.connected = False
                    participant.connection_token = None
                    raise LiveTranslationError("Participant notification queue is full") from None
            return participant, peer


    def attach_transport(self, user_id: str, session_id: UUID) -> LiveTransportAttachment:
        participant, peer = self.attach(user_id, session_id)
        token = participant.connection_token
        if token is None:
            self.detach(user_id, session_id)
            raise LiveTranslationError("Transport attachment could not be established")
        return LiveTransportAttachment(
            user_id=user_id,
            session_id=session_id,
            connection_token=token,
            peer_connected=peer.connected,
            next_client_sequence=participant.last_client_sequence + 1,
            next_server_event_sequence=participant.last_server_sequence + 1,
        )

    def detach_transport(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        self.detach(user_id, session_id, connection_token)

    async def receive_event(
        self, user_id: str, session_id: UUID, connection_token: str, timeout: float
    ) -> dict:
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise LiveTranslationError("Invalid transport receive timeout")
        with self._lock:
            session = self._sessions.get(session_id)
            participant = session.participants.get(user_id) if session else None
            if participant is None or not self._owns_connection(participant, connection_token):
                raise LiveTranslationError("Transport attachment is stale")
            queue = participant.outbound
        event = await asyncio.wait_for(queue.get(), timeout=timeout)
        with self._lock:
            session = self._sessions.get(session_id)
            participant = session.participants.get(user_id) if session else None
            if participant is None or not self._owns_connection(participant, connection_token):
                raise LiveTranslationError("Transport attachment is stale")
        return event

    def next_server_sequence(self, user_id: str, session_id: UUID, connection_token: str | None = None) -> int:
        """Allocate the next ordered outbound event/audio sequence for a participant.

        Terminal session notifications must remain sequenceable after consent revocation
        has closed the session and marked its transports disconnected.
        """
        with self._lock:
            session = self._sessions.get(session_id)
            participant = session.participants.get(user_id) if session is not None else None
            if participant is None:
                raise LiveTranslationError("Live translation session was not found")
            if connection_token is not None and (
                participant.connection_token is None
                or not secrets.compare_digest(participant.connection_token, connection_token)
            ):
                raise LiveTranslationError("Transport attachment is stale")
            participant.last_server_sequence += 1
            return participant.last_server_sequence

    def accept_client_sequence(self, user_id: str, session_id: UUID, sequence: int, connection_token: str | None = None) -> int:
        """Accept exactly the next frame sequence; reject replay, gaps, and stale reconnects."""
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
            raise LiveTranslationError("Invalid client frame sequence")
        with self._lock:
            session = self._active(session_id)
            participant = session.participants.get(user_id)
            if participant is None or not participant.connected:
                raise LiveTranslationError("Participant is not connected")
            if connection_token is not None and not self._owns_connection(participant, connection_token):
                raise LiveTranslationError("Transport attachment is stale")
            if sequence != participant.last_client_sequence + 1:
                raise LiveTranslationError("Client frame sequence is stale or out of order")
            participant.last_client_sequence = sequence
            return sequence + 1

    def register_pipeline_task(self, user_id: str, session_id: UUID, connection_token: str | None = None) -> asyncio.Task:
        """Register the current utterance task so lifecycle changes can cancel providers."""
        task = asyncio.current_task()
        if task is None:
            raise LiveTranslationError("An asynchronous pipeline task is required")
        with self._lock:
            session = self._active(session_id)
            participant = session.participants.get(user_id)
            if participant is None or not participant.audio_consent:
                raise LiveTranslationError("Participant audio consent is required")
            if connection_token is not None and not self._owns_connection(participant, connection_token):
                raise LiveTranslationError("Transport attachment is stale")
            self._pipeline_tasks.setdefault((session_id, user_id), set()).add(task)
        return task

    def unregister_pipeline_task(
        self, user_id: str, session_id: UUID, task: asyncio.Task
    ) -> None:
        with self._lock:
            key = (session_id, user_id)
            tasks = self._pipeline_tasks.get(key)
            if tasks is not None:
                tasks.discard(task)
                if not tasks:
                    self._pipeline_tasks.pop(key, None)

    def _cancel_pipeline_tasks_locked(
        self, session_id: UUID, user_id: str | None = None
    ) -> None:
        keys = (
            [(session_id, user_id)]
            if user_id is not None
            else [key for key in self._pipeline_tasks if key[0] == session_id]
        )
        for key in keys:
            for task in self._pipeline_tasks.pop(key, set()):
                if not task.done():
                    task.cancel()

    def begin_utterance(self, user_id: str, session_id: UUID, connection_token: str | None = None) -> None:
        """Apply a hard per-participant utterance quota for each live session."""
        with self._lock:
            session = self._active(session_id)
            participant = session.participants.get(user_id)
            if participant is None or not participant.connected:
                raise LiveTranslationError("Participant is not connected")
            if connection_token is not None and not self._owns_connection(participant, connection_token):
                raise LiveTranslationError("Transport attachment is stale")
            if participant.utterances >= 120:
                raise LiveTranslationError("Participant utterance quota is exhausted")
            participant.utterances += 1

    def detach(self, user_id: str, session_id: UUID, connection_token: str | None = None) -> None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None and user_id in session.participants:
                participant = session.participants[user_id]
                if connection_token is not None and not self._owns_connection(participant, connection_token):
                    return
                participant.connected = False
                participant.connection_token = None
                self._cancel_pipeline_tasks_locked(session_id, user_id)
                # Never replay queued transcript/audio/control events into a new
                # transport after reconnect. Sequence cursors remain monotonic.
                while True:
                    try:
                        participant.outbound.get_nowait()
                    except asyncio.QueueEmpty:
                        break

    async def publish_to_peer(self, user_id: str, session_id: UUID, event: dict, connection_token: str | None = None) -> None:
        # Queue insertion is deliberately non-blocking and occurs under the same
        # lock as detach(). This closes the check-then-await race where an event
        # could be enqueued after detach had drained the queue.
        with self._lock:
            session = self._active(session_id)
            participant = session.participants.get(user_id)
            if participant is None:
                raise LiveTranslationError("Live translation session was not found")
            if connection_token is not None and not self._owns_connection(participant, connection_token):
                raise LiveTranslationError("Transport attachment is stale")
            peer = next((p for uid, p in session.participants.items() if uid != user_id), None)
            if peer is None or not peer.connected:
                raise LiveTranslationError("The other participant is not connected")
            try:
                peer.outbound.put_nowait(event)
            except asyncio.QueueFull:
                raise LiveTranslationError("Peer delivery queue remained full") from None

    def close(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot:
        with self._lock:
            session = self._active(session_id)
            if user_id not in session.participants:
                raise LiveTranslationError("Live translation session was not found")
            if user_id != session.owner_id:
                raise LiveTranslationError("Only the session owner may close the session")
            session.status = LiveTranslationStatus.CLOSED
            self._cancel_pipeline_tasks_locked(session_id)
            self._revoke_all_consent(session)
            self._notify_closed(session)
            return self._snapshot(session)

    def leave(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot:
        """Any participant can withdraw consent and terminate the shared session."""
        with self._lock:
            session = self._active(session_id)
            if user_id not in session.participants:
                raise LiveTranslationError("Live translation session was not found")
            session.status = LiveTranslationStatus.CLOSED
            self._cancel_pipeline_tasks_locked(session_id)
            self._revoke_all_consent(session)
            self._notify_closed(session)
            return self._snapshot(session)

    def revoke_owner(self, owner_id: str) -> int:
        closed = 0
        with self._lock:
            for session in self._sessions.values():
                if session.owner_id == owner_id and session.status == LiveTranslationStatus.ACTIVE:
                    session.status = LiveTranslationStatus.CLOSED
                    self._cancel_pipeline_tasks_locked(session.session_id)
                    self._revoke_all_consent(session)
                    self._notify_closed(session)
                    closed += 1
        return closed

    @staticmethod
    def _owns_connection(participant: _Participant, connection_token: str) -> bool:
        return bool(
            participant.connected
            and participant.connection_token is not None
            and secrets.compare_digest(participant.connection_token, connection_token)
        )

    def _active(self, session_id: UUID) -> _LiveSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise LiveTranslationError("Live translation session was not found")
        if session.status == LiveTranslationStatus.ACTIVE and self._clock() >= session.deadline:
            session.status = LiveTranslationStatus.EXPIRED
            self._cancel_pipeline_tasks_locked(session_id)
            self._revoke_all_consent(session)
            self._notify_closed(session)
        if session.status != LiveTranslationStatus.ACTIVE:
            raise LiveTranslationError("Live translation session is not active")
        return session

    def _expire_locked(self) -> None:
        for session in self._sessions.values():
            if session.status == LiveTranslationStatus.ACTIVE and self._clock() >= session.deadline:
                session.status = LiveTranslationStatus.EXPIRED
                self._cancel_pipeline_tasks_locked(session.session_id)
                self._revoke_all_consent(session)
                self._notify_closed(session)

    def _prune_locked(self) -> None:
        self._sessions = {
            session_id: session
            for session_id, session in self._sessions.items()
            if session.status == LiveTranslationStatus.ACTIVE
        }

    @staticmethod
    def _revoke_all_consent(session: _LiveSession) -> None:
        for participant in session.participants.values():
            participant.audio_consent = False
            participant.cloud_processing_consent = False
            participant.connected = False

    @staticmethod
    def _notify_closed(session: _LiveSession) -> None:
        for participant in session.participants.values():
            try:
                participant.outbound.put_nowait({"type": "session.closed"})
            except asyncio.QueueFull:
                # Closing is fail-safe even if a bounded queue is full.
                pass

    @staticmethod
    def _snapshot(session: _LiveSession) -> LiveTranslationSnapshot:
        return LiveTranslationSnapshot(
            session_id=session.session_id,
            status=session.status,
            source_language=session.source_language,
            target_language=session.target_language,
            source_participant_connected=any(
                p.role == LiveParticipantRole.SOURCE and p.connected
                for p in session.participants.values()
            ),
            target_participant_connected=any(
                p.role == LiveParticipantRole.TARGET and p.connected
                for p in session.participants.values()
            ),
            created_at=session.created_at,
            expires_at=session.expires_at,
        )
