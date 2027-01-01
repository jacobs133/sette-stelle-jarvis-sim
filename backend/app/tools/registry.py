"""Registro centralizzato degli adattatori Tool con selezione dinamica per dominio (JARVIS v0.6.0)."""

from __future__ import annotations

import re
from typing import Any

from app.tools.base import ToolAdapter

_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)

# Domini canonici richiesti per l'esposizione intelligente ai modelli e al planner.
TOOL_DOMAINS: tuple[str, ...] = (
    "computer_perception",
    "ui_automation",
    "input_control",
    "window_management",
    "powershell_os",
    "file_system",
    "browser",
    "desktop_apps",
    "processes",
    "memory",
    "web_search",
    "tasks_automation",
)

# Keyword semantiche italiane/inglesi per indirizzare i domini pertinenti senza escludere tool.
_DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "computer_perception": (
        "schermo", "screen", "screenshot", "ocr", "vedi", "guarda", "osserva", "immagine",
        "popup", "errore", "finestra attiva", "cosa c'è", "descrizione", "analizza schermata",
    ),
    "ui_automation": (
        "pulsante", "bottone", "button", "menu", "campo", "textbox", "ui", "uia", "automation",
        "elemento", "controllo", "dialog", "schede ui", "focus", "clicca su", "trova elemento",
    ),
    "input_control": (
        "mouse", "tastiera", "clicca", "click", "doppio click", "tasto destro", "scrivi", "digita",
        "type", "hotkey", "scorciatoia", "scroll", "scorri", "trascina", "drag", "copia", "incolla",
        "schermo intero", "fullscreen", "invio", "enter",
    ),
    "window_management": (
        "finestra", "finestre", "window", "windows", "aperte", "aperti", "attiva", "focus",
        "minimizza", "massimizza", "porta in primo piano", "chiudi finestra",
    ),
    "powershell_os": (
        "powershell", "shell", "comando", "terminale", "sistema", "pc", "ram", "cpu", "gpu",
        "vram", "hardware", "risorse", "disco", "volume", "audio", "musica", "muto", "alza",
        "abbassa", "pausa", "appunti", "clipboard", "servizio",
    ),
    "file_system": (
        "file", "cartella", "folder", "directory", "documento", "pdf", "desktop", "download",
        "documenti", "immagini", "crea", "leggi", "scrivi", "sposta", "copia", "rinomina",
        "elimina", "cancella", "duplicati", "organizza", "cerca file", "trova file", "path",
    ),
    "browser": (
        "browser", "chrome", "edge", "sito", "pagina", "url", "https", "tab", "scheda", "naviga",
        "youtube", "google", "modulo", "form", "download", "scarica", "clicca link", "dom", "html",
        "web", "video",
    ),
    "desktop_apps": (
        "apri", "avvia", "lancia", "chiudi", "termina", "app", "applicazione", "programma",
        "spotify", "discord", "vscode", "notepad", "blocco note", "calcolatrice", "explorer",
        "esplora file", "office", "word", "excel", "open", "launch", "close", "riproduci", "canzone",
    ),
    "processes": (
        "processo", "processi", "task manager", "pid", "killa", "termina processo", "cosa gira",
        "consuma cpu", "consuma ram", "spegni processo",
    ),
    "memory": (
        "ricorda", "ricordi", "memoria", "dimentica", "preferenza", "salva", "progetto",
        "ieri", "prima", "abbiamo fatto", "abbiamo creato", "stavamo facendo", "continua",
        "history", "remember", "memory",
    ),
    "web_search": (
        "cerca", "ricerca", "notizie", "news", "meteo", "prezzo", "confronta", "informazioni",
        "internet", "online", "google", "ultime", "aggiornate", "search", "riepilogo", "trova online",
    ),
    "tasks_automation": (
        "git", "repo", "repository", "build", "test", "commit", "diff", "status", "codice",
        "sviluppo", "automazione", "task", "workflow", "piano", "debug", "compile", "dev",
    ),
}

# Tool fondamentali inclusi come base quando il budget di contesto lo consente.
_CORE_BASELINE_TOOLS: tuple[str, ...] = (
    "os.open_app",
    "os.app_action",
    "os.list_windows",
    "os.list_apps",
    "os.screen_read",
    "os.media_control",
    "os.close_app",
    "os.ui_automation",
    "os.input_control",
    "system.read",
    "system.process_list",
    "fs.search",
    "fs.list",
    "fs.read",
    "fs.write",
    "fs.mkdir",
    "fs.organize",
    "memory.read",
    "memory.write",
    "browser.search",
    "browser.open",
    "browser.navigate",
    "browser.extract",
    "browser.page_state",
)


