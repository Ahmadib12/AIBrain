"""Regression coverage for Redis-backed AGLI lease primitives (not executed here)."""
from __future__ import annotations

import asyncio
import secrets
from uuid import uuid4

import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis

from backend.app.agli.contracts import DataClassification, ProcessingPreference
from backend.app.agli.live_sessions import LiveTranslationCreate, LiveTranslationError
from backend.app.agli.redis_transport import (
    RedisAGLICancellationHub,
    RedisAGLILeaseStore,
    RedisLiveTranslationLifecycleAdapter,
)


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


async def provision(redis, store, session_id, invitation="invitation-token-that-is-long-enough-123"):
    await store.provision_session(
        session_id=session_id,
        owner_id="owner",
        source_language="en",
        target_language="fr",
        translation_engine_id="agli-local",
        source_speech_provider_id="local",
        target_speech_provider_id="local",
        source_synthesis_provider_id="local",
        target_synthesis_provider_id="local",
        data_classification="confidential",
        processing_preference="local_only",
        requires_cloud_consent=False,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=False,
        invitation_token=invitation,
        created_at_ms=1_700_000_000_000,
        expires_at_ms=4_102_444_800_000,
    )


@pytest.mark.asyncio
async def test_redis_lifecycle_provisions_and_reads_only_for_participants(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    await provision(redis, store, session_id)
    state = await store.read_session(session_id, "owner")
    assert state["status"] == "active"
    assert state["source_language"] == "en"
    assert "invitation_digest" not in state
    assert "owner_key" not in state
    with pytest.raises(LiveTranslationError, match="not found"):
        await store.read_session(session_id, "stranger")


@pytest.mark.asyncio
async def test_redis_lifecycle_invitation_is_atomic_single_use(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    invitation = "single-use-invitation-token-123456789"
    await provision(redis, store, session_id, invitation)
    await store.redeem_invitation(
        session_id=session_id,
        participant_id="guest",
        invitation_token=invitation,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=False,
        consented_at_ms=1_700_000_001_000,
    )
    state = await store.read_session(session_id, "guest")
    assert state["participant_count"] == "2"
    assert state[f"{store._participant_field_prefix('guest')}:role"] == "target"
    with pytest.raises(LiveTranslationError, match="invalid or has already been used"):
        await store.redeem_invitation(
            session_id=session_id,
            participant_id="another-guest",
            invitation_token=invitation,
            explicit_audio_consent=True,
            explicit_cloud_processing_consent=False,
            consented_at_ms=1_700_000_002_000,
        )


@pytest.mark.asyncio
async def test_redis_lifecycle_requires_separate_cloud_consent(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    invitation = "cloud-consent-invitation-token-123456"
    await store.provision_session(
        session_id=session_id,
        owner_id="owner",
        source_language="en",
        target_language="fr",
        translation_engine_id="agli-local",
        source_speech_provider_id="local",
        target_speech_provider_id="local",
        source_synthesis_provider_id="local",
        target_synthesis_provider_id="local",
        data_classification="public",
        processing_preference="cloud_allowed",
        requires_cloud_consent=True,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=True,
        invitation_token=invitation,
        created_at_ms=1_700_000_000_000,
        expires_at_ms=4_102_444_800_000,
    )
    with pytest.raises(LiveTranslationError, match="cloud-processing consent"):
        await store.redeem_invitation(
            session_id=session_id,
            participant_id="guest",
            invitation_token=invitation,
            explicit_audio_consent=True,
            explicit_cloud_processing_consent=False,
            consented_at_ms=1_700_000_001_000,
        )
    await store.redeem_invitation(
        session_id=session_id,
        participant_id="guest",
        invitation_token=invitation,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=True,
        consented_at_ms=1_700_000_001_000,
    )


@pytest.mark.asyncio
async def test_redis_lifecycle_owner_close_and_participant_leave(redis_store):
    redis, store, _, _, _ = redis_store
    first = uuid4()
    await provision(redis, store, first)
    await store.transition_session(session_id=first, actor_id="owner", action="owner_close")
    with pytest.raises(LiveTranslationError, match="not active"):
        await store.read_session(first, "owner")

    second = uuid4()
    invitation = "participant-leave-invitation-123456789"
    await provision(redis, store, second, invitation)
    await store.redeem_invitation(
        session_id=second,
        participant_id="guest",
        invitation_token=invitation,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=False,
        consented_at_ms=1_700_000_001_000,
    )
    await store.transition_session(session_id=second, actor_id="guest", action="participant_leave")
    with pytest.raises(LiveTranslationError, match="not active"):
        await store.read_session(second, "owner")


@pytest.mark.asyncio
async def test_async_lifecycle_adapter_maps_create_join_and_runtime(redis_store):
    _, store, _, _, _ = redis_store
    adapter = RedisLiveTranslationLifecycleAdapter(store)
    request = LiveTranslationCreate(
        source_language="en",
        target_language="fr",
        translation_engine_id="agli-local",
        source_speech_provider_id="local",
        target_speech_provider_id="local",
        source_synthesis_provider_id="local",
        target_synthesis_provider_id="local",
        explicit_audio_consent=True,
        data_classification=DataClassification.CONFIDENTIAL,
        processing_preference=ProcessingPreference.LOCAL_ONLY,
    )
    snapshot, invitation = await adapter.create("adapter-owner", request)
    assert snapshot.status.value == "active"
    assert snapshot.source_language == "en"
    assert invitation

    from backend.app.agli.live_sessions import LiveTranslationJoin
    joined = await adapter.join(
        "adapter-guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    assert joined.status.value == "active"
    runtime = await adapter.runtime("adapter-guest", snapshot.session_id)
    assert runtime.role.value == "target"
    assert runtime.source_language == "fr"
    assert runtime.target_language == "en"


@pytest.mark.asyncio
async def test_redis_owner_quota_and_owner_wide_revocation(redis_store):
    _, store, _, _, _ = redis_store
    adapter = RedisLiveTranslationLifecycleAdapter(store)
    request = LiveTranslationCreate(
        source_language="en",
        target_language="fr",
        translation_engine_id="agli-local",
        source_speech_provider_id="local",
        target_speech_provider_id="local",
        source_synthesis_provider_id="local",
        target_synthesis_provider_id="local",
        explicit_audio_consent=True,
        data_classification=DataClassification.CONFIDENTIAL,
        processing_preference=ProcessingPreference.LOCAL_ONLY,
    )
    created = [await adapter.create("quota-owner", request) for _ in range(3)]
    with pytest.raises(LiveTranslationError, match="active live-session quota"):
        await adapter.create("quota-owner", request)

    revoked = await adapter.revoke_owner("quota-owner")
    assert revoked == 3
    for snapshot, _ in created:
        with pytest.raises(LiveTranslationError, match="not active"):
            await adapter.get("quota-owner", snapshot.session_id)

    # A completed revocation releases capacity for a future authenticated session.
    replacement, _ = await adapter.create("quota-owner", request)
    assert replacement.status.value == "active"


@pytest.mark.asyncio
async def test_redis_global_session_quota_is_shared_across_owners(redis_store):
    redis, _, _, _, _ = redis_store
    limited_store = RedisAGLILeaseStore(
        redis,
        key_prefix="aibrain:agli:v1",
        participant_hmac_key=b"test-only-participant-hmac-key-32-bytes-minimum",
        lease_ttl_ms=10_000,
        max_owner_sessions=3,
        max_global_sessions=2,
    )
    adapter = RedisLiveTranslationLifecycleAdapter(limited_store)
    request = LiveTranslationCreate(
        source_language="en",
        target_language="fr",
        translation_engine_id="agli-local",
        source_speech_provider_id="local",
        target_speech_provider_id="local",
        source_synthesis_provider_id="local",
        target_synthesis_provider_id="local",
        explicit_audio_consent=True,
        data_classification=DataClassification.CONFIDENTIAL,
        processing_preference=ProcessingPreference.LOCAL_ONLY,
    )
    first, _ = await adapter.create("global-owner-a", request)
    await adapter.create("global-owner-b", request)
    with pytest.raises(LiveTranslationError, match="Global active live-session capacity"):
        await adapter.create("global-owner-c", request)

    await adapter.close("global-owner-a", first.session_id)
    replacement, _ = await adapter.create("global-owner-c", request)
    assert replacement.status.value == "active"


@pytest.mark.asyncio
async def test_redis_cancellation_notification_cancels_local_provider_task(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    await provision(redis, store, session_id)
    hub = RedisAGLICancellationHub(store)
    started = asyncio.Event()

    async def provider_work():
        await hub.register_current_task(session_id)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await hub.unregister_task(session_id, asyncio.current_task())

    worker = asyncio.create_task(provider_work())
    await started.wait()
    stop = asyncio.Event()
    watcher = asyncio.create_task(hub.watch_session(session_id, stop))
    await asyncio.sleep(0.05)

    await store.transition_session(
        session_id=session_id, actor_id="owner", action="owner_revoke"
    )

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker, timeout=2.0)
    await asyncio.wait_for(watcher, timeout=2.0)


@pytest.mark.asyncio
async def test_redis_cancellation_watcher_detects_terminal_state_before_subscribe(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    await provision(redis, store, session_id)
    await store.transition_session(
        session_id=session_id, actor_id="owner", action="owner_close"
    )
    hub = RedisAGLICancellationHub(store)
    cancelled = asyncio.Event()

    async def provider_work():
        await hub.register_current_task(session_id)
        try:
            await cancelled.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    worker = asyncio.create_task(provider_work())
    await asyncio.sleep(0)
    await asyncio.wait_for(hub.watch_session(session_id, asyncio.Event()), timeout=1.0)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker, timeout=1.0)


@pytest.mark.asyncio
async def test_ephemeral_peer_relay_delivers_and_acknowledges_without_persisting_content(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    invitation = "ephemeral-peer-relay-invitation-token-123"
    await provision(redis, store, session_id, invitation)
    await store.redeem_invitation(
        session_id=session_id,
        participant_id="relay-guest",
        invitation_token=invitation,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=False,
        consented_at_ms=1_700_000_001_000,
    )
    owner_lease = await store.acquire(session_id, "owner", "owner-relay-lease")
    guest_lease = await store.acquire(session_id, "relay-guest", "guest-relay-lease")
    subscription = await store.subscribe_peer_events(session_id, "relay-guest", "guest-relay-lease")
    try:
        publisher = asyncio.create_task(
            store.publish_peer_event(
                owner_lease,
                "relay-guest",
                {"type": "utterance.translated", "translated_text": "bonjour"},
            )
        )
        event = await asyncio.wait_for(subscription.receive(timeout=1.0), timeout=1.5)
        assert event["type"] == "utterance.translated"
        assert event["translated_text"] == "bonjour"
        assert event["event_sequence"] == 1
        await subscription.acknowledge(event["event_id"])
        assert await asyncio.wait_for(publisher, timeout=1.0) == 1

        audio_publisher = asyncio.create_task(
            store.publish_peer_event(
                owner_lease, "relay-guest",
                {"type": "audio.chunk", "bytes": b"\x00\x01\x02"},
            )
        )
        audio_event = await asyncio.wait_for(subscription.receive(timeout=1.0), timeout=1.5)
        assert audio_event["type"] == "audio.chunk"
        assert audio_event["bytes"] == b"\x00\x01\x02"
        assert audio_event["event_sequence"] == 2
        await subscription.acknowledge(audio_event["event_id"])
        assert await asyncio.wait_for(audio_publisher, timeout=1.0) == 2

        # The payload was transported over Pub/Sub, not written into Redis keys.
        keys = await redis.keys("*")
        stored_values = []
        for key in keys:
            key_type = await redis.type(key)
            if key_type == "hash":
                stored_values.extend(await redis.hvals(key))
            elif key_type == "string":
                stored_values.append(await redis.get(key))
        assert not any("bonjour" in str(value) for value in stored_values)
    finally:
        await subscription.close()
        await store.release(owner_lease)
        await store.release(guest_lease)


@pytest.mark.asyncio
async def test_ephemeral_peer_relay_rejects_missing_recipient_worker(redis_store):
    redis, store, _, _, _ = redis_store
    session_id = uuid4()
    invitation = "no-subscriber-relay-invitation-token-123"
    await provision(redis, store, session_id, invitation)
    await store.redeem_invitation(
        session_id=session_id,
        participant_id="offline-guest",
        invitation_token=invitation,
        explicit_audio_consent=True,
        explicit_cloud_processing_consent=False,
        consented_at_ms=1_700_000_001_000,
    )
    owner_lease = await store.acquire(session_id, "owner", "owner-no-subscriber")
    try:
        with pytest.raises(LiveTranslationError, match="not attached"):
            await store.publish_peer_event(
                owner_lease, "offline-guest",
                {"type": "utterance.translated", "translated_text": "must-not-be-stored"},
            )
        guest_prefix = store._participant_field_prefix("offline-guest")
        assert await redis.hget(
            store._state_key(session_id), f"{guest_prefix}:server_sequence"
        ) == "0"
    finally:
        await store.release(owner_lease)


@pytest.mark.asyncio
async def test_redis_websocket_peer_connection_owns_lease_and_subscription():
    from types import SimpleNamespace
    from backend.app.agli.redis_transport import RedisAGLIWebSocketPeerConnection

    class FakeSubscription:
        def __init__(self):
            self.acknowledged = []
            self.closed = False

        async def receive(self, timeout=1.0):
            return {"type": "peer.event"}

        async def acknowledge(self, event_id):
            self.acknowledged.append(event_id)

        async def close(self):
            self.closed = True

    class FakeStore:
        _lease_ttl_ms = 1_000

        def __init__(self):
            self.lease = SimpleNamespace(session_id=uuid4(), fencing_token="fence")
            self.subscription = FakeSubscription()
            self.released = False
            self.published = []
            self.accepted = []
            self.sequences = 0

        async def acquire(self, session_id, user_id, fencing_token):
            assert fencing_token == "fence"
            return self.lease

        async def subscribe_peer_events(self, session_id, user_id, fencing_token):
            assert fencing_token == "fence"
            return self.subscription

        async def renew(self, lease):
            return 1

        async def release(self, lease):
            self.released = True
            return True

        async def publish_peer_event(self, lease, peer_id, event):
            self.published.append((peer_id, event))
            return 7

        async def accept_client_sequence(self, lease, sequence):
            self.accepted.append(sequence)
            return sequence + 1

        async def allocate_server_sequence(self, lease, terminal=False):
            self.sequences += 1
            return self.sequences

    store = FakeStore()
    connection = await RedisAGLIWebSocketPeerConnection.open(
        store, store.lease.session_id, "participant-a", "participant-b", "fence"
    )
    assert await connection.accept_client_sequence(4) == 5
    assert await connection.next_server_sequence() == 1
    assert await connection.publish({"type": "utterance.end"}) == 7
    assert await connection.receive() == {"type": "peer.event"}
    await connection.acknowledge("event-id")
    await connection.close()
    assert store.released is True
    assert store.subscription.closed is True
    assert store.subscription.acknowledged == ["event-id"]
    assert store.published == [("participant-b", {"type": "utterance.end"})]


@pytest.mark.asyncio
async def test_shared_utterance_quota_is_atomic_and_fenced(redis_store):
    redis, store, session_id, participant, field = redis_store
    lease = await store.acquire(session_id, participant, "quota-token")
    assert await store.begin_utterance(lease, limit=2) == 1
    assert await store.begin_utterance(lease, limit=2) == 2
    with pytest.raises(LiveTranslationError, match="quota is exhausted"):
        await store.begin_utterance(lease, limit=2)
    await redis.hset(
        store._state_key(session_id),
        mapping={
            f"{field}:lease_token": "replacement-token",
            f"{field}:lease_until_ms": "4102444800000",
        },
    )
    with pytest.raises(LiveTranslationError, match="stale"):
        await store.begin_utterance(lease, limit=3)
    assert await redis.hget(store._state_key(session_id), f"{field}:utterances") == "2"


@pytest.mark.asyncio
async def test_shared_peer_connection_resolves_peer_from_lifecycle_membership():
    from types import SimpleNamespace
    from backend.app.agli.redis_transport import RedisAGLIWebSocketPeerConnection

    class FakeSubscription:
        async def close(self):
            pass

    class FakeStore:
        _lease_ttl_ms = 10_000

        def __init__(self):
            self.lease = SimpleNamespace(
                session_id=uuid4(), fencing_token="authenticated-fence",
                next_client_sequence=1, next_server_sequence=1,
            )

        async def acquire(self, session_id, user_id, fencing_token):
            assert user_id == "authenticated-user"
            assert fencing_token == "authenticated-fence"
            return self.lease

        async def subscribe_peer_events(self, session_id, user_id, fencing_token):
            return FakeSubscription()

        async def renew(self, lease):
            return 1

        async def release(self, lease):
            return True

    class FakeLifecycle:
        async def peer_identity(self, user_id, session_id):
            assert user_id == "authenticated-user"
            return "directory-resolved-peer"

    store = FakeStore()
    connection = await RedisAGLIWebSocketPeerConnection.open_for_participant(
        store, FakeLifecycle(), store.lease.session_id,
        "authenticated-user", "authenticated-fence",
    )
    assert connection.peer_id == "directory-resolved-peer"
    await connection.close()


@pytest.mark.asyncio
async def test_redis_websocket_close_attempts_lease_release_when_subscription_close_fails():
    from types import SimpleNamespace
    from backend.app.agli.redis_transport import RedisAGLIWebSocketPeerConnection

    class BrokenSubscription:
        async def close(self):
            raise RuntimeError("subscription close failed")

    class Store:
        _lease_ttl_ms = 10_000

        def __init__(self):
            self.released = False
            self.lease = SimpleNamespace(session_id=uuid4(), fencing_token="fence")

        async def release(self, lease):
            self.released = True
            return True

    store = Store()
    connection = RedisAGLIWebSocketPeerConnection(
        store, store.lease, "peer", BrokenSubscription()
    )
    with pytest.raises(LiveTranslationError, match="cleanup was incomplete"):
        await connection.close()
    assert store.released is True


@pytest.mark.asyncio
async def test_redis_websocket_close_closes_subscription_when_lease_release_fails():
    from types import SimpleNamespace
    from backend.app.agli.redis_transport import RedisAGLIWebSocketPeerConnection

    class Subscription:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    class Store:
        _lease_ttl_ms = 10_000

        def __init__(self):
            self.lease = SimpleNamespace(session_id=uuid4(), fencing_token="fence")

        async def release(self, lease):
            raise RuntimeError("redis unavailable")

    subscription = Subscription()
    store = Store()
    connection = RedisAGLIWebSocketPeerConnection(
        store, store.lease, "peer", subscription
    )
    with pytest.raises(LiveTranslationError, match="cleanup was incomplete"):
        await connection.close()
    assert subscription.closed is True



@pytest.mark.asyncio
async def test_participant_transport_recovery_state_persists_detach_and_reconnect(redis_store):
    redis, store, session_id, participant, field = redis_store
    lease = await store.acquire(session_id, participant, "first-recovery-lease")
    state_key = store._state_key(session_id)
    assert await redis.hget(state_key, f"{field}:transport_state") == "connected"
    assert await redis.hget(state_key, f"{field}:transport_recovery_generation") == "0"

    assert await store.release(lease) is True
    assert await redis.hget(state_key, f"{field}:transport_state") == "disconnected"
    assert await redis.hget(state_key, f"{field}:transport_disconnect_reason") == "transport_detached"
    assert await redis.hget(state_key, f"{field}:transport_disconnected_at_ms")

    replacement = await store.acquire(session_id, participant, "second-recovery-lease")
    assert await redis.hget(state_key, f"{field}:transport_state") == "connected"
    assert await redis.hget(state_key, f"{field}:transport_recovery_generation") == "1"
    assert await redis.hget(state_key, f"{field}:transport_last_recovery_reason") == "transport_detached"
    assert await redis.hget(state_key, f"{field}:transport_last_recovery_at_ms")
    await store.release(replacement)


@pytest.mark.asyncio
async def test_participant_transport_recovery_persists_worker_lease_expiry(redis_store):
    redis, store, session_id, participant, field = redis_store
    state_key = store._state_key(session_id)
    await redis.hset(
        state_key,
        mapping={
            f"{field}:transport_state": "connected",
            f"{field}:lease_token": "crashed-worker-token",
            f"{field}:lease_until_ms": "1",
            f"{field}:transport_recovery_generation": "0",
        },
    )

    # An authenticated lifecycle read observes the expired lease, fences the
    # crashed worker token and persists the interruption before reconnect.
    state = await store.read_session(session_id, participant)
    assert state[f"{field}:transport_state"] == "disconnected"
    assert state[f"{field}:transport_disconnect_reason"] == "lease_expired"
    assert f"{field}:lease_token" not in state

    replacement = await store.acquire(session_id, participant, "replacement-worker-token")
    assert await redis.hget(state_key, f"{field}:transport_recovery_generation") == "1"
    assert await redis.hget(state_key, f"{field}:transport_last_recovery_reason") == "lease_expired"
    await store.release(replacement)
