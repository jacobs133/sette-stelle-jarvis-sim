"""Test mirati per i fix critici Wake Word, PC Automation e ChatActionBridge (JARVIS v0.4.x)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _load_module(name: str, rel_path: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, BACKEND_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _ensure_stub_permissions() -> None:
    if "app.security.permissions" in sys.modules:
        return
    pkg = types.ModuleType("app.security")
    pkg.__path__ = [str(BACKEND_ROOT / "app" / "security")]
    sys.modules.setdefault("app.security", pkg)
    mod = types.ModuleType("app.security.permissions")

    class PermissionRequest:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class PermissionManager:
        pass

    mod.PermissionRequest = PermissionRequest
    mod.PermissionManager = PermissionManager
    sys.modules["app.security.permissions"] = mod


def _ensure_stub_lifecycle() -> None:
    if "app.tools.lifecycle" in sys.modules:
        return
    mod = types.ModuleType("app.tools.lifecycle")

    class KillSwitchController:
        is_active = False

        def register_subprocess(self, proc):
            pass

    mod.KillSwitchController = KillSwitchController
    sys.modules["app.tools.lifecycle"] = mod


def _ensure_stub_voice_base() -> None:
    if "app.voice.base" in sys.modules:
        return
    pkg = types.ModuleType("app.voice")
    pkg.__path__ = [str(BACKEND_ROOT / "app" / "voice")]
    sys.modules.setdefault("app.voice", pkg)
    mod = types.ModuleType("app.voice.base")

    class VoiceError(Exception):
        pass

    mod.VoiceError = VoiceError
    sys.modules["app.voice.base"] = mod


_ensure_stub_permissions()
_ensure_stub_lifecycle()
_ensure_stub_voice_base()

app_launcher_mod = _load_module("app.tools.app_launcher", "app/tools/app_launcher.py")
chat_actions_mod = _load_module("app.services.chat_actions", "app/services/chat_actions.py")
wakeword_mod = _load_module("app.voice.providers.wakeword", "app/voice/providers/wakeword.py")


class _FakeToolResult:
    def __init__(self, *, ok=True, status="succeeded", summary="ok", data=None, error=None, approval_id=None):
        self.ok = ok
        self.status = status
        self.summary = summary
        self.data = data or {}
        self.error = error
        self.approval_id = approval_id


class _FakeToolEngine:
    def __init__(self, high_tools=("os.close_app",)):
        self.calls: list[tuple[str, dict]] = []
        self._high_tools = set(high_tools)

    async def invoke(self, name: str, args: dict, **kwargs):
        self.calls.append((name, dict(args)))
        if name in self._high_tools:
            return _FakeToolResult(
                ok=False,
                status="awaiting_approval",
                summary="Richiesta approvazione GUI",
                approval_id="appr-1234",
            )
        return _FakeToolResult(ok=True, status="succeeded", summary=f"eseguito {name}", data={"args": args})


class _FakePathGuard:
    def __init__(self, roots: list[str]):
        self.allowed_roots = list(roots)


class _FakePM:
    def __init__(self, roots: list[str]):
        self.path_guard = _FakePathGuard(roots)


class TestCriticalFixes(unittest.TestCase):
    def test_app_launcher_normalization_and_safe_uris(self) -> None:
        self.assertEqual(app_launcher_mod.normalize_app_name("Google Chrome"), "chrome")
        self.assertEqual(app_launcher_mod.normalize_app_name("le impostazioni di Windows"), "settings")
        self.assertEqual(app_launcher_mod.normalize_app_name("Blocco note"), "notepad")
        self.assertEqual(app_launcher_mod.normalize_app_name("Esplora file"), "explorer")
        self.assertEqual(app_launcher_mod.normalize_app_name("Discord"), "discord")
        self.assertTrue(app_launcher_mod._SAFE_URI_RE.match("ms-settings:"))
        self.assertTrue(app_launcher_mod._SAFE_URI_RE.match("shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"))
        self.assertIsNone(app_launcher_mod._SAFE_URI_RE.match("powershell://evil;whoami"))

        launcher = app_launcher_mod.WindowsAppLauncher()
        res = launcher.launch("ApplicazioneInesistenteXYZ999")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "app_not_found")

    def test_wakeword_honest_diagnostics_and_custom_model_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            models_dir = Path(tmp)
            engine = wakeword_mod.LocalWakeWordEngine(models_dir=models_dir)
            st = engine.status()
            self.assertFalse(st["available"])
            self.assertFalse(st["model_loaded"])
            self.assertIsNone(st["model_path"])
            self.assertEqual(st["display_keyword"], "Jarvis")
            self.assertEqual(st["sample_rate"], 16000)

            # Crea prima hey_jarvis.onnx poi jarvis.onnx: deve dare priorità al modello custom jarvis.onnx
            hey = models_dir / "hey_jarvis.onnx"
            hey.write_bytes(b"fake-onnx")
            self.assertEqual(engine.find_local_model(), hey)
            self.assertFalse(engine.status()["custom_model_active"])

            custom = models_dir / "jarvis.onnx"
            custom.write_bytes(b"fake-custom-onnx")
            self.assertEqual(engine.find_local_model(), custom)
            self.assertTrue(engine.status()["custom_model_active"])

    def test_chat_actions_dynamic_pc_intents_and_high_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeToolEngine()
            pm = _FakePM([tmp])
            bridge = chat_actions_mod.ChatActionBridge(tool_engine=engine, permission_manager=pm)

            # Apertura app dinamica
            ctx = asyncio.run(bridge.run_for_message("Jarvis, apri Chrome", conversation_id="conv-1"))
            self.assertIn("os.open_app", ctx.executed_tools)
            self.assertEqual(engine.calls[-1], ("os.open_app", {"app": "Chrome"}))

            # Chiusura app -> SEMPRE HIGH awaiting_approval
            ctx = asyncio.run(bridge.run_for_message("chiudi Discord", conversation_id="conv-1"))
            self.assertIn("os.close_app", ctx.executed_tools)
            self.assertTrue(any("HIGH" in b and "appr-1234" in b for b in ctx.blocks))

            # Finestre aperte e app installate (read-only LOW)
            ctx = asyncio.run(bridge.run_for_message("quali applicazioni sono aperte?", conversation_id="conv-1"))
            self.assertIn("os.list_windows", ctx.executed_tools)

            ctx = asyncio.run(bridge.run_for_message("quali app sono installate?", conversation_id="conv-1"))
            self.assertIn("os.list_apps", ctx.executed_tools)

            # Creazione cartella e ricerca file dentro PathGuard
            ctx = asyncio.run(bridge.run_for_message("crea una cartella chiamata TestJarvis", conversation_id="conv-1"))
            self.assertIn("fs.mkdir", ctx.executed_tools)
            self.assertTrue(engine.calls[-1][1]["path"].endswith("TestJarvis"))

            ctx = asyncio.run(bridge.run_for_message("cerca il file appunti.txt", conversation_id="conv-1"))
            self.assertIn("fs.search", ctx.executed_tools)
            self.assertEqual(engine.calls[-1][1]["query"], "appunti.txt")

    def test_chat_actions_does_not_treat_file_open_as_app(self) -> None:
        self.assertIsNone(chat_actions_mod._extract_open_app("apri il file C:\\test\\note.txt"))
        self.assertIsNone(chat_actions_mod._extract_open_app("apri il progetto JARVIS"))
        self.assertIsNone(chat_actions_mod._extract_close_app("chiudi la chat"))
        self.assertEqual(chat_actions_mod._extract_open_app("avvia Steam"), "Steam")
        self.assertEqual(chat_actions_mod._extract_open_app("apri le impostazioni di Windows"), "impostazioni di Windows")


if __name__ == "__main__":
    unittest.main()
