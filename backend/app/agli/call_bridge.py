"""Platform-neutral contracts for authorized call-audio integration.

No cellular, PSTN, dialer, or VoIP bridge is registered by default. A bridge
must be supplied by trusted platform composition and independently prove its
OS/carrier authorization and participant-consent requirements.
"""
from collections.abc import AsyncIterator
from enum import Enum
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CallAudioTransport(str, Enum):
    IN_APP_VOIP = "in_app_voip"
    APPROVED_PLATFORM_DIALER = "approved_platform_dialer"
    CARRIER_MANAGED = "carrier_managed"


class CallAudioDirection(str, Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class CallBridgeCapabilityProfile(BaseModel):
    """Trusted deployment declaration; not accepted from an API request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bridge_id: str = Field(min_length=1, max_length=100)
    bridge_version: str = Field(min_length=1, max_length=100)
    transport: CallAudioTransport
    supported_audio_formats: tuple[str, ...] = Field(min_length=1, max_length=8)
    supports_bidirectional_audio: bool
    requires_default_dialer_role: bool = False
    requires_carrier_or_oem_authorization: bool = False
    requires_managed_device_policy: bool = False
    local_processing_only: bool = True


class CallAudioBridgeError(RuntimeError):
    """Sanitized failure to acquire or route authorized call audio."""


class CallAudioBridge(Protocol):
    """Bridge only audio the OS/provider has explicitly authorized the app to use."""

    async def open(
        self,
        *,
        session_id: UUID,
        direction: CallAudioDirection,
        audio_format: str,
    ) -> AsyncIterator[bytes]:
        """Yield ephemeral call audio; implementations must not persist it."""
        ...

    async def send(
        self,
        *,
        session_id: UUID,
        direction: CallAudioDirection,
        audio_chunks: AsyncIterator[bytes],
        audio_format: str,
    ) -> None:
        """Route translated audio only through an explicitly authorized output."""
        ...

    async def close(self, *, session_id: UUID) -> None:
        """Stop capture/output and release all platform resources."""
        ...


class CallBridgeAuthorizationVerifier(Protocol):
    """Server-side verifier for OS, managed-device, or carrier authorization."""

    def verify(self, profile: CallBridgeCapabilityProfile) -> bool:
        ...


class CallAudioBridgeRegistry:
    """Composition-owned registry; clients cannot register or select bridge code."""

    def __init__(
        self,
        *,
        max_bridges: int = 16,
        authorization_verifier: CallBridgeAuthorizationVerifier | None = None,
    ) -> None:
        if not 1 <= max_bridges <= 64:
            raise ValueError("Call bridge capacity is outside supported bounds")
        self._max_bridges = max_bridges
        self._authorization_verifier = authorization_verifier
        self._profiles: dict[str, CallBridgeCapabilityProfile] = {}
        self._bridges: dict[str, CallAudioBridge] = {}

    def register(
        self,
        profile: CallBridgeCapabilityProfile,
        bridge: CallAudioBridge,
    ) -> None:
        if profile.bridge_id in self._bridges:
            raise ValueError("Call audio bridge is already registered")
        if len(self._bridges) >= self._max_bridges:
            raise ValueError("Call audio bridge capacity is exhausted")
        if not profile.supports_bidirectional_audio:
            raise ValueError("Live translation requires bidirectional call audio")
        if (
            profile.transport == CallAudioTransport.CARRIER_MANAGED
            and not profile.requires_carrier_or_oem_authorization
        ):
            raise ValueError("Carrier-managed audio requires explicit carrier or OEM authorization")
        if (
            profile.transport == CallAudioTransport.APPROVED_PLATFORM_DIALER
            and not (
                profile.requires_default_dialer_role
                or profile.requires_managed_device_policy
            )
        ):
            raise ValueError("Platform dialer audio requires an approved OS role or managed-device policy")
        if profile.transport != CallAudioTransport.IN_APP_VOIP:
            verifier = self._authorization_verifier
            if verifier is None or not verifier.verify(profile):
                raise ValueError("Platform or carrier call-audio authorization was not independently verified")
        if not all(callable(getattr(bridge, method, None)) for method in ("open", "send", "close")):
            raise TypeError("Call audio bridge does not implement the required contract")
        self._profiles[profile.bridge_id] = profile
        self._bridges[profile.bridge_id] = bridge

    def get_profile(self, bridge_id: str) -> CallBridgeCapabilityProfile | None:
        return self._profiles.get(bridge_id)

    def resolve(self, bridge_id: str) -> CallAudioBridge | None:
        return self._bridges.get(bridge_id)

    def list_profiles(self) -> tuple[CallBridgeCapabilityProfile, ...]:
        return tuple(self._profiles[key] for key in sorted(self._profiles))
