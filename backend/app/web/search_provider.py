"""Provider di ricerca web multi-motore con verifica reale dei risultati (JARVIS v0.4.6).

Garanzie:
- Nessuna API key o dipendenza cloud obbligatoria.
- Catena resiliente multi-provider (con validazione anti-SSRF via ``WebPolicy``):
  1. SearXNG locale/self-hosted (se configurato dall'utente).
  2. DuckDuckGo HTML (``https://html.duckduckgo.com/html/``).
  3. DuckDuckGo Lite (``https://lite.duckduckgo.com/lite/``) se HTML restituisce errore o 0 risultati/CAPTCHA.
  4. Wikipedia Search API (``it.wikipedia.org`` poi ``en.wikipedia.org``) per query informative/enciclopediche.
  5. Browser isolato Playwright (``IsolatedBrowserAdapter.search_web``) se collegato e installato.
- Verifica onesta: NON restituisce MAI ``ok=True`` con 0 risultati. Se nessun risultato reale è
  ottenuto, restituisce ``ok=False, verified=False, status="no_results"`` (o ``"unavailable"``).
- Tutti i risultati restituiti sono sempre marcati ``tainted=True, taint_sources=["web"]``.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

from app.web.policy import WebPolicy

_DDG_HTML_ENDPOINT = "https://html.duckduckgo.com/html/"
_DDG_LITE_ENDPOINT = "https://lite.duckduckgo.com/lite/"
_WIKI_IT_API = "https://it.wikipedia.org/w/api.php"
_WIKI_EN_API = "https://en.wikipedia.org/w/api.php"
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: str) -> str:
    return " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw or "")).split()).strip()


def _normalize_ddg_url(raw_href: str) -> str:
    href = (raw_href or "").strip()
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
            self._current_url = _normalize_ddg_url(attr_map.get("href", ""))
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


class _DuckDuckGoLiteParser(HTMLParser):
    """Estrae risultati reali dall'endpoint ``lite.duckduckgo.com/lite/``."""

    def __init__(self, limit: int) -> None:
        super().__init__(convert_charrefs=True)
        self._limit = limit
        self.results: list[dict[str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._current_url = ""
        self._current_title: list[str] = []
        self._current_snippet: list[str] = []

    def _flush(self) -> None:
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
                    "engine": "duckduckgo_lite",
                }
            )
        self._current_url = ""
        self._current_title = []
        self._current_snippet = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.results) >= self._limit:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "").lower()
        if tag == "a" and "result-link" in cls:
            self._flush()
            self._in_link = True
            self._current_url = _normalize_ddg_url(attr_map.get("href", ""))
            self._current_title = []
            self._current_snippet = []
        elif tag == "td" and "result-snippet" in cls and self._current_url:
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
        if tag == "td" and self._in_snippet:
            self._in_snippet = False
            self._flush()

    def handle_data(self, data: str) -> None:
        if len(self.results) >= self._limit:
            return
        if self._in_link:
            self._current_title.append(data)
        elif self._in_snippet:
            self._current_snippet.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


