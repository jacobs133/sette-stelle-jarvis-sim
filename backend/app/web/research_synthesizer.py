"""Ricerca comparativa multi-pagina con estrazione reale e zero prezzi inventati (JARVIS v0.5.0).

Garanzie non negoziabili:
- Estrae prezzi/offerte e righe di confronto ESCLUSIVAMENTE dal testo/HTML realmente ottenuto
  da ``search_provider`` e ``fetch_client``.
- Ogni risultato e tabella sono sempre marcati come dati non fidati (``tainted=True``, ``taint_sources=['web']``).
- Se una pagina non è leggibile o non contiene prezzi riconoscibili, lo riporta onestamente
  (``price=None``, ``status='price_not_found'`` / ``'fetch_failed'``) senza mai simulare cifre.
"""

from __future__ import annotations

import asyncio
import re
import urllib.parse
from typing import Any

# Supporta formati EUR/USD/GBP realistici (es. "2.399,00 €", "€ 2.499", "$1,999.99", "2499 EUR")
_PRICE_RE = re.compile(
    r"(?:(€|\$|£)\s*(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})?|\d{2,6}(?:[.,]\d{2})?))"
    r"|(?:(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})?|\d{2,6}(?:[.,]\d{2})?)\s*(€|\$|£|(?:EUR|USD|GBP)\b))",
    re.IGNORECASE,
)


def _normalize_price_number(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # Formato europeo 2.399,99
            s = s.replace(".", "").replace(",", ".")
        else:
            # Formato US 2,399.99
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 2:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[-1]) == 3):
            s = s.replace(".", "")
    try:
        value = float(s)
    except ValueError:
        return None
    if not (0.5 <= value <= 500_000.0):
        return None
    return round(value, 2)


def _normalize_currency(sym: str) -> str:
    low = (sym or "").strip().lower()
    if low in {"€", "eur"}:
        return "EUR"
    if low in {"$", "usd"}:
        return "USD"
    if low in {"£", "gbp"}:
        return "GBP"
    return sym.upper() or "EUR"


def extract_price_candidates(text: str, *, limit: int = 8) -> list[dict[str, Any]]:
    """Estrae candidati di prezzo reali dal testo di una pagina senza inventare nulla."""
    if not text:
        return []
    seen: set[tuple[str, float]] = set()
    found: list[dict[str, Any]] = []
    for m in _PRICE_RE.finditer(text):
        sym = m.group(1) or m.group(4) or "€"
        num_raw = m.group(2) or m.group(3) or ""
        amount = _normalize_price_number(num_raw)
        if amount is None:
            continue
        currency = _normalize_currency(sym)
        key = (currency, amount)
        if key in seen:
            continue
        seen.add(key)
        start = max(0, m.start() - 40)
        end = min(len(text), m.end() + 40)
        snippet = re.sub(r"\s+", " ", text[start:end]).strip()
        found.append(
            {
                "amount": amount,
                "currency": currency,
                "raw": m.group(0).strip(),
                "context": snippet[:120],
            }
        )
        if len(found) >= max(1, min(20, limit)):
            break
    return found


