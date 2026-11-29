"""Regression coverage for Redis-backed AGLI lease primitives (not executed here)."""
from __future__ import annotations

import asyncio
import secrets
from uuid import uuid4

import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis

from backend.app.agli.live_sessions import LiveTranslationError
from backend.app.agli.redis_transport import RedisAGLILeaseStore


@pytest_asyncio.fixture
async def redis_store():
    redis = FakeRedis(decode_responses=True)
    store = RedisAGLILeaseStore(
        redis,
        key_prefix="aibrain:agli:v1",
        participant_hmac_key=b"test-only-participant-hmac-key-32-bytes-minimum",
        lease_ttl_ms=10_000,
    )
    session_id = uuid4()
    participant = "participant-1"
    field = store._participant_field_prefix(participant)
    await redis.hset(
        store._state_key(session_id),
        mapping={
            "status": "active",
            "expires_at_ms": "4102444800000",
            f"{field}:participant": "1",
            f"{field}:audio_consent": "1",
            f"{field}:client_sequence": "0",
            f"{field}:server_sequence": "0",
        },
    )
    yield redis, store, session_id, participant, field
    await redis.aclose()


@pytest.mark.asyncio
async def test_concurrent_attach_allows_only_one_live_lease(redis_store):
    _, store, session_id, participant, _ = redis_store
    tokens = [secrets.token_urlsafe(32), secrets.token_urlsafe(32)]
    results = await asyncio.gather(
        *(store.acquire(session_id, participant, token) for token in tokens),
        return_exceptions=True,
    )
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, LiveTranslationError) for result in results) == 1


@pytest.mark.asyncio
async def test_stale_release_cannot_remove_replacement_lease(redis_store):
    redis, store, session_id, participant, field = redis_store
    old = await store.acquire(session_id, participant, "old-fencing-token")
    await redis.hset(
        store._state_key(session_id),
        mapping={
            f"{field}:lease_token": "replacement-token",
            f"{field}:lease_until_ms": "4102444800000",
        },
    )
    assert await store.release(old) is False
    assert await redis.hget(store._state_key(session_id), f"{field}:lease_token") == "replacement-token"


@pytest.mark.asyncio
async def test_client_sequence_is_exact_and_monotonic(redis_store):
    _, store, session_id, participant, _ = redis_store
    lease = await store.acquire(session_id, participant, "sequence-token")
    assert await store.accept_client_sequence(lease, 1) == 2
    with pytest.raises(LiveTranslationError):
        await store.accept_client_sequence(lease, 3)
    assert await store.accept_client_sequence(lease, 2) == 3


@pytest.mark.asyncio
async def test_server_sequence_requires_current_lease_and_preserves_terminal_path(redis_store):
    redis, store, session_id, participant, field = redis_store
    lease = await store.acquire(session_id, participant, "server-token")
    assert await store.allocate_server_sequence(lease) == 1
    await redis.hset(store._state_key(session_id), mapping={"status": "closed"})
    with pytest.raises(LiveTranslationError):
        await store.allocate_server_sequence(lease)
    assert await store.allocate_server_sequence(lease, terminal=True) == 2


@pytest.mark.asyncio
async def test_lease_renewal_is_fenced_and_bounded_by_session_expiry(redis_store):
    redis, store, session_id, participant, field = redis_store
    lease = await store.acquire(session_id, participant, "renew-token")
    renewed_until = await store.renew(lease)
    assert renewed_until >= lease.lease_expires_at_ms
    await redis.hset(
        store._state_key(session_id),
        mapping={f"{field}:lease_token": "replacement-token"},
    )
    with pytest.raises(LiveTranslationError, match="stale"):
        await store.renew(lease)