def classify_tool_domain(name: str, category: str = "") -> str:
    """Classifica ogni tool in uno dei domini semantici canonici di JARVIS."""
    n = (name or "").strip().lower()
    cat = (category or "").strip().lower()
    if n == "os.screen_read" or "perception" in cat or "screen" in cat:
        return "computer_perception"
    if n == "os.ui_automation" or "ui_automation" in cat:
        return "ui_automation"
    if n == "os.input_control" or "input" in cat:
        return "input_control"
    if n == "os.list_windows" or "window" in cat:
        return "window_management"
    if n in {"os.powershell", "os.clipboard", "os.media_control", "system.read"}:
        return "powershell_os"
    if n in {"system.process_list", "system.process_kill"} or "process" in cat:
        return "processes"
    if n in {"os.list_apps", "os.open_app", "os.app_action", "os.close_app"}:
        return "desktop_apps"
    if n.startswith("fs.") or "file" in cat:
        return "file_system"
    if n == "browser.search" or n.startswith("web."):
        return "web_search"
    if n.startswith("browser.") or "browser" in cat:
        return "browser"
    if n.startswith("memory.") or "memory" in cat:
        return "memory"
    if n.startswith("dev.") or "dev" in cat or "task" in cat:
        return "tasks_automation"
    return "powershell_os"


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.sub(" ", (text or "").lower()).split() if len(tok) >= 2}


def _infer_domains_for_goal(goal_text: str) -> list[str]:
    """Individua i domini più rilevanti per la richiesta in linguaggio naturale."""
    low = (goal_text or "").lower()
    if not low.strip():
        return list(TOOL_DOMAINS)
    scored: list[tuple[int, str]] = []
    for domain, hints in _DOMAIN_HINTS.items():
        hits = sum(1 for h in hints if h in low)
        if hits > 0:
            scored.append((hits, domain))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    matched = [dom for _, dom in scored]
    # Se la richiesta coinvolge browser/ricerca online, esponi entrambi i domini correlati.
    if "web_search" in matched and "browser" not in matched:
        matched.append("browser")
    if "browser" in matched and "web_search" not in matched:
        matched.append("web_search")
    # Se riguarda UI/input/schermo, porta sempre anche window_management e perception.
    if ("ui_automation" in matched or "input_control" in matched) and "computer_perception" not in matched:
        matched.append("computer_perception")
    if "computer_perception" in matched and "window_management" not in matched:
        matched.append("window_management")
    # Includi sempre desktop_apps se compare un verbo di apertura/azione generico.
    if any(k in low for k in ("apri", "avvia", "lancia", "chiudi", "metti", "riproduci", "open", "play")) and "desktop_apps" not in matched:
        matched.insert(0, "desktop_apps")
    return matched


