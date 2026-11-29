import asyncio
import pytest

from backend.app.agli.contracts import DataClassification, ProcessingPreference
from backend.app.agli.live_sessions import (
    AsyncLiveTranslationLifecycleStore,
    InMemoryAsyncLiveTranslationLifecycleAdapter,
    LiveTranslationCreate,
    LiveTranslationError,
    LiveTranslationJoin,
    LiveTranslationSessionManager,
)


def create_request(**overrides):
    values = {
        "source_language": "en",
        "target_language": "fr",
        "translation_engine_id": "agli-local",
        "source_speech_provider_id": "fake",
        "target_speech_provider_id": "fake",
        "source_synthesis_provider_id": "fake",
        "target_synthesis_provider_id": "fake",
        "explicit_audio_consent": True,
    }
    values.update(overrides)
    return LiveTranslationCreate(**values)


def test_live_session_requires_creator_audio_consent():
    manager = LiveTranslationSessionManager()
    with pytest.raises(LiveTranslationError, match="Explicit audio consent"):
        manager.create("owner", create_request(explicit_audio_consent=False))


def test_invitation_is_single_use_and_each_participant_must_consent():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())

    with pytest.raises(LiveTranslationError, match="explicitly consent"):
        manager.join(
            "guest",
            snapshot.session_id,
            LiveTranslationJoin(
                invitation_token=invitation,
                explicit_audio_consent=False,
            ),
        )

    joined = manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    assert joined.target_language == "fr"
    assert joined.source_participant_connected is False


def test_cloud_session_requires_separate_consent_from_invited_participant():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create(
        "owner",
        create_request(
            data_classification=DataClassification.PUBLIC,
            processing_preference=ProcessingPreference.CLOUD_ALLOWED,
            explicit_cloud_processing_consent=True,
        ),
    )

    with pytest.raises(LiveTranslationError, match="cloud processing"):
        manager.join(
            "guest",
            snapshot.session_id,
            LiveTranslationJoin(
                invitation_token=invitation,
                explicit_audio_consent=True,
            ),
        )

    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
            explicit_cloud_processing_consent=True,
        ),
    )


def test_session_is_owner_scoped_and_only_owner_can_close():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )

    with pytest.raises(LiveTranslationError, match="not found"):
        manager.get("stranger", snapshot.session_id)
    with pytest.raises(LiveTranslationError, match="Only the session owner"):
        manager.close("guest", snapshot.session_id)

    closed = manager.close("owner", snapshot.session_id)
    assert closed.status.value == "closed"


def test_second_participant_connection_notifies_first_participant():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )

    owner, _ = manager.attach("owner", snapshot.session_id)
    guest, _ = manager.attach("guest", snapshot.session_id)

    assert owner.connected is True
    assert guest.connected is True
    assert owner.outbound.get_nowait() == {
        "type": "participant.connected",
        "next_client_sequence": 1,
    }


def test_logout_revokes_owner_sessions_and_notifies_participants():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    manager.attach("owner", snapshot.session_id)
    guest, _ = manager.attach("guest", snapshot.session_id)

    assert manager.revoke_owner("owner") == 1
    assert guest.outbound.get_nowait() == {"type": "session.closed"}
    with pytest.raises(LiveTranslationError, match="not active"):
        manager.get("owner", snapshot.session_id)



def test_live_session_enforces_per_participant_utterance_quota():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    manager.attach("owner", snapshot.session_id)
    for _ in range(120):
        manager.begin_utterance("owner", snapshot.session_id)
    with pytest.raises(LiveTranslationError, match="utterance quota"):
        manager.begin_utterance("owner", snapshot.session_id)



def test_either_participant_can_withdraw_consent_and_end_shared_session():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )

    closed = manager.leave("guest", snapshot.session_id)
    assert closed.status.value == "closed"
    with pytest.raises(LiveTranslationError, match="not active"):
        manager.runtime("owner", snapshot.session_id)



def test_cloud_allowed_session_requires_creator_cloud_consent():
    from pydantic import ValidationError

    from backend.app.agli.contracts import ProcessingPreference

    with pytest.raises(ValidationError, match="creator's separate explicit cloud consent"):
        create_request(
            data_classification=DataClassification.PUBLIC,
            processing_preference=ProcessingPreference.CLOUD_ALLOWED,
            explicit_cloud_processing_consent=False,
        )


def test_cloud_allowed_session_requires_both_participants_cloud_consent():
    from backend.app.agli.contracts import ProcessingPreference

    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create(
        "owner",
        create_request(
            data_classification=DataClassification.PUBLIC,
            processing_preference=ProcessingPreference.CLOUD_ALLOWED,
            explicit_cloud_processing_consent=True,
        ),
    )
    with pytest.raises(LiveTranslationError, match="cloud processing"):
        manager.join(
            "guest",
            snapshot.session_id,
            LiveTranslationJoin(
                invitation_token=invitation,
                explicit_audio_consent=True,
                explicit_cloud_processing_consent=False,
            ),
        )



