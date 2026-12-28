"""Test di generalizzazione, ragionamento adattivo, permessi persistenti e persistenza impostazioni (JARVIS v0.4.5).

Usa formulazioni inedite, colloquiali, indirette e riferimenti contestuali assenti dalle regex statiche
per verificare la capacità di ragionamento semantico, recupero errori e integrità di sicurezza/persistenza.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Stub condizionali solo per ambienti Linux minimali senza fastapi/starlette installati.
if "fastapi" not in sys.modules:
    fa = types.ModuleType("fastapi")
    fa.status = types.SimpleNamespace(
        HTTP_400_BAD_REQUEST=400,
        HTTP_404_NOT_FOUND=404,
        HTTP_409_CONFLICT=409,
        HTTP_413_REQUEST_ENTITY_TOO_LARGE=413,
        HTTP_422_UNPROCESSABLE_ENTITY=422,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
        HTTP_501_NOT_IMPLEMENTED=501,
        HTTP_502_BAD_GATEWAY=502,
        HTTP_503_SERVICE_UNAVAILABLE=503,
        HTTP_504_GATEWAY_TIMEOUT=504,
    )
    sys.modules["fastapi"] = fa


from app.security.path_guard import PathGuard
from app.security.permissions import (
    PermissionError as JarvisPermissionError,
    PermissionManager,
    PermissionRequest,
)
from app.services.chat_actions import ChatActionBridge
from app.services.universal_computer import (
    PlannedAction,
    ReasoningContext,
    UniversalComputerPlanner,
    should_consult_planner,
)
from app.settings_store import AppSettingsStore


class _FakeAudit:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, **kw) -> None:
        self.events.append(kw)


class _FakeOps:
    enabled = False


class _FakeRegistry:
    def __init__(self, items: list[dict]) -> None:
        self._items = items
        self._by_name = {item["name"]: item for item in items}

    def list_catalog(self) -> list[dict]:
        return list(self._items)

    def get(self, name: str):
        return self._by_name.get(name)


class _FakeResult:
    def __init__(
        self,
        *,
        ok: bool,
        status: str,
        summary: str = "",
        error: str = "",
        data: object = None,
        approval_id: str | None = None,
        tainted: bool = False,
        taint_sources: tuple[str, ...] = (),
    ) -> None:
        self.ok = ok
        self.status = status
        self.summary = summary
        self.error = error
        self.data = data
        self.approval_id = approval_id
        self.tainted = tainted
        self.taint_sources = taint_sources


class _ScriptedProvider:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    async def generate(self, req):
        user_msg = req.messages[-1].content if req.messages else ""
        self.prompts.append(user_msg)
        text = self._responses.pop(0) if self._responses else "[]"
        return types.SimpleNamespace(text=text)


class _FakeToolEngine:
    def __init__(self, registry: _FakeRegistry, handler) -> None:
        self.registry = registry
        self._handler = handler
        self.calls: list[tuple[str, dict, str]] = []

    async def invoke(self, tool_name: str, args: dict, *, actor: str = "chat", **kw):
        self.calls.append((tool_name, dict(args), actor))
        return self._handler(tool_name, args, actor)


class _FakeKS:
    def __init__(self, active: bool = False) -> None:
        self.is_active = active


def _build_catalog() -> _FakeRegistry:
    return _FakeRegistry(
        [
            {"name": "os.open_app", "description": "Apre o porta in primo piano un'applicazione.", "risk_level": "medium", "parameters_schema": {"properties": {"app": {"type": "string"}}}},
            {"name": "os.media_control", "description": "Controllo audio/volume/media.", "risk_level": "low", "parameters_schema": {"properties": {"action": {"type": "string"}, "level": {"type": "integer"}}}},
            {"name": "os.list_windows", "description": "Elenca finestre aperte.", "risk_level": "low", "parameters_schema": {"properties": {"limit": {"type": "integer"}}}},
            {"name": "os.list_apps", "description": "Elenca app installate.", "risk_level": "low", "parameters_schema": {"properties": {"limit": {"type": "integer"}}}},
            {"name": "os.screen_read", "description": "Legge finestra attiva e OCR.", "risk_level": "low", "parameters_schema": {"properties": {"include_ocr": {"type": "boolean"}}}},
            {"name": "os.close_app", "description": "Chiude un'app.", "risk_level": "high", "parameters_schema": {"properties": {"app": {"type": "string"}}}},
            {"name": "fs.search", "description": "Cerca file.", "risk_level": "low", "parameters_schema": {"properties": {"path": {"type": "string"}, "query": {"type": "string"}}}},
            {"name": "system.read", "description": "Telemetria hardware.", "risk_level": "low", "parameters_schema": {"properties": {}}},
        ]
    )


class TestV045ReasoningAndPersistence(unittest.TestCase):
    def test_planner_gating_handles_novel_indirect_and_contextual_phrases(self) -> None:
        # Saluti banali saltati per latenza
        self.assertFalse(should_consult_planner("ciao"))
        self.assertFalse(should_consult_planner("Grazie mille!"))
        self.assertFalse(should_consult_planner("ok"))

        # Domanda puramente teorica senza contesto
        self.assertFalse(should_consult_planner("Spiegami la relatività generale"))

        # Richieste colloquiali/indirette/pronominali senza keyword statiche
        self.assertTrue(should_consult_planner("Mi serve un po' di silenzio in stanza"))
        self.assertTrue(should_consult_planner("Mostrami cosa stavo guardando"))
        self.assertTrue(should_consult_planner("Aprilo di nuovo", history=[{"role": "user", "content": "Parlavamo di Blender"}]))
        self.assertTrue(should_consult_planner("Controlla se il sistema è sotto sforzo"))

    def test_semantic_planning_receives_context_memory_and_filters_hallucinations(self) -> None:
        registry = _build_catalog()
        provider = _ScriptedProvider(
            [
                json.dumps(
                    [
                        {"tool": "invented.magic", "args": {}, "reason": "allucinazione"},
                        {"tool": "os.open_app", "args": {"app": "Blender"}, "reason": "Riferimento dal turno precedente"},
                    ]
                )
            ]
        )
        planner = UniversalComputerPlanner()
        ctx = ReasoningContext(
            history=[{"role": "user", "content": "Devo sistemare il render su Blender"}],
            memory_summary="L'utente lavora spesso su progetti 3D.",
            allowed_roots=["C:\\Progetti"],
        )
        actions = asyncio.run(planner.plan_goal("Tiralo su davanti", registry=registry, provider=provider, context=ctx))
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].tool, "os.open_app")
        self.assertEqual(actions[0].args, {"app": "Blender"})
        self.assertIn("Blender", provider.prompts[0])
        self.assertIn("progetti 3D", provider.prompts[0])
        self.assertIn("C:\\Progetti", provider.prompts[0])

    def test_novel_colloquial_goal_executes_without_regex_match(self) -> None:
        registry = _build_catalog()
        provider = _ScriptedProvider(
            [json.dumps([{"tool": "os.media_control", "args": {"action": "mute"}, "reason": "Ridurre il rumore"}])]
        )
        engine = _FakeToolEngine(
            registry,
            lambda tool, args, actor: _FakeResult(ok=True, status="ok", summary="Audio silenziato", data={"muted": True}),
        )
        bridge = ChatActionBridge(tool_engine=engine, tool_registry=registry, model_provider=provider)
        ctx = asyncio.run(bridge.run_for_message("Ho una telefonata, zittisci tutto per favore", conversation_id="conv-v45"))
        self.assertEqual(ctx.overall_status, "succeeded")
        self.assertEqual(ctx.executed_tools, ["os.media_control"])
        self.assertIn("Esito complessivo verificato: succeeded.", ctx.format_for_prompt())

    def test_adaptive_recovery_adapts_after_not_found_and_reports_partial(self) -> None:
        registry = _build_catalog()
        provider = _ScriptedProvider(
            [
                # Tentativo 2 dopo fallimento os.open_app('VS Code') -> sceglie nome reale dai suggestions
                json.dumps([{"tool": "os.open_app", "args": {"app": "Visual Studio Code"}, "reason": "Usato nome esatto dai suggerimenti"}])
            ]
        )

        def handler(tool, args, actor):
            if tool == "os.open_app" and args.get("app") == "VS Code":
                return _FakeResult(
                    ok=False,
                    status="failed",
                    error="App non trovata",
                    data={"suggestions": [{"name": "Visual Studio Code"}]},
                )
            if tool == "os.open_app" and args.get("app") == "Visual Studio Code":
                return _FakeResult(ok=True, status="ok", summary="Visual Studio Code avviato (PID 4242)")
            return _FakeResult(ok=False, status="failed", error="non gestito")

        engine = _FakeToolEngine(registry, handler)
        bridge = ChatActionBridge(tool_engine=engine, tool_registry=registry, model_provider=provider)
        ctx = asyncio.run(bridge.run_for_message("Apri VS Code", conversation_id="conv-adapt"))

        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(engine.calls[1][1]["app"], "Visual Studio Code")
        self.assertEqual(ctx.outcomes[-1].status, "succeeded")
        self.assertEqual(ctx.outcomes[-1].adapted_from, "os.open_app")
        self.assertEqual(ctx.overall_status, "partial")  # 1 fallimento + 1 recupero riuscito
        self.assertIn("Recupero adattivo riuscito", ctx.format_for_prompt())

    def test_no_adaptive_retry_on_awaiting_approval_or_kill_switch(self) -> None:
        registry = _build_catalog()
        provider = _ScriptedProvider([json.dumps([{"tool": "os.close_app", "args": {"app": "Notepad"}}])])
        engine = _FakeToolEngine(
            registry,
            lambda tool, args, actor: _FakeResult(ok=False, status="awaiting_approval", approval_id="ap-99"),
        )
        bridge = ChatActionBridge(tool_engine=engine, tool_registry=registry, model_provider=provider)
        ctx = asyncio.run(bridge.run_for_message("chiudi Notepad", conversation_id="conv-safe"))
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(len(provider.prompts), 0)

        # Kill Switch blocca tutto
        ks_bridge = ChatActionBridge(tool_engine=engine, tool_registry=registry, model_provider=provider, kill_switch=_FakeKS(True))
        ks_ctx = asyncio.run(ks_bridge.run_for_message("Ho una telefonata, zittisci tutto", conversation_id="conv-ks"))
        self.assertEqual(ks_ctx.executed_tools, [])
        self.assertTrue(any("Kill Switch" in b for b in ks_ctx.blocks))

    def test_persistent_grants_and_direct_readonly_allowlist_preserve_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "note.txt").write_text("ciao", encoding="utf-8")
            pg = PathGuard(allowed_roots=[str(root)], denied_paths=[])
            pm = PermissionManager(
                ops_store=_FakeOps(),
                audit=_FakeAudit(),
                path_guard=pg,
                autonomy_mode="balanced",
            )

            # 1) Grant MEDIUM persistente -> expires_at None
            g = pm.create_grant(scope="os", target_pattern="Spotify", risk_level="medium", persistent=True, granted_by="user_ui")
            self.assertIsNone(g["expires_at"])

            # 2) Invariante: HIGH / shell / security / tainted / agent non possono creare grant persistenti
            with self.assertRaises(JarvisPermissionError):
                pm.create_grant(scope="os", target_pattern="Notepad", risk_level="high", persistent=True, granted_by="user_ui")
            with self.assertRaises(JarvisPermissionError):
                pm.create_grant(scope="shell", target_pattern="*", risk_level="medium", persistent=True, granted_by="user_ui")
            with self.assertRaises(JarvisPermissionError):
                pm.create_grant(scope="os", target_pattern="Chrome", risk_level="medium", persistent=True, granted_by="agent")
            with self.assertRaises(JarvisPermissionError):
                pm.create_grant(scope="os", target_pattern="Chrome", risk_level="medium", persistent=True, granted_by="user_ui", tainted=True)

            # 3) allow_always su approval MEDIUM non-tainted -> crea grant persistente in balanced/autonomous
            ev_ask = pm.evaluate(PermissionRequest(operation="os.open_app", target_summary="Obsidian", actor="agent"))
            self.assertFalse(ev_ask.allowed)
            self.assertIsNotNone(ev_ask.approval_id)
            pm.decide_approval(ev_ask.approval_id, approve=True, channel="ui", decided_by="user_ui", allow_always=True)
            grants = pm.list_grants()
            obs = [gr for gr in grants if gr["target_pattern"] == "Obsidian"]
            self.assertEqual(len(obs), 1)
            self.assertIsNone(obs[0]["expires_at"])

            # 4) DIRECT_USER_CHAT_ALLOWLIST include letture filesystem sicure dentro PathGuard, ma NON fuori o tainted
            ev_read = pm.evaluate(
                PermissionRequest(operation="fs.read", target_summary=str(root / "note.txt"), target_path=str(root / "note.txt"), actor="user_chat_direct")
            )
            self.assertTrue(ev_read.allowed)

            ev_outside = pm.evaluate(
                PermissionRequest(operation="fs.read", target_summary="/etc/passwd", target_path="/etc/passwd", actor="user_chat_direct")
            )
            self.assertFalse(ev_outside.allowed)

            ev_tainted = pm.evaluate(
                PermissionRequest(operation="fs.read", target_summary=str(root / "note.txt"), target_path=str(root / "note.txt"), actor="user_chat_direct", tainted=True, taint_sources=("web",))
            )
            self.assertFalse(ev_tainted.allowed)

    def test_persistent_settings_and_voice_preferences_survive_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings" / "app_settings.json"
            s1 = AppSettingsStore(settings_path)
            saved = s1.save(
                {
                    "voice": True,
                    "microphone": True,
                    "voice_mode": "wake_word",
                    "tts_voice": "it_IT-riccardo-x_low",
                    "microphone_device_id": "usb-mic-123",
                    "wake_word_threshold": 0.42,
                    "follow_up_window_s": 30.0,
                    "autonomy_mode": "autonomous",
                }
            )
            self.assertEqual(saved["wake_word_threshold"], 0.42)
            self.assertEqual(saved["follow_up_window_s"], 30.0)
            self.assertEqual(saved["autonomy_mode"], "autonomous")

            # Nuovo oggetto = simulazione riavvio completo
            s2 = AppSettingsStore(settings_path)
            reloaded = s2.load()
            self.assertTrue(reloaded["voice"])
            self.assertEqual(reloaded["voice_mode"], "wake_word")
            self.assertEqual(reloaded["tts_voice"], "it_IT-riccardo-x_low")
            self.assertEqual(reloaded["microphone_device_id"], "usb-mic-123")
            self.assertEqual(reloaded["wake_word_threshold"], 0.42)
            self.assertEqual(reloaded["follow_up_window_s"], 30.0)
            self.assertEqual(reloaded["autonomy_mode"], "autonomous")

            # Aggiornamento parziale e valori fuori range non devono cancellare preferenze salvate
            updated = s2.save({"theme": "light", "wake_word_threshold": 9.9, "autonomy_mode": "invalid"})
            self.assertEqual(updated["theme"], "light")
            self.assertEqual(updated["microphone_device_id"], "usb-mic-123")
            self.assertEqual(updated["tts_voice"], "it_IT-riccardo-x_low")
            self.assertEqual(updated["wake_word_threshold"], 0.95)
            self.assertEqual(updated["autonomy_mode"], "autonomous")


if __name__ == "__main__":
    unittest.main()
