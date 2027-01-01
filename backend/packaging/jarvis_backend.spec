# -*- mode: python ; coding: utf-8 -*-
"""Spec PyInstaller (--onedir) per il backend FastAPI locale di JARVIS (con motori vocali V3).

Include i runtime Python locali (faster-whisper, ctranslate2, onnxruntime, numpy, piper-tts)
quando installati, ma NON include alcun modello AI né file .onnx/Whisper nell'installer.
I modelli vengono scaricati una tantum in %LOCALAPPDATA%\\JARVIS\\voice_models\\.

Eseguire dalla root del repository:
    python -m PyInstaller --noconfirm --clean backend/packaging/jarvis_backend.spec
"""

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
BACKEND_DIR = SPEC_DIR.parent

hidden_imports = []
hidden_imports += collect_submodules("app")
hidden_imports += [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "anyio._backends._asyncio",
    "sqlite3",
    "ctypes.wintypes",
    "pydantic_settings",
    "pydantic_core",
    "httpx",
    "httpcore",
    "h11",
    "psutil",
    "app.api.v1.diagnostics_api",
    "app.services.universal_computer",
    "app.tools.computer_perception",
    "app.tools.computer_autonomy",
    "app.tools.screen_capture",
    "app.tools.ui_automation_tool",
    "app.agents.orchestrator",
    "app.memory.experience_store",
]

binaries = []
datas = []

# Raccoglie in modo condizionale i motori vocali, vision/OCR, browser isolato e certificati TLS se installati.
for pkg in (
    "certifi",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "piper_tts",
    "piper",
    "espeakbridge",
    "openwakeword",
    "mss",
    "PIL",
    "pytesseract",
    "playwright",
):
    if importlib.util.find_spec(pkg) is not None:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_binaries
        hidden_imports += pkg_hidden

a = Analysis(
    [str(SPEC_DIR / "jarvis_backend.py")],
    pathex=[str(BACKEND_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "pytest_asyncio",
        "ruff",
        "tkinter",
        "torch",
        "torchaudio",
        "torchvision",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="jarvis-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="jarvis-backend",
)
