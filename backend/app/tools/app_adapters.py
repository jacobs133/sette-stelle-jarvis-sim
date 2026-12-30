"""Registro modulare di adattatori applicativi (JARVIS v0.5.1).

Separa le capacità specifiche di ciascuna app dal core dell'orchestratore così da poter
aggiungere nuove applicazioni senza modificare la logica di percezione o esecuzione:
- SpotifyAdapter: controllo riproduzione/ricerca con verifica stato reale.
- BrowserAppAdapter: Chrome/Edge con navigazione HTTPS sicura e supporto Playwright isolato.
- DiscordAdapter: esclusivamente apertura/bozza locale (MAI invio automatico messaggi).
- OfficeExplorerAdapter: apertura file/cartelle confinata a PathGuard.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ApplicationAdapterSpec:
    """Contratto descrittivo e di sicurezza di un adattatore applicativo locale."""

    app_id: str
    display_name: str
    category: str
    supported_actions: tuple[str, ...]
    verification_strategy: str
    safety_notes: str
    platform: str = "windows"
    max_risk_hint: str = "medium"
    draft_only: bool = False
    path_guard_required: bool = False
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def matches(self, name: str) -> bool:
        key = (name or "").strip().lower()
        if not key:
            return False
        if key == self.app_id or key == self.display_name.lower():
            return True
        return key in {a.lower() for a in self.aliases}

    def availability(self) -> dict[str, Any]:
        if self.platform == "windows" and sys.platform != "win32":
            return {"available": False, "reason": "Richiede Windows 11."}
        return {"available": True, "reason": "Registrato e pronto."}

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "display_name": self.display_name,
            "category": self.category,
            "supported_actions": list(self.supported_actions),
            "verification_strategy": self.verification_strategy,
            "safety_notes": self.safety_notes,
            "platform": self.platform,
            "max_risk_hint": self.max_risk_hint,
            "draft_only": self.draft_only,
            "path_guard_required": self.path_guard_required,
            "aliases": list(self.aliases),
            "availability": self.availability(),
        }


class ApplicationAdapterRegistry:
    """Registro estensibile degli adattatori applicativi di JARVIS."""

    def __init__(self) -> None:
        self._adapters: dict[str, ApplicationAdapterSpec] = {}

    def register(self, spec: ApplicationAdapterSpec) -> None:
        self._adapters[spec.app_id] = spec

    def get(self, app_id: str) -> ApplicationAdapterSpec | None:
        return self._adapters.get((app_id or "").strip().lower())

    def resolve_by_name(self, name: str) -> ApplicationAdapterSpec | None:
        for spec in self._adapters.values():
            if spec.matches(name):
                return spec
        return None

    def list_adapters(self) -> list[dict[str, Any]]:
        return [spec.to_dict() for spec in self._adapters.values()]

    def supports(self, app_name: str, action: str) -> bool:
        spec = self.resolve_by_name(app_name)
        if spec is None:
            return False
        return (action or "").strip().lower() in {a.lower() for a in spec.supported_actions}


def build_default_app_adapter_registry() -> ApplicationAdapterRegistry:
    """Istanzia il registro predefinito con gli adattatori v0.5.1."""
    reg = ApplicationAdapterRegistry()
    reg.register(
        ApplicationAdapterSpec(
            app_id="spotify",
            display_name="Spotify",
            category="media",
            supported_actions=("open", "search", "play", "pause", "resume", "next", "prev", "now_playing"),
            verification_strategy="Conferma traccia/stato tramite finestra/SMTC/UIA prima di dichiarare riproduzione attiva.",
            safety_notes="Schemi URI spotify: sanificati; nessuna credenziale esterna richiesta.",
            platform="windows",
            max_risk_hint="medium",
            aliases=("spotify.exe", "musica"),
        )
    )
    reg.register(
        ApplicationAdapterSpec(
            app_id="browser",
            display_name="Chrome / Edge",
            category="browser",
            supported_actions=("open_url", "search", "new_tab", "switch_tab", "close_tab", "extract", "accessibility_tree", "scroll", "download"),
            verification_strategy="Verifica URL effettivo, titolo pagina e risultati estratti; aprire solo la pagina di ricerca è partially_completed.",
            safety_notes="Solo URL HTTPS pubblici validati da WebPolicy anti-SSRF; profilo isolato Playwright e taint web.",
            platform="cross_platform",
            max_risk_hint="medium",
            aliases=("chrome", "google chrome", "edge", "microsoft edge", "chromium"),
        )
    )
    reg.register(
        ApplicationAdapterSpec(
            app_id="discord",
            display_name="Discord",
            category="communication",
            supported_actions=("open", "draft_message"),
            verification_strategy="Conferma presenza finestra e bozza pronta; nessun invio automatico.",
            safety_notes="Solo bozza locale: l'invio effettivo resta sempre un'azione manuale dell'utente.",
            platform="windows",
            max_risk_hint="medium",
            draft_only=True,
            aliases=("discord.exe",),
        )
    )
    reg.register(
        ApplicationAdapterSpec(
            app_id="explorer_office",
            display_name="Esplora file & Office",
            category="files_documents",
            supported_actions=("open_folder", "open_document", "reveal_file"),
            verification_strategy="Verifica percorso canonico autorizzato in PathGuard e PID processo avviato.",
            safety_notes="Ogni percorso è obbligatoriamente confinato alle cartelle autorizzate da PathGuard.",
            platform="windows",
            max_risk_hint="medium",
            path_guard_required=True,
            aliases=("explorer", "esplora file", "word", "excel", "powerpoint", "office", "notepad"),
        )
    )
    return reg
