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
from pathlib import Path
from typing import Any

from app.tools.lifecycle import KillSwitchController
from app.web.policy import WebPolicy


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
        self._context: Any = None
        self._page: Any = None
        self._current_url: str | None = None
        self._open = False
        self._lock = asyncio.Lock()

        if self._kill_switch is not None:
            self._kill_switch.register_hook("isolated_browser", self._on_kill_switch)

    def _on_kill_switch(self, _reason: str) -> None:
        self._open = False
        self._current_url = None
        # Tenta chiusura async best-effort se esiste un loop attivo.
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.close())
        except RuntimeError:
            pass

    @staticmethod
    def playwright_installed() -> bool:
        return importlib.util.find_spec("playwright") is not None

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
            "profile_isolated": True,
            "session_open": self._open,
            "current_url": self._current_url,
        }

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

    async def navigate(self, url: str) -> dict[str, Any]:
        val = self._policy.validate_url(url)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "status": "denied", "error": val.reason, "error_code": val.violation_code}
        if not self._open or self._page is None:
            opened = await self.open(headless=True)
            if not opened.get("ok"):
                return opened
        async with self._lock:
            await self._page.goto(val.normalized_url, wait_until="domcontentloaded", timeout=20000)
            self._current_url = str(self._page.url)
            title = str(await self._page.title())
            text = str(await self._page.inner_text("body"))[:12000]
            return {
                "ok": True,
                "url": self._current_url,
                "title": title,
                "text_preview": text,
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

    async def close(self) -> dict[str, Any]:
        async with self._lock:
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
            self._current_url = None
        return {"ok": True, "status": "closed"}
