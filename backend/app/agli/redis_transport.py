"""Redis-backed AGLI lifecycle, transport, cancellation and recovery state.

AppState composes these adapters when AGLI_LIVE_BACKEND=redis. Redis stores
bounded session/consent metadata, invitation digests, owner indexes, leases,
sequence cursors, encrypted peer identities, and transport recovery metadata.
It never stores audio, transcripts, synthesized media, raw invitation tokens,
or provider credentials. Peer media delivery uses transient acknowledged
Pub/Sub and is not durable or replayable.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import asyncio
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID, uuid4

from redis.asyncio import Redis
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from redis.exceptions import RedisError

from backend.app.agli.live_sessions import (
    AsyncLiveTranslationLifecycleStore, LiveParticipantRole, LiveTranslationCreate, LiveTranslationError,
    LiveTranslationJoin, LiveTranslationRuntime, LiveTranslationSnapshot,
    LiveTranslationStatus,
)
from backend.app.agli.contracts import DataClassification, ProcessingPreference



_PROVISION_SESSION = """
if redis.call('EXISTS', KEYS[1]) == 1 then return {'exists'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(ARGV[#ARGV]) <= now_ms then return {'expired'} end
for index = 1, #ARGV - 1, 2 do
  redis.call('HSET', KEYS[1], ARGV[index], ARGV[index + 1])
end
redis.call('PEXPIREAT', KEYS[1], tonumber(ARGV[#ARGV]))
return {'ok'}
"""

_JOIN_SESSION = """
if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then return {'expired'} end
if redis.call('HGET', KEYS[1], 'invitation_digest') ~= ARGV[1] then return {'invitation'} end
local prefix = ARGV[2]
if redis.call('HGET', KEYS[1], 'owner_key') == prefix then return {'owner'} end
if redis.call('HGET', KEYS[1], prefix .. ':participant') == '1' then return {'duplicate'} end
if tonumber(redis.call('HGET', KEYS[1], 'participant_count') or '0') >= 2 then return {'full'} end
if ARGV[3] ~= '1' then return {'consent'} end
if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and ARGV[4] ~= '1' then return {'cloud_consent'} end
redis.call('HSET', KEYS[1],
  'invitation_digest', '',
  'participant_count', '2',
  prefix .. ':participant', '1',
  prefix .. ':role', 'target',
  prefix .. ':audio_consent', '1',
  prefix .. ':audio_consent_at_ms', tostring(now_ms),
  prefix .. ':cloud_consent', ARGV[4],
  prefix .. ':cloud_consent_at_ms', ARGV[5],
  prefix .. ':transport_state', 'pending',
  prefix .. ':transport_recovery_generation', '0',
  'identity:' .. prefix, ARGV[6])
return {'ok'}
"""


_READ_SESSION = """
local status = redis.call('HGET', KEYS[1], 'status')
if not status then return {'missing'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms and status == 'active' then
  redis.call('HSET', KEYS[1], 'status', 'expired', 'closed_at_ms', tostring(now_ms))
  local fields = redis.call('HKEYS', KEYS[1])
  for _, field in ipairs(fields) do
    if string.sub(field, 1, 9) == 'identity:' then redis.call('HDEL', KEYS[1], field) end
  end
  status = 'expired'
end
if status ~= 'active' then return {status} end
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], prefix .. ':participant') ~= '1' then return {'forbidden'} end
-- Persist worker-crash lease expiry only after participant membership is
-- established. Removing the expired token fences the old worker before any
-- replacement connection is issued.
local fields = redis.call('HKEYS', KEYS[1])
for _, field in ipairs(fields) do
  if string.sub(field, -15) == ':lease_until_ms' then
    local until_ms = tonumber(redis.call('HGET', KEYS[1], field) or '0')
    if until_ms > 0 and until_ms <= now_ms then
      local participant = string.sub(field, 1, string.len(field) - 15)
      if redis.call('HGET', KEYS[1], participant .. ':lease_token') then
        redis.call('HDEL', KEYS[1], participant .. ':lease_token')
        redis.call('HSET', KEYS[1],
          participant .. ':transport_state', 'disconnected',
          participant .. ':transport_disconnect_reason', 'lease_expired',
          participant .. ':transport_disconnected_at_ms', tostring(now_ms))
      end
    end
  end
end
local values = redis.call('HGETALL', KEYS[1])
return {'ok', unpack(values)}
"""

_CLOSE_SESSION = """
if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then
  redis.call('HSET', KEYS[1], 'status', 'expired', 'closed_at_ms', tostring(now_ms))
  local fields = redis.call('HKEYS', KEYS[1])
  for _, field in ipairs(fields) do
    if string.sub(field, 1, 9) == 'identity:' then redis.call('HDEL', KEYS[1], field) end
  end
  return {'expired'}
end
local actor = ARGV[1]
if redis.call('HGET', KEYS[1], actor .. ':participant') ~= '1' then return {'forbidden'} end
if ARGV[2] == 'owner' and redis.call('HGET', KEYS[1], 'owner_key') ~= actor then return {'forbidden'} end
if ARGV[2] == 'owner' and ARGV[3] ~= 'owner_close' and ARGV[3] ~= 'owner_revoke' then return {'forbidden'} end
redis.call('HSET', KEYS[1], 'status', 'closed', 'closed_at_ms', tostring(now_ms), 'close_reason', ARGV[3], 'invitation_digest', '')
local fields = redis.call('HKEYS', KEYS[1])
for _, field in ipairs(fields) do
  if string.sub(field, 1, 9) == 'identity:' then redis.call('HDEL', KEYS[1], field) end
end
local generation = redis.call('HINCRBY', KEYS[1], 'cancellation_generation', 1)
redis.call('PUBLISH', ARGV[4], tostring(generation))
return {'ok', tostring(generation)}
"""

_ACQUIRE = """
local status = redis.call('HGET', KEYS[1], 'status')
if not status then return {'missing'} end
if status ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
local expires_at = tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0')
if expires_at <= now_ms then return {'expired'} end
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], prefix .. ':participant') ~= '1' then return {'forbidden'} end
if redis.call('HGET', KEYS[1], prefix .. ':audio_consent') ~= '1' then return {'consent'} end
if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and redis.call('HGET', KEYS[1], prefix .. ':cloud_consent') ~= '1' then return {'consent'} end
local old_until = tonumber(redis.call('HGET', KEYS[1], prefix .. ':lease_until_ms') or '0')
if old_until > now_ms then return {'busy'} end
local lease_until = now_ms + tonumber(ARGV[3])
local previous_state = redis.call('HGET', KEYS[1], prefix .. ':transport_state')
if previous_state == 'connected' and old_until > 0 then
  previous_state = 'disconnected'
  redis.call('HSET', KEYS[1],
    prefix .. ':transport_state', 'disconnected',
    prefix .. ':transport_disconnect_reason', 'lease_expired',
    prefix .. ':transport_disconnected_at_ms', tostring(now_ms))
end
if previous_state == 'disconnected' then
  redis.call('HINCRBY', KEYS[1], prefix .. ':transport_recovery_generation', 1)
  redis.call('HSET', KEYS[1],
    prefix .. ':transport_last_recovery_at_ms', tostring(now_ms),
    prefix .. ':transport_last_recovery_reason',
      redis.call('HGET', KEYS[1], prefix .. ':transport_disconnect_reason') or 'unknown')
end
redis.call('HSET', KEYS[1],
  prefix .. ':lease_token', ARGV[2],
  prefix .. ':lease_until_ms', tostring(lease_until),
  prefix .. ':transport_state', 'connected')
redis.call('HDEL', KEYS[1], prefix .. ':transport_disconnected_at_ms')
local client_seq = tonumber(redis.call('HGET', KEYS[1], prefix .. ':client_sequence') or '0')
local server_seq = tonumber(redis.call('HGET', KEYS[1], prefix .. ':server_sequence') or '0')
return {'ok', tostring(client_seq + 1), tostring(server_seq + 1), tostring(lease_until)}
"""

_RENEW = """
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then return {'expired'} end
if redis.call('HGET', KEYS[1], prefix .. ':lease_token') ~= ARGV[2] then return {'stale'} end
if tonumber(redis.call('HGET', KEYS[1], prefix .. ':lease_until_ms') or '0') <= now_ms then return {'stale'} end
if redis.call('HGET', KEYS[1], prefix .. ':audio_consent') ~= '1' then return {'consent'} end
if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and redis.call('HGET', KEYS[1], prefix .. ':cloud_consent') ~= '1' then return {'consent'} end
local lease_until = math.min(now_ms + tonumber(ARGV[3]), tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms')))
redis.call('HSET', KEYS[1], prefix .. ':lease_until_ms', tostring(lease_until))
return {'ok', tostring(lease_until)}
"""

_RELEASE = """
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], prefix .. ':lease_token') ~= ARGV[2] then
  return 0
end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
redis.call('HDEL', KEYS[1], prefix .. ':lease_token', prefix .. ':lease_until_ms')
redis.call('HSET', KEYS[1],
  prefix .. ':transport_state', 'disconnected',
  prefix .. ':transport_disconnect_reason', 'transport_detached',
  prefix .. ':transport_disconnected_at_ms', tostring(now_ms))
return 1
"""


_BEGIN_UTTERANCE = """
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then return {'expired'} end
if redis.call('HGET', KEYS[1], prefix .. ':participant') ~= '1' then return {'forbidden'} end
if redis.call('HGET', KEYS[1], prefix .. ':lease_token') ~= ARGV[2] then return {'stale'} end
if tonumber(redis.call('HGET', KEYS[1], prefix .. ':lease_until_ms') or '0') <= now_ms then return {'stale'} end
if redis.call('HGET', KEYS[1], prefix .. ':audio_consent') ~= '1' then return {'consent'} end
if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and redis.call('HGET', KEYS[1], prefix .. ':cloud_consent') ~= '1' then return {'consent'} end
local used = tonumber(redis.call('HGET', KEYS[1], prefix .. ':utterances') or '0')
local limit = tonumber(ARGV[3])
if used >= limit then return {'quota'} end
used = redis.call('HINCRBY', KEYS[1], prefix .. ':utterances', 1)
return {'ok', tostring(used), tostring(limit - used)}
"""

_ACCEPT_CLIENT = """
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then return {'expired'} end
if redis.call('HGET', KEYS[1], prefix .. ':lease_token') ~= ARGV[2] then return {'stale'} end
if tonumber(redis.call('HGET', KEYS[1], prefix .. ':lease_until_ms') or '0') <= now_ms then return {'stale'} end
if redis.call('HGET', KEYS[1], prefix .. ':audio_consent') ~= '1' then return {'consent'} end
if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and redis.call('HGET', KEYS[1], prefix .. ':cloud_consent') ~= '1' then return {'consent'} end
local current = tonumber(redis.call('HGET', KEYS[1], prefix .. ':client_sequence') or '0')
local requested = tonumber(ARGV[3])
if not requested or requested ~= current + 1 then return {'sequence'} end
redis.call('HSET', KEYS[1], prefix .. ':client_sequence', tostring(requested))
return {'ok', tostring(requested + 1)}
"""


_PUBLISH_PEER_EVENT = """
local status = redis.call('HGET', KEYS[1], 'status')
if status ~= 'active' then return {'inactive'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then return {'expired'} end
local sender = ARGV[1]
local recipient = ARGV[3]
if redis.call('HGET', KEYS[1], sender .. ':participant') ~= '1' or redis.call('HGET', KEYS[1], recipient .. ':participant') ~= '1' then return {'forbidden'} end
if redis.call('HGET', KEYS[1], sender .. ':audio_consent') ~= '1' or redis.call('HGET', KEYS[1], recipient .. ':audio_consent') ~= '1' then return {'consent'} end
if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and (redis.call('HGET', KEYS[1], sender .. ':cloud_consent') ~= '1' or redis.call('HGET', KEYS[1], recipient .. ':cloud_consent') ~= '1') then return {'consent'} end
if redis.call('HGET', KEYS[1], sender .. ':lease_token') ~= ARGV[2] then return {'stale'} end
local sender_until = tonumber(redis.call('HGET', KEYS[1], sender .. ':lease_until_ms') or '0')
if sender_until <= now_ms then return {'stale'} end
local recipient_token = redis.call('HGET', KEYS[1], recipient .. ':lease_token')
local recipient_until = tonumber(redis.call('HGET', KEYS[1], recipient .. ':lease_until_ms') or '0')
if not recipient_token or recipient_until <= now_ms then return {'busy'} end
local sequence = redis.call('HINCRBY', KEYS[1], recipient .. ':server_sequence', 1)
local event = cjson.decode(ARGV[5])
event['event_id'] = ARGV[4]
event['event_sequence'] = sequence
local subscribers = redis.call('PUBLISH', ARGV[6], cjson.encode(event))
if subscribers < 1 then
  redis.call('HINCRBY', KEYS[1], recipient .. ':server_sequence', -1)
  return {'offline'}
end
return {'ok', tostring(sequence), tostring(subscribers)}
"""
_FAIL_PEER_DELIVERY = """
if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
local generation = redis.call('HINCRBY', KEYS[1], 'cancellation_generation', 1)
redis.call('HSET', KEYS[1], 'status', 'closed', 'closed_at_ms', ARGV[2], 'close_reason', 'peer_delivery_unacknowledged')
redis.call('HDEL', KEYS[1], 'invitation_digest')
redis.call('PUBLISH', ARGV[1], tostring(generation))
return {'ok'}
"""

_ALLOCATE_SERVER = """
local prefix = ARGV[1]
if redis.call('HGET', KEYS[1], prefix .. ':lease_token') ~= ARGV[2] then return {'stale'} end
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
if tonumber(redis.call('HGET', KEYS[1], prefix .. ':lease_until_ms') or '0') <= now_ms then return {'stale'} end
if ARGV[3] ~= '1' then
  if redis.call('HGET', KEYS[1], 'status') ~= 'active' then return {'inactive'} end
  if tonumber(redis.call('HGET', KEYS[1], 'expires_at_ms') or '0') <= now_ms then return {'expired'} end
  if redis.call('HGET', KEYS[1], prefix .. ':audio_consent') ~= '1' then return {'consent'} end
  if redis.call('HGET', KEYS[1], 'requires_cloud_consent') == '1' and redis.call('HGET', KEYS[1], prefix .. ':cloud_consent') ~= '1' then return {'consent'} end
end
local next_value = redis.call('HINCRBY', KEYS[1], prefix .. ':server_sequence', 1)
return {'ok', tostring(next_value)}
"""



_RESERVE_OWNER_SESSION = """
local now_parts = redis.call('TIME')
local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
local expired = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now_ms)
for _, member in ipairs(expired) do redis.call('ZREM', KEYS[1], member) end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then return {'quota'} end
if redis.call('ZSCORE', KEYS[1], ARGV[1]) then return {'exists'} end
redis.call('ZADD', KEYS[1], tonumber(ARGV[2]), ARGV[1])
redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[4]))
return {'ok'}
"""

_RELEASE_OWNER_SESSION = """
redis.call('ZREM', KEYS[1], ARGV[1])
return 1
"""

_REVOKE_OWNER_SESSIONS = """
-- Keep entries until each session has been closed and explicitly released.
-- A retry after worker failure therefore resumes rather than losing the batch.
return redis.call('ZRANGE', KEYS[1], 0, -1)
"""

@dataclass(frozen=True)
class RedisLease:
    session_id: UUID
    participant_key: str
    fencing_token: str
    next_client_sequence: int
    next_server_sequence: int
    lease_expires_at_ms: int


class RedisAGLILeaseStore:
    """Atomic shared leases and sequence cursors; not a complete transport.

    The lifecycle writer must provision the session hash before this store can
    attach. All per-session fields live in one Redis hash, so each Lua operation
    is single-key atomic and remains Redis-Cluster-slot safe.
    """

    def __init__(
        self,
        redis: Redis,
        *,
        key_prefix: str,
        participant_hmac_key: bytes,
        lease_ttl_ms: int = 30_000,
        max_owner_sessions: int = 3,
        max_global_sessions: int = 100,
    ) -> None:
        if not key_prefix or len(key_prefix) > 100 or not re.fullmatch(r"[a-zA-Z0-9:_-]+", key_prefix):
            raise ValueError("AGLI Redis key prefix is invalid")
        if len(participant_hmac_key) < 32:
            raise ValueError("AGLI participant HMAC key must contain at least 32 bytes")
        if not 1_000 <= lease_ttl_ms <= 60_000:
            raise ValueError("AGLI transport lease TTL is outside supported bounds")
        self._redis = redis
        self._prefix = key_prefix
        self._participant_key = bytes(participant_hmac_key)
        self._identity_encryption_key = hmac.new(self._participant_key, b'AIBrain/AGLI/identity-encryption/v1', hashlib.sha256).digest()
        self._lease_ttl_ms = lease_ttl_ms
        # Reserve 20% of the lease (at least 250 ms) for clock/transport
        # uncertainty. Recovery retries must stop before this safety window.
        self._lease_safety_margin_seconds = max(0.25, (lease_ttl_ms / 1000) * 0.20)
        if not 1 <= max_owner_sessions <= 20:
            raise ValueError("AGLI owner session quota is outside supported bounds")
        self._max_owner_sessions = max_owner_sessions
        if not 1 <= max_global_sessions <= 10_000:
            raise ValueError("AGLI global session quota is outside supported bounds")
        self._max_global_sessions = max_global_sessions

    def _cancellation_channel(self, session_id: UUID) -> str:
        return f"{self._prefix}:cancel:{session_id}"

    def _global_index_key(self) -> str:
        return f"{self._prefix}:global:sessions"

    def _owner_index_key(self, owner_key: str) -> str:
        return f"{self._prefix}:owner:{owner_key}:sessions"

    def _state_key(self, session_id: UUID) -> str:
        return f"{self._prefix}:{{{session_id}}}:state"

    def _participant_field_prefix(self, participant_id: str) -> str:
        digest = hmac.new(
            self._participant_key, participant_id.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return f"p:{digest}"

    @staticmethod
    def _raise_status(status: str) -> None:
        messages = {
            "missing": "Live translation session was not found",
            "inactive": "Live translation session is not active",
            "closed": "Live translation session is not active",
            "expired": "Live translation session has expired",
            "forbidden": "Participant is not authorized for this session",
            "consent": "Participant audio consent is required",
            "busy": "Participant already has an active transport lease",
            "stale": "Transport lease is stale",
            "sequence": "Client frame sequence is stale or out of order",
        }
        raise LiveTranslationError(messages.get(status, "AGLI shared coordination rejected the operation"))

    @staticmethod
    def _text(value: object) -> str:
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)

    async def _eval(self, script: str, session_id: UUID, *args: object) -> list | int:
        try:
            return await self._redis.eval(script, 1, self._state_key(session_id), *args)
        except RedisError:
            # Never fall back to process-local state after a shared-store failure.
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None




    async def reserve_owner_session(
        self, owner_id: str, session_id: UUID, expires_at_ms: int
    ) -> None:
        """Reserve an active-session quota slot before session provisioning.

        The owner index is a single-key atomic Redis operation. A reservation
        expires automatically if a process dies before provisioning completes.
        """
        owner_key = self._participant_field_prefix(owner_id)
        try:
            result = await self._redis.eval(
                _RESERVE_OWNER_SESSION,
                1,
                self._owner_index_key(owner_key),
                str(session_id),
                expires_at_ms,
                self._max_owner_sessions,
                86_400_000,
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None
        status = self._text(result[0])
        if status == "quota":
            raise LiveTranslationError("Owner has reached the active live-session quota")
        if status != "ok":
            self._raise_status(status)


    async def reserve_global_session(self, session_id: UUID, expires_at_ms: int) -> None:
        try:
            result = await self._redis.eval(
                _RESERVE_OWNER_SESSION, 1, self._global_index_key(),
                str(session_id), expires_at_ms, self._max_global_sessions, 86_400_000,
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None
        status = self._text(result[0])
        if status == "quota":
            raise LiveTranslationError("Global active live-session capacity has been reached")
        if status != "ok":
            self._raise_status(status)

    async def release_global_session(self, session_id: UUID) -> None:
        try:
            await self._redis.eval(
                _RELEASE_OWNER_SESSION, 1, self._global_index_key(), str(session_id)
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None

    async def release_owner_session(self, owner_id: str, session_id: UUID) -> None:
        owner_key = self._participant_field_prefix(owner_id)
        try:
            await self._redis.eval(
                _RELEASE_OWNER_SESSION, 1,
                self._owner_index_key(owner_key), str(session_id)
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None

    async def begin_owner_revocation(self, owner_id: str) -> list[UUID]:
        """Atomically snapshot and remove all currently indexed owner sessions.

        New reservations serialized after this operation are new sessions and
        are not part of the revocation batch.
        """
        owner_key = self._participant_field_prefix(owner_id)
        try:
            members = await self._redis.eval(
                _REVOKE_OWNER_SESSIONS, 1, self._owner_index_key(owner_key)
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None
        try:
            return [UUID(self._text(item)) for item in members]
        except (ValueError, TypeError):
            raise LiveTranslationError("AGLI owner session index is malformed") from None


    async def release_session_owner_index(self, session_id: UUID) -> None:
        """Remove a session from its owner's index after terminal transition."""
        try:
            owner_key = await self._redis.hget(self._state_key(session_id), "owner_key")
            if owner_key is None:
                return
            owner_key = self._text(owner_key)
            await self._redis.eval(
                _RELEASE_OWNER_SESSION, 1,
                self._owner_index_key(owner_key), str(session_id)
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared coordination is unavailable") from None

    async def read_session(self, session_id: UUID, participant_id: str) -> dict[str, str]:
        """Read active session metadata for an authenticated participant."""
        if not participant_id or len(participant_id) > 200:
            raise LiveTranslationError("An authenticated participant is required")
        prefix = self._participant_field_prefix(participant_id)
        result = await self._eval(_READ_SESSION, session_id, prefix)
        status = self._text(result[0])
        if status != "ok":
            self._raise_status(status)
        values = result[1:]
        if len(values) % 2:
            raise LiveTranslationError("AGLI shared session state is malformed")
        state = {
            self._text(values[index]): self._text(values[index + 1])
            for index in range(0, len(values), 2)
        }
        # Internal authorization material must never escape the lifecycle store.
        state.pop("invitation_digest", None)
        state.pop("owner_key", None)
        for key in tuple(state):
            if key.endswith(":lease_token"):
                state.pop(key, None)
        return state

    async def provision_session(
        self,
        *,
        session_id: UUID,
        owner_id: str,
        source_language: str,
        target_language: str,
        translation_engine_id: str,
        source_speech_provider_id: str,
        target_speech_provider_id: str,
        source_synthesis_provider_id: str,
        target_synthesis_provider_id: str,
        data_classification: str,
        processing_preference: str,
        requires_cloud_consent: bool,
        explicit_audio_consent: bool,
        explicit_cloud_processing_consent: bool,
        invitation_token: str,
        created_at_ms: int,
        expires_at_ms: int,
    ) -> None:
        """Atomically provision immutable session metadata and owner consent."""
        if not owner_id or len(owner_id) > 200 or not explicit_audio_consent:
            raise LiveTranslationError("An authenticated owner and explicit audio consent are required")
        if expires_at_ms <= created_at_ms or expires_at_ms - created_at_ms > 900_000:
            raise LiveTranslationError("Invalid live translation session expiry")
        if not invitation_token or len(invitation_token) > 128:
            raise LiveTranslationError("Invalid invitation token")
        if requires_cloud_consent and not explicit_cloud_processing_consent:
            raise LiveTranslationError("Explicit cloud-processing consent is required")
        owner_key = self._participant_field_prefix(owner_id)
        invitation_digest = hashlib.sha256(invitation_token.encode("utf-8")).hexdigest()
        fields = {
            "status": "active",
            "owner_key": owner_key,
            "participant_count": "1",
            "source_language": source_language,
            "target_language": target_language,
            "translation_engine_id": translation_engine_id,
            "source_speech_provider_id": source_speech_provider_id,
            "target_speech_provider_id": target_speech_provider_id,
            "source_synthesis_provider_id": source_synthesis_provider_id,
            "target_synthesis_provider_id": target_synthesis_provider_id,
            "data_classification": data_classification,
            "processing_preference": processing_preference,
            "requires_cloud_consent": "1" if requires_cloud_consent else "0",
            "invitation_digest": invitation_digest,
            "created_at_ms": str(created_at_ms),
            "expires_at_ms": str(expires_at_ms),
            f"{owner_key}:participant": "1",
            f"{owner_key}:role": "source",
            f"{owner_key}:audio_consent": "1",
            f"{owner_key}:audio_consent_at_ms": str(created_at_ms),
            f"{owner_key}:cloud_consent": "1" if explicit_cloud_processing_consent else "0",
            f"{owner_key}:cloud_consent_at_ms": str(created_at_ms if explicit_cloud_processing_consent else 0),
            f"{owner_key}:client_sequence": "0",
            f"{owner_key}:server_sequence": "0",
            f"{owner_key}:transport_state": "pending",
            f"{owner_key}:transport_recovery_generation": "0",
            f"identity:{owner_key}": encrypted_owner,
        }
        args: list[object] = []
        for key, value in fields.items():
            args.extend((key, value))
        args.append(expires_at_ms + 86_400_000)
        result = await self._eval(_PROVISION_SESSION, session_id, *args)
        status = self._text(result[0])
        if status != "ok":
            if status == "exists":
                raise LiveTranslationError("Live translation session already exists")
            self._raise_status(status)

    async def redeem_invitation(
        self,
        *,
        session_id: UUID,
        participant_id: str,
        invitation_token: str,
        explicit_audio_consent: bool,
        explicit_cloud_processing_consent: bool,
        consented_at_ms: int,
    ) -> None:
        """Atomically consume a one-time invitation and record guest consent."""
        if not participant_id or len(participant_id) > 200:
            raise LiveTranslationError("An authenticated participant is required")
        if not explicit_audio_consent:
            raise LiveTranslationError("Explicit participant audio consent is required")
        if not invitation_token or len(invitation_token) > 128:
            raise LiveTranslationError("Invalid invitation token")
        prefix = self._participant_field_prefix(participant_id)
        encrypted_identity = self._encrypt_identity(session_id, prefix, participant_id)
        digest = hashlib.sha256(invitation_token.encode("utf-8")).hexdigest()
        result = await self._eval(
            _JOIN_SESSION,
            session_id,
            digest,
            prefix,
            "1" if explicit_audio_consent else "0",
            "1" if explicit_cloud_processing_consent else "0",
            consented_at_ms if explicit_cloud_processing_consent else 0,
            encrypted_identity,
        )
        status = self._text(result[0])
        if status == "invitation":
            raise LiveTranslationError("Invitation is invalid or has already been used")
        if status == "owner":
            raise LiveTranslationError("Session owner is already a participant")
        if status == "duplicate":
            raise LiveTranslationError("Participant has already joined")
        if status == "full":
            raise LiveTranslationError("Live translation session is full")
        if status == "cloud_consent":
            raise LiveTranslationError("Explicit cloud-processing consent is required")
        if status != "ok":
            self._raise_status(status)


    def _encrypt_identity(self, session_id: UUID, participant_key: str, participant_id: str) -> str:
        """Encrypt an authenticated participant ID before it enters Redis."""
        import secrets
        nonce = secrets.token_bytes(12)
        aad = f"agli-identity:v1:{session_id}:{participant_key}".encode("utf-8")
        ciphertext = AESGCM(self._identity_encryption_key).encrypt(nonce, participant_id.encode("utf-8"), aad)
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def _decrypt_identity(self, session_id: UUID, participant_key: str, value: str) -> str:
        try:
            payload = base64.urlsafe_b64decode(value.encode("ascii"))
            if len(payload) < 28:
                raise ValueError("short ciphertext")
            aad = f"agli-identity:v1:{session_id}:{participant_key}".encode("utf-8")
            plaintext = AESGCM(self._identity_encryption_key).decrypt(payload[:12], payload[12:], aad)
            identity = plaintext.decode("utf-8")
            if not identity or len(identity) > 200:
                raise ValueError("invalid identity")
            return identity
        except Exception:
            raise LiveTranslationError("AGLI peer identity record is unavailable or invalid") from None

    async def resolve_peer_identity(self, session_id: UUID, authenticated_user_id: str) -> str:
        """Resolve only the other participant for an authenticated session member."""
        state = await self.read_session(session_id, authenticated_user_id)
        own_key = self._participant_field_prefix(authenticated_user_id)
        if state.get(f"{own_key}:audio_consent") != "1":
            raise LiveTranslationError("Participant audio consent is required")
        peers = [
            key[:-len(":participant")] for key, value in state.items()
            if key.endswith(":participant") and value == "1" and key[:-len(":participant")] != own_key
        ]
        if len(peers) != 1:
            raise LiveTranslationError("The other live-session participant is not available")
        peer_key = peers[0]
        if state.get(f"{peer_key}:audio_consent") != "1":
            raise LiveTranslationError("Peer audio consent is required")
        if state.get("requires_cloud_consent") == "1" and (
            state.get(f"{own_key}:cloud_consent") != "1"
            or state.get(f"{peer_key}:cloud_consent") != "1"
        ):
            raise LiveTranslationError("Participant cloud-processing consent is required")
        try:
            encrypted = await self._redis.hget(self._state_key(session_id), f"identity:{peer_key}")
        except RedisError:
            raise LiveTranslationError("AGLI shared identity directory is unavailable") from None
        if encrypted is None:
            raise LiveTranslationError("AGLI peer identity record is unavailable")
        return self._decrypt_identity(session_id, peer_key, self._text(encrypted))

    async def transition_session(
        self,
        *,
        session_id: UUID,
        actor_id: str,
        action: str,
    ) -> str:
        """Close a session as owner or end it when either participant leaves."""
        if action not in {"owner_close", "participant_leave", "owner_revoke"}:
            raise LiveTranslationError("Unsupported live-session lifecycle action")
        actor = self._participant_field_prefix(actor_id)
        result = await self._eval(
            _CLOSE_SESSION,
            session_id,
            actor,
            "owner" if action in {"owner_close", "owner_revoke"} else "participant",
            action,
            self._cancellation_channel(session_id),
        )
        status = self._text(result[0])
        if status != "ok":
            self._raise_status(status)
        return "closed"

    async def participant_attached(self, session_id: UUID, participant_id: str) -> bool:
        """Check peer presence using Redis server time, without exposing lease tokens."""
        prefix = self._participant_field_prefix(participant_id)
        try:
            token, lease_until, status, expires_at = await self._redis.hmget(
                self._state_key(session_id),
                f"{prefix}:lease_token", f"{prefix}:lease_until_ms",
                "status", "expires_at_ms",
            )
            seconds, microseconds = await self._redis.time()
        except RedisError:
            raise LiveTranslationError("AGLI shared transport is unavailable") from None
        now_ms = int(seconds) * 1000 + int(microseconds) // 1000
        return bool(
            token is not None and lease_until is not None
            and int(self._text(lease_until)) > now_ms
            and status is not None and self._text(status) == "active"
            and expires_at is not None and int(self._text(expires_at)) > now_ms
        )

    async def acquire(
        self, session_id: UUID, participant_id: str, fencing_token: str
    ) -> RedisLease:
        if not participant_id or len(participant_id) > 200 or not fencing_token or len(fencing_token) > 128:
            raise LiveTranslationError("Invalid transport lease identity")
        prefix = self._participant_field_prefix(participant_id)
        result = await self._eval(
            _ACQUIRE, session_id, prefix, fencing_token, self._lease_ttl_ms
        )
        status = self._text(result[0])
        if status != "ok":
            self._raise_status(status)
        return RedisLease(
            session_id=session_id,
            participant_key=prefix,
            fencing_token=fencing_token,
            next_client_sequence=int(result[1]),
            next_server_sequence=int(result[2]),
            lease_expires_at_ms=int(result[3]),
        )

    async def renew(self, lease: RedisLease) -> int:
        """Extend a live lease without allowing it to outlive session expiry."""
        result = await self._eval(
            _RENEW,
            lease.session_id,
            lease.participant_key,
            lease.fencing_token,
            self._lease_ttl_ms,
        )
        if self._text(result[0]) != "ok":
            self._raise_status(self._text(result[0]))
        return int(result[1])

    async def release(self, lease: RedisLease) -> bool:
        result = await self._eval(
            _RELEASE, lease.session_id, lease.participant_key, lease.fencing_token
        )
        return int(result) == 1


    def _event_channel(self, session_id: UUID, participant_key: str) -> str:
        return f"{self._prefix}:events:{session_id}:{participant_key}"

    def _event_ack_key(self, session_id: UUID, participant_key: str, event_id: str) -> str:
        return f"{self._prefix}:event-ack:{session_id}:{participant_key}:{event_id}"

    async def publish_peer_event(
        self, lease: RedisLease, recipient_id: str, event: dict, *, ack_timeout: float = 2.0
    ) -> int:
        """Publish a bounded transient event and wait for WebSocket-worker acknowledgement.

        Event content is carried only in Redis Pub/Sub and is never written to a
        Redis key, stream, list, or log. The acknowledgement key contains only
        a one-byte marker and expires automatically.
        """
        if not isinstance(event, dict) or not recipient_id or len(recipient_id) > 200:
            raise LiveTranslationError("Invalid AGLI peer event")
        if not 0.1 <= ack_timeout <= 5.0:
            raise LiveTranslationError("AGLI peer acknowledgement timeout is invalid")
        safe_event = dict(event)
        audio = safe_event.get("bytes")
        if isinstance(audio, (bytes, bytearray, memoryview)):
            safe_event["bytes_base64"] = base64.b64encode(bytes(audio)).decode("ascii")
            safe_event.pop("bytes", None)
        try:
            event_json = json.dumps(safe_event, separators=(",", ":"), ensure_ascii=False)
        except (TypeError, ValueError):
            raise LiveTranslationError("AGLI peer event is not serializable") from None
        if len(event_json.encode("utf-8")) > 256 * 1024:
            raise LiveTranslationError("AGLI peer event exceeds the bounded relay size")
        recipient_key = self._participant_field_prefix(recipient_id)
        event_id = str(uuid4())
        channel = self._event_channel(lease.session_id, recipient_key)
        try:
            result = await self._redis.eval(
                _PUBLISH_PEER_EVENT, 1, self._state_key(lease.session_id),
                lease.participant_key, lease.fencing_token, recipient_key,
                event_id, event_json, channel,
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared event relay is unavailable") from None
        status = self._text(result[0])
        if status == "offline":
            raise LiveTranslationError("Peer transport is not attached to a worker")
        if status != "ok":
            self._raise_status(status)
        sequence = int(result[1])
        ack_key = self._event_ack_key(lease.session_id, recipient_key, event_id)
        deadline = asyncio.get_running_loop().time() + ack_timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                if await self._redis.get(ack_key):
                    return sequence
            except RedisError:
                raise LiveTranslationError("AGLI peer acknowledgement is unavailable") from None
            await asyncio.sleep(0.02)
        # Pub/Sub is intentionally ephemeral. Once a sequence is allocated,
        # continuing after an unacknowledged event would let later events create
        # an unrecoverable sequence gap. Close the shared session atomically and
        # notify every worker instead of silently continuing with partial audio.
        try:
            seconds, microseconds = await self._redis.time()
            closed_at_ms = int(seconds) * 1000 + int(microseconds) // 1000
            failure = await self._redis.eval(
                _FAIL_PEER_DELIVERY, 1, self._state_key(lease.session_id),
                self._cancellation_channel(lease.session_id), closed_at_ms,
            )
        except RedisError:
            raise LiveTranslationError(
                "Peer delivery acknowledgement failed; session state is uncertain"
            ) from None
        if self._text(failure[0]) == "ok":
            with suppress(LiveTranslationError):
                await self.release_session_owner_index(lease.session_id)
            with suppress(LiveTranslationError):
                await self.release_global_session(lease.session_id)
        raise LiveTranslationError(
            "Peer delivery was not acknowledged; the live session was closed"
        )

    async def subscribe_peer_events(
        self, session_id: UUID, participant_id: str, fencing_token: str
    ):
        """Subscribe only while holding the current participant transport lease."""
        state = await self.read_session(session_id, participant_id)
        participant_key = self._participant_field_prefix(participant_id)
        if state.get(f"{participant_key}:audio_consent") != "1":
            raise LiveTranslationError("Participant audio consent is required")
        if not fencing_token or len(fencing_token) > 128:
            raise LiveTranslationError("Invalid recipient transport fencing token")
        try:
            current_token, lease_until = await self._redis.hmget(
                self._state_key(session_id),
                f"{participant_key}:lease_token",
                f"{participant_key}:lease_until_ms",
            )
            seconds, microseconds = await self._redis.time()
        except RedisError:
            raise LiveTranslationError("AGLI shared event relay is unavailable") from None
        now_ms = int(seconds) * 1000 + int(microseconds) // 1000
        if (
            current_token is None
            or self._text(current_token) != fencing_token
            or lease_until is None
            or int(self._text(lease_until)) <= now_ms
        ):
            raise LiveTranslationError("Recipient transport lease is stale")
        pubsub = self._redis.pubsub()
        channel = self._event_channel(session_id, participant_key)
        try:
            await pubsub.subscribe(channel)
        except RedisError:
            with suppress(Exception):
                await pubsub.aclose()
            raise LiveTranslationError("AGLI shared event relay is unavailable") from None
        return RedisAGLIEventSubscription(
            redis=self._redis, pubsub=pubsub, channel=channel,
            state_key=self._state_key(session_id),
            participant_key=participant_key, fencing_token=fencing_token,
            ack_prefix=f"{self._prefix}:event-ack:{session_id}:{participant_key}:",
        )

    async def accept_client_sequence(
        self, lease: RedisLease, sequence: int
    ) -> int:
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
            raise LiveTranslationError("Invalid client frame sequence")
        result = await self._eval(
            _ACCEPT_CLIENT,
            lease.session_id,
            lease.participant_key,
            lease.fencing_token,
            sequence,
        )
        if self._text(result[0]) != "ok":
            self._raise_status(self._text(result[0]))
        return int(result[1])




class RedisAGLIEventSubscription:
    """Ephemeral subscriber; acknowledgement follows successful WebSocket send."""

    def __init__(
        self, *, redis, pubsub, channel: str, state_key: str,
        participant_key: str, fencing_token: str, ack_prefix: str
    ) -> None:
        self._redis = redis
        self._pubsub = pubsub
        self._channel = channel
        self._state_key = state_key
        self._participant_key = participant_key
        self._fencing_token = fencing_token
        self._ack_prefix = ack_prefix

    async def _assert_current_lease(self) -> None:
        try:
            token, lease_until, status, expires_at = await self._redis.hmget(
                self._state_key,
                f"{self._participant_key}:lease_token",
                f"{self._participant_key}:lease_until_ms",
                "status",
                "expires_at_ms",
            )
            seconds, microseconds = await self._redis.time()
        except RedisError:
            raise LiveTranslationError("AGLI shared event relay is unavailable") from None
        now_ms = int(seconds) * 1000 + int(microseconds) // 1000
        if (
            token is None or self._redis_text(token) != self._fencing_token
            or lease_until is None or int(self._redis_text(lease_until)) <= now_ms
            or status is None or self._redis_text(status) != "active"
            or expires_at is None or int(self._redis_text(expires_at)) <= now_ms
        ):
            raise LiveTranslationError("Recipient transport lease is stale")

    @staticmethod
    def _redis_text(value: object) -> str:
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)

    async def receive(self, timeout: float = 1.0) -> dict | None:
        if not 0.05 <= timeout <= 30.0:
            raise LiveTranslationError("AGLI event receive timeout is invalid")
        await self._assert_current_lease()
        try:
            message = await self._pubsub.get_message(
                ignore_subscribe_messages=True, timeout=timeout
            )
        except RedisError:
            raise LiveTranslationError("AGLI shared event relay is unavailable") from None
        if message is None:
            return None
        await self._assert_current_lease()
        try:
            event = json.loads(message["data"])
        except (KeyError, TypeError, ValueError):
            raise LiveTranslationError("AGLI peer event is malformed") from None
        if not isinstance(event, dict) or not isinstance(event.get("event_id"), str):
            raise LiveTranslationError("AGLI peer event envelope is malformed")
        if "bytes_base64" in event:
            try:
                event["bytes"] = base64.b64decode(event.pop("bytes_base64"), validate=True)
            except (ValueError, TypeError):
                raise LiveTranslationError("AGLI peer audio frame is malformed") from None
        return event

    async def acknowledge(self, event_id: str) -> None:
        if not isinstance(event_id, str) or len(event_id) != 36:
            raise LiveTranslationError("Invalid AGLI peer event acknowledgement")
        await self._assert_current_lease()
        try:
            await self._redis.set(self._ack_prefix + event_id, "1", ex=5)
        except RedisError:
            raise LiveTranslationError("AGLI peer acknowledgement is unavailable") from None

    async def close(self) -> None:
        with suppress(Exception):
            await self._pubsub.unsubscribe(self._channel)
        with suppress(Exception):
            await self._pubsub.aclose()


class RedisAGLIWebSocketPeerConnection:
    """Lease-fenced Redis peer relay binding for one authenticated WebSocket.

    The caller supplies the other participant's authenticated ID from its
    lifecycle/peer-directory adapter. This object owns the Redis lease and
    subscription, and exposes explicit acknowledge-after-send semantics.
    """

    def __init__(self, store: RedisAGLILeaseStore, lease: RedisLease, peer_id: str | None, subscription):
        self._store = store
        self.lease = lease
        self.peer_id = peer_id
        self._subscription = subscription
        self._closed = False
        self._renew_task: asyncio.Task | None = None
        self._renewal_failure: LiveTranslationError | None = None
        self._failure_event = asyncio.Event()
        self._lease_deadline = 0.0

    @classmethod
    async def open(
        cls, store: RedisAGLILeaseStore, session_id: UUID,
        user_id: str, peer_id: str | None, fencing_token: str,
    ) -> "RedisAGLIWebSocketPeerConnection":
        if peer_id is not None and (not peer_id or peer_id == user_id):
            raise LiveTranslationError("Invalid AGLI peer identity")
        acquired_at = asyncio.get_running_loop().time()
        lease = await store.acquire(session_id, user_id, fencing_token)
        try:
            subscription = await store.subscribe_peer_events(
                session_id, user_id, fencing_token
            )
        except Exception:
            await store.release(lease)
            raise
        connection = cls(store, lease, peer_id, subscription)
        # Use a monotonic deadline derived conservatively from the acquisition
        # request start. Wall-clock skew cannot extend a lease during an outage.
        connection._lease_deadline = (
            acquired_at + store._lease_ttl_ms / 1000 - store._lease_safety_margin_seconds
        )
        connection._renew_task = asyncio.create_task(connection._renew_loop())
        return connection

    @classmethod
    async def open_for_participant(
        cls,
        store: RedisAGLILeaseStore,
        lifecycle: RedisLiveTranslationLifecycleAdapter,
        session_id: UUID,
        user_id: str,
        fencing_token: str,
    ) -> "RedisAGLIWebSocketPeerConnection":
        """Resolve the peer from authenticated lifecycle membership, never caller input."""
        state = await store.read_session(session_id, user_id)
        if int(state.get("participant_count", "0")) == 2:
            peer_id = await lifecycle.peer_identity(user_id, session_id)
        else:
            # The owner may attach while the invitation is still waiting to be
            # redeemed. The peer is resolved from authenticated membership at
            # first publish, after the second participant joins.
            peer_id = None
        return await cls.open(store, session_id, user_id, peer_id, fencing_token)

    async def _renew_loop(self) -> None:
        ttl_seconds = self._store._lease_ttl_ms / 1000
        interval = max(0.1, ttl_seconds / 3)
        try:
            while not self._closed:
                await asyncio.sleep(interval)
                retry_delay = 0.05
                last_renewal_error: Exception | None = None
                while not self._closed:
                    now = asyncio.get_running_loop().time()
                    if now >= self._lease_deadline:
                        if last_renewal_error is not None and any(
                            marker in str(last_renewal_error).lower()
                            for marker in ("redis", "coordination", "shared transport")
                        ):
                            raise LiveTranslationError(
                                "AGLI shared coordination unavailable during lease renewal"
                            ) from None
                        raise LiveTranslationError(
                            "AGLI shared transport lease expired before renewal"
                        )
                    attempt_started = now
                    try:
                        await self._store.renew(self.lease)
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        # A short Redis/network interruption may recover while
                        # this exact fencing lease is still valid. Retry only
                        # inside the original lease's conservative monotonic
                        # deadline; never extend the deadline on a failed call.
                        last_renewal_error = error
                        remaining = self._lease_deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            continue
                        await asyncio.sleep(min(retry_delay, remaining))
                        retry_delay = min(retry_delay * 2, 0.5)
                        continue
                    # Subtract the full request duration from the TTL window,
                    # making this deadline conservative even with network RTT.
                    self._lease_deadline = (
                        attempt_started + ttl_seconds
                        - self._store._lease_safety_margin_seconds
                    )
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            self._closed = True
            self._renewal_failure = LiveTranslationError(
                "AGLI shared transport lease renewal failed"
            )
            self._failure_event.set()

    def _assert_healthy(self) -> None:
        if self._renewal_failure is not None:
            raise self._renewal_failure
        if self._closed:
            raise LiveTranslationError("AGLI shared transport is closed")

    async def wait_for_failure(self) -> None:
        """Wait until lease renewal fails so a WebSocket handler can terminate promptly."""
        await self._failure_event.wait()
        self._assert_healthy()

    async def begin_utterance(self, *, limit: int = 120) -> int:
        self._assert_healthy()
        return await self._store.begin_utterance(self.lease, limit=limit)

    async def accept_client_sequence(self, sequence: int) -> int:
        self._assert_healthy()
        if self._closed:
            raise LiveTranslationError("AGLI shared transport is closed")
        return await self._store.accept_client_sequence(self.lease, sequence)

    async def next_server_sequence(self, *, terminal: bool = False) -> int:
        if self._closed and not terminal:
            raise LiveTranslationError("AGLI shared transport is closed")
        return await self._store.allocate_server_sequence(
            self.lease, terminal=terminal
        )

    async def publish(self, event: dict) -> int:
        self._assert_healthy()
        if self._closed:
            raise LiveTranslationError("AGLI shared transport is closed")
        if self.peer_id is None:
            raise LiveTranslationError("The other live-session participant has not joined")
        return await self._store.publish_peer_event(self.lease, self.peer_id, event)

    async def receive(self, timeout: float = 1.0) -> dict | None:
        self._assert_healthy()
        if self._closed:
            raise LiveTranslationError("AGLI shared transport is closed")
        return await self._subscription.receive(timeout)

    async def acknowledge(self, event_id: str) -> None:
        self._assert_healthy()
        if self._closed:
            raise LiveTranslationError("AGLI shared transport is closed")
        await self._subscription.acknowledge(event_id)

    async def close(self) -> None:
        """Idempotently release local and shared resources, even after Redis errors."""
        if self._closed and self._renew_task is None:
            return
        self._closed = True
        renew_task = self._renew_task
        self._renew_task = None
        if renew_task is not None:
            renew_task.cancel()
            await asyncio.gather(renew_task, return_exceptions=True)

        # A failed subscription close must not skip the fenced lease release.
        # Preserve the first cleanup error, but always attempt both operations.
        cleanup_error: Exception | None = None
        try:
            await self._subscription.close()
        except Exception as error:
            cleanup_error = error
        try:
            await self._store.release(self.lease)
        except Exception as error:
            if cleanup_error is None:
                cleanup_error = error
        if cleanup_error is not None:
            raise LiveTranslationError(
                "AGLI shared transport cleanup was incomplete"
            ) from None


class RedisAGLICancellationHub:
    """Worker-local task registry driven by durable Redis terminal state.

    Pub/Sub carries only a wake-up generation. The session hash remains the
    source of truth, so missed notifications are detected on subscription.
    """

    def __init__(self, store: RedisAGLILeaseStore) -> None:
        self._store = store
        self._tasks: dict[UUID, set[asyncio.Task]] = {}
        self._lock = asyncio.Lock()

    async def register_current_task(self, session_id: UUID) -> asyncio.Task:
        task = asyncio.current_task()
        if task is None:
            raise LiveTranslationError("An asynchronous provider task is required")
        # Serialize local registration with watcher cancellation. Checking the
        # authoritative Redis state while holding this lock closes the race
        # where revocation is observed before a just-starting task is added.
        async with self._lock:
            try:
                status, expires_at = await self._store._redis.hmget(
                    self._store._state_key(session_id), "status", "expires_at_ms"
                )
                seconds, microseconds = await self._store._redis.time()
            except RedisError:
                raise LiveTranslationError(
                    "AGLI cancellation coordination is unavailable"
                ) from None
            now_ms = int(seconds) * 1000 + int(microseconds) // 1000
            if (
                status is None
                or self._store._text(status) != "active"
                or expires_at is None
                or int(self._store._text(expires_at)) <= now_ms
            ):
                raise LiveTranslationError("AGLI session is no longer active")
            self._tasks.setdefault(session_id, set()).add(task)
        return task

    async def unregister_task(self, session_id: UUID, task: asyncio.Task) -> None:
        async with self._lock:
            tasks = self._tasks.get(session_id)
            if tasks is not None:
                tasks.discard(task)
                if not tasks:
                    self._tasks.pop(session_id, None)

    async def cancel_session_tasks(self, session_id: UUID) -> int:
        current = asyncio.current_task()
        async with self._lock:
            tasks = tuple(self._tasks.get(session_id, ()))
        cancelled = 0
        for task in tasks:
            if task is not current and not task.done():
                task.cancel()
                cancelled += 1
        return cancelled

    async def watch_session(self, session_id: UUID, stop: asyncio.Event) -> None:
        """Watch terminal transitions while this worker hosts session tasks."""
        pubsub = self._store._redis.pubsub()
        channel = self._store._cancellation_channel(session_id)
        try:
            await pubsub.subscribe(channel)
            while not stop.is_set():
                state_key = self._store._state_key(session_id)
                status, expires_at = await self._store._redis.hmget(
                    state_key, "status", "expires_at_ms"
                )
                server_seconds, server_microseconds = await self._store._redis.time()
                server_now_ms = int(server_seconds) * 1000 + int(server_microseconds) // 1000
                if (
                    status is None
                    or self._store._text(status) != "active"
                    or expires_at is None
                    or int(self._store._text(expires_at)) <= server_now_ms
                ):
                    await self.cancel_session_tasks(session_id)
                    return
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if message is not None:
                    state_key = self._store._state_key(session_id)
                    status, expires_at = await self._store._redis.hmget(
                        state_key, "status", "expires_at_ms"
                    )
                    server_seconds, server_microseconds = await self._store._redis.time()
                    server_now_ms = int(server_seconds) * 1000 + int(server_microseconds) // 1000
                    if (
                        status is None
                        or self._store._text(status) != "active"
                        or expires_at is None
                        or int(self._store._text(expires_at)) <= server_now_ms
                    ):
                        await self.cancel_session_tasks(session_id)
                        return
        except RedisError:
            await self.cancel_session_tasks(session_id)
            raise LiveTranslationError(
                "AGLI cancellation coordination is unavailable"
            ) from None
        finally:
            with suppress(Exception):
                await pubsub.unsubscribe(channel)
            with suppress(Exception):
                await pubsub.aclose()

class RedisLiveTranslationLifecycleAdapter(AsyncLiveTranslationLifecycleStore):
    """Async Redis lifecycle adapter selected by explicit AppState Redis configuration."""

    def __init__(self, store: RedisAGLILeaseStore) -> None:
        self._store = store

    @staticmethod
    def _snapshot(state: dict[str, str], session_id: UUID) -> LiveTranslationSnapshot:
        from datetime import datetime, timezone

        def as_datetime(field: str):
            return datetime.fromtimestamp(int(state[field]) / 1000, tz=timezone.utc)

        return LiveTranslationSnapshot(
            session_id=session_id,
            status=LiveTranslationStatus(state["status"]),
            source_language=state["source_language"],
            target_language=state["target_language"],
            source_participant_connected=False,
            target_participant_connected=False,
            created_at=as_datetime("created_at_ms"),
            expires_at=as_datetime("expires_at_ms"),
        )

    async def create(self, owner_id: str, request: LiveTranslationCreate):
        import secrets
        from datetime import datetime, timezone

        session_id = uuid4()
        invitation = secrets.token_urlsafe(32)
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        expires_ms = now_ms + request.max_duration_seconds * 1000
        # Reserve before provisioning. If the network fails after Redis commits,
        # keep the reservation until its expiry rather than risk an active,
        # unindexed session that would evade owner-wide revocation.
        await self._store.reserve_owner_session(owner_id, session_id, expires_ms)
        try:
            await self._store.reserve_global_session(session_id, expires_ms)
        except LiveTranslationError as error:
            # A definitive global quota rejection releases the owner slot. A
            # shared-store outage is ambiguous and deliberately retains it.
            if "capacity has been reached" in str(error):
                await self._store.release_owner_session(owner_id, session_id)
            raise
        await self._store.provision_session(
            session_id=session_id, owner_id=owner_id,
            source_language=request.source_language,
            target_language=request.target_language,
            translation_engine_id=request.translation_engine_id,
            source_speech_provider_id=request.source_speech_provider_id,
            target_speech_provider_id=request.target_speech_provider_id,
            source_synthesis_provider_id=request.source_synthesis_provider_id,
            target_synthesis_provider_id=request.target_synthesis_provider_id,
            data_classification=request.data_classification.value,
            processing_preference=request.processing_preference.value,
            requires_cloud_consent=request.processing_preference == ProcessingPreference.CLOUD_ALLOWED,
            explicit_audio_consent=request.explicit_audio_consent,
            explicit_cloud_processing_consent=request.explicit_cloud_processing_consent,
            invitation_token=invitation, created_at_ms=now_ms,
            expires_at_ms=expires_ms,
        )
        state = await self._store.read_session(session_id, owner_id)
        return self._snapshot(state, session_id), invitation

    async def join(self, user_id: str, session_id: UUID, request: LiveTranslationJoin):
        from datetime import datetime, timezone

        await self._store.redeem_invitation(
            session_id=session_id, participant_id=user_id,
            invitation_token=request.invitation_token,
            explicit_audio_consent=request.explicit_audio_consent,
            explicit_cloud_processing_consent=request.explicit_cloud_processing_consent,
            consented_at_ms=int(datetime.now(timezone.utc).timestamp() * 1000),
        )
        return await self.get(user_id, session_id)

    async def get(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot:
        state = await self._store.read_session(session_id, user_id)
        own_prefix = self._store._participant_field_prefix(user_id)
        own_role = LiveParticipantRole(state.get(f"{own_prefix}:role", ""))
        own_connected = await self._store.participant_attached(session_id, user_id)
        peer_connected = False
        if int(state.get("participant_count", "0")) == 2:
            peer_id = await self.peer_identity(user_id, session_id)
            peer_connected = await self._store.participant_attached(session_id, peer_id)
        return self._snapshot(
            state,
            session_id,
        ).model_copy(update={
            "source_participant_connected": (
                own_connected if own_role == LiveParticipantRole.SOURCE else peer_connected
            ),
            "target_participant_connected": (
                own_connected if own_role == LiveParticipantRole.TARGET else peer_connected
            ),
        })

    async def peer_identity(self, user_id: str, session_id: UUID) -> str:
        """Return the other participant ID only after authenticated membership checks."""
        return await self._store.resolve_peer_identity(session_id, user_id)

    async def runtime(self, user_id: str, session_id: UUID) -> LiveTranslationRuntime:
        state = await self._store.read_session(session_id, user_id)
        prefix = self._store._participant_field_prefix(user_id)
        role = LiveParticipantRole(state.get(f"{prefix}:role", ""))
        if state.get(f"{prefix}:audio_consent") != "1":
            raise LiveTranslationError("Participant audio consent is required")
        if state.get("requires_cloud_consent") == "1" and state.get(f"{prefix}:cloud_consent") != "1":
            raise LiveTranslationError("Participant cloud-processing consent is required")
        source_side = role == LiveParticipantRole.SOURCE
        return LiveTranslationRuntime(
            role=role,
            source_language=state["source_language"] if source_side else state["target_language"],
            target_language=state["target_language"] if source_side else state["source_language"],
            translation_engine_id=state["translation_engine_id"],
            speech_provider_id=state["source_speech_provider_id"] if source_side else state["target_speech_provider_id"],
            synthesis_provider_id=state["target_synthesis_provider_id"] if source_side else state["source_synthesis_provider_id"],
            data_classification=DataClassification(state["data_classification"]),
            processing_preference=ProcessingPreference(state["processing_preference"]),
        )

    async def close(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot:
        before = await self.get(user_id, session_id)
        await self._store.transition_session(session_id=session_id, actor_id=user_id, action="owner_close")
        await self._store.release_session_owner_index(session_id)
        await self._store.release_global_session(session_id)
        return before.model_copy(update={
            "status": LiveTranslationStatus.CLOSED,
            "source_participant_connected": False,
            "target_participant_connected": False,
        })

    async def leave(self, user_id: str, session_id: UUID) -> LiveTranslationSnapshot:
        before = await self.get(user_id, session_id)
        await self._store.transition_session(session_id=session_id, actor_id=user_id, action="participant_leave")
        await self._store.release_session_owner_index(session_id)
        await self._store.release_global_session(session_id)
        return before.model_copy(update={"status": LiveTranslationStatus.CLOSED})

    async def revoke_owner(self, owner_id: str) -> int:
        session_ids = await self._store.begin_owner_revocation(owner_id)
        revoked = 0
        for session_id in session_ids:
            try:
                await self._store.transition_session(
                    session_id=session_id, actor_id=owner_id, action="owner_revoke"
                )
                revoked += 1
            except LiveTranslationError as error:
                # An already closed/expired/missing session is terminal. Other
                # failures leave the index entry in place for a safe retry.
                message = str(error).lower()
                if not any(token in message for token in ("not active", "expired", "not found")):
                    raise
            await self._store.release_owner_session(owner_id, session_id)
            await self._store.release_global_session(session_id)
        return revoked

    async def allocate_server_sequence(
        self, lease: RedisLease, *, terminal: bool = False
    ) -> int:
        result = await self._eval(
            _ALLOCATE_SERVER,
            lease.session_id,
            lease.participant_key,
            lease.fencing_token,
            "1" if terminal else "0",
        )
        if self._text(result[0]) != "ok":
            self._raise_status(self._text(result[0]))
        return int(result[1])


class RedisAsyncLiveTranslationTransportAdapter:
    """Async WebSocket transport coordinator backed by fenced Redis peer connections.

    Provider tasks remain worker-local; all participant leases, sequencing,
    quotas, and peer delivery are enforced by Redis.
    """

    def __init__(self, store: RedisAGLILeaseStore, lifecycle: RedisLiveTranslationLifecycleAdapter):
        self._store = store
        self._lifecycle = lifecycle
        self._connections: dict[tuple[str, UUID], RedisAGLIWebSocketPeerConnection] = {}
        self._pipeline_tasks: dict[tuple[str, UUID], set[asyncio.Task]] = {}
        self._lock = asyncio.Lock()

    async def attach_transport(self, user_id: str, session_id: UUID):
        from secrets import token_urlsafe
        from backend.app.agli.live_sessions import LiveTransportAttachment

        key = (user_id, session_id)
        token = token_urlsafe(32)
        connection = await RedisAGLIWebSocketPeerConnection.open_for_participant(
            self._store, self._lifecycle, session_id, user_id, token
        )
        async with self._lock:
            if key in self._connections:
                await connection.close()
                raise LiveTranslationError("Participant already has an attached transport")
            self._connections[key] = connection
        try:
            peer_connected = (
                await self._store.participant_attached(session_id, connection.peer_id)
                if connection.peer_id is not None else False
            )
            return LiveTransportAttachment(
                user_id=user_id,
                session_id=session_id,
                connection_token=token,
                peer_connected=peer_connected,
                next_client_sequence=connection.lease.next_client_sequence,
                next_server_event_sequence=connection.lease.next_server_sequence,
            )
        except Exception:
            async with self._lock:
                if self._connections.get(key) is connection:
                    self._connections.pop(key, None)
            await connection.close()
            raise

    async def _connection(self, user_id: str, session_id: UUID, token: str):
        async with self._lock:
            connection = self._connections.get((user_id, session_id))
        if connection is None or connection.lease.fencing_token != token:
            raise LiveTranslationError("AGLI transport attachment is unavailable")
        connection._assert_healthy()
        return connection

    async def detach_transport(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        key = (user_id, session_id)
        async with self._lock:
            connection = self._connections.get(key)
            if connection is None or connection.lease.fencing_token != connection_token:
                return
            self._connections.pop(key, None)
            tasks = tuple(self._pipeline_tasks.pop(key, set()))
        for task in tasks:
            if task is not asyncio.current_task() and not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await connection.close()

    async def accept_client_sequence(self, user_id: str, session_id: UUID, sequence: int, connection_token: str) -> int:
        connection = await self._connection(user_id, session_id, connection_token)
        return await connection.accept_client_sequence(sequence)

    async def begin_utterance(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        connection = await self._connection(user_id, session_id, connection_token)
        if connection.peer_id is None:
            connection.peer_id = await self._lifecycle.peer_identity(user_id, session_id)
        if not await self._store.participant_attached(session_id, connection.peer_id):
            raise LiveTranslationError("The other participant has not attached a live transport")
        await connection.begin_utterance(limit=120)

    async def register_pipeline_task(self, user_id: str, session_id: UUID, connection_token: str) -> asyncio.Task:
        connection = await self._connection(user_id, session_id, connection_token)
        task = asyncio.current_task()
        if task is None:
            raise LiveTranslationError("An asynchronous pipeline task is required")
        key = (user_id, session_id)
        async with self._lock:
            if self._connections.get(key) is not connection:
                raise LiveTranslationError("AGLI transport attachment changed")
            self._pipeline_tasks.setdefault(key, set()).add(task)
        return task

    async def unregister_pipeline_task(self, user_id: str, session_id: UUID, task: asyncio.Task) -> None:
        key = (user_id, session_id)
        async with self._lock:
            tasks = self._pipeline_tasks.get(key)
            if tasks is not None:
                tasks.discard(task)
                if not tasks:
                    self._pipeline_tasks.pop(key, None)

    async def publish_to_peer(self, user_id: str, session_id: UUID, event: dict, connection_token: str) -> None:
        connection = await self._connection(user_id, session_id, connection_token)
        if connection.peer_id is None:
            connection.peer_id = await self._lifecycle.peer_identity(user_id, session_id)
        await connection.publish(event)

    async def next_server_sequence(self, user_id: str, session_id: UUID, connection_token: str) -> int:
        connection = await self._connection(user_id, session_id, connection_token)
        return await connection.next_server_sequence()

    async def receive_event(self, user_id: str, session_id: UUID, connection_token: str, timeout: float) -> dict:
        connection = await self._connection(user_id, session_id, connection_token)
        if not 0.05 <= timeout <= 30.0:
            raise LiveTranslationError("AGLI event receive timeout is invalid")
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            event = await connection.receive(timeout=min(remaining, 1.0))
            if event is not None:
                return event

    async def acknowledge_event(self, user_id: str, session_id: UUID, connection_token: str, event_id: str) -> None:
        connection = await self._connection(user_id, session_id, connection_token)
        await connection.acknowledge(event_id)

    async def wait_for_failure(self, user_id: str, session_id: UUID, connection_token: str) -> None:
        connection = await self._connection(user_id, session_id, connection_token)
        await connection.wait_for_failure()

    async def close(self) -> None:
        """Release all worker-local WebSocket leases during application shutdown."""
        async with self._lock:
            active = [
                (user_id, session_id, connection.lease.fencing_token)
                for (user_id, session_id), connection in self._connections.items()
            ]
        results = await asyncio.gather(
            *(
                self.detach_transport(user_id, session_id, token)
                for user_id, session_id, token in active
            ),
            return_exceptions=True,
        )
        if any(isinstance(result, Exception) for result in results):
            raise LiveTranslationError("AGLI transport shutdown cleanup was incomplete")