class SearXNGSearchProvider:
    """Provider di ricerca web resiliente: SearXNG -> DDG HTML -> DDG Lite -> Wikipedia -> Browser isolato."""

    def __init__(
        self,
        *,
        base_url: str = "",
        timeout_seconds: float = 10.0,
        allow_direct_fallback: bool = True,
        browser_adapter: Any | None = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._timeout = max(2.0, min(30.0, timeout_seconds))
        self._allow_direct_fallback = allow_direct_fallback
        self._browser_adapter = browser_adapter
        self._policy = WebPolicy(allow_http=True, resolve_dns=True)
        self._https_policy = WebPolicy(allow_http=False, resolve_dns=True)

    def attach_browser(self, browser_adapter: Any | None) -> None:
        self._browser_adapter = browser_adapter

    @property
    def configured(self) -> bool:
        return bool(self._base_url)

    @property
    def base_url(self) -> str:
        return self._base_url

    def configure(self, base_url: str) -> None:
        self._base_url = base_url.strip().rstrip("/")

    def status(self) -> dict[str, Any]:
        browser_ready = False
        if self._browser_adapter is not None and hasattr(self._browser_adapter, "status"):
            try:
                browser_ready = bool(self._browser_adapter.status().get("available"))
            except Exception:
                browser_ready = False
        if self.configured:
            return {
                "provider": "searxng",
                "configured": True,
                "direct_fallback_enabled": self._allow_direct_fallback,
                "browser_fallback_available": browser_ready,
                "base_url": self._base_url,
                "reason": "",
            }
        return {
            "provider": "multi_https" if self._allow_direct_fallback else "searxng",
            "configured": self._allow_direct_fallback,
            "direct_fallback_enabled": self._allow_direct_fallback,
            "browser_fallback_available": browser_ready,
            "base_url": None,
            "reason": (
                "Nessuna istanza SearXNG configurata: usa catena HTTPS reale (DuckDuckGo HTML/Lite + Wikipedia"
                + (" + Browser isolato Playwright)." if browser_ready else ").")
                if self._allow_direct_fallback
                else "Nessuna istanza SearXNG configurata (ricerca web opzionale)."
            ),
        }

    def _finalize_result(
        self,
        *,
        provider: str,
        query: str,
        items: list[dict[str, Any]],
        attempts: list[dict[str, Any]],
        note: str = "",
        error: str = "",
        status: str | None = None,
    ) -> dict[str, Any]:
        verified = len(items) > 0
        out: dict[str, Any] = {
            "ok": verified,
            "verified": verified,
            "provider": provider,
            "query": query,
            "query_sent": query,
            "count": len(items),
            "results": items,
            "attempts": attempts,
            "tainted": True,
            "taint_sources": ["web"],
        }
        if verified:
            out["status"] = "completed"
        else:
            out["status"] = status or "no_results"
            out["error"] = error or f"Nessun risultato reale trovato per '{query}'."
        if note:
            out["note"] = note
        return out

    async def _search_duckduckgo_html(self, query: str, *, limit: int) -> dict[str, Any]:
        val = self._https_policy.validate_url(_DDG_HTML_ENDPOINT)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "provider": "duckduckgo_https", "status": "denied", "error": val.reason, "results": []}

        data = urllib.parse.urlencode({"q": query}).encode("utf-8")

        def _do() -> dict[str, Any]:
            req = urllib.request.Request(
                val.normalized_url,
                data=data,
                method="POST",
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "text/html",
                    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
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
                if not items:
                    return {
                        "ok": False,
                        "provider": "duckduckgo_https",
                        "status": "no_results",
                        "error": "DuckDuckGo HTML non ha restituito risultati leggibili (possibile blocco/CAPTCHA o query senza esiti).",
                        "results": [],
                    }
                return {"ok": True, "provider": "duckduckgo_https", "results": items}
            except Exception as exc:
                return {"ok": False, "provider": "duckduckgo_https", "status": "unavailable", "error": str(exc), "results": []}

        return await asyncio.to_thread(_do)

    async def _search_duckduckgo_lite(self, query: str, *, limit: int) -> dict[str, Any]:
        val = self._https_policy.validate_url(_DDG_LITE_ENDPOINT)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "provider": "duckduckgo_lite", "status": "denied", "error": val.reason, "results": []}

        data = urllib.parse.urlencode({"q": query}).encode("utf-8")

        def _do() -> dict[str, Any]:
            req = urllib.request.Request(
                val.normalized_url,
                data=data,
                method="POST",
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "text/html",
                    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read(512 * 1024)
                body = raw.decode("utf-8", errors="replace")
                parser = _DuckDuckGoLiteParser(limit=limit)
                parser.feed(body)
                parser.close()
                items = parser.results[:limit]
                if not items:
                    return {
                        "ok": False,
                        "provider": "duckduckgo_lite",
                        "status": "no_results",
                        "error": "DuckDuckGo Lite non ha restituito risultati.",
                        "results": [],
                    }
                return {"ok": True, "provider": "duckduckgo_lite", "results": items}
            except Exception as exc:
                return {"ok": False, "provider": "duckduckgo_lite", "status": "unavailable", "error": str(exc), "results": []}

        return await asyncio.to_thread(_do)

    async def _search_wikipedia_api(self, query: str, *, limit: int, language: str = "it") -> dict[str, Any]:
        endpoint_base = _WIKI_IT_API if language.lower().startswith("it") else _WIKI_EN_API
        wiki_host = "it.wikipedia.org" if language.lower().startswith("it") else "en.wikipedia.org"
        qs = urllib.parse.urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": max(1, min(8, limit)),
                "utf8": "1",
                "format": "json",
            }
        )
        full_url = f"{endpoint_base}?{qs}"
        val = self._https_policy.validate_url(full_url)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "provider": f"wikipedia_{language}", "status": "denied", "error": val.reason, "results": []}

        def _do() -> dict[str, Any]:
            req = urllib.request.Request(
                val.normalized_url,
                headers={"User-Agent": "JARVIS-Local/0.4.6 (personal local assistant)"},
            )
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read(256 * 1024)
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                hits = (parsed.get("query") or {}).get("search") or []
                items: list[dict[str, str]] = []
                for entry in hits[:limit]:
                    if not isinstance(entry, dict):
                        continue
                    title = str(entry.get("title") or "").strip()
                    if not title:
                        continue
                    url = f"https://{wiki_host}/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
                    items.append(
                        {
                            "title": title[:200],
                            "url": url[:500],
                            "snippet": _strip_html(str(entry.get("snippet") or ""))[:400],
                            "engine": f"wikipedia_{language[:2]}",
                        }
                    )
                if not items:
                    return {
                        "ok": False,
                        "provider": f"wikipedia_{language[:2]}",
                        "status": "no_results",
                        "error": "Nessuna voce Wikipedia pertinente trovata.",
                        "results": [],
                    }
                return {"ok": True, "provider": f"wikipedia_{language[:2]}", "results": items}
            except Exception as exc:
                return {"ok": False, "provider": f"wikipedia_{language[:2]}", "status": "unavailable", "error": str(exc), "results": []}

        return await asyncio.to_thread(_do)

    async def _search_duckduckgo_https(self, query: str, *, limit: int) -> dict[str, Any]:
        """Wrapper di compatibilità che interroga DDG HTML."""
        res = await self._search_duckduckgo_html(query, limit=limit)
        if res.get("ok"):
            return self._finalize_result(
                provider="duckduckgo_https",
                query=query,
                items=list(res.get("results") or []),
                attempts=[{"provider": "duckduckgo_https", "ok": True, "count": len(res.get("results") or [])}],
            )
        return self._finalize_result(
            provider="duckduckgo_https",
            query=query,
            items=[],
            attempts=[{"provider": "duckduckgo_https", "ok": False, "count": 0, "error": res.get("error", "")}],
            error=str(res.get("error") or ""),
            status=str(res.get("status") or "unavailable"),
        )

    async def _search_searxng(self, query: str, *, limit: int, language: str) -> dict[str, Any]:
        val = self._policy.validate_url(self._base_url, allow_local_loopback=True)
        if not val.allowed or not val.normalized_url:
            return {"ok": False, "provider": "searxng", "status": "denied", "error": f"URL SearXNG non valido: {val.reason}", "results": []}
        qs = urllib.parse.urlencode({"q": query, "format": "json", "language": language})
        endpoint = f"{val.normalized_url}/search?{qs}"

        def _do_search() -> dict[str, Any]:
            req = urllib.request.Request(endpoint, headers={"User-Agent": "JARVIS-Local/0.4.6"})
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read(512 * 1024)
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                items: list[dict[str, str]] = []
                for entry in (parsed.get("results") or [])[:limit]:
                    if not isinstance(entry, dict):
                        continue
                    url = str(entry.get("url") or "").strip()[:500]
                    title = str(entry.get("title") or "").strip()[:200]
                    if not url or not title:
                        continue
                    items.append(
                        {
                            "title": title,
                            "url": url,
                            "snippet": str(entry.get("content") or "").strip()[:400],
                            "engine": str(entry.get("engine") or "searxng"),
                        }
                    )
                if not items:
                    return {"ok": False, "provider": "searxng", "status": "no_results", "error": "SearXNG ha restituito 0 risultati.", "results": []}
                return {"ok": True, "provider": "searxng", "results": items}
            except Exception as exc:
                return {"ok": False, "provider": "searxng", "status": "unavailable", "error": f"SearXNG non raggiungibile: {exc}", "results": []}

        return await asyncio.to_thread(_do_search)

    async def search(
        self,
        query: str,
        *,
        limit: int = 8,
        language: str = "it",
        preferred_engine: str | None = None,
    ) -> dict[str, Any]:
        clean_q = query.strip()
        if not clean_q:
            return self._finalize_result(
                provider="none",
                query="",
                items=[],
                attempts=[],
                error="Query di ricerca vuota.",
                status="failed",
            )
        safe_limit = max(1, min(20, limit))
        attempts: list[dict[str, Any]] = []

        # 1. SearXNG se configurato dall'utente
        if self.configured:
            sx = await self._search_searxng(clean_q, limit=safe_limit, language=language)
            items = list(sx.get("results") or [])
            attempts.append({"provider": "searxng", "ok": bool(sx.get("ok")), "count": len(items), "error": sx.get("error", "")})
            if sx.get("ok") and items:
                return self._finalize_result(provider="searxng", query=clean_q, items=items, attempts=attempts)
            if not self._allow_direct_fallback:
                return self._finalize_result(
                    provider="searxng",
                    query=clean_q,
                    items=[],
                    attempts=attempts,
                    error=str(sx.get("error") or "SearXNG non ha restituito risultati."),
                    status=str(sx.get("status") or "unavailable"),
                )

        if not self._allow_direct_fallback:
            return self._finalize_result(
                provider="searxng",
                query=clean_q,
                items=[],
                attempts=attempts,
                error="SearXNG non configurato e fallback diretto disabilitato.",
                status="unavailable",
            )

        # 2. Browser isolato Playwright prioritario solo se l'utente ha chiesto un motore specifico (es. Google/Bing)
        if preferred_engine in {"google", "bing"} and self._browser_adapter is not None and hasattr(self._browser_adapter, "search_web"):
            try:
                br = await self._browser_adapter.search_web(clean_q, engine=preferred_engine, limit=safe_limit)
                b_items = list(br.get("results") or [])
                attempts.append({"provider": f"browser_{preferred_engine}", "ok": bool(br.get("ok")), "count": len(b_items), "error": br.get("error", "")})
                if br.get("ok") and b_items:
                    return self._finalize_result(provider=f"browser_{preferred_engine}", query=clean_q, items=b_items, attempts=attempts)
            except Exception as exc:
                attempts.append({"provider": f"browser_{preferred_engine}", "ok": False, "count": 0, "error": str(exc)[:180]})

        # 3. DuckDuckGo HTML diretto HTTPS
        ddg_res = await self._search_duckduckgo_html(clean_q, limit=safe_limit)
        d_items = list(ddg_res.get("results") or [])
        attempts.append({"provider": "duckduckgo_https", "ok": bool(ddg_res.get("ok")), "count": len(d_items), "error": ddg_res.get("error", "")})
        if ddg_res.get("ok") and d_items:
            note = "Usato fallback HTTPS DuckDuckGo." if self.configured else ""
            return self._finalize_result(provider="duckduckgo_https", query=clean_q, items=d_items, attempts=attempts, note=note)

        # 4. DuckDuckGo Lite fallback
        lite_res = await self._search_duckduckgo_lite(clean_q, limit=safe_limit)
        l_items = list(lite_res.get("results") or [])
        attempts.append({"provider": "duckduckgo_lite", "ok": bool(lite_res.get("ok")), "count": len(l_items), "error": lite_res.get("error", "")})
        if lite_res.get("ok") and l_items:
            return self._finalize_result(
                provider="duckduckgo_lite",
                query=clean_q,
                items=l_items,
                attempts=attempts,
                note="Usato endpoint alternativo DuckDuckGo Lite dopo fallback dal provider primario.",
            )

        # 5. Browser isolato Playwright (se non già tentato sopra)
        if preferred_engine not in {"google", "bing"} and self._browser_adapter is not None and hasattr(self._browser_adapter, "search_web"):
            try:
                br = await self._browser_adapter.search_web(clean_q, engine="duckduckgo", limit=safe_limit)
                b_items = list(br.get("results") or [])
                attempts.append({"provider": "browser_duckduckgo", "ok": bool(br.get("ok")), "count": len(b_items), "error": br.get("error", "")})
                if br.get("ok") and b_items:
                    return self._finalize_result(
                        provider="browser_duckduckgo",
                        query=clean_q,
                        items=b_items,
                        attempts=attempts,
                        note="Risultati estratti tramite browser isolato Playwright.",
                    )
            except Exception as exc:
                attempts.append({"provider": "browser_duckduckgo", "ok": False, "count": 0, "error": str(exc)[:180]})

        # 6. Wikipedia Search API (utile per query informative/enciclopediche quando i motori bloccano)
        for lang in (language[:2].lower() if language else "it", "en"):
            wiki_res = await self._search_wikipedia_api(clean_q, limit=min(5, safe_limit), language=lang)
            w_items = list(wiki_res.get("results") or [])
            attempts.append({"provider": f"wikipedia_{lang}", "ok": bool(wiki_res.get("ok")), "count": len(w_items), "error": wiki_res.get("error", "")})
            if wiki_res.get("ok") and w_items:
                return self._finalize_result(
                    provider=f"wikipedia_{lang}",
                    query=clean_q,
                    items=w_items,
                    attempts=attempts,
                    note="I motori web generici non hanno restituito risultati; recuperate fonti reali da Wikipedia.",
                )

        # Nessun risultato reale verificato: sii rigorosamente onesto.
        last_err = next((str(a.get("error")) for a in reversed(attempts) if a.get("error")), "Nessun risultato reale ottenuto.")
        any_network_err = any("reach" in str(a.get("error", "")).lower() or "timed out" in str(a.get("error", "")).lower() or "urlopen" in str(a.get("error", "")).lower() for a in attempts)
        return self._finalize_result(
            provider="multi_search",
            query=clean_q,
            items=[],
            attempts=attempts,
            error=last_err,
            status="unavailable" if any_network_err else "no_results",
        )