def build_comparison_table(rows: list[dict[str, Any]]) -> str:
    """Genera una tabella Markdown leggibile a partire dalle offerte realmente estratte."""
    if not rows:
        return "Nessuna fonte confrontabile disponibile."
    lines = [
        "| Fonte | Titolo | Prezzo rilevato | Stato verifica | URL |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        domain = str(r.get("domain") or "—").replace("|", " ")
        title = str(r.get("title") or "—").replace("|", " ")[:60]
        price = r.get("best_price")
        price_str = f"{price['amount']:.2f} {price['currency']}" if isinstance(price, dict) else "Non rilevato"
        status = str(r.get("status") or "unknown")
        url = str(r.get("url") or "")
        lines.append(f"| {domain} | {title} | {price_str} | {status} | {url} |")
    return "\n".join(lines)


class ResearchSynthesizer:
    """Orchestra ricerca web + fetch parallelo di pagine reali + confronto prezzi/fonti."""

    def __init__(self, *, search_provider: Any, fetch_client: Any) -> None:
        self._searcher = search_provider
        self._fetcher = fetch_client

    async def compare(
        self,
        query: str,
        *,
        max_sources: int = 5,
        language: str = "it",
    ) -> dict[str, Any]:
        clean_q = (query or "").strip()[:250]
        if not clean_q:
            return {
                "ok": False,
                "status": "failed",
                "error": "Query di confronto vuota.",
                "rows": [],
                "markdown_table": "",
                "tainted": True,
                "taint_sources": ["web"],
            }

        limit = max(1, min(8, int(max_sources)))
        search_res = await self._searcher.search(clean_q, limit=limit, language=language)
        raw_results = (search_res.get("results") or []) if isinstance(search_res, dict) else []
        if not search_res.get("ok") or not raw_results:
            return {
                "ok": False,
                "status": str(search_res.get("status") or "no_results"),
                "query": clean_q,
                "error": str(search_res.get("error") or "Nessun risultato reale trovato per il confronto."),
                "rows": [],
                "markdown_table": "",
                "tainted": True,
                "taint_sources": ["web"],
            }

        urls_to_fetch = [r for r in raw_results[:limit] if isinstance(r, dict) and str(r.get("url") or "").startswith("https://")]

        async def _inspect(item: dict[str, Any]) -> dict[str, Any]:
            url = str(item.get("url") or "")
            parsed = urllib.parse.urlparse(url)
            domain = (parsed.hostname or "").lower()
            title = str(item.get("title") or domain)
            snippet = str(item.get("snippet") or "")
            try:
                page = await self._fetcher.fetch(url, use_cache=True)
            except Exception as exc:
                page = {"ok": False, "error": str(exc)[:160]}

            if not isinstance(page, dict) or not page.get("ok"):
                snippet_prices = extract_price_candidates(snippet, limit=3)
                return {
                    "domain": domain,
                    "title": title,
                    "url": url,
                    "status": "snippet_only" if snippet_prices else "fetch_failed",
                    "verified": bool(snippet_prices),
                    "best_price": snippet_prices[0] if snippet_prices else None,
                    "price_candidates": snippet_prices,
                    "error": str(page.get("error") or "Pagina non leggibile.") if isinstance(page, dict) else "fetch_error",
                }

            body_text = str(page.get("text") or "")
            combined_text = f"{title}\n{snippet}\n{body_text}"
            prices = extract_price_candidates(combined_text, limit=6)
            return {
                "domain": domain,
                "title": str(page.get("title") or title)[:120],
                "url": url,
                "status": "verified_with_price" if prices else "verified_no_price",
                "verified": True,
                "best_price": min(prices, key=lambda p: p["amount"]) if prices else None,
                "price_candidates": prices,
                "excerpt": body_text[:280].strip(),
            }

        rows = await asyncio.gather(*(_inspect(it) for it in urls_to_fetch))
        with_price = [r for r in rows if isinstance(r.get("best_price"), dict)]
        with_price.sort(key=lambda r: float(r["best_price"]["amount"]))
        without_price = [r for r in rows if not isinstance(r.get("best_price"), dict)]
        ordered_rows = with_price + without_price

        return {
            "ok": True,
            "verified": any(r.get("verified") for r in ordered_rows),
            "status": "completed" if ordered_rows else "no_results",
            "query": clean_q,
            "provider": str(search_res.get("provider") or "web"),
            "sources_checked": len(ordered_rows),
            "sources_with_price": len(with_price),
            "lowest_offer": with_price[0] if with_price else None,
            "rows": ordered_rows,
            "markdown_table": build_comparison_table(ordered_rows),
            "tainted": True,
            "taint_sources": ["web"],
        }
