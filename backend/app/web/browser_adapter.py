"""Adattatore Browser isolato (Edge/Chrome) con profilo dedicato (JARVIS v0.4.0 F4).

Garanzie di isolamento:
- Utilizza Edge o Chrome già installato, MAI il profilo personale dell'utente.
- Crea una directory isolata dedicata sotto ``<data_dir>/browser_profile``.
- Tutte le navigazioni passano dalla ``WebPolicy`` (anti-SSRF).
- Tutte le azioni sensibili (click, fill, download) richiedono approvazione HIGH UI.
- Integrato con ``KillSwitchController`` per arresto immediato.
- Riporta onestamente ``available=False`` se Playwright o browser mancano.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from urllib.parse import urlparse

from app.observability.tracing import record_trace_event
from app.tools.lifecycle import KillSwitchController
from app.web.policy import WebPolicy

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def validate_cdp_endpoint(endpoint_url: str) -> tuple[bool, str, str | None]:
    """Valida che l'endpoint CDP sia strettamente loopback locale senza credenziali."""
    raw = (endpoint_url or "").strip()
    if not raw:
        return False, "Endpoint CDP vuoto.", None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "ws"}:
        return False, "Solo endpoint locali http:// o ws:// sono ammessi per CDP.", None
    if parsed.username or parsed.password:
        return False, "Credenziali non ammesse nell'endpoint CDP.", None
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return False, f"CDP ammesso solo su loopback locale (ricevuto '{host or 'vuoto'}').", None
    try:
        port = parsed.port
    except ValueError:
        return False, "Porta CDP non valida.", None
    if port is None or not (1024 <= port <= 65535):
        return False, "Specifica una porta locale valida (1024–65535, es. 9222).", None
    normalized = f"{parsed.scheme}://{host}:{port}"
    return True, "", normalized


