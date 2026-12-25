"""Entry point desktop per il packaging PyInstaller (--onedir) del backend JARVIS.

Avvia FastAPI/Uvicorn importando esplicitamente `create_app` per evitare errori
di caricamento dinamico dei moduli quando l'app è impacchettata su Windows.
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path
from typing import TextIO

# Garantisce la risoluzione del pacchetto `app` anche in esecuzione diretta.
BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _ensure_fallback_windows_data_dir() -> Path | None:
    raw = os.environ.get("JARVIS_DATA_DIR", "").strip()
    if not raw and os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            raw = str(Path(local_app_data) / "JARVIS")
            os.environ["JARVIS_DATA_DIR"] = raw
    if not raw:
        return None
    data_dir = Path(raw).expanduser()
    try:
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return data_dir


def _configure_safe_streams(data_dir: Path | None) -> TextIO | None:
    """Evita crash con PyInstaller console=False dove sys.stdout/sys.stderr sono None."""
    if sys.stdout is not None and sys.stderr is not None:
        return None

    log_stream: TextIO | None = None
    if data_dir is not None:
        try:
            log_path = data_dir / "logs" / "backend.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_stream = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        except OSError:
            log_stream = None

    fallback = log_stream if log_stream is not None else open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = fallback
    if sys.stderr is None:
        sys.stderr = fallback
    return log_stream


def main() -> None:
    data_dir = _ensure_fallback_windows_data_dir()
    log_stream = _configure_safe_streams(data_dir)
    try:
        import uvicorn

        from app.config import get_settings
        from app.main import create_app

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
    except Exception:
        if sys.stderr is not None:
            traceback.print_exc(file=sys.stderr)
            try:
                sys.stderr.flush()
            except OSError:
                pass
        raise
    finally:
        if log_stream is not None:
            try:
                log_stream.flush()
            except OSError:
                pass


if __name__ == "__main__":
    main()
