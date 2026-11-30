from backend.app.config import Settings, get_settings
from backend.app.agli.engine_registry import LanguageEngineRegistry
from backend.app.agli.contracts import (
    EngineCapabilityProfile,
    EngineCapabilityState,
    EngineExecutionLocation,
)
from backend.app.agli.provider_adapter import ProviderTranslationEngine
from backend.app.agli.schemas import LanguageCapability
from backend.app.agli.live_sessions import (
    LiveTranslationSessionManager,
    LiveTranslationTransportCoordinator,
    InMemoryAsyncLiveTranslationLifecycleAdapter,
    InMemoryAsyncLiveTranslationTransportAdapter,
)
from backend.app.agli.redis_transport import (
    RedisAGLILeaseStore,
    RedisAGLICancellationHub,
    RedisLiveTranslationLifecycleAdapter,
    RedisAsyncLiveTranslationTransportAdapter,
)
from backend.app.agli.call_bridge import CallAudioBridgeRegistry
from backend.app.automation.trigger_verifier import DeviceTriggerEventVerifier
from backend.app.automation.trigger_sources import (
    AutomationTriggerSourceVerifier,
    TrustedProviderTriggerVerifierRegistry,
)
from backend.app.auth.webauthn_service import WebAuthnService
from backend.app.persistence.database import Database
from backend.app.persistence.automation import AutomationRepository
from backend.app.persistence.automation_advanced import AdvancedAutomationRepository
from backend.app.persistence.devices import DeviceRepository
from backend.app.persistence.device_security_events import DeviceSecurityEventRepository
from backend.app.persistence.session_security_events import SessionSecurityEventRepository
from backend.app.persistence.security_notifications import SecurityNotificationOutbox
from backend.app.persistence.security_notification_operations import SecurityNotificationOperations
from backend.app.persistence.security_recovery_abuse import (
    RedisSecurityRecoveryAbuseMonitor,
    SecurityRecoveryAbuseMonitor,
)
from backend.app.devices.proof import DeviceProofRepository
from backend.app.persistence.agents import AgentRepository
from backend.app.persistence.agent_control import AgentControlRepository
from backend.app.persistence.agent_execution import AgentExecutionRepository
from backend.app.persistence.agent_workers import WorkerRegistryRepository
from backend.app.persistence.agent_supervisor import SupervisorLeaseRepository
from backend.app.multi_agent.roles import AgentRoleRegistry
from backend.app.multi_agent.coordinator import MultiAgentCoordinator
from backend.app.providers.runtime import build_provider_router
from backend.app.persistence.identity import IdentityRepository
from backend.app.persistence.integration_connections import IntegrationConnectionRepository
from backend.app.persistence.learning import BehavioralLearningRepository
from backend.app.persistence.memory import MemoryRepository
from backend.app.persistence.tool_requests import ToolRequestRepository
from backend.app.persistence.webauthn import WebAuthnRepository
from backend.app.tools.integrations import IntegrationRegistry
from backend.app.tools.integration_vault import IntegrationSecretVault
from backend.app.tools.integration_lifecycle import (
    IntegrationConnectionLifecycle,
    ProviderVerifierRegistry,
)
from backend.app.tools.integration_runtime import (
    IntegrationAdapterRegistry,
    ReadOnlyIntegrationRuntime,
)
from backend.app.tools.integration_orchestrator import IntegrationAgentRunOrchestrator
from backend.app.tools.provider_health import ProviderHealthRefreshWorker, ProviderHealthRegistry
from backend.app.voice.session import VoiceSessionManager
from backend.app.voice.registry import VoiceProviderRegistry


