"""Aggregatore dei router della versione v1."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    agents_api,
    audit_api,
    chat,
    diagnostics_api,
    events,
    health,
    memory,
    permissions_api,
    proactive_api,
    resources_api,
    router_api,
    settings_api,
    system_api,
    tools_api,
    voice,
    web_api,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(chat.router)
api_v1_router.include_router(voice.router)
api_v1_router.include_router(memory.router)
api_v1_router.include_router(router_api.router)
api_v1_router.include_router(settings_api.router)
api_v1_router.include_router(events.router)
api_v1_router.include_router(system_api.router)
api_v1_router.include_router(diagnostics_api.router)
api_v1_router.include_router(permissions_api.router)
api_v1_router.include_router(audit_api.router)
api_v1_router.include_router(resources_api.router)
api_v1_router.include_router(tools_api.router)
api_v1_router.include_router(web_api.router)
api_v1_router.include_router(agents_api.router)
api_v1_router.include_router(proactive_api.router)
