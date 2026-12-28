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

    def test_wakeword_guards_missing_backbone_and_forwards_kwargs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            models_dir = Path(tmp)
            (models_dir / "hey_jarvis_v0.1.onnx").write_bytes(b"jarvis-onnx")

            calls: list[dict] = []

            class FakeModel:
                def __init__(self, wakeword_models=None, inference_framework="onnx", **kwargs):
                    calls.append(
                        {
                            "wakeword_models": wakeword_models,
                            "inference_framework": inference_framework,
                            **kwargs,
                        }
                    )
                    self.models = {"hey_jarvis": object()}

            fake_oww = types.ModuleType("openwakeword")
            fake_oww.__file__ = str(models_dir / "__init__.py")
            fake_oww_model = types.ModuleType("openwakeword.model")
            fake_oww_model.Model = FakeModel
            fake_oww.model = fake_oww_model

            orig_oww = sys.modules.get("openwakeword")
            orig_oww_model = sys.modules.get("openwakeword.model")
            orig_find_spec = wakeword_mod.importlib.util.find_spec
            sys.modules["openwakeword"] = fake_oww
            sys.modules["openwakeword.model"] = fake_oww_model
            wakeword_mod.importlib.util.find_spec = (
                lambda name, package=None: types.SimpleNamespace(origin=fake_oww.__file__)
                if name == "openwakeword"
                else orig_find_spec(name, package)
            )
            try:
                engine = wakeword_mod.LocalWakeWordEngine(models_dir=models_dir)
                # 1) Senza backbone ONNX: non deve chiamare Model(...) né cercare in _internal\openwakeword\...
                ok, err = engine._ensure_loaded()
                self.assertFalse(ok)
                self.assertIn("melspectrogram.onnx", err)
                self.assertIn("embedding_model.onnx", err)
                self.assertEqual(calls, [])

                # 2) Con backbone presenti in voice_models/wakeword: deve passare entrambi via **kwargs
                melspec = models_dir / "melspectrogram.onnx"
                embedding = models_dir / "embedding_model.onnx"
                melspec.write_bytes(b"mel")
                embedding.write_bytes(b"emb")

                ok, err = engine._ensure_loaded()
                self.assertTrue(ok, msg=err)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["melspec_model_path"], str(melspec))
                self.assertEqual(calls[0]["embedding_model_path"], str(embedding))
                self.assertEqual(calls[0]["inference_framework"], "onnx")
                self.assertEqual(calls[0]["wakeword_models"], [str(models_dir / "hey_jarvis_v0.1.onnx")])
            finally:
                wakeword_mod.importlib.util.find_spec = orig_find_spec
                if orig_oww is None:
                    sys.modules.pop("openwakeword", None)
                else:
                    sys.modules["openwakeword"] = orig_oww
                if orig_oww_model is None:
                    sys.modules.pop("openwakeword.model", None)
                else:
                    sys.modules["openwakeword.model"] = orig_oww_model

    def test_wakeword_installer_requires_backbone_and_repairs_via_fallback(self) -> None:
        if "httpx" not in sys.modules:
            httpx_stub = types.ModuleType("httpx")
            httpx_stub.HTTPError = Exception
            sys.modules["httpx"] = httpx_stub
        if "app.errors" not in sys.modules:
            errors_stub = types.ModuleType("app.errors")

            class JarvisError(Exception):
                def __init__(self, message: str, code: str = "error", status_code: int = 500):
                    super().__init__(message)
                    self.message = message
                    self.code = code
                    self.status_code = status_code

            errors_stub.JarvisError = JarvisError
            sys.modules["app.errors"] = errors_stub

        installer_mod = _load_module("app.voice.providers.installer", "app/voice/providers/installer.py")
        spec = installer_mod.find_model_spec("wakeword", "hey_jarvis")
        self.assertIsNotNone(spec)
        assert spec is not None

        with tempfile.TemporaryDirectory() as tmp:
            ww_dir = Path(tmp) / "wakeword"
            ww_dir.mkdir(parents=True)
            (ww_dir / "hey_jarvis_v0.1.onnx").write_bytes(b"jarvis")

            # Solo hey_jarvis senza backbone -> NON installato
            self.assertFalse(
                installer_mod.is_model_installed(
                    spec,
                    whisper_dir=Path(tmp) / "whisper",
                    piper_dir=Path(tmp) / "piper",
                    vad_path=Path(tmp) / "silero_vad.onnx",
                    wakeword_dir=ww_dir,
                )
            )

            # Simula openwakeword.utils.download_models che fallisce in build frozen:
            # install_voice_model deve riparare i backbone mancanti via _download_file fallback.
            downloaded: list[tuple[str, str]] = []

            async def fake_download(url: str, dest: Path) -> None:
                downloaded.append((url, dest.name))
                dest.write_bytes(b"downloaded-onnx")

            fake_oww = types.ModuleType("openwakeword")
            fake_oww.__file__ = str(Path(tmp) / "pkg" / "__init__.py")
            fake_oww_utils = types.ModuleType("openwakeword.utils")

            def failing_download_models(model_names=None, target_directory=None):
                raise RuntimeError("frozen download_models failure")

            fake_oww_utils.download_models = failing_download_models
            fake_oww.utils = fake_oww_utils

            orig_oww = sys.modules.get("openwakeword")
            orig_oww_utils = sys.modules.get("openwakeword.utils")
            orig_dl = installer_mod._download_file
            sys.modules["openwakeword"] = fake_oww
            sys.modules["openwakeword.utils"] = fake_oww_utils
            installer_mod._download_file = fake_download
            try:
                out_path = asyncio.run(
                    installer_mod.install_voice_model(
                        spec,
                        whisper_dir=Path(tmp) / "whisper",
                        piper_dir=Path(tmp) / "piper",
                        vad_path=Path(tmp) / "silero_vad.onnx",
                        wakeword_dir=ww_dir,
                    )
                )
                self.assertEqual(out_path.name, "hey_jarvis_v0.1.onnx")
                names = [name for _, name in downloaded]
                self.assertEqual(names, ["melspectrogram.onnx", "embedding_model.onnx"])
                self.assertTrue(
                    installer_mod.is_model_installed(
                        spec,
                        whisper_dir=Path(tmp) / "whisper",
                        piper_dir=Path(tmp) / "piper",
                        vad_path=Path(tmp) / "silero_vad.onnx",
                        wakeword_dir=ww_dir,
                    )
                )
            finally:
                installer_mod._download_file = orig_dl
                if orig_oww is None:
                    sys.modules.pop("openwakeword", None)
                else:
                    sys.modules["openwakeword"] = orig_oww
                if orig_oww_utils is None:
                    sys.modules.pop("openwakeword.utils", None)
                else:
                    sys.modules["openwakeword.utils"] = orig_oww_utils


if __name__ == "__main__":
    unittest.main()