def test_client_frame_sequences_are_monotonic_and_survive_reconnect():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    participant, _ = manager.attach("owner", snapshot.session_id)
    assert participant.last_client_sequence == 0
    assert manager.accept_client_sequence("owner", snapshot.session_id, 1) == 2
    with pytest.raises(LiveTranslationError, match="stale or out of order"):
        manager.accept_client_sequence("owner", snapshot.session_id, 1)
    with pytest.raises(LiveTranslationError, match="stale or out of order"):
        manager.accept_client_sequence("owner", snapshot.session_id, 3)
    manager.detach("owner", snapshot.session_id)
    participant, _ = manager.attach("owner", snapshot.session_id)
    assert participant.last_client_sequence + 1 == 2
    assert manager.accept_client_sequence("owner", snapshot.session_id, 2) == 3



def test_server_event_sequence_is_monotonic_and_terminal_event_remains_sequenceable():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    manager.attach("owner", snapshot.session_id)
    manager.attach("guest", snapshot.session_id)

    assert manager.next_server_sequence("owner", snapshot.session_id) == 1
    assert manager.next_server_sequence("owner", snapshot.session_id) == 2
    manager.close("owner", snapshot.session_id)
    # Session closure revokes consent and disconnects transports, but the queued
    # terminal notification still needs a sequence number for ordered delivery.
    assert manager.next_server_sequence("owner", snapshot.session_id) == 3



def test_disconnect_discards_queued_peer_events_without_resetting_sequence():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    owner, _ = manager.attach("owner", snapshot.session_id)
    guest, _ = manager.attach("guest", snapshot.session_id)
    # Consume the connection notification before adding an undelivered event.
    owner.outbound.get_nowait()
    asyncio.run(
        manager.publish_to_peer(
            "owner", snapshot.session_id, {"type": "utterance.translated", "translated_text": "stale"}
        )
    )
    assert guest.outbound.qsize() == 1
    manager.detach("guest", snapshot.session_id)
    assert guest.outbound.empty()
    assert manager.next_server_sequence("guest", snapshot.session_id) == 1
    manager.attach("guest", snapshot.session_id)
    assert guest.last_server_sequence == 1



def test_leave_cancels_all_registered_provider_pipeline_tasks():
    async def scenario():
        manager = LiveTranslationSessionManager()
        snapshot, invitation = manager.create("owner", create_request())
        manager.join(
            "guest",
            snapshot.session_id,
            LiveTranslationJoin(
                invitation_token=invitation,
                explicit_audio_consent=True,
            ),
        )
        started = asyncio.Queue()

        async def provider_work(user_id):
            task = manager.register_pipeline_task(user_id, snapshot.session_id)
            await started.put(user_id)
            try:
                await asyncio.Event().wait()
            finally:
                manager.unregister_pipeline_task(user_id, snapshot.session_id, task)

        owner_task = asyncio.create_task(provider_work("owner"))
        guest_task = asyncio.create_task(provider_work("guest"))
        await started.get()
        await started.get()

        manager.leave("guest", snapshot.session_id)
        results = await asyncio.gather(owner_task, guest_task, return_exceptions=True)
        assert all(isinstance(result, asyncio.CancelledError) for result in results)

    asyncio.run(scenario())


def test_transport_detach_cancels_only_that_participants_pipeline():
    async def scenario():
        manager = LiveTranslationSessionManager()
        snapshot, invitation = manager.create("owner", create_request())
        manager.join(
            "guest",
            snapshot.session_id,
            LiveTranslationJoin(
                invitation_token=invitation,
                explicit_audio_consent=True,
            ),
        )
        owner, _ = manager.attach("owner", snapshot.session_id)
        manager.attach("guest", snapshot.session_id)
        owner.outbound.get_nowait()
        started = asyncio.Queue()

        async def provider_work(user_id):
            task = manager.register_pipeline_task(user_id, snapshot.session_id)
            await started.put(user_id)
            try:
                await asyncio.Event().wait()
            finally:
                manager.unregister_pipeline_task(user_id, snapshot.session_id, task)

        owner_task = asyncio.create_task(provider_work("owner"))
        guest_task = asyncio.create_task(provider_work("guest"))
        await started.get()
        await started.get()

        manager.detach("owner", snapshot.session_id)
        assert isinstance((await asyncio.gather(owner_task, return_exceptions=True))[0], asyncio.CancelledError)
        assert not guest_task.done()
        guest_task.cancel()
        await asyncio.gather(guest_task, return_exceptions=True)

    asyncio.run(scenario())



