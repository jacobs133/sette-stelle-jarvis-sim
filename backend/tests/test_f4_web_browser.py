"""Test suite per JARVIS v0.4.0 F4: anti-SSRF WebPolicy, SafeWebFetchClient, SearXNG & Browser isolation."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from app.web.browser_adapter import IsolatedBrowserAdapter
from app.web.fetch_client import html_to_text
from app.web.policy import WebPolicy
from app.web.search_provider import SearXNGSearchProvider


def test_anti_ssrf_blocks_private_loopback_and_non_https() -> None:
    policy = WebPolicy(resolve_dns=False)
    for bad in (
        "http://example.com",
        "file:///etc/passwd",
        "https://localhost/admin",
        "https://127.0.0.1/status",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/internal",
        "https://192.168.1.1/router",
        "https://user:pass@example.com/secret",
        "https://example.com:22/ssh",
    ):
        res = policy.validate_url(bad)
        assert not res.allowed, f"URL non sicuro non bloccato: {bad}"

    ok = policy.validate_url("https://example.com/docs")
    assert ok.allowed and ok.hostname == "example.com"


def test_html_extraction_strips_scripts_and_styles() -> None:
    title, text = html_to_text(
        "<html><head><title>Doc</title><style>.x{color:red}</style></head>"
        "<body><h1>Titolo</h1><script>alert(1)</script><p>Contenuto reale</p></body></html>"
    )
    assert title == "Doc"
    assert "Contenuto reale" in text
    assert "alert(1)" not in text
    assert "color:red" not in text


def test_searxng_and_browser_honest_unavailable_status() -> None:
    sp = SearXNGSearchProvider(base_url="")
    assert not sp.configured
    res = asyncio.run(sp.search("jarvis"))
    assert not res["ok"] and res["status"] == "unavailable" and res["tainted"] is True

    with tempfile.TemporaryDirectory() as d:
        ba = IsolatedBrowserAdapter(data_dir=Path(d))
        st = ba.status()
        assert st["profile_isolated"] is True
        assert str(Path(d) / "browser_profile") == st["profile_dir"]
        if not st["available"]:
            assert len(st["reason"]) > 0