class AppState:
    def __init__(self, settings: Settings) -> None:
        self.database = Database(settings.database_url)
        self.voice_sessions = VoiceSessionManager()
        self.voice_providers = VoiceProviderRegistry()
        if (
            settings.openai_api_key is not None
            and settings.openai_api_key.get_secret_value().strip()
        ):
            from backend.app.voice.openai_provider import OpenAISpeechToTextProvider
            from backend.app.voice.contracts import VoiceProviderCapabilities

            openai_speech = OpenAISpeechToTextProvider(
                api_key=settings.openai_api_key.get_secret_value(),
                base_url=settings.openai_base_url,
            )
            self.voice_providers.register(
                VoiceProviderCapabilities(
                    provider_id="openai",
                    speech_to_text=True,
                    text_to_speech=True,
                    streaming_input=True,
                    streaming_output=True,
                    local_processing=False,
                    supported_audio_formats=("pcm_s16le_16000_mono",),
                    supported_output_audio_formats=("pcm_s16le_24000_mono",),
                ),
                speech_to_text=openai_speech,
                text_to_speech=openai_speech,
            )
        # Runtime engines are registered only by trusted server composition.
        self.agli_engines = LanguageEngineRegistry()
        self.agli_live_sessions = LiveTranslationSessionManager()
        self.agli_live_lifecycle = InMemoryAsyncLiveTranslationLifecycleAdapter(
            self.agli_live_sessions
        )
        self.agli_live_transport: LiveTranslationTransportCoordinator = self.agli_live_sessions
        self.agli_live_transport_async = InMemoryAsyncLiveTranslationTransportAdapter(
            self.agli_live_transport
        )
        # Preserve the process-local adapters as the clean baseline so an
        # AppState reused across lifespan restarts never retains a closed
        # Redis transport or lifecycle adapter.
        self._agli_live_memory_lifecycle = self.agli_live_lifecycle
        self._agli_live_memory_transport_async = self.agli_live_transport_async
        self.agli_cancellation = None
        self._agli_live_redis = None
        self.agli_call_bridges = CallAudioBridgeRegistry()
        self.provider_router = build_provider_router(settings)
        # Register one explicit AGLI translation engine per configured, non-mock
        # provider. The adapter never uses the router's fallback mechanism.
        for provider in self.provider_router.registry.enabled():
            if provider.id == "mock" or not provider.models:
                continue
            model_id = provider.models[0]
            engine_id = f"agli-{provider.id}"
            execution_location = (
                EngineExecutionLocation.LOCAL
                if provider.id == "local"
                else EngineExecutionLocation.CLOUD
            )
            self.agli_engines.register(
                EngineCapabilityProfile(
                    engine_id=engine_id,
                    engine_version=model_id,
                    capability=LanguageCapability.TEXT_TRANSLATION,
                    state=EngineCapabilityState.AVAILABLE,
                    execution_location=execution_location,
                    supported_languages=("en", "es", "fr", "ar"),
                ),
                ProviderTranslationEngine(
                    engine_id=engine_id,
                    engine_version=model_id,
                    provider=provider,
                    model_id=model_id,
                ),
            )
        self.devices = DeviceRepository(self.database)
        self.device_security_events = DeviceSecurityEventRepository(self.database)
        self.session_security_events = SessionSecurityEventRepository(self.database)
        self.security_notifications = SecurityNotificationOutbox(self.database)
        self.security_notification_operations = SecurityNotificationOperations(self.database)
        self._security_recovery_abuse_redis = None
        if settings.security_recovery_abuse_backend == "redis":
            try:
                from redis import Redis
            except ImportError as exc:
                raise RuntimeError(
                    "Redis recovery abuse backend requires the redis package"
                ) from exc
            self._security_recovery_abuse_redis = Redis.from_url(
                settings.security_recovery_abuse_redis_url.get_secret_value(),
                decode_responses=True,
                socket_connect_timeout=settings.security_recovery_abuse_redis_timeout_seconds,
                socket_timeout=settings.security_recovery_abuse_redis_timeout_seconds,
                health_check_interval=30,
            )
            self.security_recovery_abuse = RedisSecurityRecoveryAbuseMonitor(
                self._security_recovery_abuse_redis,
                hmac_key=settings.security_recovery_abuse_hmac_key.get_secret_value(),
                key_prefix=settings.security_recovery_abuse_redis_key_prefix,
            )
        else:
            self.security_recovery_abuse = SecurityRecoveryAbuseMonitor(self.database)
        self.device_proofs = DeviceProofRepository(self.database)
        self.identity = IdentityRepository(
            self.database,
            session_ttl_seconds=settings.session_ttl_seconds,
        )
        self.memory = MemoryRepository(self.database)
        self.automations = AutomationRepository(self.database)
        self.integration_connections = IntegrationConnectionRepository(self.database)
        self.automation_trigger_provider_verifiers = TrustedProviderTriggerVerifierRegistry()
        self.automation_advanced = AdvancedAutomationRepository(
            self.database, self.automations,
            trigger_event_verifier=AutomationTriggerSourceVerifier(
                self.database,
                DeviceTriggerEventVerifier(self.database),
                self.automation_trigger_provider_verifiers,
                self.integration_connections,
            ),
        )
        self.learning = BehavioralLearningRepository(self.database)
        self.agents = AgentRepository(self.database)
        self.agent_control = AgentControlRepository(self.database)
        self.agent_execution = AgentExecutionRepository(self.database)
        self.agent_workers = WorkerRegistryRepository(self.database)
        self.agent_supervisors = SupervisorLeaseRepository(self.database)
        self.agent_roles = AgentRoleRegistry()
        self.multi_agent_coordinator = MultiAgentCoordinator(
            self.database,
            self.provider_router,
            self.agent_roles,
        )
        vault_key = (
            settings.integration_vault_key_b64.get_secret_value()
            if settings.integration_vault_key_b64 is not None else None
        )
        self.integration_vault = IntegrationSecretVault(self.database, vault_key)
        self.integration_provider_verifiers = ProviderVerifierRegistry()
        self.integration_connection_lifecycle = IntegrationConnectionLifecycle(
            connections=self.integration_connections,
            vault=self.integration_vault,
            verifiers=self.integration_provider_verifiers,
        )
        self.integrations = IntegrationRegistry()
        self.integration_adapters = IntegrationAdapterRegistry()
        # Provider health is operational telemetry only; it never authorizes execution.
        self.provider_health = ProviderHealthRegistry()
        self.provider_health_worker = ProviderHealthRefreshWorker(self.provider_health)
        self.integration_runtime = ReadOnlyIntegrationRuntime(
            manifests=self.integrations,
            adapters=self.integration_adapters,
            connections=self.integration_connections,
        )
        self.integration_orchestrator = IntegrationAgentRunOrchestrator(
            execution=self.agent_execution,
            runtime=self.integration_runtime,
        )
        suite_trust = None
        if settings.conformance_suite_authority_public_key_b64 is not None:
            import base64
            suite_trust = {
                "public_key": base64.b64decode(
                    settings.conformance_suite_authority_public_key_b64,
                    validate=True,
                ),
                "authority_key_id": settings.conformance_suite_authority_key_id,
                "expected_suite_id": settings.conformance_suite_expected_id,
                "expected_suite_version": settings.conformance_suite_expected_version,
            }
        self.tool_requests = ToolRequestRepository(
            self.database, conformance_suite_trust=suite_trust
        )
        self.webauthn = WebAuthnRepository(self.database)
        self.webauthn_service = WebAuthnService(
            repository=self.webauthn,
            tool_requests=self.tool_requests,
            settings=settings,
        )

    async def startup(self, settings: Settings | None = None) -> None:
        """Initialize configured Redis AGLI coordination and verify availability."""
        if getattr(self, "_agli_live_started", False):
            await self.provider_health_worker.start()
            return
        self._agli_live_started = True
        if settings is None:
            settings = get_settings()
        if settings.agli_live_backend != "redis":
            await self.provider_health_worker.start()
            return
        client = None
        try:
            from redis.asyncio import Redis

            client = Redis.from_url(
                settings.agli_live_redis_url.get_secret_value(),
                decode_responses=True,
                socket_connect_timeout=settings.agli_live_redis_timeout_seconds,
                socket_timeout=settings.agli_live_redis_timeout_seconds,
                health_check_interval=30,
            )
            await client.ping()
            store = RedisAGLILeaseStore(
                client,
                key_prefix=settings.agli_live_redis_key_prefix,
                participant_hmac_key=settings.agli_live_redis_hmac_key.get_secret_value().encode("utf-8"),
                max_owner_sessions=settings.agli_live_max_owner_sessions,
                max_global_sessions=settings.agli_live_max_global_sessions,
            )
            lifecycle = RedisLiveTranslationLifecycleAdapter(store)
            transport = RedisAsyncLiveTranslationTransportAdapter(store, lifecycle)
            cancellation = RedisAGLICancellationHub(store)
        except Exception:
            if client is not None:
                await client.aclose()
            self._agli_live_started = False
            raise
        self._agli_live_redis = client
        await self.provider_health_worker.start()
        self.agli_live_lifecycle = lifecycle
        self.agli_live_transport_async = transport
        self.agli_cancellation = cancellation

    async def shutdown(self) -> None:
        """Close AGLI transports before releasing their shared Redis client."""
        await self.provider_health_worker.stop()
        client = self._agli_live_redis
        self._agli_live_redis = None
        self.agli_cancellation = None
        try:
            close_transport = getattr(self.agli_live_transport_async, "close", None)
            if close_transport is not None:
                await close_transport()
        finally:
            if client is not None:
                await client.aclose()
            # Restore the in-memory baseline after closing the Redis-backed
            # adapters. A later lifespan startup can safely select Redis again.
            self.agli_live_lifecycle = self._agli_live_memory_lifecycle
            self.agli_live_transport_async = self._agli_live_memory_transport_async
            self.agli_cancellation = None
            self._agli_live_started = False

    def close(self) -> None:
        redis_client = self._security_recovery_abuse_redis
        self._security_recovery_abuse_redis = None
        try:
            if redis_client is not None:
                redis_client.close()
        finally:
            self.database.shutdown()


_app_state: AppState | None = None


def get_app_state(settings: Settings | None = None) -> AppState:
    global _app_state
    if _app_state is None:
        resolved_settings = settings if settings is not None else get_settings()
        _app_state = AppState(resolved_settings)
    return _app_state


def set_app_state(state: AppState) -> None:
    global _app_state
    previous = _app_state
    if previous is state:
        return
    if previous is not None:
        previous.close()
    _app_state = state


def reset_app_state() -> None:
    global _app_state
    state = _app_state
    _app_state = None
    if state is not None:
        state.close()