class ToolRegistry:
    """Catalogo thread-safe di tool registrati per nome canonico con esposizione intelligente."""

    def __init__(self) -> None:
        self._adapters: dict[str, ToolAdapter] = {}

    def register(self, adapter: ToolAdapter) -> None:
        name = adapter.spec.name.strip().lower()
        if not name:
            raise ValueError("Nome tool vuoto non consentito.")
        self._adapters[name] = adapter

    def get(self, name: str) -> ToolAdapter | None:
        return self._adapters.get(name.strip().lower())

    def names(self) -> list[str]:
        return sorted(self._adapters.keys())

    def _serialize_adapter(self, adapter: ToolAdapter) -> dict[str, Any]:
        spec = adapter.spec
        avail = adapter.availability()
        domain = classify_tool_domain(spec.name, spec.category)
        return {
            "name": spec.name,
            "title": spec.title,
            "description": spec.description,
            "category": spec.category,
            "domain": domain,
            "scope": spec.scope,
            "risk_level": spec.backend_risk_level,
            "read_only": spec.read_only,
            "idempotent": spec.idempotent,
            "default_timeout_s": spec.default_timeout_s,
            "produces_taint": list(spec.produces_taint),
            "platform": spec.platform,
            "parameters_schema": spec.parameters_schema,
            "availability": avail.to_dict(),
        }

    def list_catalog(self) -> list[dict[str, Any]]:
        return [self._serialize_adapter(self._adapters[name]) for name in sorted(self._adapters.keys())]

    def list_domains(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {d: [] for d in TOOL_DOMAINS}
        for name in sorted(self._adapters.keys()):
            spec = self._adapters[name].spec
            dom = classify_tool_domain(spec.name, spec.category)
            grouped.setdefault(dom, []).append(spec.name)
        return {k: v for k, v in grouped.items() if v}

    def select_tools_for_goal(
        self,
        goal_text: str = "",
        *,
        max_tools: int | None = None,
        include_unavailable: bool = True,
        preferred_domains: tuple[str, ...] | list[str] | None = None,
        extra_names: tuple[str, ...] | list[str] | set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Seleziona i tool più pertinenti per dominio e capacità, MAI per taglio alfabetico."""
        all_items = self.list_catalog()
        if not include_unavailable:
            all_items = [
                item for item in all_items
                if bool((item.get("availability") or {}).get("available", True))
            ]
        if not all_items:
            return []
        if max_tools is None or len(all_items) <= max_tools:
            # Nessun troncamento necessario: restituisci tutti i tool ordinati per rilevanza.
            return self._rank_items(all_items, goal_text, preferred_domains, extra_names)

        limit = max(1, int(max_tools))
        ranked = self._rank_items(all_items, goal_text, preferred_domains, extra_names)
        extra_set = {str(n).strip().lower() for n in (extra_names or ()) if str(n).strip()}
        selected: list[dict[str, Any]] = []
        selected_names: set[str] = set()

        def _add(item: dict[str, Any]) -> None:
            nm = str(item.get("name") or "").strip().lower()
            if nm and nm not in selected_names and len(selected) < limit:
                selected_names.add(nm)
                selected.append(item)

        # 1) Tool richiesti esplicitamente (es. scoperti via tools.discover o già usati nel turno).
        for item in ranked:
            if str(item.get("name") or "").strip().lower() in extra_set:
                _add(item)

        # 2) Copertura bilanciata: almeno i migliori tool per ciascun dominio pertinente.
        matched_domains = list(preferred_domains or ()) + [
            d for d in _infer_domains_for_goal(goal_text) if d not in (preferred_domains or ())
        ]
        by_domain: dict[str, list[dict[str, Any]]] = {}
        for item in ranked:
            by_domain.setdefault(str(item.get("domain") or "powershell_os"), []).append(item)

        for dom in matched_domains:
            for item in by_domain.get(dom, [])[:3]:
                _add(item)

        # 3) Baseline trasversale: garantisce visibilità minima a tutte le categorie chiave.
        for dom in TOOL_DOMAINS:
            for item in by_domain.get(dom, [])[:1]:
                _add(item)

        # 4) Riempimento residuo in ordine di punteggio di rilevanza.
        for item in ranked:
            if len(selected) >= limit:
                break
            _add(item)

        return selected

    def _rank_items(
        self,
        items: list[dict[str, Any]],
        goal_text: str,
        preferred_domains: tuple[str, ...] | list[str] | None,
        extra_names: tuple[str, ...] | list[str] | set[str] | None,
    ) -> list[dict[str, Any]]:
        matched_domains = _infer_domains_for_goal(goal_text)
        pref_set = {str(d).strip().lower() for d in (preferred_domains or ()) if str(d).strip()}
        extra_set = {str(n).strip().lower() for n in (extra_names or ()) if str(n).strip()}
        goal_tokens = _tokenize(goal_text)
        core_index = {name: idx for idx, name in enumerate(_CORE_BASELINE_TOOLS)}

        scored: list[tuple[float, int, str, dict[str, Any]]] = []
        for item in items:
            name = str(item.get("name") or "").strip().lower()
            domain = str(item.get("domain") or "powershell_os")
            score = 0.0
            if name in extra_set:
                score += 100.0
            if domain in pref_set:
                score += 30.0
            if domain in matched_domains:
                # Peso decrescente in base all'ordine di rilevanza del dominio
                rank_idx = matched_domains.index(domain)
                score += max(8.0, 24.0 - rank_idx * 2.5)
            text_blob = f"{name.replace('.', ' ')} {item.get('title', '')} {item.get('description', '')}"
            if goal_tokens:
                item_tokens = _tokenize(text_blob)
                overlap = len(goal_tokens & item_tokens)
                score += overlap * 4.5
            if name in core_index:
                score += 3.5 - core_index[name] * 0.05
            avail = item.get("availability") if isinstance(item.get("availability"), dict) else {}
            if avail.get("available", True):
                score += 2.0
            if str(item.get("risk_level") or "medium").lower() == "low":
                score += 0.5
            scored.append((-score, core_index.get(name, 999), name, item))

        scored.sort(key=lambda t: (t[0], t[1], t[2]))
        return [entry[3] for entry in scored]

    def discover_tools(
        self,
        query: str = "",
        *,
        domain: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Scoperta su richiesta di ulteriori tool filtrati per query o dominio."""
        q_tokens = _tokenize(query)
        dom_filter = (domain or "").strip().lower() or None
        items = self.list_catalog()
        if dom_filter:
            items = [i for i in items if str(i.get("domain") or "").lower() == dom_filter]
        if not q_tokens:
            return self._rank_items(items, query, (dom_filter,) if dom_filter else None, None)[: max(1, min(limit, 52))]

        scored: list[tuple[float, str, dict[str, Any]]] = []
        for item in items:
            blob = f"{item.get('name', '')} {item.get('domain', '')} {item.get('title', '')} {item.get('description', '')}"
            blob_low = blob.lower()
            item_tokens = _tokenize(blob)
            exact_hits = len(q_tokens & item_tokens)
            stem_hits = 0
            for qt in q_tokens:
                if qt in item_tokens:
                    continue
                if len(qt) >= 5:
                    prefix = qt[:5]
                    if any(it.startswith(prefix) for it in item_tokens if len(it) >= 5):
                        stem_hits += 1
            score = exact_hits * 2.0 + stem_hits * 1.2
            if score > 0 or (query.strip().lower() in blob_low):
                scored.append((-max(score, 0.5), str(item.get("name") or ""), item))
        scored.sort(key=lambda t: (t[0], t[1]))
        return [entry[2] for entry in scored[: max(1, min(limit, 52))]]

