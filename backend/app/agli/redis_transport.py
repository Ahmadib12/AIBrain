"""Redis-backed atomic AGLI transport lease and sequence primitives.

This module is intentionally not the WebSocket transport adapter yet. It owns
only shared authorization leases and monotonic cursors. It never stores audio,
transcripts, synthesized media, invitation tokens, or provider credentials.
Cross-worker media delivery requires a separate ephemeral media relay.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from backend.app.agli.live_sessions import LiveTranslationError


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
redis.call('HSET', KEYS[1],
  prefix .. ':lease_token', ARGV[2],
  prefix .. ':lease_until_ms', tostring(lease_until))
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
redis.call('HDEL', KEYS[1], prefix .. ':lease_token', prefix .. ':lease_until_ms')
return 1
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
        self._lease_ttl_ms = lease_ttl_ms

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
