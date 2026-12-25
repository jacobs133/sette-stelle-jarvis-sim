"""Entry point desktop per il packaging PyInstaller (--onedir) del backend JARVIS.

Avvia FastAPI/Uvicorn importando esplicitamente `create_app` per evitare errori
di caricamento dinamico dei moduli quando l'app è impacchettata su Windows.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Garantisce la risoluzione del pacchetto `app` anche in esecuzione diretta.
BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import uvicorn  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.main import create_app  # noqa: E402


def _ensure_fallback_windows_data_dir() -> None:
    if os.environ.get("JARVIS_DATA_DIR"):
        return
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            os.environ["JARVIS_DATA_DIR"] = str(Path(local_app_data) / "JARVIS")


def main() -> None:
    _ensure_fallback_windows_data_dir()
    get_settings.cache_clear()
    settings = get_settings()
    settings.ensure_data_dirs()

    app = create_app(settings=settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
