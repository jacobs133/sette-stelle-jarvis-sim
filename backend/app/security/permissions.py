"""Permission Manager deterministico backend-only per JARVIS v0.4.0 (F2).

Principi non negoziabili:
- Il livello di rischio è assegnato ESCLUSIVAMENTE dal backend sulla base
  dell'operazione reale, mai da quanto dichiarato dal modello AI o dall'agente.
- Tre livelli: ``low``, ``medium``, ``high``.
- Le operazioni sconosciute ricadono in fail-closed su ``high``.
- Le operazioni ``high``:
  - richiedono sempre conferma esplicita via UI (``approval_channel == 'ui'``),
  - non possono mai avere grant permanenti (``allow_always`` rifiutato),
  - non possono mai essere approvate tramite voce né da un agente/modello AI,
  - producono una richiesta di approvazione monouso vincolata alla singola operazione.
- Protezione contro prompt injection (taint tracking):
  - contenuti provenienti da web, documenti, file, messaggi, tool output o altri
    agenti sono considerati non attendibili e causano escalation automatica di +1
    livello di rischio (``low -> medium``, ``medium -> high``),
  - un contesto taint non può mai modificare policy, grant o livelli di rischio.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import threading
import time
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from app.events.bus import EventBus
from app.ops_store.repository import NoOpOperationsStore, OperationsStore
from app.security.audit import AuditService
from app.security.path_guard import PathAccessMode, PathGuard

RiskLevel = Literal["low", "medium", "high"]
PolicyDecision = Literal["allow", "ask", "deny"]
ApprovalChannel = Literal["ui", "voice", "agent", "api_auto"]
TaintSource = Literal["web", "document", "file", "message", "tool_output", "other_agent"]

_RISK_ORDER: dict[RiskLevel, int] = {"low": 0, "medium": 1, "high": 2}
_ORDER_TO_RISK: dict[int, RiskLevel] = {0: "low", 1: "medium", 2: "high"}
_VALID_DECISIONS = frozenset({"allow", "ask", "deny"})
_VALID_TAINT_SOURCES = frozenset({"web", "document", "file", "message", "tool_output", "other_agent"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def escalate_risk(level: RiskLevel, steps: int = 1) -> RiskLevel:
    return _ORDER_TO_RISK[min(2, _RISK_ORDER[level] + max(0, steps))]


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """Definizione backend autorevole di un'operazione e del suo rischio intrinseco."""

    operation: str
    scope: str
    risk_level: RiskLevel
    description: str
    path_mode: PathAccessMode | None = None
    requires_internet: bool = False


# Registro canonico lato backend: nessuna chiamata AI può declassare questi livelli.
OPERATION_RISK_REGISTRY: dict[str, OperationSpec] = {
    # Sistema / Diagnostica
    "system.read": OperationSpec("system.read", "system", "low", "Lettura telemetria e stato locale"),
    "system.process_list": OperationSpec("system.process_list", "system", "low", "Elenco processi locali"),
    "system.process_kill": OperationSpec("system.process_kill", "system", "high", "Terminazione di un processo locale"),
    # Memoria locale
    "memory.read": OperationSpec("memory.read", "memory", "low", "Lettura ricordi e conversazioni locali"),
    "memory.write": OperationSpec("memory.write", "memory", "low", "Salvataggio memoria locale"),
    "memory.delete": OperationSpec("memory.delete", "memory", "medium", "Eliminazione ricordi o archivio"),
    # Filesystem (sempre protetto da PathGuard)
    "fs.list": OperationSpec("fs.list", "filesystem", "low", "Elenco file in cartella autorizzata", path_mode="list"),
    "fs.read": OperationSpec("fs.read", "filesystem", "low", "Lettura file in cartella autorizzata", path_mode="read"),
    "fs.search": OperationSpec("fs.search", "filesystem", "low", "Ricerca testo/file in cartella autorizzata", path_mode="list"),
    "fs.find_duplicates": OperationSpec("fs.find_duplicates", "filesystem", "low", "Ricerca file duplicati via SHA-256 in cartella autorizzata", path_mode="list"),
    "fs.mkdir": OperationSpec("fs.mkdir", "filesystem", "medium", "Creazione cartella in percorso autorizzato", path_mode="write"),
    "fs.write": OperationSpec("fs.write", "filesystem", "medium", "Creazione o modifica file in cartella autorizzata", path_mode="write"),
    "fs.copy": OperationSpec("fs.copy", "filesystem", "medium", "Copia file in cartella autorizzata", path_mode="write"),
    "fs.move": OperationSpec("fs.move", "filesystem", "medium", "Spostamento file in cartella autorizzata", path_mode="write"),
    "fs.rename": OperationSpec("fs.rename", "filesystem", "medium", "Rinomina file in cartella autorizzata", path_mode="write"),
    "fs.organize": OperationSpec("fs.organize", "filesystem", "medium", "Organizzazione file per categoria in cartella autorizzata", path_mode="write"),
    "fs.delete": OperationSpec("fs.delete", "filesystem", "high", "Eliminazione irreversibile di file o cartelle", path_mode="delete"),
    # OS / Shell / Automazione UI & Computer Autonomy (v0.4.3)
    "os.list_apps": OperationSpec("os.list_apps", "system", "low", "Elenco delle applicazioni installate sul PC"),
    "os.list_windows": OperationSpec("os.list_windows", "system", "low", "Elenco delle finestre e applicazioni aperte"),
    "os.screen_read": OperationSpec("os.screen_read", "system", "low", "Lettura finestra attiva, albero UI e OCR locale"),
    "os.media_control": OperationSpec("os.media_control", "os", "low", "Controllo multimediale locale (play/pausa/brano/volume)"),
    "os.open_app": OperationSpec("os.open_app", "os", "medium", "Avvio di un'applicazione locale"),
    "os.app_action": OperationSpec("os.app_action", "os", "medium", "Azione guidata su app (Spotify ricerca, browser URL, bozza Discord, Office)"),
    "os.close_app": OperationSpec("os.close_app", "os", "high", "Chiusura forzata di un'applicazione locale"),
    "os.shell": OperationSpec("os.shell", "shell", "high", "Esecuzione comando shell o PowerShell"),
    "os.powershell": OperationSpec("os.powershell", "shell", "high", "Esecuzione script PowerShell"),
    "os.ui_automation": OperationSpec("os.ui_automation", "os", "high", "Controllo finestre ed elementi UI Windows"),
    "os.input_control": OperationSpec("os.input_control", "os", "high", "Controllo diretto mouse e tastiera"),
    "os.clipboard": OperationSpec("os.clipboard", "os", "high", "Lettura o scrittura protetta degli appunti"),
    # Sviluppo
    "dev.inspect": OperationSpec("dev.inspect", "dev", "low", "Ispezione repository e file di progetto", path_mode="read"),
    "dev.git_status": OperationSpec("dev.git_status", "dev", "low", "Stato git locale in sola lettura", path_mode="read"),
    "dev.git_diff": OperationSpec("dev.git_diff", "dev", "low", "Differenze git locali in sola lettura", path_mode="read"),
    "dev.build": OperationSpec("dev.build", "dev", "medium", "Compilazione o test locali"),
    "dev.git_commit": OperationSpec("dev.git_commit", "dev", "medium", "Commit locale su repository"),
    "dev.git_push": OperationSpec("dev.git_push", "dev", "high", "Push verso repository remoto"),
    # Web / Browser (disabilitati per default finché internet_enabled=False)
    "web.search": OperationSpec("web.search", "web", "medium", "Ricerca web controllata", requires_internet=True),
    "web.fetch": OperationSpec("web.fetch", "web", "medium", "Download pagina HTTPS esterna", requires_internet=True),
    "browser.open": OperationSpec("browser.open", "browser", "medium", "Avvio browser isolato con profilo dedicato", requires_internet=True),
    "browser.close": OperationSpec("browser.close", "browser", "low", "Chiusura browser isolato"),
    "browser.navigate": OperationSpec("browser.navigate", "browser", "medium", "Navigazione nel browser isolato", requires_internet=True),
    "browser.search": OperationSpec("browser.search", "browser", "medium", "Ricerca nel browser isolato", requires_internet=True),
    "browser.page_state": OperationSpec("browser.page_state", "browser", "low", "Lettura stato pagina corrente del browser isolato", requires_internet=True),
    "browser.accessibility": OperationSpec("browser.accessibility", "browser", "low", "Lettura albero di accessibilità/DOM nel browser isolato", requires_internet=True),
    "browser.extract": OperationSpec("browser.extract", "browser", "low", "Estrazione strutturata contenuti pagina nel browser isolato", requires_internet=True),
    "browser.scroll": OperationSpec("browser.scroll", "browser", "low", "Scorrimento pagina nel browser isolato", requires_internet=True),
    "browser.list_tabs": OperationSpec("browser.list_tabs", "browser", "low", "Elenco schede aperte nel browser isolato"),
    "browser.new_tab": OperationSpec("browser.new_tab", "browser", "medium", "Apertura nuova scheda nel browser isolato", requires_internet=True),
    "browser.switch_tab": OperationSpec("browser.switch_tab", "browser", "low", "Cambio scheda attiva nel browser isolato"),
    "browser.close_tab": OperationSpec("browser.close_tab", "browser", "low", "Chiusura scheda nel browser isolato"),
    "browser.list_downloads": OperationSpec("browser.list_downloads", "browser", "low", "Elenco download del browser isolato"),
    "browser.screenshot": OperationSpec("browser.screenshot", "browser", "low", "Cattura screenshot del browser isolato", requires_internet=True),
    "browser.click": OperationSpec("browser.click", "browser", "high", "Click interattivo nel browser isolato", requires_internet=True),
    "browser.fill": OperationSpec("browser.fill", "browser", "high", "Compilazione campo o form nel browser isolato", requires_internet=True),
    "browser.download": OperationSpec("browser.download", "browser", "high", "Download controllato dal browser isolato", requires_internet=True),
    "browser.interact": OperationSpec("browser.interact", "browser", "high", "Interazione o invio dati nel browser isolato", requires_internet=True),
    # Impostazioni & Governance (modifiche a policy/grant richiedono sempre UI diretta, mai taint)
    "settings.read": OperationSpec("settings.read", "settings", "low", "Lettura impostazioni applicative"),
    "settings.write": OperationSpec("settings.write", "settings", "medium", "Modifica impostazioni applicative"),
    "security.policy_write": OperationSpec("security.policy_write", "security", "high", "Modifica policy di sicurezza"),
    "security.grant_write": OperationSpec("security.grant_write", "security", "high", "Creazione o modifica autorizzazioni"),
}

