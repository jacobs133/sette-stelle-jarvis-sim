"""Adattatori ToolRegistry per il browser isolato (Edge/Chrome via Playwright) — JARVIS v0.5.2.

Garanzie di sicurezza:
- Ogni tool passa sempre da ``ToolExecutionEngine`` -> ``PermissionManager`` -> ``WebPolicy``.
- Tutti i tool che leggono contenuti dal web dichiarano ``produces_taint=("web",)``.
- Le azioni interattive/sensibili (``browser.click``, ``browser.fill``, ``browser.download``,
  ``browser.interact``) restano ``HIGH`` nel registro permessi backend e richiedono approvazione GUI.
- Riporta onestamente ``status="unavailable"`` quando Playwright, browser o ``JARVIS_DATA_DIR`` mancano.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolResult, ToolSpec


def _availability_from_adapter(adapter: Any, *, requires_playwright: bool = True) -> ToolAvailability:
    if adapter is None:
        return ToolAvailability(available=False, reason="Adattatore browser isolato non inizializzato.", platform="all")
    if not requires_playwright:
        return ToolAvailability(available=True, platform="all")
    if hasattr(adapter, "status"):
        try:
            st = adapter.status()
            return ToolAvailability(
                available=bool(st.get("available")),
                reason=str(st.get("reason") or ""),
                platform="all",
            )
        except Exception as exc:
            return ToolAvailability(available=False, reason=str(exc), platform="all")
    return ToolAvailability(available=False, reason="Stato browser non verificabile.", platform="all")


def _wrap_browser_dict(
    tool_name: str,
    res: Mapping[str, Any],
    *,
    ok_summary: str,
    fail_summary: str,
    default_taint: tuple[str, ...] = (),
) -> ToolResult:
    ok = bool(res.get("ok"))
    raw_status = str(res.get("status") or ("succeeded" if ok else "failed")).strip().lower()
    if raw_status == "completed":
        raw_status = "succeeded"
    elif raw_status in {"already_open", "opened", "closed"}:
        raw_status = "succeeded"
    elif raw_status == "no_results":
        raw_status = "failed"
    taint_sources = tuple(res.get("taint_sources") or default_taint)
    tainted = bool(res.get("tainted") or taint_sources)
    error = str(res.get("error") or "") or None
    error_code = str(res.get("error_code") or "") or None
    return ToolResult(
        ok=ok,
        tool_name=tool_name,
        status=raw_status if raw_status else ("succeeded" if ok else "failed"),
        summary=ok_summary if ok else (error or fail_summary),
        data=dict(res),
        error=None if ok else (error or fail_summary),
        error_code=None if ok else error_code,
        tainted=tainted,
        taint_sources=taint_sources,
    )


class _BaseBrowserTool(ToolAdapter):
    def __init__(self, browser_adapter: Any) -> None:
        self._browser = browser_adapter

    def availability(self) -> ToolAvailability:
        return _availability_from_adapter(self._browser, requires_playwright=True)

    async def release_all_inputs(self) -> None:
        """Non detiene input OS globali; su Kill Switch il browser viene chiuso dall'hook dedicato."""
        return None


class BrowserOpenTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.open",
        title="Apri browser isolato",
        description="Avvia Edge o Chrome con profilo isolato dedicato di JARVIS.",
        category="browser",
        parameters_schema={
            "type": "object",
            "properties": {"headless": {"type": "boolean", "default": False}},
        },
        read_only=False,
        idempotent=True,
        default_timeout_s=25.0,
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        res = await self._browser.open(headless=bool(args.get("headless", False)))
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Browser isolato pronto ({res.get('status', 'opened')}).",
            fail_summary="Impossibile avviare il browser isolato.",
        )


class BrowserCloseTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.close",
        title="Chiudi browser isolato",
        description="Chiude la sessione corrente del browser isolato di JARVIS.",
        category="browser",
        parameters_schema={"type": "object", "properties": {}},
        read_only=False,
        idempotent=True,
        default_timeout_s=15.0,
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    def availability(self) -> ToolAvailability:
        return _availability_from_adapter(self._browser, requires_playwright=False)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        res = await self._browser.close()
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary="Sessione browser isolata chiusa.",
            fail_summary="Impossibile chiudere la sessione browser.",
        )


class BrowserNavigateTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.navigate",
        title="Naviga nel browser isolato",
        description="Naviga verso un URL HTTPS validato da WebPolicy nel browser isolato (tainted=web).",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["url"],
            "properties": {"url": {"type": "string"}},
        },
        read_only=True,
        idempotent=True,
        default_timeout_s=30.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        url = str(args.get("url") or "").strip()
        if not url:
            return ToolResult(ok=False, tool_name=self._SPEC.name, status="failed", summary="URL mancante.", error="URL mancante.", error_code="missing_url")
        res = await self._browser.navigate(url)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Pagina aperta: {res.get('title') or res.get('url') or url}",
            fail_summary=f"Navigazione fallita verso {url}.",
            default_taint=("web",),
        )


class BrowserSearchTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.search",
        title="Cerca nel browser isolato",
        description="Esegue una ricerca web reale nel browser isolato ed estrae i risultati (tainted=web).",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "engine": {"type": "string", "enum": ["duckduckgo", "google", "bing"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 15},
            },
        },
        read_only=True,
        idempotent=True,
        default_timeout_s=30.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args.get("query") or "").strip()
        engine = str(args.get("engine") or "duckduckgo").strip().lower()
        limit = max(1, min(15, int(args.get("limit") or 8)))
        res = await self._browser.search_web(query, engine=engine, limit=limit)
        count = int(res.get("count") or len(res.get("results") or []))
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Trovati {count} risultati reali per '{query}' su {engine}.",
            fail_summary=f"Nessun risultato reale per '{query}'.",
            default_taint=("web",),
        )


class BrowserPageStateTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.page_state",
        title="Stato pagina browser",
        description="Legge URL, titolo, stato di caricamento, scroll e focus della pagina attiva.",
        category="browser",
        parameters_schema={"type": "object", "properties": {}},
        read_only=True,
        idempotent=True,
        default_timeout_s=15.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        res = await self._browser.page_state()
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Stato pagina letto: {res.get('title') or res.get('url') or 'attiva'}.",
            fail_summary="Impossibile leggere lo stato della pagina.",
            default_taint=("web",),
        )


class BrowserAccessibilityTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.accessibility",
        title="Albero accessibilità browser",
        description="Acquisisce lo snapshot ARIA/accessibilità della pagina attiva nel browser isolato.",
        category="browser",
        parameters_schema={
            "type": "object",
            "properties": {"max_nodes": {"type": "integer", "minimum": 10, "maximum": 200}},
        },
        read_only=True,
        idempotent=True,
        default_timeout_s=20.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        max_nodes = max(10, min(200, int(args.get("max_nodes") or 80)))
        res = await self._browser.accessibility_tree(max_nodes=max_nodes)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Snapshot accessibilità letto ({res.get('node_count', 0)} nodi).",
            fail_summary="Impossibile acquisire l'albero di accessibilità.",
            default_taint=("web",),
        )


class BrowserExtractTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.extract",
        title="Estrai dati dalla pagina",
        description="Estrae titoli, link HTTPS, tabelle e possibili prezzi dalla pagina attiva (tainted=web).",
        category="browser",
        parameters_schema={"type": "object", "properties": {}},
        read_only=True,
        idempotent=True,
        default_timeout_s=20.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        res = await self._browser.extract_structured_data()
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Estratti contenuti strutturati da {res.get('url') or 'pagina attiva'}.",
            fail_summary="Impossibile estrarre contenuti strutturati dalla pagina.",
            default_taint=("web",),
        )


class BrowserScrollTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.scroll",
        title="Scorri pagina browser",
        description="Scorre la pagina attiva nel browser isolato in una direzione specifica.",
        category="browser",
        parameters_schema={
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "left", "right", "top", "bottom"]},
                "amount": {"type": "integer", "minimum": 50, "maximum": 4000},
            },
        },
        read_only=False,
        idempotent=True,
        default_timeout_s=15.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        direction = str(args.get("direction") or "down").strip().lower()
        amount = max(50, min(4000, int(args.get("amount") or 600)))
        res = await self._browser.scroll(direction=direction, amount=amount)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Scorrimento eseguito ({direction}, {amount}px).",
            fail_summary="Impossibile scorrere la pagina.",
            default_taint=("web",),
        )


class BrowserListTabsTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.list_tabs",
        title="Elenca schede browser",
        description="Elenca le schede aperte nella sessione isolata del browser.",
        category="browser",
        parameters_schema={"type": "object", "properties": {}},
        read_only=True,
        idempotent=True,
        default_timeout_s=10.0,
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    def availability(self) -> ToolAvailability:
        return _availability_from_adapter(self._browser, requires_playwright=False)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        res = await self._browser.list_tabs()
        tabs = res.get("tabs") or []
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"{len(tabs)} schede aperte nel browser isolato.",
            fail_summary="Impossibile elencare le schede.",
        )


class BrowserNewTabTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.new_tab",
        title="Nuova scheda browser",
        description="Apre una nuova scheda nel browser isolato (URL validato da WebPolicy).",
        category="browser",
        parameters_schema={
            "type": "object",
            "properties": {"url": {"type": "string"}},
        },
        read_only=False,
        idempotent=False,
        default_timeout_s=25.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        url = str(args.get("url") or "").strip() or None
        res = await self._browser.new_tab(url=url)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Nuova scheda aperta (indice {res.get('index')}).",
            fail_summary="Impossibile aprire una nuova scheda.",
            default_taint=("web",) if url else (),
        )


class BrowserSwitchTabTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.switch_tab",
        title="Cambia scheda browser",
        description="Attiva una scheda specifica nel browser isolato.",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["index"],
            "properties": {"index": {"type": "integer", "minimum": 0}},
        },
        read_only=False,
        idempotent=True,
        default_timeout_s=10.0,
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        index = int(args.get("index", 0))
        res = await self._browser.switch_tab(index)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Scheda attiva impostata su indice {index}.",
            fail_summary=f"Impossibile passare alla scheda {index}.",
        )


class BrowserCloseTabTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.close_tab",
        title="Chiudi scheda browser",
        description="Chiude una scheda specifica nel browser isolato.",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["index"],
            "properties": {"index": {"type": "integer", "minimum": 0}},
        },
        read_only=False,
        idempotent=False,
        default_timeout_s=10.0,
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        index = int(args.get("index", 0))
        res = await self._browser.close_tab(index)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Scheda {index} chiusa.",
            fail_summary=f"Impossibile chiudere la scheda {index}.",
        )


class BrowserListDownloadsTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.list_downloads",
        title="Elenca download isolati",
        description="Elenca i file presenti nella cartella download isolata del browser.",
        category="browser",
        parameters_schema={"type": "object", "properties": {}},
        read_only=True,
        idempotent=True,
        default_timeout_s=10.0,
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    def availability(self) -> ToolAvailability:
        return _availability_from_adapter(self._browser, requires_playwright=False)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        downloads = self._browser.list_downloads()
        return ToolResult(
            ok=True,
            tool_name=self._SPEC.name,
            status="succeeded",
            summary=f"{len(downloads)} download rilevati nella cartella isolata.",
            data={"ok": True, "downloads": downloads, "count": len(downloads)},
        )


class BrowserScreenshotTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.screenshot",
        title="Screenshot pagina browser",
        description="Cattura uno screenshot PNG della pagina attiva nel browser isolato.",
        category="browser",
        parameters_schema={"type": "object", "properties": {}},
        read_only=True,
        idempotent=True,
        default_timeout_s=20.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        res = await self._browser.screenshot()
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary="Screenshot della pagina acquisito.",
            fail_summary="Impossibile acquisire lo screenshot della pagina.",
            default_taint=("web",),
        )


class BrowserClickTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.click",
        title="Click nel browser isolato",
        description="Esegue un click su un selettore DOM nel browser isolato (operazione HIGH).",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["selector"],
            "properties": {"selector": {"type": "string"}},
        },
        read_only=False,
        idempotent=False,
        default_timeout_s=20.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        selector = str(args.get("selector") or "").strip()
        res = await self._browser.interact(action="click", selector=selector)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Click eseguito su '{selector}'.",
            fail_summary=f"Click fallito su '{selector}'.",
            default_taint=("web",),
        )


class BrowserFillTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.fill",
        title="Compila campo browser",
        description="Compila un campo o form nel browser isolato (operazione HIGH).",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["selector", "value"],
            "properties": {
                "selector": {"type": "string"},
                "value": {"type": "string"},
            },
        },
        read_only=False,
        idempotent=False,
        default_timeout_s=20.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        selector = str(args.get("selector") or "").strip()
        value = str(args.get("value") or "")
        res = await self._browser.interact(action="fill", selector=selector, value=value)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Campo '{selector}' compilato.",
            fail_summary=f"Compilazione fallita su '{selector}'.",
            default_taint=("web",),
        )


class BrowserInteractTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.interact",
        title="Interazione browser isolato",
        description="Esegue click o compilazione su un selettore nel browser isolato (operazione HIGH).",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["action", "selector"],
            "properties": {
                "action": {"type": "string", "enum": ["click", "fill"]},
                "selector": {"type": "string"},
                "value": {"type": "string"},
            },
        },
        read_only=False,
        idempotent=False,
        default_timeout_s=20.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        action = str(args.get("action") or "").strip().lower()
        selector = str(args.get("selector") or "").strip()
        value = args.get("value")
        res = await self._browser.interact(
            action=action,
            selector=selector,
            value=str(value) if value is not None else None,
        )
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary=f"Interazione '{action}' eseguita su '{selector}'.",
            fail_summary=f"Interazione '{action}' fallita su '{selector}'.",
            default_taint=("web",),
        )


class BrowserDownloadTool(_BaseBrowserTool):
    _SPEC = ToolSpec(
        name="browser.download",
        title="Download controllato browser",
        description="Avvia un download nella cartella isolata del browser (operazione HIGH).",
        category="browser",
        parameters_schema={
            "type": "object",
            "required": ["selector"],
            "properties": {"selector": {"type": "string"}},
        },
        read_only=False,
        idempotent=False,
        default_timeout_s=30.0,
        produces_taint=("web",),
    )

    @property
    def spec(self) -> ToolSpec:
        return self._SPEC

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        if not hasattr(self._browser, "download"):
            return ToolResult(
                ok=False,
                tool_name=self._SPEC.name,
                status="unavailable",
                summary="Download automatico non implementato sull'adattatore browser corrente.",
                error="Download automatico non ancora supportato su questo adattatore browser.",
                error_code="download_not_supported",
                tainted=True,
                taint_sources=("web",),
            )
        selector = str(args.get("selector") or "").strip()
        res = await self._browser.download(selector=selector)
        return _wrap_browser_dict(
            self._SPEC.name,
            res,
            ok_summary="Download avviato nella cartella isolata.",
            fail_summary="Download non riuscito.",
            default_taint=("web",),
        )


def build_browser_tools(browser_adapter: Any) -> list[ToolAdapter]:
    """Restituisce tutti gli adattatori ToolRegistry collegati al browser isolato."""
    return [
        BrowserOpenTool(browser_adapter),
        BrowserCloseTool(browser_adapter),
        BrowserNavigateTool(browser_adapter),
        BrowserSearchTool(browser_adapter),
        BrowserPageStateTool(browser_adapter),
        BrowserAccessibilityTool(browser_adapter),
        BrowserExtractTool(browser_adapter),
        BrowserScrollTool(browser_adapter),
        BrowserListTabsTool(browser_adapter),
        BrowserNewTabTool(browser_adapter),
        BrowserSwitchTabTool(browser_adapter),
        BrowserCloseTabTool(browser_adapter),
        BrowserListDownloadsTool(browser_adapter),
        BrowserScreenshotTool(browser_adapter),
        BrowserClickTool(browser_adapter),
        BrowserFillTool(browser_adapter),
        BrowserInteractTool(browser_adapter),
        BrowserDownloadTool(browser_adapter),
    ]