def test_logout_revocation_cancels_registered_provider_pipeline_tasks():
    async def scenario():
        manager = LiveTranslationSessionManager()
        snapshot, invitation = manager.create("owner", create_request())
        manager.join(
            "guest",
            snapshot.session_id,
            LiveTranslationJoin(
                invitation_token=invitation,
                explicit_audio_consent=True,
            ),
        )
        started = asyncio.Event()

        async def provider_work():
            task = manager.register_pipeline_task("owner", snapshot.session_id)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                manager.unregister_pipeline_task("owner", snapshot.session_id, task)

        task = asyncio.create_task(provider_work())
        await started.wait()
        assert manager.revoke_owner("owner") == 1
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        assert isinstance(result, asyncio.CancelledError)

    asyncio.run(scenario())



def test_peer_publish_rejects_when_recipient_detaches():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    manager.attach("owner", snapshot.session_id)
    manager.attach("guest", snapshot.session_id)
    manager.detach("guest", snapshot.session_id)

    with pytest.raises(LiveTranslationError, match="not connected"):
        asyncio.run(
            manager.publish_to_peer(
                "owner", snapshot.session_id, {"type": "audio.chunk", "bytes": b"audio"}
            )
        )


def test_peer_publish_fails_closed_when_bounded_queue_is_full():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    manager.attach("owner", snapshot.session_id)
    guest, _ = manager.attach("guest", snapshot.session_id)
    while not guest.outbound.full():
        guest.outbound.put_nowait({"type": "queued"})
    
    with pytest.raises(LiveTranslationError, match="queue remained full"):
        asyncio.run(
            manager.publish_to_peer(
                "owner", snapshot.session_id, {"type": "audio.chunk", "bytes": b"audio"}
            )
        )
    assert guest.outbound.qsize() == 16


def test_transport_attachment_is_queue_free_and_exposes_resume_cursors():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(invitation_token=invitation, explicit_audio_consent=True),
    )

    owner = manager.attach_transport("owner", snapshot.session_id)
    guest = manager.attach_transport("guest", snapshot.session_id)

    assert owner.peer_connected is False
    assert guest.peer_connected is True
    assert owner.next_client_sequence == 1
    assert owner.next_server_event_sequence == 1
    assert not hasattr(owner, "outbound")
    event = asyncio.run(
        manager.receive_event("owner", snapshot.session_id, owner.connection_token, timeout=1)
    )
    assert event["type"] == "participant.connected"


def test_stale_transport_token_cannot_detach_or_sequence_replacement_connection():
    manager = LiveTranslationSessionManager()
    snapshot, invitation = manager.create("owner", create_request())
    manager.join(
        "guest",
        snapshot.session_id,
        LiveTranslationJoin(invitation_token=invitation, explicit_audio_consent=True),
    )

    old = manager.attach_transport("owner", snapshot.session_id)
    manager.detach_transport("owner", snapshot.session_id, old.connection_token)
    current = manager.attach_transport("owner", snapshot.session_id)

    manager.detach_transport("owner", snapshot.session_id, old.connection_token)
    with pytest.raises(LiveTranslationError, match="stale"):
        manager.accept_client_sequence(
            "owner", snapshot.session_id, 1, old.connection_token
        )
    with pytest.raises(LiveTranslationError, match="stale"):
        manager.next_server_sequence(
            "owner", snapshot.session_id, old.connection_token
        )

    assert manager.accept_client_sequence(
        "owner", snapshot.session_id, 1, current.connection_token
    ) == 2
    assert manager.next_server_sequence(
        "owner", snapshot.session_id, current.connection_token
    ) == 1


@pytest.mark.asyncio
async def test_async_local_lifecycle_adapter_preserves_manager_semantics():
    manager = LiveTranslationSessionManager()
    lifecycle = InMemoryAsyncLiveTranslationLifecycleAdapter(manager)
    assert isinstance(lifecycle, AsyncLiveTranslationLifecycleStore)

    snapshot, invitation = await lifecycle.create("async-owner", create_request())
    joined = await lifecycle.join(
        "async-guest",
        snapshot.session_id,
        LiveTranslationJoin(
            invitation_token=invitation,
            explicit_audio_consent=True,
        ),
    )
    runtime = await lifecycle.runtime("async-guest", snapshot.session_id)
    assert joined.session_id == snapshot.session_id
    assert runtime.source_language == "fr"
    assert runtime.target_language == "en"
    assert (await lifecycle.get("async-guest", snapshot.session_id)).status.value == "active"
    assert (await lifecycle.leave("async-guest", snapshot.session_id)).status.value == "closed"
