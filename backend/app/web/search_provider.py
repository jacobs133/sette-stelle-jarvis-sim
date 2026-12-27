"""Provider di ricerca web opzionale SearXNG (local-first, nessuna dipendenza cloud) (JARVIS v0.4.0 F4)."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from typing import Any

from app.web.policy import WebPolicy


class SearXNGSearchProvider:
    """Interroga un'istanza SearXNG configurata dall'utente senza mai inventare risultati."""

    def __init__(self, *, base_url: str = "", timeout_seconds: float = 10.0) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._timeout = max(2.0, min(30.0, timeout_seconds))
        self._policy = WebPolicy(allow_http=True, resolve_dns=True)

    @property
    def configured(self) -> bool:
        return bool(self._base_url)

    @property
    def base_url(self) -> str:
        return self._base_url

    def configure(self, base_url: str) -> None:
        self._base_url = base_url.strip().rstrip("/")

    def status(self) -> dict[str, Any]:
        return {
            "provider": "searxng",
            "configured": self.configured,
            "base_url": self._base_url or None,
            "reason": "" if self.configured else "Nessuna istanza SearXNG configurata (ricerca web opzionale).",
        }

    async def search(self, query: str, *, limit: int = 8, language: str = "it") -> dict[str, Any]:
        clean_q = query.strip()
        if not clean_q:
            return {"ok": False, "error": "Query di ricerca vuota.", "results": [], "tainted": True, "taint_sources": ["web"]}
        if not self.configured:
            return {
                "ok": False,
                "status": "unavailable",
                "error": "SearXNG non configurato. Imposta un URL locale o self-hosted nelle impostazioni Web.",
                "results": [],
                "tainted": True,
                "taint_sources": ["web"],
            }

        # Consente loopback solo per l'URL SearXNG esplicitamente configurato dall'utente.
        val = self._policy.validate_url(self._base_url, allow_local_loopback=True)
        if not val.allowed or not val.normalized_url:
            return {
                "ok": False,
                "status": "denied",
                "error": f"URL SearXNG non valido: {val.reason}",
                "results": [],
                "tainted": True,
                "taint_sources": ["web"],
            }

        safe_limit = max(1, min(20, limit))
        qs = urllib.parse.urlencode({"q": clean_q, "format": "json", "language": language})
        endpoint = f"{val.normalized_url}/search?{qs}"

        def _do_search() -> dict[str, Any]:
            req = urllib.request.Request(endpoint, headers={"User-Agent": "JARVIS-Local/0.4"})
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read(512 * 1024)
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                items = []
                for entry in (parsed.get("results") or [])[:safe_limit]:
                    if not isinstance(entry, dict):
                        continue
                    items.append(
                        {
                            "title": str(entry.get("title") or "").strip()[:200],
                            "url": str(entry.get("url") or "").strip()[:500],
                            "snippet": str(entry.get("content") or "").strip()[:400],
                            "engine": str(entry.get("engine") or "searxng"),
                        }
                    )
                return {
                    "ok": True,
                    "provider": "searxng",
                    "query": clean_q,
                    "count": len(items),
                    "results": items,
                    "tainted": True,
                    "taint_sources": ["web"],
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "provider": "searxng",
                    "status": "unavailable",
                    "error": f"SearXNG non raggiungibile: {exc}",
                    "results": [],
                    "tainted": True,
                    "taint_sources": ["web"],
                }

        return await asyncio.to_thread(_do_search)
