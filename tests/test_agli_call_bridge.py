import pytest

from backend.app.agli.call_bridge import (
    CallAudioBridgeRegistry,
    CallAudioDirection,
    CallAudioTransport,
    CallBridgeCapabilityProfile,
)


class FakeBridge:
    async def open(self, *, session_id, direction, audio_format):
        yield b"audio"

    async def send(self, *, session_id, direction, audio_chunks, audio_format):
        async for _ in audio_chunks:
            pass

    async def close(self, *, session_id):
        return None


def test_call_bridge_registry_is_empty_by_default():
    registry = CallAudioBridgeRegistry()
    assert registry.list_profiles() == ()


def test_carrier_bridge_requires_carrier_or_oem_authorization():
    registry = CallAudioBridgeRegistry()
    profile = CallBridgeCapabilityProfile(
        bridge_id="carrier-test",
        bridge_version="1",
        transport=CallAudioTransport.CARRIER_MANAGED,
        supported_audio_formats=("pcm_s16le_16000_mono",),
        supports_bidirectional_audio=True,
    )
    with pytest.raises(ValueError, match="carrier or OEM authorization"):
        registry.register(profile, FakeBridge())


def test_platform_dialer_bridge_requires_approved_os_role_or_managed_policy():
    registry = CallAudioBridgeRegistry()
    profile = CallBridgeCapabilityProfile(
        bridge_id="dialer-test",
        bridge_version="1",
        transport=CallAudioTransport.APPROVED_PLATFORM_DIALER,
        supported_audio_formats=("pcm_s16le_16000_mono",),
        supports_bidirectional_audio=True,
    )
    with pytest.raises(ValueError, match="approved OS role"):
        registry.register(profile, FakeBridge())


def test_registered_in_app_bridge_must_be_bidirectional():
    registry = CallAudioBridgeRegistry()
    profile = CallBridgeCapabilityProfile(
        bridge_id="voip-test",
        bridge_version="1",
        transport=CallAudioTransport.IN_APP_VOIP,
        supported_audio_formats=("pcm_s16le_16000_mono",),
        supports_bidirectional_audio=False,
    )
    with pytest.raises(ValueError, match="bidirectional"):
        registry.register(profile, FakeBridge())


def test_authorized_in_app_bridge_can_be_registered():
    registry = CallAudioBridgeRegistry()
    profile = CallBridgeCapabilityProfile(
        bridge_id="voip-test",
        bridge_version="1",
        transport=CallAudioTransport.IN_APP_VOIP,
        supported_audio_formats=("pcm_s16le_16000_mono",),
        supports_bidirectional_audio=True,
    )
    registry.register(profile, FakeBridge())
    assert registry.resolve("voip-test") is not None
    assert registry.get_profile("voip-test") == profile



def test_platform_bridge_requires_independent_authorization_verifier():
    registry = CallAudioBridgeRegistry()
    profile = CallBridgeCapabilityProfile(
        bridge_id="authorized-dialer",
        bridge_version="1",
        transport=CallAudioTransport.APPROVED_PLATFORM_DIALER,
        supported_audio_formats=("pcm_s16le_16000_mono",),
        supports_bidirectional_audio=True,
        requires_default_dialer_role=True,
    )
    with pytest.raises(ValueError, match="independently verified"):
        registry.register(profile, FakeBridge())


def test_platform_bridge_registers_only_after_server_verification():
    class Verifier:
        def verify(self, profile):
            return profile.requires_default_dialer_role

    registry = CallAudioBridgeRegistry(authorization_verifier=Verifier())
    profile = CallBridgeCapabilityProfile(
        bridge_id="verified-dialer",
        bridge_version="1",
        transport=CallAudioTransport.APPROVED_PLATFORM_DIALER,
        supported_audio_formats=("pcm_s16le_16000_mono",),
        supports_bidirectional_audio=True,
        requires_default_dialer_role=True,
    )
    registry.register(profile, FakeBridge())
    assert registry.resolve("verified-dialer") is not None
