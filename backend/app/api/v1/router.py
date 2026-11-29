from fastapi import APIRouter

from backend.app.api.v1.automation import router as automation_router
from backend.app.api.v1.automation_advanced import router as automation_advanced_router
from backend.app.api.v1.agli import router as agli_router
from backend.app.api.v1.agli_live import router as agli_live_router
from backend.app.api.v1.agents import router as agents_router
from backend.app.api.v1.agent_control import router as agent_control_router
from backend.app.api.v1.agent_execution import router as agent_execution_router
from backend.app.api.v1.agent_workers import router as agent_workers_router
from backend.app.api.v1.health import router as health_router
from backend.app.api.v1.devices import router as devices_router
from backend.app.api.v1.intelligence import router as intelligence_router
from backend.app.api.v1.integrations import router as integrations_router
from backend.app.api.v1.providers import router as providers_router
from backend.app.api.v1.auth import router as auth_router
from backend.app.api.v1.personal import router as personal_router
from backend.app.api.v1.tools import router as tools_router
from backend.app.api.v1.devices import router as devices_router
from backend.app.api.v1.security_notifications import router as security_notifications_router
from backend.app.api.v1.multi_agent import router as multi_agent_router
from backend.app.api.v1.voice import router as voice_router
from backend.app.api.v1.voice_stream import router as voice_stream_router


api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(automation_router)
api_router.include_router(automation_advanced_router)
api_router.include_router(devices_router)
api_router.include_router(security_notifications_router)
api_router.include_router(agli_router, prefix="/agli")
api_router.include_router(agli_live_router)
api_router.include_router(providers_router)
api_router.include_router(intelligence_router)
api_router.include_router(auth_router)
api_router.include_router(personal_router)
api_router.include_router(tools_router)
api_router.include_router(integrations_router)
api_router.include_router(agents_router)
api_router.include_router(agent_control_router)
api_router.include_router(agent_execution_router)
api_router.include_router(agent_workers_router)
api_router.include_router(multi_agent_router)
api_router.include_router(voice_router)
api_router.include_router(voice_stream_router)
