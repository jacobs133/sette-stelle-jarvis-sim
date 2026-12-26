"""Aggregatore dei router della versione v1."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import chat, health, memory, router_api, settings_api, voice

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(chat.router)
api_v1_router.include_router(voice.router)
api_v1_router.include_router(memory.router)
api_v1_router.include_router(router_api.router)
api_v1_router.include_router(settings_api.router)
