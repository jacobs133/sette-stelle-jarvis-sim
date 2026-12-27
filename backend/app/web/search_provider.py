"""Provider di ricerca web (SearXNG opzionale + fallback HTTPS diretto DuckDuckGo) (JARVIS v0.4.0 F4).

Garanzie:
- Nessuna API key o dipendenza cloud obbligatoria.
- Se l'utente configura un'istanza SearXNG locale/self-hosted, viene usata in via prioritaria.
- Se SearXNG non è configurato (e Internet è stato abilitato dall'utente nel PermissionManager),
  usa DuckDuckGo HTML diretto via HTTPS con validazione anti-SSRF tramite ``WebPolicy``.
- Tutti i risultati restituiti sono sempre marcati ``tainted=True, taint_sources=["web"]``.
- Non inventa mai risultati fittizi se la rete è offline o irraggiungibile.
"""

from __future__ import annotations

import asyncio
import html
import json
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

from app.web.policy import WebPolicy

_DDG_HTML_ENDPOINT = "https://html.duckduckgo.com/html/"


class _DuckDuckGoHtmlParser(HTMLParser):
    """Estrae titoli, URL e snippet reali dalla pagina HTML leggera di DuckDuckGo."""

    def __init__(self, limit: int) -> None:
        super().__init__(convert_charrefs=True)
        self._limit = limit
        self.results: list[dict[str, str]] = []
        self._in_title_link = False
        self._in_snippet = False
        self._current_url = ""
        self._current_title: list[str] = []
        self._current_snippet: list[str] = []

    def _normalize_ddg_url(self, raw_href: str) -> str:
        href = raw_href.strip()
        if not href:
            return ""
        if href.startswith("//"):
            href = f"https:{href}"
        parsed = urllib.parse.urlparse(href)
        if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
            qs = urllib.parse.parse_qs(parsed.query)
            target = qs.get("uddg", [""])[0]
            if target:
                return urllib.parse.unquote(target)
        return href

    def _flush_current(self) -> None:
        if not self._current_url:
            return
        title = " ".join("".join(self._current_title).split()).strip()
        snippet = " ".join("".join(self._current_snippet).split()).strip()
        if title and self._current_url.startswith(("https://", "http://")):
            self.results.append(
                {
                    "title": html.unescape(title)[:200],
                    "url": self._current_url[:500],
                    "snippet": html.unescape(snippet)[:400],
                    "engine": "duckduckgo_https",
                }
            )
        self._current_url = ""
        self._current_title = []
        self._current_snippet = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.results) >= self._limit:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")
        if tag == "a" and "result__a" in cls:
            self._flush_current()
            self._in_title_link = True
            self._current_url = self._normalize_ddg_url(attr_map.get("href", ""))
            self._current_title = []
            self._current_snippet = []
        elif tag in ("a", "div", "span") and "result__snippet" in cls and self._current_url:
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title_link:
            self._in_title_link = False
        if tag in ("a", "div", "span") and self._in_snippet:
            self._in_snippet = False
            self._flush_current()

    def handle_data(self, data: str) -> None:
        if len(self.results) >= self._limit:
            return
        if self._in_title_link:
            self._current_title.append(data)
        elif self._in_snippet:
            self._current_snippet.append(data)

    def close(self) -> None:
        super().close()
        self._flush_current()


class SearXNGSearchProvider:
    """Interroga SearXNG se configurato, altrimenti ricerca HTTPS diretta via DuckDuckGo."""

    def __init__(
        self,
        *,
        base_url: str = "",
        timeout_seconds: float = 10.0,
        allow_direct_fallback: bool = True,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._timeout = max(2.0, min(30.0, timeout_seconds))
        self._allow_direct_fallback = allow_direct_fallback
        self._policy = WebPolicy(allow_http=True, resolve_dns=True)
        self._https_policy = WebPolicy(allow_http=False, resolve_dns=True)

    @property
    def configured(self) -> bool:
        return bool(self._base_url)

    @property
    def base_url(self) -> str:
        return self._base_url

    def configure(self, base_url: str) -> None:
        self._base_url = base_url.strip().rstrip("/")

    def status(self) -> dict[str, Any]:
        if self.configured:
            return {
                "provider": "searxng",
                "configured": True,
                "direct_fallback_enabled": self._allow_direct_fallback,
                "base_url": self._base_url,
                "reason": "",
            }
        return {
            "provider": "duckduckgo_https" if self._allow_direct_fallback else "searxng",
            "configured": self._allow_direct_fallback,
            "direct_fallback_enabled": self._allow_direct_fallback,
            "base_url": None,
            "reason": (
                "Nessuna istanza SearXNG configurata: attiva ricerca HTTPS diretta DuckDuckGo quando Internet è abilitato."
                if self._allow_direct_fallback
                else "Nessuna istanza SearXNG configurata (ricerca web opzionale)."
            ),
        }

    async def _search_duckduckgo_https(self, query: str, *, limit: int) -> dict[str, Any]:
        val = self._https_policy.validate_url(_DDG_HTML_ENDPOINT)
        if not val.allowed or not val.normalized_url:
            return {
                "ok": False,
                "provider": "duckduckgo_https",
                "status": "denied",
                "error": f"Endpoint ricerca diretta bloccato dalla WebPolicy: {val.reason}",
                "results": [],
                "tainted": True,
                "taint_sources": ["web"],
            }

        data = urllib.parse.urlencode({"q": query}).encode("utf-8")

        def _do_ddg() -> dict[str, Any]:
            req = urllib.request.Request(
                val.normalized_url,
                data=data,
                method="POST",
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "text/html",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read(512 * 1024)
                body = raw.decode("utf-8", errors="replace")
                parser = _DuckDuckGoHtmlParser(limit=limit)
                parser.feed(body)
                parser.close()
                items = parser.results[:limit]
                return {
                    "ok": True,
                    "provider": "duckduckgo_https",
                    "query": query,
                    "count": len(items),
                    "results": items,
                    "tainted": True,
                    "taint_sources": ["web"],
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "provider": "duckduckgo_https",
                    "status": "unavailable",
                    "error": f"Ricerca HTTPS diretta non raggiungibile: {exc}",
                    "results": [],
                    "tainted": True,
                    "taint_sources": ["web"],
                }

        return await asyncio.to_thread(_do_ddg)

    async def search(self, query: str, *, limit: int = 8, language: str = "it") -> dict[str, Any]:
        clean_q = query.strip()
        if not clean_q:
            return {
                "ok": False,
                "error": "Query di ricerca vuota.",
                "results": [],
                "tainted": True,
                "taint_sources": ["web"],
            }
        safe_limit = max(1, min(20, limit))

        if not self.configured:
            if self._allow_direct_fallback:
                return await self._search_duckduckgo_https(clean_q, limit=safe_limit)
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

        res = await asyncio.to_thread(_do_search)
        if not res.get("ok") and self._allow_direct_fallback:
            fallback = await self._search_duckduckgo_https(clean_q, limit=safe_limit)
            if fallback.get("ok"):
                fallback["note"] = "SearXNG non raggiungibile: usato fallback HTTPS diretto DuckDuckGo."
                return fallback
        return res
