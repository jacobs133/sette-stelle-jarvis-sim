"""Catalogo e download esplicito una tantum dei modelli vocali locali (mai automatico)."""

from __future__ import annotations

import asyncio
import inspect
import json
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
        return any("jarvis" in cand.name.lower() for cand in target_dir.glob("*.onnx"))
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

        def _download_wakeword() -> Path:
            import openwakeword  # type: ignore[import-not-found]
            from openwakeword.utils import download_models  # type: ignore[import-not-found]

            sig = inspect.signature(download_models)
            kwargs: dict[str, Any] = {}
            if "model_names" in sig.parameters:
                kwargs["model_names"] = [spec.name]
            if "target_directory" in sig.parameters:
                kwargs["target_directory"] = str(target_dir)
            download_models(**kwargs)

            # Se la versione installata non supporta target_directory, copia i file ONNX locali.
            resources_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
            if resources_dir.is_dir():
                for onnx_file in resources_dir.glob("*.onnx"):
                    name_lower = onnx_file.name.lower()
                    if any(
                        token in name_lower
                        for token in ("jarvis", "melspectrogram", "embedding_model")
                    ):
                        dest = target_dir / onnx_file.name
                        if not dest.is_file():
                            shutil.copy2(onnx_file, dest)

            # Alcune versioni di openWakeWord scaricano solo hey_jarvis senza backbone se model_names è valorizzato.
            for required_backbone in ("melspectrogram.onnx", "embedding_model.onnx"):
                if not (target_dir / required_backbone).is_file() and not (resources_dir / required_backbone).is_file():
                    if "target_directory" in sig.parameters:
                        try:
                            download_models(model_names=[], target_directory=str(target_dir))
                        except Exception:
                            pass
                    break

            for cand in sorted(target_dir.glob("*.onnx")):
                if "jarvis" in cand.name.lower():
                    return cand
            raise RuntimeError(
                "Download completato ma nessun modello *jarvis*.onnx trovato in voice_models/wakeword."
            )

        try:
            return await asyncio.to_thread(_download_wakeword)
        except ImportError as exc:
            raise JarvisError(
                "Pacchetto opzionale 'openwakeword' non installato nell'ambiente backend.",
                code="voice_wakeword_dependency_missing",
                status_code=503,
            ) from exc
        except Exception as exc:
            raise JarvisError(
                f"Impossibile scaricare il modello Wake Word '{spec.name}': {exc}",
                code="voice_model_download_failed",
                status_code=502,
            ) from exc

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
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(config_path)
