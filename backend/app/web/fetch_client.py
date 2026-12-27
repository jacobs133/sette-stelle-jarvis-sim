"""Client HTTPS controllato con estrazione testo, citazioni, cache locale e taint (JARVIS v0.4.0 F4)."""

from __future__ import annotations

import asyncio
import hashlib
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

from app.web.policy import WebPolicy


class _TextExtractor(HTMLParser):
    """Estrae testo leggibile e titolo ignorando script/style/noscript."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False
        elif t in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = data.strip()
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        else:
            self.text_parts.append(cleaned + " ")


def html_to_text(raw_html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(raw_html)
    title = " ".join(parser.title_parts).strip()[:200]
    text = " ".join(part for part in "".join(parser.text_parts).splitlines() if part.strip())
    return title, text.strip()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Impedisce redirect automatici verso target interni (anti-SSRF hop check)."""

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


class SafeWebFetchClient:
    """Esegue fetch HTTPS sicuri, con ri-validazione redirect, citazioni e cache TTL."""

    def __init__(
        self,
        *,
        policy: WebPolicy | None = None,
        timeout_seconds: float = 12.0,
        cache_ttl_seconds: float = 300.0,
        max_cache_entries: int = 40,
        max_redirects: int = 3,
    ) -> None:
        self._policy = policy or WebPolicy()
        self._timeout = max(2.0, min(30.0, timeout_seconds))
        self._cache_ttl = max(10.0, cache_ttl_seconds)
        self._max_cache = max(5, max_cache_entries)
        self._max_redirects = max(0, min(5, max_redirects))
        self._cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def _get_cached(self, url: str) -> dict[str, Any] | None:
        item = self._cache.get(url)
        if item is None:
            return None
        ts, payload = item
        if time.monotonic() - ts > self._cache_ttl:
            self._cache.pop(url, None)
            return None
        self._cache.move_to_end(url)
        return dict(payload, cached=True)

    def _set_cached(self, url: str, payload: dict[str, Any]) -> None:
        self._cache[url] = (time.monotonic(), dict(payload))
        self._cache.move_to_end(url)
        while len(self._cache) > self._max_cache:
            self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        self._cache.clear()

    async def fetch(self, url: str, *, use_cache: bool = True) -> dict[str, Any]:
        validation = self._policy.validate_url(url)
        if not validation.allowed or not validation.normalized_url:
            return {
                "ok": False,
                "url": url,
                "error": validation.reason,
                "error_code": validation.violation_code or "url_blocked",
                "tainted": True,
                "taint_sources": ["web"],
            }

        target = validation.normalized_url
        if use_cache:
            cached = self._get_cached(target)
            if cached is not None:
                return cached

        def _do_fetch() -> dict[str, Any]:
            opener = urllib.request.build_opener(_NoRedirectHandler)
            current = target
            for _ in range(self._max_redirects + 1):
                req = urllib.request.Request(
                    current,
                    headers={"User-Agent": "JARVIS-Local/0.4 (offline-first assistant)"},
                )
                try:
                    with opener.open(req, timeout=self._timeout) as resp:
                        ctype = resp.headers.get("Content-Type", "")
                        if not self._policy.is_content_type_allowed(ctype):
                            return {
                                "ok": False,
                                "url": current,
                                "error": f"Content-Type non consentito: {ctype}",
                                "error_code": "content_type_blocked",
                                "tainted": True,
                                "taint_sources": ["web"],
                            }
                        raw = resp.read(self._policy.max_fetch_bytes + 1)
                        truncated = len(raw) > self._policy.max_fetch_bytes
                        raw = raw[: self._policy.max_fetch_bytes]
                        decoded = raw.decode("utf-8", errors="replace")
                        if "html" in ctype.lower():
                            title, text = html_to_text(decoded)
                        else:
                            title, text = current, decoded.strip()
                        digest = hashlib.sha256(raw).hexdigest()[:16]
                        fetched_at = datetime.now(timezone.utc).isoformat()
                        payload = {
                            "ok": True,
                            "url": current,
                            "status_code": int(getattr(resp, "status", 200)),
                            "content_type": ctype,
                            "title": title or current,
                            "text": text[:20000],
                            "truncated": truncated,
                            "bytes_read": len(raw),
                            "sha256_short": digest,
                            "fetched_at": fetched_at,
                            "cached": False,
                            "tainted": True,
                            "taint_sources": ["web"],
                            "citation": {"title": title or current, "url": current, "fetched_at": fetched_at},
                        }
                        return payload
                except urllib.error.HTTPError as exc:
                    if exc.code in {301, 302, 303, 307, 308}:
                        loc = exc.headers.get("Location") if exc.headers else None
                        if not loc:
                            return {"ok": False, "url": current, "error": "Redirect senza Location.", "error_code": "bad_redirect", "tainted": True, "taint_sources": ["web"]}
                        from urllib.parse import urljoin
                        next_url = urljoin(current, loc)
                        next_val = self._policy.validate_url(next_url)
                        if not next_val.allowed or not next_val.normalized_url:
                            return {"ok": False, "url": next_url, "error": f"Redirect bloccato (anti-SSRF): {next_val.reason}", "error_code": "redirect_ssrf_blocked", "tainted": True, "taint_sources": ["web"]}
                        current = next_val.normalized_url
                        continue
                    return {"ok": False, "url": current, "error": f"Errore HTTP {exc.code}", "error_code": f"http_{exc.code}", "tainted": True, "taint_sources": ["web"]}
                except Exception as exc:
                    return {"ok": False, "url": current, "error": f"Fetch non riuscito: {exc}", "error_code": "fetch_error", "tainted": True, "taint_sources": ["web"]}
            return {"ok": False, "url": current, "error": "Troppi redirect.", "error_code": "too_many_redirects", "tainted": True, "taint_sources": ["web"]}

        result = await asyncio.to_thread(_do_fetch)
        if result.get("ok") and use_cache:
            self._set_cached(target, result)
        return result