def detect_installed_browser() -> tuple[str | None, str | None]:
    """Individua Edge o Chrome già installato sul sistema senza assumere percorsi."""
    if sys.platform == "win32":
        candidates = [
            ("edge", os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe")),
            ("edge", os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")),
            ("chrome", os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe")),
            ("chrome", os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe")),
            ("chrome", os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")),
        ]
        for kind, path in candidates:
            if path and os.path.isfile(path):
                return kind, path
    for kind, bin_name in (
        ("edge", "microsoft-edge"),
        ("chrome", "google-chrome"),
        ("chromium", "chromium"),
        ("chromium", "chromium-browser"),
    ):
        found = shutil.which(bin_name)
        if found:
            return kind, found
    return None, None


class IsolatedBrowserAdapter:
    """Gestore sessione Playwright isolata e pronta per Kill Switch."""

    def __init__(
        self,
        *,
        data_dir: Path | None,
        policy: WebPolicy | None = None,
        kill_switch: KillSwitchController | None = None,
    ) -> None:
        self._profile_dir = (data_dir / "browser_profile") if data_dir is not None else None
        self._downloads_dir = (data_dir / "browser_downloads") if data_dir is not None else None
        self._policy = policy or WebPolicy()
        self._kill_switch = kill_switch
        self._playwright: Any = None
        self._cdp_browser: Any = None
        self._cdp_attached = False
        self._cdp_endpoint: str | None = None
        self._context: Any = None
        self._page: Any = None
        self._current_url: str | None = None
        self._open = False
        self._downloads: list[dict[str, Any]] = []
        self._history: deque[dict[str, str]] = deque(maxlen=40)
        self._lock = asyncio.Lock()

        if self._kill_switch is not None:
            self._kill_switch.register_hook("isolated_browser", self._on_kill_switch)

    @property
    def is_cdp_attached(self) -> bool:
        return bool(self._cdp_attached and self._open and self._page is not None)

    @property
    def browser_mode(self) -> str:
        if self._cdp_attached and self._open:
            return "cdp_attached"
        if self._open:
            return "isolated"
        return "none"

    def cdp_status(self) -> dict[str, Any]:
        return {
            "attached": self.is_cdp_attached,
            "endpoint": self._cdp_endpoint if self._cdp_attached else None,
            "browser_mode": self.browser_mode,
            "playwright_installed": self.playwright_installed(),
            "opt_in_required": True,
            "note": (
                "Collegamento CDP attivo sul browser avviato esplicitamente con porta di debug locale."
                if self.is_cdp_attached
                else "Nessun collegamento CDP attivo. Per collegare il tuo Chrome/Edge già aperto, avvialo esplicitamente con --remote-debugging-port=9222 su 127.0.0.1 e conferma il collegamento."
            ),
        }

    def _record_history(self, url: str, title: str = "") -> None:
        clean_url = (url or "").strip()
        if not clean_url or clean_url == "about:blank":
            return
        self._history.append(
            {
                "url": clean_url[:500],
                "title": (title or "").strip()[:200],
                "visited_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    def history(self, limit: int = 20) -> list[dict[str, str]]:
        """Restituisce la cronologia di navigazione recente della sessione browser isolata."""
        safe_limit = max(1, min(40, int(limit)))
        return list(reversed(list(self._history)[-safe_limit:]))

    async def _on_kill_switch(self, _reason: str) -> None:
        self._open = False
        self._current_url = None
        await self.close()

    @staticmethod
    def playwright_installed() -> bool:
        return importlib.util.find_spec("playwright") is not None

    def _tab_count(self) -> int:
        if not self._open or self._context is None:
            return 0
        try:
            return len(self._context.pages)
        except Exception:
            return 1 if self._page is not None else 0

    def status(self) -> dict[str, Any]:
        browser_kind, browser_path = detect_installed_browser()
        pw = self.playwright_installed()
        available = bool(pw and browser_path and self._profile_dir is not None)
        if not pw:
            reason = "Playwright non installato (opzionale per automazione browser)."
        elif not browser_path:
            reason = "Edge/Chrome non rilevati su questo sistema."
        elif self._profile_dir is None:
            reason = "JARVIS_DATA_DIR non configurata: profilo isolato non disponibile."
        else:
            reason = ""
        return {
            "available": available,
            "reason": reason,
            "playwright_installed": pw,
            "browser_kind": browser_kind,
            "browser_path": browser_path,
            "profile_dir": str(self._profile_dir) if self._profile_dir else None,
            "downloads_dir": str(self._downloads_dir) if self._downloads_dir else None,
            "profile_isolated": not self._cdp_attached,
            "browser_mode": self.browser_mode,
            "cdp_attached": self.is_cdp_attached,
            "cdp_endpoint": self._cdp_endpoint if self._cdp_attached else None,
            "session_open": self._open,
            "current_url": self._current_url,
            "tabs_count": self._tab_count(),
            "downloads_count": len(self.list_downloads()),
        }

    async def connect_cdp(self, endpoint_url: str = "http://127.0.0.1:9222") -> dict[str, Any]:
        """Collega esplicitamente (opt-in utente) una sessione Chrome/Edge già aperta su loopback CDP."""
        ok, err, normalized = validate_cdp_endpoint(endpoint_url)
        if not ok or not normalized:
            record_trace_event(
                event_type="permission_decision",
                component="browser",
                status="denied",
                summary=f"Endpoint CDP rifiutato: {err}",
                data={"endpoint": endpoint_url[:120]},
            )
            return {"ok": False, "status": "denied", "error": err, "browser_mode": self.browser_mode}
        if not self.playwright_installed():
            return {
                "ok": False,
                "status": "unavailable",
                "error": "Playwright non installato: impossibile collegarsi via CDP.",
                "browser_mode": self.browser_mode,
            }
        async with self._lock:
            # Se era aperta una sessione isolata precedente, la chiude prima di agganciarsi al CDP opt-in.
            if self._open and not self._cdp_attached:
                try:
                    if self._context is not None:
                        await self._context.close()
                except Exception:
                    pass
                try:
                    if self._playwright is not None:
                        await self._playwright.stop()
                except Exception:
                    pass
                self._context = None
                self._playwright = None
                self._page = None
                self._open = False
            try:
                from playwright.async_api import async_playwright  # type: ignore[import-not-found]

                pw = await async_playwright().start()
                browser = await pw.chromium.connect_over_cdp(normalized, timeout=8000)
                contexts = list(getattr(browser, "contexts", []) or [])
                ctx = contexts[0] if contexts else await browser.new_context()
                pages = list(getattr(ctx, "pages", []) or [])
                page = pages[0] if pages else await ctx.new_page()
                self._playwright = pw
                self._cdp_browser = browser
                self._context = ctx
                self._page = page
                self._cdp_attached = True
                self._cdp_endpoint = normalized
                self._open = True
                self._current_url = str(getattr(page, "url", "") or "about:blank")
                record_trace_event(
                    event_type="observation",
                    component="browser",
                    status="ok",
                    summary=f"Collegato al browser utente via CDP opt-in ({normalized})",
                    data={"endpoint": normalized, "tabs_count": len(pages), "browser_mode": "cdp_attached"},
                )
                return {
                    "ok": True,
                    "status": "cdp_attached",
                    "browser_mode": "cdp_attached",
                    "endpoint": normalized,
                    "tabs_count": len(pages),
                    "current_url": self._current_url,
                }
            except Exception as exc:
                record_trace_event(
                    event_type="observation",
                    component="browser",
                    status="error",
                    summary=f"Connessione CDP non riuscita ({exc.__class__.__name__})",
                    data={"endpoint": normalized},
                )
                return {
                    "ok": False,
                    "status": "unavailable",
                    "error": (
                        f"Impossibile collegarsi al browser su {normalized} ({exc.__class__.__name__}). "
                        "Assicurati di aver avviato Chrome/Edge con --remote-debugging-port=<porta>."
                    ),
                    "browser_mode": self.browser_mode,
                }

    async def disconnect_cdp(self) -> dict[str, Any]:
        """Scollega la sessione CDP senza chiudere il browser personale dell'utente."""
        async with self._lock:
            if not self._cdp_attached:
                return {"ok": True, "status": "not_attached", "browser_mode": self.browser_mode}
            try:
                if self._playwright is not None:
                    await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
            self._cdp_browser = None
            self._context = None
            self._page = None
            self._cdp_attached = False
            self._cdp_endpoint = None
            self._open = False
            self._current_url = None
            record_trace_event(
                event_type="observation",
                component="browser",
                status="ok",
                summary="Sessione CDP scollegata (browser utente lasciato aperto).",
            )
            return {"ok": True, "status": "disconnected", "browser_mode": "none"}

    async def open(self, *, headless: bool = False) -> dict[str, Any]:
        st = self.status()
        if not st["available"]:
            return {"ok": False, "status": "unavailable", "error": st["reason"]}
        async with self._lock:
            if self._open and self._page is not None:
                return {"ok": True, "status": "already_open", "current_url": self._current_url}
            assert self._profile_dir is not None
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            if self._downloads_dir is not None:
                self._downloads_dir.mkdir(parents=True, exist_ok=True)
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]

            self._playwright = await async_playwright().start()
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self._profile_dir),
                executable_path=st["browser_path"],
                headless=headless,
                accept_downloads=True,
                downloads_path=str(self._downloads_dir) if self._downloads_dir else None,
                args=["--no-first-run", "--disable-sync", "--disable-extensions"],
            )
            pages = self._context.pages
            self._page = pages[0] if pages else await self._context.new_page()
            self._open = True
            self._current_url = "about:blank"
            return {"ok": True, "status": "opened", "profile_dir": str(self._profile_dir), "headless": headless}

    async def _dismiss_cookie_banners(self) -> None:
        """Tenta best-effort di chiudere banner cookie comuni (IT/EN) rifiutando o proseguendo."""
        if self._page is None:
            return
        selectors = (
            "#W0wltc",  # Google "Rifiuta tutto"
            "button:has-text('Rifiuta tutto')",
            "button:has-text('Reject all')",
            "#onetrust-reject-all-handler",
            "#CybotCookiebotDialogBodyButtonDecline",
            "button:has-text('Accetta tutto')",
            "button:has-text('Accept all')",
        )
        for sel in selectors:
            try:
                loc = self._page.locator(sel).first
                if await loc.is_visible(timeout=400):
                    await loc.click(timeout=1200)
                    return
            except Exception:
                continue

    async def navigate(self, url: str) -> dict[str, Any]:
        val = self._policy.validate_url(url)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "verified": False, "status": "denied", "error": val.reason, "error_code": val.violation_code}
        if not self._open or self._page is None:
            opened = await self.open(headless=True)
            if not opened.get("ok"):
                return opened
        async with self._lock:
            await self._page.goto(val.normalized_url, wait_until="domcontentloaded", timeout=20000)
            await self._dismiss_cookie_banners()
            self._current_url = str(self._page.url)
            title = str(await self._page.title())
            text = str(await self._page.inner_text("body"))[:12000]
            self._record_history(self._current_url, title)
            verified = bool(self._current_url.startswith(("https://", "http://")) and (title or text.strip()))
            return {
                "ok": verified,
                "verified": verified,
                "url": self._current_url,
                "title": title,
                "text_preview": text,
                "tainted": True,
                "taint_sources": ["web"],
            }

    async def search_web(self, query: str, *, engine: str = "duckduckgo", limit: int = 8) -> dict[str, Any]:
        """Esegue una ricerca reale nel browser isolato, gestisce banner cookie ed estrae risultati verificati."""
        import urllib.parse

        clean_q = (query or "").strip()
        if not clean_q:
            return {"ok": False, "verified": False, "status": "failed", "error": "Query vuota.", "results": []}
        eng = (engine or "duckduckgo").strip().lower()
        encoded = urllib.parse.quote_plus(clean_q)
        if eng == "google":
            target_url = f"https://www.google.com/search?q={encoded}&hl=it"
        elif eng == "bing":
            target_url = f"https://www.bing.com/search?q={encoded}"
        else:
            eng = "duckduckgo"
            target_url = f"https://duckduckgo.com/?q={encoded}"

        val = self._policy.validate_url(target_url)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "verified": False, "status": "denied", "error": val.reason, "results": []}
        if not self._open or self._page is None:
            opened = await self.open(headless=True)
            if not opened.get("ok"):
                return {**opened, "verified": False, "results": []}

        async with self._lock:
            await self._page.goto(val.normalized_url, wait_until="domcontentloaded", timeout=20000)
            await self._dismiss_cookie_banners()
            self._current_url = str(self._page.url)
            try:
                await self._page.wait_for_timeout(1200)
            except Exception:
                pass
            raw_items = await self._page.evaluate(
                """([maxItems, engineName]) => {
                    const out = [];
                    const seen = new Set();
                    const push = (title, url, snippet) => {
                        const t = (title || '').trim();
                        const u = (url || '').trim();
                        if (!t || !u || !u.startsWith('http') || seen.has(u)) return;
                        seen.add(u);
                        out.push({ title: t.slice(0, 200), url: u.slice(0, 500), snippet: (snippet || '').trim().slice(0, 400), engine: 'browser_' + engineName });
                    };
                    if (engineName === 'google') {
                        document.querySelectorAll('div.g, div[data-sokoban-container]').forEach(el => {
                            if (out.length >= maxItems) return;
                            const a = el.querySelector('a[href^="http"]');
                            const h3 = el.querySelector('h3');
                            const sn = el.querySelector('div[data-sncf], div.VwiC3b');
                            if (a && h3) push(h3.innerText, a.href, sn ? sn.innerText : '');
                        });
                    } else if (engineName === 'bing') {
                        document.querySelectorAll('li.b_algo').forEach(el => {
                            if (out.length >= maxItems) return;
                            const a = el.querySelector('h2 a[href^="http"]');
                            const sn = el.querySelector('.b_caption p, p');
                            if (a) push(a.innerText, a.href, sn ? sn.innerText : '');
                        });
                    } else {
                        document.querySelectorAll('article[data-testid="result"], .result').forEach(el => {
                            if (out.length >= maxItems) return;
                            const a = el.querySelector('a[data-testid="result-title-a"], a.result__a');
                            const sn = el.querySelector('[data-result="snippet"], .result__snippet');
                            if (a) push(a.innerText, a.href, sn ? sn.innerText : '');
                        });
                    }
                    return out.slice(0, maxItems);
                }""",
                [max(1, min(15, limit)), eng],
            )
            items = raw_items if isinstance(raw_items, list) else []
            verified = len(items) > 0
            return {
                "ok": verified,
                "verified": verified,
                "status": "completed" if verified else "no_results",
                "provider": f"browser_{eng}",
                "url": self._current_url,
                "query": clean_q,
                "count": len(items),
                "results": items,
                "error": "" if verified else f"Nessun risultato estratto dalla pagina {eng}.",
                "tainted": True,
                "taint_sources": ["web"],
            }

    def list_downloads(self) -> list[dict[str, Any]]:
        """Restituisce i file realmente presenti nella cartella download isolata del browser."""
        if self._downloads_dir is None or not self._downloads_dir.is_dir():
            return list(self._downloads)
        items: list[dict[str, Any]] = []
        try:
            for entry in sorted(self._downloads_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if not entry.is_file() or entry.is_symlink():
                    continue
                stat = entry.stat()
                items.append(
                    {
                        "name": entry.name,
                        "size_bytes": stat.st_size,
                        "in_progress": entry.suffix.lower() in {".crdownload", ".part", ".tmp"},
                        "modified_ts": round(stat.st_mtime, 2),
                    }
                )
                if len(items) >= 30:
                    break
        except OSError:
            return list(self._downloads)
        return items

    async def list_tabs(self) -> dict[str, Any]:
        if not self._open or self._context is None:
            return {"ok": True, "session_open": False, "tabs": []}
        tabs: list[dict[str, Any]] = []
        for idx, page in enumerate(list(self._context.pages)):
            try:
                title = str(await page.title())
            except Exception:
                title = ""
            tabs.append(
                {
                    "index": idx,
                    "url": str(getattr(page, "url", "") or ""),
                    "title": title,
                    "active": page is self._page,
                }
            )
        return {"ok": True, "session_open": True, "tabs": tabs}

    async def new_tab(self, url: str | None = None) -> dict[str, Any]:
        if url:
            val = self._policy.validate_url(url)
            if not val.allowed or not val.normalized_url:
                return {"ok": False, "status": "denied", "error": val.reason, "error_code": val.violation_code}
            safe_url = val.normalized_url
        else:
            safe_url = None
        if not self._open or self._context is None:
            opened = await self.open(headless=True)
            if not opened.get("ok"):
                return opened
        async with self._lock:
            page = await self._context.new_page()
            self._page = page
            if safe_url:
                await page.goto(safe_url, wait_until="domcontentloaded", timeout=20000)
                await self._dismiss_cookie_banners()
                self._current_url = str(page.url)
            else:
                self._current_url = "about:blank"
            idx = max(0, len(self._context.pages) - 1)
            return {"ok": True, "index": idx, "url": self._current_url, "tabs_count": len(self._context.pages)}

    async def switch_tab(self, index: int) -> dict[str, Any]:
        if not self._open or self._context is None:
            return {"ok": False, "status": "unavailable", "error": "Sessione browser non aperta."}
        async with self._lock:
            pages = list(self._context.pages)
            if not (0 <= index < len(pages)):
                return {"ok": False, "status": "failed", "error": f"Indice scheda non valido: {index}."}
            self._page = pages[index]
            self._current_url = str(getattr(self._page, "url", "") or "")
            try:
                await self._page.bring_to_front()
            except Exception:
                pass
            return {"ok": True, "index": index, "url": self._current_url}

    async def close_tab(self, index: int) -> dict[str, Any]:
        if not self._open or self._context is None:
            return {"ok": False, "status": "unavailable", "error": "Sessione browser non aperta."}
        async with self._lock:
            pages = list(self._context.pages)
            if not (0 <= index < len(pages)):
                return {"ok": False, "status": "failed", "error": f"Indice scheda non valido: {index}."}
            target = pages[index]
            await target.close()
            remaining = list(self._context.pages)
            self._page = remaining[-1] if remaining else None
            self._current_url = str(getattr(self._page, "url", "") or "") if self._page else None
            return {"ok": True, "closed_index": index, "tabs_count": len(remaining), "current_url": self._current_url}

    async def extract_structured_data(self) -> dict[str, Any]:
        """Estrae titoli, link, tabelle e candidati prezzo reali dalla pagina attiva (tainted=web)."""
        if not self._open or self._page is None:
            return {"ok": False, "status": "unavailable", "error": "Sessione browser non aperta.", "tainted": True, "taint_sources": ["web"]}
        from app.web.research_synthesizer import extract_price_candidates

        async with self._lock:
            payload = await self._page.evaluate(
                """() => {
                    const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
                        .slice(0, 20)
                        .map(el => (el.innerText || '').trim())
                        .filter(Boolean);
                    const links = Array.from(document.querySelectorAll('a[href^="https://"]'))
                        .slice(0, 30)
                        .map(a => ({ text: (a.innerText || '').trim().slice(0, 100), url: a.href.slice(0, 400) }))
                        .filter(l => l.text);
                    const tables = Array.from(document.querySelectorAll('table'))
                        .slice(0, 5)
                        .map(tbl => Array.from(tbl.querySelectorAll('tr')).slice(0, 20).map(tr =>
                            Array.from(tr.querySelectorAll('th, td')).slice(0, 8).map(c => (c.innerText || '').trim().slice(0, 80))
                        ));
                    const bodyText = (document.body ? document.body.innerText : '').slice(0, 10000);
                    return { title: document.title || '', url: location.href || '', headings, links, tables, bodyText };
                }"""
            )
            body_text = str((payload or {}).get("bodyText") or "")
            prices = extract_price_candidates(body_text, limit=12)
            return {
                "ok": True,
                "url": str((payload or {}).get("url") or self._current_url or ""),
                "title": str((payload or {}).get("title") or ""),
                "headings": (payload or {}).get("headings") or [],
                "links": (payload or {}).get("links") or [],
                "tables": (payload or {}).get("tables") or [],
                "price_candidates": prices,
                "tainted": True,
                "taint_sources": ["web"],
            }

    async def interact(self, *, action: str, selector: str, value: str | None = None) -> dict[str, Any]:
        if not self._open or self._page is None:
            return {"ok": False, "status": "unavailable", "error": "Sessione browser non aperta."}
        act = action.strip().lower()
        async with self._lock:
            if act == "click":
                await self._page.click(selector, timeout=10000)
                self._current_url = str(self._page.url)
                return {"ok": True, "action": "click", "selector": selector, "url": self._current_url, "tainted": True, "taint_sources": ["web"]}
            if act == "fill":
                await self._page.fill(selector, value or "", timeout=10000)
                return {"ok": True, "action": "fill", "selector": selector, "url": self._current_url, "tainted": True, "taint_sources": ["web"]}
            return {"ok": False, "status": "failed", "error": f"Azione browser non supportata: {action}"}

    async def page_state(self) -> dict[str, Any]:
        """Restituisce lo stato attuale della pagina attiva (URL, titolo, scroll, focus, readiness)."""
        if not self._open or self._page is None:
            return {
                "ok": False,
                "status": "unavailable",
                "error": "Sessione browser non aperta.",
                "tainted": True,
                "taint_sources": ["web"],
            }
        async with self._lock:
            payload = await self._page.evaluate(
                """() => {
                    const active = document.activeElement;
                    return {
                        url: location.href || '',
                        title: document.title || '',
                        ready_state: document.readyState || '',
                        scroll_x: Math.round(window.scrollX || 0),
                        scroll_y: Math.round(window.scrollY || 0),
                        scroll_height: Math.round((document.documentElement && document.documentElement.scrollHeight) || 0),
                        viewport_height: Math.round(window.innerHeight || 0),
                        focused_tag: active ? (active.tagName || '').toLowerCase() : '',
                        focused_role: active ? (active.getAttribute('role') || '') : '',
                    };
                }"""
            )
            data = payload if isinstance(payload, dict) else {}
            self._current_url = str(data.get("url") or self._current_url or "")
            return {
                "ok": True,
                **data,
                "history_count": len(self._history),
                "tainted": True,
                "taint_sources": ["web"],
            }

    async def accessibility_tree(self, *, max_nodes: int = 80) -> dict[str, Any]:
        """Acquisisce uno snapshot ARIA/accessibilità leggero della pagina attiva (tainted=web)."""
        if not self._open or self._page is None:
            return {
                "ok": False,
                "status": "unavailable",
                "error": "Sessione browser non aperta.",
                "tainted": True,
                "taint_sources": ["web"],
            }
        safe_max = max(10, min(200, int(max_nodes)))
        async with self._lock:
            nodes: list[dict[str, Any]] = []
            source = "dom_aria_fallback"
            # Usa API Playwright accessibility se disponibile; altrimenti fallback DOM ARIA.
            a11y = getattr(self._page, "accessibility", None)
            if a11y is not None and hasattr(a11y, "snapshot"):
                try:
                    snap = await a11y.snapshot(interesting_only=True)
                    if isinstance(snap, dict):
                        source = "playwright_accessibility"

                        def _walk(node: dict[str, Any], depth: int = 0) -> None:
                            if len(nodes) >= safe_max:
                                return
                            role = str(node.get("role") or "")
                            name = str(node.get("name") or "")[:160]
                            if role or name:
                                nodes.append(
                                    {
                                        "role": role,
                                        "name": name,
                                        "depth": depth,
                                        "disabled": bool(node.get("disabled", False)),
                                        "focused": bool(node.get("focused", False)),
                                    }
                                )
                            for child in node.get("children") or []:
                                if isinstance(child, dict):
                                    _walk(child, depth + 1)

                        _walk(snap)
                except Exception:
                    nodes = []
            if not nodes:
                raw = await self._page.evaluate(
                    """(maxNodes) => {
                        const sel = 'a, button, input, select, textarea, [role], h1, h2, h3, label';
                        return Array.from(document.querySelectorAll(sel)).slice(0, maxNodes).map((el, i) => ({
                            node_id: 'dom:' + (i + 1),
                            tag: (el.tagName || '').toLowerCase(),
                            role: el.getAttribute('role') || (el.tagName || '').toLowerCase(),
                            name: ((el.getAttribute('aria-label') || el.innerText || el.getAttribute('placeholder') || '') + '').trim().slice(0, 140),
                            disabled: !!el.disabled,
                            sensitive: (el.getAttribute('type') || '').toLowerCase() === 'password',
                        }));
                    }""",
                    safe_max,
                )
                nodes = raw if isinstance(raw, list) else []
            return {
                "ok": True,
                "url": self._current_url,
                "source": source,
                "node_count": len(nodes),
                "nodes": nodes,
                "tainted": True,
                "taint_sources": ["web"],
            }

    async def scroll(self, *, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        """Scorre la pagina attiva in modo sicuro e restituisce la nuova posizione di scroll."""
        if not self._open or self._page is None:
            return {"ok": False, "status": "unavailable", "error": "Sessione browser non aperta."}
        dir_low = (direction or "down").strip().lower()
        safe_amount = max(50, min(4000, int(amount)))
        dx = 0
        dy = 0
        if dir_low == "down":
            dy = safe_amount
        elif dir_low == "up":
            dy = -safe_amount
        elif dir_low == "right":
            dx = safe_amount
        elif dir_low == "left":
            dx = -safe_amount
        elif dir_low == "top":
            dy = -999999
        elif dir_low == "bottom":
            dy = 999999
        else:
            return {"ok": False, "status": "failed", "error": f"Direzione scroll non valida: {direction}"}
        async with self._lock:
            pos = await self._page.evaluate(
                """([dx, dy]) => {
                    window.scrollBy({ left: dx, top: dy, behavior: 'instant' });
                    return { scroll_x: Math.round(window.scrollX || 0), scroll_y: Math.round(window.scrollY || 0) };
                }""",
                [dx, dy],
            )
            return {
                "ok": True,
                "direction": dir_low,
                "amount": safe_amount,
                "position": pos if isinstance(pos, dict) else {},
                "url": self._current_url,
                "tainted": True,
                "taint_sources": ["web"],
            }

    async def screenshot(self) -> dict[str, Any]:
        if not self._open or self._page is None:
            return {"ok": False, "status": "unavailable", "error": "Sessione browser non aperta."}
        import base64

        async with self._lock:
            raw = await self._page.screenshot(type="png", full_page=False)
            return {
                "ok": True,
                "url": self._current_url,
                "mime_type": "image/png",
                "base64_png": base64.b64encode(raw).decode("ascii"),
            }

    @staticmethod
    def _sanitize_download_filename(raw_name: str) -> str:
        """Sanifica un nome file di download bloccando traversal e caratteri riservati Windows."""
        import re as _re

        base = Path(raw_name or "download.bin").name
        # Rimuove caratteri di controllo e riservati su Windows (<>:"/\|?*).
        cleaned = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")
        if not cleaned or cleaned in {".", ".."}:
            cleaned = "download.bin"
        stem = Path(cleaned).stem.upper()
        reserved = {
            "CON", "PRN", "AUX", "NUL",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
        if stem in reserved:
            cleaned = f"file_{cleaned}"
        return cleaned[:160]

    def _resolve_unique_download_path(self, filename: str) -> Path:
        """Garantisce percorso unico e strettamente confinato in ``self._downloads_dir``."""
        root = self._downloads_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)
        safe_name = self._sanitize_download_filename(filename)
        candidate = (root / safe_name).resolve()
        if candidate.parent != root:
            candidate = root / "download.bin"
        if not candidate.exists():
            return candidate
        stem = candidate.stem
        suffix = candidate.suffix
        for idx in range(1, 1000):
            alt = (root / f"{stem}_{idx}{suffix}").resolve()
            if alt.parent == root and not alt.exists():
                return alt
        import uuid as _uuid

        return root / f"{stem}_{_uuid.uuid4().hex[:8]}{suffix}"

    async def download(self, *, selector: str, timeout_ms: int = 20000) -> dict[str, Any]:
        """Avvia e verifica un download reale in modalità isolata (mai auto-esecuzione)."""
        if not self._open or self._page is None:
            return {
                "ok": False,
                "status": "unavailable",
                "error": "Sessione browser non aperta.",
                "tainted": True,
                "taint_sources": ["web"],
            }
        if self._downloads_dir is None:
            return {
                "ok": False,
                "status": "unavailable",
                "error": "Directory download isolata non configurata.",
                "tainted": True,
                "taint_sources": ["web"],
            }
        clean_selector = (selector or "").strip()
        if not clean_selector:
            return {
                "ok": False,
                "status": "failed",
                "error": "Selettore di download mancante.",
                "tainted": True,
                "taint_sources": ["web"],
            }
        safe_timeout = max(1000, min(120000, int(timeout_ms)))
        dangerous_exts = {".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".scr", ".jar", ".dll"}

        async with self._lock:
            try:
                async with self._page.expect_download(timeout=safe_timeout) as dl_info:
                    await self._page.locator(clean_selector).first.click(timeout=min(safe_timeout, 15000))
                download_obj = await dl_info.value
                suggested = str(getattr(download_obj, "suggested_filename", "") or "download.bin")
                target_path = self._resolve_unique_download_path(suggested)
                await download_obj.save_as(str(target_path))
            except Exception as exc:
                return {
                    "ok": False,
                    "status": "failed",
                    "error": f"Download non riuscito o scaduto: {exc}",
                    "selector": clean_selector,
                    "url": self._current_url,
                    "tainted": True,
                    "taint_sources": ["web"],
                }

            exists = target_path.is_file()
            size_bytes = target_path.stat().st_size if exists else 0
            if not exists or size_bytes == 0:
                return {
                    "ok": False,
                    "status": "partially_completed" if exists else "failed",
                    "error": "File scaricato vuoto o non confermato su disco." if exists else "File scaricato non trovato su disco.",
                    "path": str(target_path),
                    "filename": target_path.name,
                    "size_bytes": size_bytes,
                    "url": self._current_url,
                    "tainted": True,
                    "taint_sources": ["web"],
                }

            ext = target_path.suffix.lower()
            is_executable = ext in dangerous_exts
            return {
                "ok": True,
                "status": "succeeded",
                "verified": True,
                "filename": target_path.name,
                "path": str(target_path),
                "size_bytes": size_bytes,
                "source_url": self._current_url,
                "executable_warning": is_executable,
                "warning": (
                    "File potenzialmente eseguibile scaricato dal web: NON verrà mai eseguito automaticamente."
                    if is_executable
                    else ""
                ),
                "tainted": True,
                "taint_sources": ["web"],
            }

    async def close(self) -> dict[str, Any]:
        async with self._lock:
            was_cdp = self._cdp_attached
            # Se siamo collegati via CDP opt-in NON chiudiamo le schede/finestre personali dell'utente.
            if not was_cdp:
                try:
                    if self._context is not None:
                        await self._context.close()
                except Exception:
                    pass
            try:
                if self._playwright is not None:
                    await self._playwright.stop()
            except Exception:
                pass
            self._context = None
            self._cdp_browser = None
            self._playwright = None
            self._page = None
            self._cdp_attached = False
            self._cdp_endpoint = None
            self._open = False
            self._current_url = None
        return {"ok": True, "status": "disconnected" if was_cdp else "closed", "browser_mode": "none"}