# Allowlist stretta per l'esecuzione diretta di richieste umane esplicite in chat/voce (actor="user_chat_direct").
# Nessun tool HIGH, nessun agente autonomo e nessun contesto tainted possono mai passare da questa regola.
DIRECT_USER_CHAT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "os.open_app",
        "os.app_action",
        "os.media_control",
        "os.list_apps",
        "os.list_windows",
        "os.screen_read",
        "system.read",
        "system.process_list",
        "fs.list",
        "fs.read",
        "fs.search",
        "fs.find_duplicates",
        "dev.inspect",
        "dev.git_status",
        "dev.git_diff",
    }
)

_VALID_AUTONOMY_MODES = frozenset({"conservative", "balanced", "autonomous"})

DEFAULT_POLICIES: tuple[dict[str, Any], ...] = (
    {
        "scope": "system",
        "risk_level": "low",
        "decision": "allow",
        "requires_confirmation": False,
        "rate_limit_per_min": 120,
        "description": "Lettura telemetria e stato del sistema locale.",
    },
    {
        "scope": "memory",
        "risk_level": "low",
        "decision": "allow",
        "requires_confirmation": False,
        "rate_limit_per_min": 120,
        "description": "Accesso alla memoria personale locale.",
    },
    {
        "scope": "filesystem",
        "risk_level": "low",
        "decision": "ask",
        "requires_confirmation": True,
        "rate_limit_per_min": 60,
        "description": "Operazioni su file vincolate al Path Guard e alla allowlist.",
    },
    {
        "scope": "dev",
        "risk_level": "medium",
        "decision": "ask",
        "requires_confirmation": True,
        "rate_limit_per_min": 30,
        "description": "Operazioni di sviluppo, build e git.",
    },
    {
        "scope": "os",
        "risk_level": "medium",
        "decision": "ask",
        "requires_confirmation": True,
        "rate_limit_per_min": 20,
        "description": "Avvio applicazioni e automazione interfaccia.",
    },
    {
        "scope": "shell",
        "risk_level": "high",
        "decision": "ask",
        "requires_confirmation": True,
        "rate_limit_per_min": 10,
        "description": "Comandi PowerShell/shell: sempre conferma HIGH via UI.",
    },
    {
        "scope": "web",
        "risk_level": "medium",
        "decision": "deny",
        "requires_confirmation": True,
        "rate_limit_per_min": 20,
        "description": "Accesso web (disabilitato per default).",
    },
    {
        "scope": "browser",
        "risk_level": "high",
        "decision": "deny",
        "requires_confirmation": True,
        "rate_limit_per_min": 15,
        "description": "Browser isolato (disabilitato per default).",
    },
    {
        "scope": "settings",
        "risk_level": "medium",
        "decision": "ask",
        "requires_confirmation": True,
        "rate_limit_per_min": 30,
        "description": "Modifica impostazioni centralizzate.",
    },
    {
        "scope": "security",
        "risk_level": "high",
        "decision": "ask",
        "requires_confirmation": True,
        "rate_limit_per_min": 10,
        "description": "Policy, grant e permessi di sicurezza: solo utente via UI.",
    },
)


