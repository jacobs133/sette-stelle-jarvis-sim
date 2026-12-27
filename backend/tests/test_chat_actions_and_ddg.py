"""Test unitari per ChatActionBridge e fallback HTTPS diretto DuckDuckGo."""

from __future__ import annotations

import asyncio

from app.services.chat_actions import (
    ChatActionBridge,
    _extract_local_path,
    _extract_open_app,
    _extract_search_query,
)
from app.web.search_provider import SearXNGSearchProvider, _DuckDuckGoHtmlParser


class _FakeToolResult:
    def __init__(self, ok: bool = True, status: str = "succeeded", summary: str = "ok", data: object = None, error: str | None = None, approval_id: str | None = None) -> None:
        self.ok = ok
        self.status = status
        self.summary = summary
        self.data = data if data is not None else {}
        self.error = error
        self.approval_id = approval_id


class _FakeToolEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def invoke(self, name: str, args: dict[str, object], **_kwargs: object) -> _FakeToolResult:
        self.calls.append((name, dict(args)))
        return _FakeToolResult(summary=f"{name} completato", data={"ok": True})


class _FakeEval:
    def __init__(self, allowed: bool, reason: str = "") -> None:
        self.allowed = allowed
        self.reason = reason


class _FakePermissionManager:
    def __init__(self, allow_web: bool) -> None:
        self.allow_web = allow_web

    def evaluate(self, _req: object) -> _FakeEval:
        return _FakeEval(self.allow_web, "" if self.allow_web else "Internet disabilitato")


class _FakeSearcher:
    async def search(self, query: str, limit: int = 6, language: str = "it") -> dict[str, object]:
        return {
            "ok": True,
            "provider": "duckduckgo_https",
            "query": query,
            "results": [
                {
                    "title": "Python Docs",
                    "url": "https://docs.python.org/3/",
                    "snippet": "Documentazione ufficiale",
                }
            ],
        }


def test_duckduckgo_html_parser_unwraps_links_and_flushes_last() -> None:
    html_doc = """
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F&amp;rut=1">Python 3 &amp; Docs</a>
      <a class="result__snippet">Official <b>Python</b> documentation.</a>
    </div>
    <div class="result">
      <a class="result__a" href="https://example.org/only-title">Only Title Result</a>
    </div>
    """
    parser = _DuckDuckGoHtmlParser(limit=5)
    parser.feed(html_doc)
    parser.close()

    assert len(parser.results) == 2
    assert parser.results[0]["url"] == "https://docs.python.org/3/"
    assert parser.results[0]["title"] == "Python 3 & Docs"
    assert "Official Python documentation." in parser.results[0]["snippet"]
    assert parser.results[1]["url"] == "https://example.org/only-title"
    assert parser.results[1]["title"] == "Only Title Result"


def test_search_provider_reports_duckduckgo_fallback_when_searxng_empty() -> None:
    provider = SearXNGSearchProvider(base_url="")
    status = provider.status()
    assert status["provider"] == "duckduckgo_https"
    assert status["configured"] is True
    assert status["direct_fallback_enabled"] is True


def test_intent_extractors_stay_selective() -> None:
    assert _extract_search_query("Cerca su internet Python 3.13 novità?") == "Python 3.13 novità"
    assert _extract_search_query("notizie su missioni lunari") == "notizie su missioni lunari"
    assert _extract_search_query("meteo a Roma oggi") == "meteo a Roma oggi"
    assert _extract_search_query("scrivi una poesia sul mare") is None
    assert _extract_open_app("Apri blocco note") == "blocco note"
    assert _extract_open_app("Chiudi blocco note") is None
    assert _extract_local_path(r"Elenca i file in C:\Users\Mario\Documents") == r"C:\Users\Mario\Documents"


def test_chat_action_bridge_enforces_web_gating_and_taint() -> None:
    async def _run() -> None:
        engine = _FakeToolEngine()

        bridge_off = ChatActionBridge(
            tool_engine=engine,
            permission_manager=_FakePermissionManager(False),
            web_search_provider=_FakeSearcher(),
        )
        ctx_off = await bridge_off.run_for_message(
            "Controlla la RAM e cerca online Python 3.13",
            conversation_id="conv-11112222",
        )
        assert "system.read" in ctx_off.executed_tools
        assert "web.search" not in ctx_off.executed_tools
        assert "non eseguita" in ctx_off.format_for_prompt()

        bridge_on = ChatActionBridge(
            tool_engine=engine,
            permission_manager=_FakePermissionManager(True),
            web_search_provider=_FakeSearcher(),
        )
        ctx_on = await bridge_on.run_for_message(
            "Apri calcolatrice e cerca online Python 3.13",
            conversation_id="conv-33334444",
        )
        assert "os.open_app" in ctx_on.executed_tools
        assert "web.search" in ctx_on.executed_tools
        assert ctx_on.tainted is True
        assert "web" in ctx_on.taint_sources
        prompt_block = ctx_on.format_for_prompt()
        assert "tainted=web" in prompt_block
        assert "https://docs.python.org/3/" in prompt_block

    asyncio.run(_run())
