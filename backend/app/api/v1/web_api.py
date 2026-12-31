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


class InternetToggleRequest(BaseModel):
    enabled: bool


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


def sync_internet_policies(pm: PermissionManager, enabled: bool, *, actor: str = "user_ui") -> None:
    """Sincronizza in modo atomico internet_enabled con le policy persistenti pol:web e pol:browser."""
    pm.configure(internet_enabled=enabled)
    if enabled:
        pm.update_policy(
            scope="web",
            decision="allow",
            requires_confirmation=False,
            description="Accesso web HTTPS controllato (abilitato dall'utente).",
            actor=actor,
            tainted=False,
        )
        pm.update_policy(
            scope="browser",
            decision="ask",
            requires_confirmation=True,
            description="Browser (isolato o CDP opt-in; richiede conferma per azioni interattive).",
            actor=actor,
            tainted=False,
        )
    else:
        pm.update_policy(
            scope="web",
            decision="deny",
            requires_confirmation=True,
            description="Accesso web (disabilitato per default).",
            actor=actor,
            tainted=False,
        )
        pm.update_policy(
            scope="browser",
            decision="deny",
            requires_confirmation=True,
            description="Browser (disabilitato per default).",
            actor=actor,
            tainted=False,
        )


@router.put("/internet")
async def set_internet_enabled(payload: InternetToggleRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, searcher, browser = _deps(request)
    enabled = bool(payload.enabled)
    try:
        sync_internet_policies(pm, enabled, actor="user_ui")
        if not enabled:
            await browser.close()
    except Exception:
        pass
    settings_store = getattr(request.app.state, "app_settings_store", None)
    if settings_store is not None and hasattr(settings_store, "save"):
        try:
            settings_store.save({"security": {"internet_enabled": enabled}})
        except Exception:
            pass
    audit = getattr(request.app.state, "audit_service", None)
    if audit is not None:
        audit.record(
            event_type="security.internet_toggled",
            outcome="enabled" if enabled else "disabled",
            actor="user_ui",
            severity="warning" if enabled else "info",
            target_summary="security.internet_enabled",
            metadata={"internet_enabled": enabled},
        )
    return {
        "internet_enabled": pm.internet_enabled,
        "kill_switch_active": ks.is_active,
        "search": searcher.status(),
        "browser": browser.status(),
    }


@router.put("/search/config")
async def configure_searxng(payload: SearxngConfigRequest, request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, searcher, _browser = _deps(request)
    cleaned = payload.base_url.strip()
    searcher.configure(cleaned)
    settings_store = getattr(request.app.state, "app_settings_store", None)
    if settings_store is not None and hasattr(settings_store, "save"):
        try:
            settings_store.save({"security": {"searxng_url": cleaned}})
        except Exception:
            pass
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
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.screenshot", target_summary="browser:screenshot", actor="user_ui", agent_id="user_ui", create_approval_if_needed=False))
    if not ev.allowed:
        return {"ok": False, "status": "denied", "error": ev.reason, "violation_code": ev.violation_code}
    return await browser.screenshot()


class BrowserTabNewRequest(BaseModel):
    url: str | None = Field(default=None, max_length=1200)
    approval_id: str | None = None


class BrowserTabIndexRequest(BaseModel):
    index: int = Field(..., ge=0, le=50)


class WebCompareRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=250)
    max_sources: int = Field(default=5, ge=1, le=8)
    language: str = Field(default="it", max_length=10)
    approval_id: str | None = None


@router.post("/compare")
async def web_compare(payload: WebCompareRequest, request: Request) -> dict[str, Any]:
    pm, ks, fetcher, searcher, _browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo.", "rows": []}
    ev = pm.evaluate(
        PermissionRequest(
            operation="web.search",
            target_summary=f"compare:{payload.query[:180]}",
            actor="user_ui",
            agent_id="research",
            approval_id=payload.approval_id,
        )
    )
    if not ev.allowed:
        return {
            "ok": False,
            "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied",
            "error": ev.reason,
            "approval_id": ev.approval_id,
            "requires_ui_confirmation": ev.requires_ui_confirmation,
            "rows": [],
        }
    from app.web.research_synthesizer import ResearchSynthesizer

    synth = ResearchSynthesizer(search_provider=searcher, fetch_client=fetcher)
    return await synth.compare(payload.query, max_sources=payload.max_sources, language=payload.language)


@router.get("/browser/tabs")
async def browser_list_tabs(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return await browser.list_tabs()


@router.post("/browser/tabs/new")
async def browser_new_tab(payload: BrowserTabNewRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(
        PermissionRequest(
            operation="browser.navigate",
            target_summary=(payload.url or "about:blank")[:300],
            actor="user_ui",
            agent_id="user_ui",
            approval_id=payload.approval_id,
        )
    )
    if not ev.allowed:
        return {"ok": False, "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied", "error": ev.reason, "approval_id": ev.approval_id, "requires_ui_confirmation": ev.requires_ui_confirmation}
    return await browser.new_tab(payload.url)


@router.post("/browser/tabs/switch")
async def browser_switch_tab(payload: BrowserTabIndexRequest, request: Request) -> dict[str, Any]:
    _pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    return await browser.switch_tab(payload.index)


@router.post("/browser/tabs/close")
async def browser_close_tab(payload: BrowserTabIndexRequest, request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return await browser.close_tab(payload.index)


class BrowserScrollRequest(BaseModel):
    direction: str = Field(default="down", pattern="^(up|down|left|right|top|bottom)$")
    amount: int = Field(default=600, ge=50, le=4000)


class BrowserAccessibilityRequest(BaseModel):
    max_nodes: int = Field(default=80, ge=10, le=200)


@router.get("/browser/state")
async def browser_page_state(request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.page_state", target_summary="browser:state", actor="user_ui", agent_id="user_ui", create_approval_if_needed=False))
    if not ev.allowed:
        return {"ok": False, "status": "denied", "error": ev.reason, "violation_code": ev.violation_code}
    return await browser.page_state()


@router.get("/browser/history")
async def browser_history(request: Request, limit: int = 20) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    items = browser.history(limit=max(1, min(40, int(limit))))
    return {"ok": True, "items": items, "count": len(items), "tainted": True, "taint_sources": ["web"]}


@router.post("/browser/accessibility")
async def browser_accessibility(payload: BrowserAccessibilityRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.accessibility", target_summary="browser:accessibility", actor="user_ui", agent_id="user_ui", create_approval_if_needed=False))
    if not ev.allowed:
        return {"ok": False, "status": "denied", "error": ev.reason, "violation_code": ev.violation_code}
    return await browser.accessibility_tree(max_nodes=payload.max_nodes)


@router.post("/browser/scroll")
async def browser_scroll(payload: BrowserScrollRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.scroll", target_summary=f"browser:scroll:{payload.direction}", actor="user_ui", agent_id="user_ui", create_approval_if_needed=False))
    if not ev.allowed:
        return {"ok": False, "status": "denied", "error": ev.reason, "violation_code": ev.violation_code}
    return await browser.scroll(direction=payload.direction, amount=payload.amount)


@router.post("/browser/extract")
async def browser_extract(request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(PermissionRequest(operation="browser.extract", target_summary="browser:extract", actor="user_ui", agent_id="user_ui", create_approval_if_needed=False))
    if not ev.allowed:
        return {"ok": False, "status": "denied", "error": ev.reason, "violation_code": ev.violation_code}
    return await browser.extract_structured_data()


class BrowserDownloadRequest(BaseModel):
    selector: str = Field(..., min_length=1, max_length=240)
    timeout_ms: int = Field(default=20000, ge=1000, le=120000)
    approval_id: str | None = Field(default=None, max_length=120)


@router.get("/browser/downloads")
async def browser_downloads(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return {"ok": True, "downloads": browser.list_downloads()}


@router.post("/browser/download")
async def browser_download(payload: BrowserDownloadRequest, request: Request) -> dict[str, Any]:
    pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    ev = pm.evaluate(
        PermissionRequest(
            operation="browser.download",
            target_summary=payload.selector[:200],
            actor="user_ui",
            agent_id="user_ui",
            approval_id=payload.approval_id,
        )
    )
    if not ev.allowed:
        return {
            "ok": False,
            "status": "awaiting_approval" if ev.requires_ui_confirmation else "denied",
            "error": ev.reason,
            "approval_id": ev.approval_id,
            "requires_ui_confirmation": ev.requires_ui_confirmation,
            "violation_code": ev.violation_code,
        }
    return await browser.download(selector=payload.selector, timeout_ms=payload.timeout_ms)


class BrowserCdpConnectRequest(BaseModel):
    endpoint_url: str = Field(default="http://127.0.0.1:9222", min_length=10, max_length=160)
    user_opt_in: bool = Field(default=False)


@router.get("/browser/cdp/status")
async def browser_cdp_status(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return browser.cdp_status()


@router.post("/browser/cdp/connect")
async def browser_cdp_connect(payload: BrowserCdpConnectRequest, request: Request) -> dict[str, Any]:
    _pm, ks, _fetcher, _searcher, browser = _deps(request)
    if ks.is_active:
        return {"ok": False, "status": "kill_switch_active", "error": "Kill Switch globale attivo."}
    if not payload.user_opt_in:
        return {
            "ok": False,
            "status": "opt_in_required",
            "error": "Per collegare il tuo browser personale via CDP è richiesta conferma esplicita (user_opt_in=true).",
        }
    return await browser.connect_cdp(payload.endpoint_url)


@router.post("/browser/cdp/disconnect")
async def browser_cdp_disconnect(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return await browser.disconnect_cdp()


@router.post("/browser/close")
async def browser_close(request: Request) -> dict[str, Any]:
    _pm, _ks, _fetcher, _searcher, browser = _deps(request)
    return await browser.close()