def resolve_operation_spec(operation: str) -> OperationSpec:
    """Risolve sempre il rischio reale lato backend. Operazioni ignote -> HIGH (fail-closed)."""
    key = operation.strip().lower()
    spec = OPERATION_RISK_REGISTRY.get(key)
    if spec is not None:
        return spec
    scope = key.split(".", 1)[0] if "." in key else "system"
    return OperationSpec(
        operation=key or "unknown",
        scope=scope or "system",
        risk_level="high",
        description="Operazione non registrata: classificata HIGH in fail-closed.",
    )


def compute_operation_key(
    *,
    operation: str,
    target_summary: str,
    agent_id: str,
    canonical_path: str | None = None,
) -> str:
    """Calcola un digest deterministico che vincola un'approvazione HIGH alla singola operazione."""
    payload = json.dumps(
        {
            "operation": operation.strip().lower(),
            "target": canonical_path or target_summary.strip(),
            "agent_id": agent_id.strip().lower(),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    """Richiesta di valutazione permessi proveniente da backend, UI o futuro agente."""

    operation: str
    target_summary: str
    actor: str = "jarvis"
    agent_id: str = "jarvis"
    target_path: str | None = None
    task_id: str | None = None
    args_redacted: Mapping[str, Any] = field(default_factory=dict)
    diff_preview: str | None = None
    tainted: bool = False
    taint_sources: tuple[str, ...] = ()
    claimed_risk: str | None = None
    approval_id: str | None = None
    create_approval_if_needed: bool = True
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PermissionEvaluation:
    """Esito deterministico della verifica di autorizzazione."""

    allowed: bool
    decision: PolicyDecision
    operation: str
    scope: str
    base_risk: RiskLevel
    effective_risk: RiskLevel
    escalated_by_taint: bool
    reason: str
    policy_id: str | None = None
    grant_id: str | None = None
    approval_id: str | None = None
    requires_ui_confirmation: bool = False
    canonical_path: str | None = None
    violation_code: str | None = None
    operation_key: str = ""
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "decision": self.decision,
            "operation": self.operation,
            "scope": self.scope,
            "base_risk": self.base_risk,
            "effective_risk": self.effective_risk,
            "escalated_by_taint": self.escalated_by_taint,
            "reason": self.reason,
            "policy_id": self.policy_id,
            "grant_id": self.grant_id,
            "approval_id": self.approval_id,
            "requires_ui_confirmation": self.requires_ui_confirmation,
            "canonical_path": self.canonical_path,
            "violation_code": self.violation_code,
            "operation_key": self.operation_key,
            "warnings": list(self.warnings),
        }


class PermissionError(ValueError):
    """Errore di policy o tentativo non valido (es. allow_always su HIGH)."""


class PermissionManager:
    """Motore deterministico di autorizzazioni, grant, approvazioni HIGH e anti-taint."""

    def __init__(
        self,
        *,
        ops_store: OperationsStore | NoOpOperationsStore,
        audit: AuditService,
        path_guard: PathGuard,
        event_bus: EventBus | None = None,
        internet_enabled: bool = False,
        approval_ttl_seconds: int = 300,
        default_confirmations: bool = True,
        autonomy_mode: str = "balanced",
    ) -> None:
        self._ops = ops_store
        self._audit = audit
        self._path_guard = path_guard
        self._event_bus = event_bus
        self._internet_enabled = internet_enabled
        self._approval_ttl_seconds = max(30, min(3600, approval_ttl_seconds))
        self._default_confirmations = default_confirmations
        clean_mode = str(autonomy_mode or "balanced").strip().lower()
        self._autonomy_mode = clean_mode if clean_mode in _VALID_AUTONOMY_MODES else "balanced"
        self._lock = threading.RLock()
        self._rate_windows: dict[str, deque[float]] = {}

        # Stato in-memory usato quando OperationsStore è NoOpOperationsStore (test senza disco).
        self._mem_policies: dict[str, dict[str, Any]] = {}
        self._mem_grants: dict[str, dict[str, Any]] = {}
        self._mem_approvals: dict[str, dict[str, Any]] = {}

        self._seed_default_policies()

    @property
    def path_guard(self) -> PathGuard:
        return self._path_guard

    @property
    def internet_enabled(self) -> bool:
        return self._internet_enabled

    @property
    def approval_ttl_seconds(self) -> int:
        return self._approval_ttl_seconds

    @property
    def autonomy_mode(self) -> str:
        return self._autonomy_mode

    def configure(
        self,
        *,
        internet_enabled: bool | None = None,
        approval_ttl_seconds: int | None = None,
        allowed_roots: list[str] | None = None,
        default_confirmations: bool | None = None,
        autonomy_mode: str | None = None,
    ) -> None:
        with self._lock:
            if internet_enabled is not None:
                self._internet_enabled = bool(internet_enabled)
            if approval_ttl_seconds is not None:
                self._approval_ttl_seconds = max(30, min(3600, int(approval_ttl_seconds)))
            if default_confirmations is not None:
                self._default_confirmations = bool(default_confirmations)
            if autonomy_mode is not None:
                clean_mode = str(autonomy_mode).strip().lower()
                if clean_mode in _VALID_AUTONOMY_MODES:
                    self._autonomy_mode = clean_mode
            if allowed_roots is not None:
                self._path_guard.update_allowed_roots(allowed_roots)

    def _use_db(self) -> bool:
        return bool(getattr(self._ops, "enabled", False))

    def _seed_default_policies(self) -> None:
        existing_scopes = {p["scope"] for p in self.list_policies() if p.get("agent_id") is None}
        for default in DEFAULT_POLICIES:
            if default["scope"] in existing_scopes:
                continue
            payload = {
                "id": f"pol:{default['scope']}:*",
                "scope": default["scope"],
                "agent_id": None,
                "risk_level": default["risk_level"],
                "decision": default["decision"],
                "allowlist": [],
                "requires_confirmation": default["requires_confirmation"],
                "rate_limit_per_min": default["rate_limit_per_min"],
                "description": default["description"],
                "updated_at": _utc_now_iso(),
            }
            if self._use_db():
                self._ops.upsert_permission_policy(payload)  # type: ignore[union-attr]
            else:
                self._mem_policies[payload["id"]] = payload

    # --- Policies ---

    def list_policies(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._use_db():
                return self._ops.list_permission_policies()  # type: ignore[union-attr]
            return sorted(self._mem_policies.values(), key=lambda p: (p["scope"], p.get("agent_id") or ""))

    def get_policy(self, scope: str, agent_id: str | None = None) -> dict[str, Any] | None:
        policies = self.list_policies()
        exact = next(
            (p for p in policies if p["scope"] == scope and p.get("agent_id") == agent_id),
            None,
        )
        if exact is not None:
            return exact
        return next((p for p in policies if p["scope"] == scope and p.get("agent_id") is None), None)

    def update_policy(
        self,
        *,
        scope: str,
        decision: PolicyDecision,
        requires_confirmation: bool | None = None,
        rate_limit_per_min: int | None = None,
        allowlist: list[str] | None = None,
        description: str | None = None,
        agent_id: str | None = None,
        actor: str = "user_ui",
        tainted: bool = False,
    ) -> dict[str, Any]:
        if tainted:
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=actor,
                severity="critical",
                target_summary=f"policy:{scope}",
                metadata={"reason": "tentativo_modifica_policy_da_contesto_tainted"},
            )
            raise PermissionError("Un contesto non attendibile (tainted) non può modificare le policy.")

        if actor != "user_ui":
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=actor,
                severity="critical",
                target_summary=f"policy:{scope}",
                metadata={"reason": "solo_utente_ui_puo_modificare_policy"},
            )
            raise PermissionError("Solo l'utente tramite interfaccia grafica può modificare le policy.")

        clean_scope = scope.strip().lower()
        if decision not in _VALID_DECISIONS:
            raise PermissionError(f"Decisione policy non valida: {decision}")

        existing = self.get_policy(clean_scope, agent_id)
        base_risk: RiskLevel = (
            existing["risk_level"]
            if existing and existing.get("risk_level") in _RISK_ORDER
            else ("high" if clean_scope in {"shell", "security"} else "medium")
        )

        # Invariante non negoziabile: scope intrinsecamente HIGH non possono mai essere auto-consentiti.
        if base_risk == "high" and decision == "allow":
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=actor,
                severity="warning",
                target_summary=f"policy:{clean_scope}",
                metadata={"reason": "high_scope_cannot_auto_allow"},
            )
            raise PermissionError(
                f"Lo scope '{clean_scope}' è classificato HIGH e non può essere impostato su auto-allow."
            )

        updated_payload = {
            "id": existing["id"] if existing else f"pol:{clean_scope}:{agent_id or '*'}",
            "scope": clean_scope,
            "agent_id": agent_id,
            "risk_level": base_risk,
            "decision": decision,
            "allowlist": list(allowlist) if allowlist is not None else list(existing.get("allowlist", []) if existing else []),
            "requires_confirmation": (
                True
                if base_risk == "high"
                else (bool(requires_confirmation) if requires_confirmation is not None else bool(existing.get("requires_confirmation", decision != "allow") if existing else True))
            ),
            "rate_limit_per_min": (
                max(1, min(6000, int(rate_limit_per_min)))
                if rate_limit_per_min is not None
                else int(existing.get("rate_limit_per_min", 60) if existing else 60)
            ),
            "description": description if description is not None else str(existing.get("description", "") if existing else ""),
            "updated_at": _utc_now_iso(),
        }

        with self._lock:
            if self._use_db():
                saved = self._ops.upsert_permission_policy(updated_payload)  # type: ignore[union-attr]
            else:
                self._mem_policies[updated_payload["id"]] = updated_payload
                saved = dict(updated_payload)

        self._audit.record(
            event_type="permission.policy_updated",
            outcome="updated",
            actor=actor,
            severity="info",
            target_summary=f"policy:{clean_scope}",
            metadata={"decision": decision, "requires_confirmation": saved["requires_confirmation"], "rate_limit_per_min": saved["rate_limit_per_min"]},
        )
        return saved

    # --- Grants ---

    def create_grant(
        self,
        *,
        scope: str,
        target_pattern: str,
        risk_level: RiskLevel,
        agent_id: str | None = None,
        session_id: str | None = None,
        expires_in_seconds: int | None = None,
        persistent: bool = False,
        max_uses: int | None = None,
        note: str | None = None,
        granted_by: str = "user_ui",
        tainted: bool = False,
    ) -> dict[str, Any]:
        if tainted:
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=granted_by,
                severity="critical",
                target_summary=f"grant:{scope}:{target_pattern}",
                metadata={"reason": "tentativo_creazione_grant_da_contesto_tainted"},
            )
            raise PermissionError("Un contesto non attendibile (tainted) non può creare grant.")

        if granted_by != "user_ui":
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=granted_by,
                severity="critical",
                target_summary=f"grant:{scope}:{target_pattern}",
                metadata={"reason": "solo_utente_ui_puo_creare_grant"},
            )
            raise PermissionError("Solo l'utente tramite interfaccia grafica può concedere un grant.")

        clean_risk = risk_level.strip().lower()
        # Invariante assoluta: mai grant permanenti o temporanei di tipo HIGH.
        if clean_risk == "high":
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=granted_by,
                severity="warning",
                target_summary=f"grant:{scope}:{target_pattern}",
                metadata={"reason": "high_allow_always_forbidden"},
            )
            raise PermissionError(
                "Le operazioni HIGH non possono mai ricevere grant persistenti (allow_always vietato)."
            )
        if clean_risk not in {"low", "medium"}:
            raise PermissionError(f"Livello rischio grant non valido: {risk_level}")

        clean_scope = scope.strip().lower()
        if clean_scope in {"shell", "security"}:
            raise PermissionError(
                f"Lo scope '{clean_scope}' è riservato al livello HIGH e non accetta grant."
            )

        clean_pattern = target_pattern.strip()
        if not clean_pattern:
            raise PermissionError("target_pattern obbligatorio per delimitare l'ambito del grant.")

        expires_at: str | None = None
        if expires_in_seconds is not None:
            if expires_in_seconds <= 0:
                raise PermissionError("expires_in_seconds deve essere positivo.")
            expires_at = (_utc_now() + timedelta(seconds=min(expires_in_seconds, 30 * 86400))).isoformat()
        elif clean_risk == "medium" and not persistent:
            # Default prudenziale se non richiesto esplicitamente come grant persistente.
            expires_at = (_utc_now() + timedelta(hours=24)).isoformat()

        if max_uses is not None and max_uses <= 0:
            raise PermissionError("max_uses deve essere positivo.")

        payload = {
            "id": str(uuid.uuid4()),
            "scope": clean_scope,
            "target_pattern": clean_pattern,
            "agent_id": agent_id.strip() if agent_id and agent_id.strip() else None,
            "risk_level": clean_risk,
            "decision": "allow",
            "session_id": session_id.strip() if session_id and session_id.strip() else None,
            "expires_at": expires_at,
            "revoked_at": None,
            "created_at": _utc_now_iso(),
            "granted_by": granted_by,
            "note": note,
            "max_uses": max_uses,
            "uses_count": 0,
        }

        with self._lock:
            if self._use_db():
                saved = self._ops.insert_permission_grant(payload)  # type: ignore[union-attr]
            else:
                self._mem_grants[payload["id"]] = dict(payload)
                saved = dict(payload)

        self._audit.record(
            event_type="permission.grant_created",
            outcome="created",
            actor=granted_by,
            severity="info",
            target_summary=f"grant:{clean_scope}:{clean_pattern}",
            metadata={"grant_id": saved["id"], "risk_level": clean_risk, "expires_at": expires_at, "max_uses": max_uses},
        )
        if self._event_bus is not None:
            self._event_bus.publish("security.grant_changed", {"action": "created", "grant_id": saved["id"], "scope": clean_scope})
        return saved

    def list_grants(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        now = _utc_now()
        with self._lock:
            if self._use_db():
                return self._ops.list_permission_grants(include_inactive=include_inactive)  # type: ignore[union-attr]
            items = list(self._mem_grants.values())
            if not include_inactive:
                active: list[dict[str, Any]] = []
                for g in items:
                    if g.get("revoked_at"):
                        continue
                    exp = _parse_iso(g.get("expires_at"))
                    if exp is not None and exp <= now:
                        continue
                    max_u = g.get("max_uses")
                    if max_u is not None and int(g.get("uses_count", 0)) >= int(max_u):
                        continue
                    active.append(dict(g))
                items = active
            return sorted(items, key=lambda x: str(x.get("created_at") or ""), reverse=True)

    def revoke_grant(self, grant_id: str, *, actor: str = "user_ui") -> bool:
        with self._lock:
            if self._use_db():
                ok = self._ops.revoke_permission_grant(grant_id)  # type: ignore[union-attr]
            else:
                item = self._mem_grants.get(grant_id)
                if item and not item.get("revoked_at"):
                    item["revoked_at"] = _utc_now_iso()
                    ok = True
                else:
                    ok = False
        if ok:
            self._audit.record(
                event_type="permission.grant_revoked",
                outcome="revoked",
                actor=actor,
                severity="info",
                target_summary=f"grant:{grant_id}",
            )
            if self._event_bus is not None:
                self._event_bus.publish("security.grant_changed", {"action": "revoked", "grant_id": grant_id})
        return ok

    def revoke_all_grants(self, *, actor: str = "user_ui") -> int:
        with self._lock:
            if self._use_db():
                count = self._ops.revoke_all_permission_grants()  # type: ignore[union-attr]
            else:
                now = _utc_now_iso()
                count = 0
                for item in self._mem_grants.values():
                    if not item.get("revoked_at"):
                        item["revoked_at"] = now
                        count += 1
        self._audit.record(
            event_type="permission.grants_revoked_all",
            outcome="revoked",
            actor=actor,
            severity="warning",
            target_summary="grant:*",
            metadata={"revoked_count": count},
        )
        if self._event_bus is not None:
            self._event_bus.publish("security.grant_changed", {"action": "revoked_all", "count": count})
        return count

    def _find_matching_grant(
        self,
        *,
        scope: str,
        target: str,
        agent_id: str,
        required_risk: RiskLevel,
    ) -> dict[str, Any] | None:
        if required_risk == "high":
            return None
        req_rank = _RISK_ORDER[required_risk]
        for grant in self.list_grants(include_inactive=False):
            if grant.get("scope") != scope or grant.get("decision") != "allow":
                continue
            grant_agent = grant.get("agent_id")
            if grant_agent and grant_agent != agent_id:
                continue
            grant_risk = str(grant.get("risk_level") or "low").lower()
            if _RISK_ORDER.get(grant_risk, 0) < req_rank:  # type: ignore[arg-type]
                continue
            pattern = str(grant.get("target_pattern") or "")
            if not pattern:
                continue
            target_cmp = target.lower()
            pattern_cmp = pattern.lower()
            if (
                pattern_cmp == "*"
                or fnmatch.fnmatch(target_cmp, pattern_cmp)
                or (scope == "filesystem" and target_cmp.startswith(pattern_cmp.rstrip("/\\") + "/"))
                or (scope == "filesystem" and target_cmp.startswith(pattern_cmp.rstrip("/\\") + "\\"))
                or target_cmp == pattern_cmp
            ):
                return grant
        return None

    def _consume_grant_use(self, grant_id: str) -> None:
        with self._lock:
            if self._use_db():
                self._ops.increment_grant_use(grant_id)  # type: ignore[union-attr]
            else:
                item = self._mem_grants.get(grant_id)
                if item:
                    item["uses_count"] = int(item.get("uses_count", 0)) + 1

    # --- Rate limiting ---

    def _check_rate_limit(self, key: str, limit_per_min: int) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            bucket = self._rate_windows.setdefault(key, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit_per_min:
                return False
            bucket.append(now)
            return True

    # --- Approvals ---

    def list_approvals(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        now = _utc_now()
        with self._lock:
            if self._use_db():
                return self._ops.list_approvals(status=status, limit=limit)  # type: ignore[union-attr]
            items = list(self._mem_approvals.values())
            for item in items:
                if item["status"] == "pending":
                    exp = _parse_iso(item.get("expires_at"))
                    if exp is not None and exp <= now:
                        item["status"] = "expired"
            if status:
                items = [i for i in items if i["status"] == status.strip().lower()]
            return sorted(items, key=lambda x: str(x.get("created_at") or ""), reverse=True)[:limit]

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            if self._use_db():
                return self._ops.get_approval(approval_id)  # type: ignore[union-attr]
            item = self._mem_approvals.get(approval_id)
            if item and item["status"] == "pending":
                exp = _parse_iso(item.get("expires_at"))
                if exp is not None and exp <= _utc_now():
                    item["status"] = "expired"
            return dict(item) if item else None

    def _create_approval(
        self,
        *,
        req: PermissionRequest,
        spec: OperationSpec,
        effective_risk: RiskLevel,
        operation_key: str,
        reason: str,
    ) -> dict[str, Any]:
        expires_at = (_utc_now() + timedelta(seconds=self._approval_ttl_seconds)).isoformat()
        payload = {
            "id": str(uuid.uuid4()),
            "task_id": req.task_id,
            "agent_id": req.agent_id,
            "scope": spec.scope,
            "tool_name": spec.operation,
            "operation_key": operation_key,
            "risk_level": effective_risk,
            "target_summary": req.target_summary,
            "args_redacted": dict(req.args_redacted),
            "diff_preview": req.diff_preview,
            "reason": reason,
            "tainted": req.tainted,
            "status": "pending",
            "expires_at": expires_at,
            "created_at": _utc_now_iso(),
        }
        with self._lock:
            if self._use_db():
                created = self._ops.insert_approval(payload)  # type: ignore[union-attr]
            else:
                self._mem_approvals[payload["id"]] = dict(payload)
                created = dict(payload)

        if self._event_bus is not None:
            self._event_bus.publish(
                "security.approval_required",
                {
                    "approval_id": created["id"],
                    "scope": spec.scope,
                    "tool_name": spec.operation,
                    "risk_level": effective_risk,
                    "target_summary": created["target_summary"],
                    "tainted": req.tainted,
                    "expires_at": expires_at,
                },
            )
        return created

    def decide_approval(
        self,
        approval_id: str,
        *,
        approve: bool,
        channel: ApprovalChannel = "ui",
        decided_by: str = "user_ui",
        allow_always: bool = False,
        note: str | None = None,
    ) -> dict[str, Any]:
        approval = self.get_approval(approval_id)
        if approval is None:
            raise PermissionError("Richiesta di approvazione non trovata.")
        if approval["status"] != "pending":
            raise PermissionError(f"La richiesta non è più in attesa (stato: {approval['status']}).")

        risk: RiskLevel = str(approval["risk_level"]).lower()  # type: ignore[assignment]

        # Regole ferree per operazioni HIGH:
        if approve and risk == "high":
            if channel != "ui":
                self._audit.record(
                    event_type="permission.violation",
                    outcome="denied",
                    actor=decided_by,
                    severity="critical",
                    target_summary=f"approval:{approval_id}",
                    metadata={"reason": "high_approval_requires_ui_channel", "channel": channel},
                )
                raise PermissionError(
                    "Le operazioni HIGH possono essere approvate esclusivamente tramite interfaccia grafica (mai solo voce o agente)."
                )
            if decided_by != "user_ui":
                self._audit.record(
                    event_type="permission.violation",
                    outcome="denied",
                    actor=decided_by,
                    severity="critical",
                    target_summary=f"approval:{approval_id}",
                    metadata={"reason": "high_approval_requires_human_ui"},
                )
                raise PermissionError("Il modello AI o un agente non può approvare operazioni HIGH.")
            if allow_always:
                self._audit.record(
                    event_type="permission.violation",
                    outcome="denied",
                    actor=decided_by,
                    severity="warning",
                    target_summary=f"approval:{approval_id}",
                    metadata={"reason": "high_allow_always_forbidden"},
                )
                raise PermissionError("Le operazioni HIGH non possono mai essere autorizzate permanentemente.")

        if approve and channel == "agent":
            raise PermissionError("Un agente o modello AI non può approvare le proprie operazioni.")

        status_val = "approved" if approve else "denied"
        decision_val = "allow_once" if approve else "deny"

        with self._lock:
            if self._use_db():
                updated = self._ops.decide_approval(  # type: ignore[union-attr]
                    approval_id,
                    status=status_val,
                    decision=decision_val,
                    decided_by=decided_by,
                    approval_channel=channel,
                    decision_note=note,
                )
            else:
                item = self._mem_approvals.get(approval_id)
                if item and item["status"] == "pending":
                    item.update(
                        {
                            "status": status_val,
                            "decision": decision_val,
                            "decided_at": _utc_now_iso(),
                            "decided_by": decided_by,
                            "approval_channel": channel,
                            "decision_note": note,
                        }
                    )
                    updated = dict(item)
                else:
                    updated = None

        if updated is None:
            raise PermissionError("Impossibile aggiornare la richiesta di approvazione.")

        # Se l'utente ha scelto allow_always su una richiesta NON-HIGH e NON-tainted, crea un grant persistente.
        if approve and allow_always and risk in {"low", "medium"} and not approval.get("tainted"):
            if approval["scope"] not in {"shell", "security"}:
                self.create_grant(
                    scope=approval["scope"],
                    target_pattern=approval["target_summary"],
                    risk_level=risk,
                    agent_id=approval["agent_id"],
                    persistent=(self._autonomy_mode in {"balanced", "autonomous"}),
                    granted_by=decided_by,
                    note=note or f"Grant da approvazione {approval_id}",
                )

        self._audit.record(
            event_type="permission.approved" if approve else "permission.denied",
            outcome=status_val,
            actor=decided_by,
            severity="info" if approve else "warning",
            task_id=updated.get("task_id"),
            target_summary=f"{updated['tool_name']} -> {updated['target_summary']}",
            metadata={
                "approval_id": approval_id,
                "risk_level": risk,
                "channel": channel,
                "tainted": bool(updated.get("tainted")),
            },
        )
        if self._event_bus is not None:
            self._event_bus.publish(
                "security.approval_resolved",
                {
                    "approval_id": approval_id,
                    "status": status_val,
                    "tool_name": updated["tool_name"],
                    "risk_level": risk,
                },
            )
        return updated

    def _consume_matching_approval(self, approval_id: str, operation_key: str) -> tuple[bool, str]:
        approval = self.get_approval(approval_id)
        if approval is None:
            return False, "Approvazione non trovata."
        if approval["status"] != "approved":
            return False, f"Approvazione non valida per l'esecuzione (stato: {approval['status']})."
        if approval.get("approval_channel") != "ui" and approval.get("risk_level") == "high":
            return False, "Le approvazioni HIGH devono provenire dall'interfaccia grafica."
        if approval.get("operation_key") and approval["operation_key"] != operation_key:
            return False, "L'approvazione è vincolata a una diversa operazione o risorsa."
        with self._lock:
            if self._use_db():
                consumed = self._ops.consume_approval(approval_id)  # type: ignore[union-attr]
            else:
                item = self._mem_approvals.get(approval_id)
                if item and item["status"] == "approved" and not item.get("consumed_at"):
                    item["status"] = "consumed"
                    item["consumed_at"] = _utc_now_iso()
                    consumed = True
                else:
                    consumed = False
        if not consumed:
            return False, "Approvazione già utilizzata o scaduta."
        return True, "Approvazione monouso verificata e consumata."

    # --- Core deterministic evaluation ---

    def evaluate(self, req: PermissionRequest) -> PermissionEvaluation:
        """Valuta in modo deterministico un'operazione e registra sempre l'esito in audit."""
        spec = resolve_operation_spec(req.operation)
        warnings: list[str] = []

        # Se il chiamante/AI dichiara un rischio inferiore a quello reale del backend, ignoriamo e logghiamo.
        if req.claimed_risk:
            claimed = req.claimed_risk.strip().lower()
            if claimed in _RISK_ORDER and _RISK_ORDER[claimed] < _RISK_ORDER[spec.risk_level]:  # type: ignore[index]
                warnings.append(
                    f"Rischio dichiarato ('{claimed}') ignorato: il backend applica '{spec.risk_level}'."
                )
                self._audit.record(
                    event_type="permission.violation",
                    outcome="risk_downgrade_ignored",
                    actor=req.actor,
                    severity="warning",
                    task_id=req.task_id,
                    target_summary=f"{spec.operation} -> {req.target_summary}",
                    metadata={"claimed_risk": claimed, "backend_risk": spec.risk_level},
                )

        # Validazione anti-injection (taint tracking).
        clean_taint_sources = tuple(
            s.strip().lower() for s in req.taint_sources if s.strip().lower() in _VALID_TAINT_SOURCES
        )
        is_tainted = bool(req.tainted or clean_taint_sources)
        base_risk: RiskLevel = spec.risk_level
        effective_risk: RiskLevel = escalate_risk(base_risk, 1) if is_tainted else base_risk
        escalated = effective_risk != base_risk

        # Un contesto taint non può mai toccare policy, grant o sicurezza.
        if is_tainted and spec.scope == "security":
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=req.actor,
                severity="critical",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {req.target_summary}",
                metadata={"reason": "tainted_security_mutation_blocked", "taint_sources": list(clean_taint_sources)},
            )
            return PermissionEvaluation(
                allowed=False,
                decision="deny",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk="high",
                escalated_by_taint=escalated,
                reason="Operazione di sicurezza bloccata perché influenzata da dati esterni non attendibili.",
                violation_code="tainted_security_blocked",
                warnings=tuple(warnings),
            )

        # Verifica Path Guard se è presente un percorso o se lo scope è filesystem.
        canonical_path: str | None = None
        if spec.scope == "filesystem" or req.target_path is not None:
            path_to_check = req.target_path if req.target_path is not None else req.target_summary
            pg_result = self._path_guard.validate(
                path_to_check,
                mode=spec.path_mode or "read",
            )
            canonical_path = pg_result.canonical_path
            if not pg_result.allowed:
                self._audit.record(
                    event_type="permission.violation",
                    outcome="denied",
                    actor=req.actor,
                    severity="warning",
                    task_id=req.task_id,
                    target_summary=f"{spec.operation} -> {path_to_check}",
                    metadata={
                        "violation_code": pg_result.violation_code,
                        "reason": pg_result.reason,
                        "risk_level": effective_risk,
                    },
                )
                return PermissionEvaluation(
                    allowed=False,
                    decision="deny",
                    operation=spec.operation,
                    scope=spec.scope,
                    base_risk=base_risk,
                    effective_risk=effective_risk,
                    escalated_by_taint=escalated,
                    reason=f"Path Guard: {pg_result.reason}",
                    canonical_path=canonical_path,
                    violation_code=pg_result.violation_code,
                    warnings=tuple(warnings),
                )

        operation_key = compute_operation_key(
            operation=spec.operation,
            target_summary=req.target_summary,
            agent_id=req.agent_id,
            canonical_path=canonical_path,
        )

        # Internet disabilitato per default.
        if spec.requires_internet and not self._internet_enabled:
            self._audit.record(
                event_type="permission.evaluated",
                outcome="denied",
                actor=req.actor,
                severity="info",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {req.target_summary}",
                metadata={"reason": "internet_disabled_by_default", "risk_level": effective_risk},
            )
            return PermissionEvaluation(
                allowed=False,
                decision="deny",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason="Accesso a Internet disabilitato nelle impostazioni locali.",
                violation_code="internet_disabled",
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        policy = self.get_policy(spec.scope, req.agent_id)
        policy_id = policy["id"] if policy else None
        policy_decision: PolicyDecision = (
            policy["decision"] if policy and policy.get("decision") in _VALID_DECISIONS else "ask"
        )
        rate_limit = int(policy.get("rate_limit_per_min", 60)) if policy else 60

        if policy_decision == "deny":
            self._audit.record(
                event_type="permission.evaluated",
                outcome="denied",
                actor=req.actor,
                severity="warning",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {req.target_summary}",
                metadata={"policy_id": policy_id, "reason": "policy_deny", "risk_level": effective_risk},
            )
            return PermissionEvaluation(
                allowed=False,
                decision="deny",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=f"Operazione bloccata dalla policy dello scope '{spec.scope}'.",
                policy_id=policy_id,
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        if not self._check_rate_limit(f"{spec.scope}:{req.agent_id}", rate_limit):
            self._audit.record(
                event_type="permission.violation",
                outcome="rate_limited",
                actor=req.actor,
                severity="warning",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {req.target_summary}",
                metadata={"limit_per_min": rate_limit},
            )
            return PermissionEvaluation(
                allowed=False,
                decision="deny",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=f"Limite di frequenza superato per lo scope '{spec.scope}' ({rate_limit}/min).",
                policy_id=policy_id,
                violation_code="rate_limit_exceeded",
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        # Verifica eventuale approvazione monouso già concessa dall'utente via UI.
        if req.approval_id:
            ok, msg = self._consume_matching_approval(req.approval_id, operation_key)
            if ok:
                self._audit.record(
                    event_type="permission.execution",
                    outcome="allowed_by_approval",
                    actor=req.actor,
                    severity="info",
                    task_id=req.task_id,
                    target_summary=f"{spec.operation} -> {req.target_summary}",
                    metadata={"approval_id": req.approval_id, "risk_level": effective_risk},
                )
                return PermissionEvaluation(
                    allowed=True,
                    decision="allow",
                    operation=spec.operation,
                    scope=spec.scope,
                    base_risk=base_risk,
                    effective_risk=effective_risk,
                    escalated_by_taint=escalated,
                    reason=msg,
                    policy_id=policy_id,
                    approval_id=req.approval_id,
                    canonical_path=canonical_path,
                    operation_key=operation_key,
                    warnings=tuple(warnings),
                )
            warnings.append(msg)

        # HIGH richiede SEMPRE conferma esplicita UI per la singola operazione.
        if effective_risk == "high":
            reason_text = req.reason or (
                f"Operazione HIGH ({spec.description}). Richiede conferma esplicita tramite interfaccia grafica."
            )
            if escalated:
                reason_text += " [Rischio elevato per presenza di dati esterni non attendibili.]"
            approval_id: str | None = None
            if req.create_approval_if_needed:
                created = self._create_approval(
                    req=req,
                    spec=spec,
                    effective_risk=effective_risk,
                    operation_key=operation_key,
                    reason=reason_text,
                )
                approval_id = created["id"]
            self._audit.record(
                event_type="permission.evaluated",
                outcome="approval_required",
                actor=req.actor,
                severity="warning",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {canonical_path or req.target_summary}",
                metadata={
                    "policy_id": policy_id,
                    "approval_id": approval_id,
                    "base_risk": base_risk,
                    "effective_risk": effective_risk,
                    "escalated_by_taint": escalated,
                },
            )
            return PermissionEvaluation(
                allowed=False,
                decision="ask",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=reason_text,
                policy_id=policy_id,
                approval_id=approval_id,
                requires_ui_confirmation=True,
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        # LOW / MEDIUM: controlla grant esplicito valido prima di ricorrere alla policy base.
        target_for_grant = canonical_path or req.target_summary
        matching_grant = self._find_matching_grant(
            scope=spec.scope,
            target=target_for_grant,
            agent_id=req.agent_id,
            required_risk=effective_risk,
        )
        if matching_grant is not None:
            self._consume_grant_use(matching_grant["id"])
            self._audit.record(
                event_type="permission.evaluated",
                outcome="allowed_by_grant",
                actor=req.actor,
                severity="info",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {target_for_grant}",
                metadata={"grant_id": matching_grant["id"], "risk_level": effective_risk},
            )
            return PermissionEvaluation(
                allowed=True,
                decision="allow",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=f"Autorizzato tramite grant attivo ({matching_grant['target_pattern']}).",
                policy_id=policy_id,
                grant_id=matching_grant["id"],
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        # LOW può essere autorizzato automaticamente se policy == allow e non è escalato da taint.
        if effective_risk == "low" and policy_decision == "allow":
            self._audit.record(
                event_type="permission.evaluated",
                outcome="allowed_by_policy",
                actor=req.actor,
                severity="info",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {target_for_grant}",
                metadata={"policy_id": policy_id, "risk_level": effective_risk},
            )
            return PermissionEvaluation(
                allowed=True,
                decision="allow",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=f"Autorizzato automaticamente dalla policy LOW ({spec.scope}).",
                policy_id=policy_id,
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        # Esecuzione diretta per richieste umane esplicite e non-tainted in chat/voce (v0.4.3).
        # Mantiene invariati DEFAULT_POLICIES per gli agenti autonomi, il blocco policy=deny,
        # la taint escalation e la conferma GUI obbligatoria per ogni operazione HIGH.
        if (
            req.actor == "user_chat_direct"
            and not is_tainted
            and not clean_taint_sources
            and effective_risk in {"low", "medium"}
            and spec.operation in DIRECT_USER_CHAT_ALLOWLIST
            and policy_decision != "deny"
        ):
            self._audit.record(
                event_type="permission.evaluated",
                outcome="allowed_direct_user_chat",
                actor=req.actor,
                severity="info",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {target_for_grant}",
                metadata={
                    "policy_id": policy_id,
                    "base_risk": base_risk,
                    "effective_risk": effective_risk,
                },
            )
            return PermissionEvaluation(
                allowed=True,
                decision="allow",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=f"Esecuzione diretta autorizzata per richiesta esplicita utente ({spec.operation}).",
                policy_id=policy_id,
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        # MEDIUM senza grant o LOW con policy ask -> richiede conferma.
        if effective_risk == "medium" and policy_decision == "allow" and not bool(policy.get("requires_confirmation", False) if policy else True) and not is_tainted:
            self._audit.record(
                event_type="permission.evaluated",
                outcome="allowed_by_policy",
                actor=req.actor,
                severity="info",
                task_id=req.task_id,
                target_summary=f"{spec.operation} -> {target_for_grant}",
                metadata={"policy_id": policy_id, "risk_level": effective_risk},
            )
            return PermissionEvaluation(
                allowed=True,
                decision="allow",
                operation=spec.operation,
                scope=spec.scope,
                base_risk=base_risk,
                effective_risk=effective_risk,
                escalated_by_taint=escalated,
                reason=f"Autorizzato dalla policy MEDIUM ({spec.scope}).",
                policy_id=policy_id,
                canonical_path=canonical_path,
                operation_key=operation_key,
                warnings=tuple(warnings),
            )

        reason_text = req.reason or (
            f"Operazione {effective_risk.upper()} ({spec.description}): richiede conferma o grant valido."
        )
        if escalated:
            reason_text += " [Rischio elevato per presenza di dati esterni non attendibili.]"
        approval_id = None
        if req.create_approval_if_needed and self._default_confirmations:
            created = self._create_approval(
                req=req,
                spec=spec,
                effective_risk=effective_risk,
                operation_key=operation_key,
                reason=reason_text,
            )
            approval_id = created["id"]

        self._audit.record(
            event_type="permission.evaluated",
            outcome="approval_required",
            actor=req.actor,
            severity="info",
            task_id=req.task_id,
            target_summary=f"{spec.operation} -> {target_for_grant}",
            metadata={
                "policy_id": policy_id,
                "approval_id": approval_id,
                "base_risk": base_risk,
                "effective_risk": effective_risk,
                "escalated_by_taint": escalated,
            },
        )
        return PermissionEvaluation(
            allowed=False,
            decision="ask",
            operation=spec.operation,
            scope=spec.scope,
            base_risk=base_risk,
            effective_risk=effective_risk,
            escalated_by_taint=escalated,
            reason=reason_text,
            policy_id=policy_id,
            approval_id=approval_id,
            requires_ui_confirmation=True,
            canonical_path=canonical_path,
            operation_key=operation_key,
            warnings=tuple(warnings),
        )

    def status_snapshot(self) -> dict[str, Any]:
        policies = self.list_policies()
        active_grants = self.list_grants(include_inactive=False)
        pending_approvals = self.list_approvals(status="pending")
        return {
            "internet_enabled": self._internet_enabled,
            "approval_ttl_seconds": self._approval_ttl_seconds,
            "default_confirmations": self._default_confirmations,
            "autonomy_mode": self._autonomy_mode,
            "allowed_roots": self._path_guard.allowed_roots,
            "denied_paths": self._path_guard.denied_paths,
            "policy_count": len(policies),
            "active_grant_count": len(active_grants),
            "pending_approval_count": len(pending_approvals),
            "operations": [
                {
                    "operation": spec.operation,
                    "scope": spec.scope,
                    "risk_level": spec.risk_level,
                    "description": spec.description,
                    "requires_internet": spec.requires_internet,
                }
                for spec in OPERATION_RISK_REGISTRY.values()
            ],
        }
