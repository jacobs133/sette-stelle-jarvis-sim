"""Catalogo e download esplicito una tantum dei modelli vocali locali (mai automatico)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from app.errors import JarvisError

ModelKind = Literal["stt", "tts", "vad", "wakeword"]


@dataclass(frozen=True, slots=True)
class VoiceModelSpec:
    kind: ModelKind
    name: str
    label: str
    size_label: str
    language: str
    description: str
    urls: tuple[tuple[str, str], ...] = ()  # (relative_filename, url)


VOICE_MODEL_CATALOG: tuple[VoiceModelSpec, ...] = (
    VoiceModelSpec(
        kind="vad",
        name="silero_vad",
        label="Silero VAD (ONNX)",
        size_label="~2 MB",
        language="multilingua",
        description="Rilevamento locale della voce su CPU (senza PyTorch).",
        urls=(
            (
                "silero_vad.onnx",
                "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx",
            ),
        ),
    ),
    VoiceModelSpec(
        kind="wakeword",
        name="hey_jarvis",
        label="Wake Word «Jarvis» (openWakeWord ONNX)",
        size_label="~12 MB",
        language="multilingua",
        description="Attivazione vocale locale su CPU (zero VRAM). Scarica una tantum hey_jarvis + backbone ONNX.",
        urls=(
            (
                "hey_jarvis_v0.1.onnx",
                "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/hey_jarvis_v0.1.onnx",
            ),
            (
                "melspectrogram.onnx",
                "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/melspectrogram.onnx",
            ),
            (
                "embedding_model.onnx",
                "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/embedding_model.onnx",
            ),
        ),
    ),
    VoiceModelSpec(
        kind="tts",
        name="it_IT-paola-medium",
        label="Paola · Italiano (Medium)",
        size_label="~63 MB",
        language="it",
        description="Voce femminile italiana naturale (dataset CC0).",
        urls=(
            (
                "it_IT-paola-medium.onnx",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/it/it_IT/paola/medium/it_IT-paola-medium.onnx",
            ),
            (
                "it_IT-paola-medium.onnx.json",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/it/it_IT/paola/medium/it_IT-paola-medium.onnx.json",
            ),
        ),
    ),
    VoiceModelSpec(
        kind="tts",
        name="it_IT-riccardo-x_low",
        label="Riccardo · Italiano (Leggera)",
        size_label="~29 MB",
        language="it",
        description="Voce maschile italiana leggera e veloce.",
        urls=(
            (
                "it_IT-riccardo-x_low.onnx",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/it/it_IT/riccardo/x_low/it_IT-riccardo-x_low.onnx",
            ),
            (
                "it_IT-riccardo-x_low.onnx.json",
                "https://huggingface.co/rhasspy/piper-voices/resolve/main/it/it_IT/riccardo/x_low/it_IT-riccardo-x_low.onnx.json",
            ),
        ),
    ),
    VoiceModelSpec(
        kind="stt",
        name="tiny",
        label="Whisper tiny (int8)",
        size_label="~75 MB",
        language="it",
        description="Velocissimo su CPU, precisione base.",
    ),
    VoiceModelSpec(
        kind="stt",
        name="base",
        label="Whisper base (int8)",
        size_label="~145 MB",
        language="it",
        description="Ottimo compromesso velocità/qualità.",
    ),
    VoiceModelSpec(
        kind="stt",
        name="small",
        label="Whisper small (int8 · consigliato)",
        size_label="~465 MB",
        language="it",
        description="Consigliato per l'italiano su CPU int8.",
    ),
    VoiceModelSpec(
        kind="stt",
        name="medium",
        label="Whisper medium (int8)",
        size_label="~1.5 GB",
        language="it",
        description="Alta precisione in italiano (richiede più RAM/tempo CPU).",
    ),
)


def find_model_spec(kind: ModelKind, name: str) -> VoiceModelSpec | None:
    target = name.strip()
    for spec in VOICE_MODEL_CATALOG:
        if spec.kind == kind and spec.name == target:
            return spec
    return None


def _is_non_empty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _openwakeword_resources_dir() -> Path | None:
    try:
        import importlib.util

        spec = importlib.util.find_spec("openwakeword")
        if spec and spec.origin:
            res_dir = Path(spec.origin).resolve().parent / "resources" / "models"
            if res_dir.is_dir():
                return res_dir
    except Exception:
        pass
    return None


def _has_wakeword_backbone(target_dir: Path) -> bool:
    candidates: list[Path] = [target_dir]
    res_dir = _openwakeword_resources_dir()
    if res_dir is not None:
        candidates.append(res_dir)
    for required in ("melspectrogram.onnx", "embedding_model.onnx"):
        if not any(_is_non_empty_file(base / required) for base in candidates):
            return False
    return True


def is_model_installed(
    spec: VoiceModelSpec,
    *,
    whisper_dir: Path | None,
    piper_dir: Path | None,
    vad_path: Path | None,
    wakeword_dir: Path | None = None,
) -> bool:
    if spec.kind == "vad":
        return vad_path is not None and vad_path.is_file()
    if spec.kind == "wakeword":
        target_dir = wakeword_dir or (piper_dir.parent / "wakeword" if piper_dir is not None else None)
        if target_dir is None or not target_dir.is_dir():
            return False
        has_keyword = any(
            "jarvis" in cand.name.lower() and _is_non_empty_file(cand)
            for cand in target_dir.glob("*.onnx")
        )
        return has_keyword and _has_wakeword_backbone(target_dir)
    if spec.kind == "tts":
        if piper_dir is None:
            return False
        return (piper_dir / f"{spec.name}.onnx").is_file() and (
            piper_dir / f"{spec.name}.onnx.json"
        ).is_file()
    if whisper_dir is None:
        return False
    direct = whisper_dir / spec.name
    if direct.is_dir() and (direct / "model.bin").is_file():
        return True
    return any(
        (cand / "model.bin").is_file()
        for cand in whisper_dir.glob(f"models--*faster-whisper-{spec.name}*/snapshots/*")
    )


async def _download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        async with (
            httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(120.0, connect=15.0)) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code != 200:
                raise JarvisError(
                    f"Download fallito (HTTP {response.status_code}) per {dest.name}.",
                    code="voice_model_download_failed",
                    status_code=502,
                )
            with open(tmp, "wb") as handle:
                async for chunk in response.aiter_bytes(chunk_size=1024 * 64):
                    handle.write(chunk)
        tmp.replace(dest)
    except JarvisError:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    except httpx.HTTPError as exc:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise JarvisError(
            f"Connessione fallita durante il download di {dest.name}.",
            code="voice_model_download_failed",
            status_code=502,
        ) from exc


async def install_voice_model(
    spec: VoiceModelSpec,
    *,
    whisper_dir: Path,
    piper_dir: Path,
    vad_path: Path,
    wakeword_dir: Path | None = None,
) -> Path:
    """Scarica esplicitamente un modello vocale nella cartella locale persistente."""
    if spec.kind == "vad":
        _, url = spec.urls[0]
        await _download_file(url, vad_path)
        return vad_path

    if spec.kind == "wakeword":
        target_dir = wakeword_dir or (piper_dir.parent / "wakeword")
        target_dir.mkdir(parents=True, exist_ok=True)
        fallback_urls = dict(spec.urls)

        def _try_openwakeword_download() -> None:
            import openwakeword  # type: ignore[import-not-found]
            from openwakeword.utils import download_models  # type: ignore[import-not-found]

            sig = inspect.signature(download_models)
            kwargs: dict[str, Any] = {}
            if "model_names" in sig.parameters:
                kwargs["model_names"] = [spec.name]
            if "target_directory" in sig.parameters:
                kwargs["target_directory"] = str(target_dir)
            try:
                download_models(**kwargs)
            except Exception:
                # Alcune build PyInstaller non riescono a usare download_models; fallback HTTPS diretto sotto.
                pass

            resources_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
            if resources_dir.is_dir():
                for onnx_file in resources_dir.glob("*.onnx"):
                    name_lower = onnx_file.name.lower()
                    if any(
                        token in name_lower
                        for token in ("jarvis", "melspectrogram", "embedding_model")
                    ) and _is_non_empty_file(onnx_file):
                        dest = target_dir / onnx_file.name
                        if not _is_non_empty_file(dest):
                            shutil.copy2(onnx_file, dest)

        try:
            await asyncio.to_thread(_try_openwakeword_download)
        except ImportError as exc:
            raise JarvisError(
                "Pacchetto opzionale 'openwakeword' non installato nell'ambiente backend.",
                code="voice_wakeword_dependency_missing",
                status_code=503,
            ) from exc

        # Garantisce in modo deterministico che backbone ONNX e modello *jarvis*.onnx esistano
        # nella cartella scrivibile locale voice_models/wakeword/.
        has_jarvis = any(
            "jarvis" in cand.name.lower() and _is_non_empty_file(cand)
            for cand in target_dir.glob("*.onnx")
        )
        if not has_jarvis and "hey_jarvis_v0.1.onnx" in fallback_urls:
            await _download_file(
                fallback_urls["hey_jarvis_v0.1.onnx"],
                target_dir / "hey_jarvis_v0.1.onnx",
            )

        for required_backbone in ("melspectrogram.onnx", "embedding_model.onnx"):
            dest = target_dir / required_backbone
            if not _is_non_empty_file(dest):
                url = fallback_urls.get(required_backbone)
                if not url:
                    raise JarvisError(
                        f"URL di download mancante per il file backbone {required_backbone}.",
                        code="voice_model_download_failed",
                        status_code=502,
                    )
                await _download_file(url, dest)

        missing = [
            name
            for name in ("melspectrogram.onnx", "embedding_model.onnx")
            if not _is_non_empty_file(target_dir / name)
        ]
        jarvis_model = next(
            (
                cand
                for cand in sorted(target_dir.glob("*.onnx"))
                if "jarvis" in cand.name.lower() and _is_non_empty_file(cand)
            ),
            None,
        )
        if jarvis_model is None:
            missing.insert(0, "hey_jarvis_v0.1.onnx")
        if missing:
            raise JarvisError(
                f"Download Wake Word incompleto: mancano {', '.join(missing)} in {target_dir}.",
                code="voice_model_download_failed",
                status_code=502,
            )
        return jarvis_model

    if spec.kind == "tts":
        piper_dir.mkdir(parents=True, exist_ok=True)
        for filename, url in spec.urls:
            await _download_file(url, piper_dir / filename)
        return piper_dir / f"{spec.name}.onnx"

    # STT faster-whisper: scarica tramite helper ufficiale in whisper_dir/<model>.
    target_dir = whisper_dir / spec.name
    whisper_dir.mkdir(parents=True, exist_ok=True)

    def _download_whisper() -> str:
        from faster_whisper import download_model

        return download_model(spec.name, output_dir=str(target_dir))

    try:
        path_str = await asyncio.to_thread(_download_whisper)
    except ImportError as exc:
        raise JarvisError(
            "Pacchetto 'faster-whisper' non installato nell'ambiente backend.",
            code="voice_stt_dependency_missing",
            status_code=503,
        ) from exc
    except Exception as exc:
        raise JarvisError(
            f"Impossibile scaricare il modello Whisper '{spec.name}'.",
            code="voice_model_download_failed",
            status_code=502,
        ) from exc
    return Path(path_str)


def load_persisted_voice_config(config_path: Path | None) -> dict[str, Any]:
    if config_path is None or not config_path.is_file():
        return {}
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_persisted_voice_config(config_path: Path | None, payload: dict[str, Any]) -> None:
    if config_path is None:
        return
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(".json.tmp")
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(config_path)
