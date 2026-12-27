"""Endpoint API v1 autenticati per Web Intelligence e Browser isolato (JARVIS v0.4.0 F4)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.security.permissions import PermissionManager, PermissionRequest
from app.tools.lifecycle import KillSwitchController
from app.web.browser_adapter import IsolatedBrowserAdapter
from app.web.fetch_client import SafeWebFetchClient
from app.web.search_provider import SearXNGSearchProvider

router = APIRouter(prefix="/web", tags=["web"])


class WebSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=400)
    limit: int = Field(default=8, ge=1, le=20)
    language: str = Field(default="it", max_length=10)
    approval_id: str | None = None


class WebFetchRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=1200)
    use_cache: bool = True
    approval_id: str | None = None


class BrowserOpenRequest(BaseModel):
    headless: bool = False
    approval_id: str | None = None


class BrowserNavigateRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=1200)
    approval_id: str | None = None


class BrowserActionRequest(BaseModel):
    action: str = Field(..., pattern="^(click|fill)$")
    selector: str = Field(..., min_length=1, max_length=400)
    value: str | None = Field(default=None, max_length=2000)
    approval_id: str | None = None


class SearxngConfigRequest(BaseModel):
    base_url: str = Field(default="", max_length=400)


def _deps(request: Request) -> tuple[PermissionManager, KillSwitchController, SafeWebFetchClient, SearXNGSearchProvider, IsolatedBrowserAdapter]:
    pm = getattr(request.app.state, "permission_manager", None)
    ks = getattr(request.app.state, "kill_switch", None)
    fetcher = getattr(request.app.state, "web_fetch_client", None)
    searcher = getattr(request.app.state, "web_search_provider", None)
    browser = getattr(request.app.state, "browser_adapter", None)
    if not all((pm, ks, fetcher, searcher, browser)):
        raise HTTPException(status_code=503, detail="Servizi Web/Browser non inizializzati.")
    return pm, ks, fetcher, searcher, browser


@router.get("/status")
async def web_status(request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, searcher, browser = _deps(request)
    return {
        "internet_enabled": pm.internet_enabled,
        "kill_switch_active": ks.is_active,
        "search": searcher.status(),
        "browser": browser.status(),
    }


@router.put("/search/config")
async def configure_searxng(payload: SearxngConfigRequest, request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, searcher, _browser = _deps(request)
    searcher.configure(payload.base_url)
    return searcher.status()


@router.post("/search")
async def web_search(payload: WebSearchRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, searcher, _browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo.", "results": []}
    ev = pm.evaluate(
        PermissionRequest(
            operation="web.search",
            target_summary=payload.query[:200],
            actor="user_ui",
            agent_id="user_ui",
            approval_id=payload.approval_id,
        )
    )
    if not ev.allowed:
        return {"ok": False, "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied", "error": ev.reason, "approval_id": ev.approval_id, "requires_ui_confirmation": ev.requires_ui_confirmation, "violation_code": ev.violation_code, "results": []}
    return await searcher.search(payload.query, limit=payload.limit, language=payload.language)


@router.post("/fetch")
async def web_fetch(payload: WebFetchRequest, request: Request) -> dict[str, Any]:
    pm, ks, fetcher, _searcher, _browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(
        PermissionRequest(
            operation="web.fetch",
            target_summary=payload.url[:300],
            actor="user_ui",
            agent_id="user_ui",
            approval_id=payload.approval_id,
        )
    )
    if not ev.allowed:
        return {"ok": False, "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied", "error": ev.reason, "approval_id": ev.approval_id, "requires_ui_confirmation": ev.requires_ui_confirmation, "violation_code": ev.violation_code}
    return await fetcher.fetch(payload.url, use_cache=payload.use_cache)


@router.get("/browser/status")
async def browser_status(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return browser.status()


@router.post("/browser/open")
async def browser_open(payload: BrowserOpenRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.open", target_summary="browser:isolated", actor="user_ui", agent_id="user_ui", approval_id=payload.approval_id))
    if not ev.allowed:
        return {"ok": False, "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied", "error": ev.reason, "approval_id": ev.approval_id, "requires_ui_confirmation": ev.requires_ui_confirmation}
    return await browser.open(headless=payload.headless)


@router.post("/browser/navigate")
async def browser_navigate(payload: BrowserNavigateRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.navigate", target_summary=payload.url[:300], actor="user_ui", agent_id="user_ui", approval_id=payload.approval_id))
    if not ev.allowed:
        return {"ok": False, "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied", "error": ev.reason, "approval_id": ev.approval_id, "requires_ui_confirmation": ev.requires_ui_confirmation}
    return await browser.navigate(payload.url)


@router.post("/browser/action")
async def browser_action(payload: BrowserActionRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    op = "browser.click" if payload.action == "click" else "browser.fill"
    ev = pm.evaluate(PermissionRequest(operation=op, target_summary=f"{payload.action}:{payload.selector[:160]}", actor="user_ui", agent_id="user_ui", tainted=True, taint_sources=("web",), approval_id=payload.approval_id))
    if not ev.allowed:
        return {"ok": False, "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied", "error": ev.reason, "approval_id": ev.approval_id, "requires_ui_confirmation": ev.requires_ui_confirmation}
    return await browser.interact(action=payload.action, selector=payload.selector, value=payload.value)


@router.post("/browser/screenshot")
async def browser_screenshot(request: Request) -> dict[str, Any]:
    _pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    return await browser.screenshot()


@router.post("/browser/close")
async def browser_close(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return await browser.close()
