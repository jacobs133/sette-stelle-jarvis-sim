"""Endpoint REST locali del sottosistema vocale (V2 + V3 Push-to-Talk)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.voice.schemas import (
    VoiceCatalogResponse,
    VoiceConfigResponse,
    VoiceConfigUpdateRequest,
    VoiceHealthResponse,
    VoiceInterruptRequest,
    VoiceInterruptResponse,
    VoiceModelInstallRequest,
    VoiceModelInstallResponse,
    VoiceSpeakRequest,
    VoiceTranscribeResponse,
)
from app.voice.service import VoiceService

router = APIRouter(tags=["voice"])


def _get_voice_service(request: Request) -> VoiceService:
    return request.app.state.voice_service


@router.get("/voice/health", response_model=VoiceHealthResponse)
async def get_voice_health(request: Request) -> VoiceHealthResponse:
    """Restituisce stato reale di STT, TTS, VAD e configurazione vocale locale."""
    service = _get_voice_service(request)
    return await service.check_health()


@router.post("/voice/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_audio(
    request: Request,
    sample_rate: int = Query(default=16000, ge=8000, le=48000),
    channels: int = Query(default=1, ge=1, le=2),
    language: str | None = Query(default=None, min_length=2, max_length=16),
    turn_id: str | None = Query(default=None, max_length=128),
) -> VoiceTranscribeResponse:
    """Trascrive audio PCM signed 16-bit LE inviato come body binario in memoria."""
    service = _get_voice_service(request)
    pcm_bytes = await request.body()
    header_turn = request.headers.get("X-Jarvis-Turn-Id")
    return await service.transcribe_pcm(
        pcm_bytes=pcm_bytes,
        sample_rate=sample_rate,
        channels=channels,
        language=language,
        turn_id=turn_id or header_turn,
    )


@router.post("/voice/speak")
async def synthesize_speech(request: Request, payload: VoiceSpeakRequest) -> Response:
    """Sintetizza testo in byte WAV in memoria per riproduzione progressiva Web Audio."""
    service = _get_voice_service(request)
    header_turn = request.headers.get("X-Jarvis-Turn-Id")
    resolved_turn = payload.turn_id or header_turn
    wav_bytes, voice_used = await service.synthesize_speech(
        text=payload.text,
        voice=payload.voice,
        language=payload.language,
        speed=payload.speed,
        turn_id=resolved_turn,
    )
    headers: dict[str, str] = {"Cache-Control": "no-store"}
    if voice_used:
        headers["X-Jarvis-Voice"] = voice_used
    if resolved_turn:
        headers["X-Jarvis-Turn-Id"] = resolved_turn
    return Response(content=wav_bytes, media_type="audio/wav", headers=headers)


@router.post("/voice/interrupt", response_model=VoiceInterruptResponse)
async def interrupt_voice(
    request: Request,
    payload: VoiceInterruptRequest | None = None,
) -> VoiceInterruptResponse:
    """Interrompe immediatamente l'attività vocale (STT/TTS) del turno corrente."""
    service = _get_voice_service(request)
    turn_id = payload.turn_id if payload is not None else request.headers.get("X-Jarvis-Turn-Id")
    return await service.interrupt(turn_id=turn_id)


@router.get("/voice/config", response_model=VoiceConfigResponse)
async def get_voice_config(request: Request) -> VoiceConfigResponse:
    """Restituisce configurazione vocale corrente e voci Piper installate localmente."""
    return _get_voice_service(request).get_config()


@router.post("/voice/config", response_model=VoiceConfigResponse)
async def update_voice_config(
    request: Request,
    payload: VoiceConfigUpdateRequest,
) -> VoiceConfigResponse:
    """Aggiorna e persiste la configurazione vocale locale ricaricando i provider."""
    res = await _get_voice_service(request).update_config(payload)
    tm = getattr(request.app.state, "voice_turn_manager", None)
    if tm is not None:
        state = tm.configure(
            mode=res.mode if payload.mode in {"push_to_talk", "wake_word", "continuous"} else None,
            voice_enabled=bool(res.enabled) if payload.enabled is not None else None,
        )
        bus = getattr(request.app.state, "event_bus", None)
        if bus is not None:
            bus.publish("voice.mode_changed", state)
    return res


@router.get("/voice/models", response_model=VoiceCatalogResponse)
async def list_voice_models(request: Request) -> VoiceCatalogResponse:
    """Elenca i modelli vocali supportati e indica quali sono già presenti in locale."""
    return _get_voice_service(request).list_models()


@router.post("/voice/models/install", response_model=VoiceModelInstallResponse)
async def install_voice_model_endpoint(
    request: Request,
    payload: VoiceModelInstallRequest,
) -> VoiceModelInstallResponse:
    """Scarica esplicitamente una tantum un modello vocale nella cartella locale."""
    kind: Literal["stt", "tts", "vad", "wakeword"] = payload.kind  # type: ignore[assignment]
    res = await _get_voice_service(request).install_model(kind, payload.name)
    if kind == "wakeword":
        ww = getattr(request.app.state, "wake_word_engine", None)
        if ww is not None and hasattr(ww, "verify_load"):
            verified = ww.verify_load()
            if not verified.get("verified"):
                res.installed = False
                res.message = (
                    f"{res.message} Attenzione: verifica caricamento ONNX non riuscita — "
                    f"{verified.get('reason') or 'errore sconosciuto'}"
                )
            else:
                labels = ", ".join(verified.get("model_labels") or []) or "hey_jarvis"
                res.message = f"{res.message} Modello verificato in memoria ({labels})."
    return res


@router.post("/voice/wakeword/verify")
async def verify_wakeword_model(request: Request) -> dict[str, object]:
    """Forza il caricamento reale ONNX del modello Wake Word «Jarvis» e restituisce diagnostica."""
    ww = getattr(request.app.state, "wake_word_engine", None)
    tm = getattr(request.app.state, "voice_turn_manager", None)
    if ww is None:
        return {"available": False, "verified": False, "reason": "Motore wake word non inizializzato.", "provider": "openwakeword_cpu"}
    snap = ww.verify_load() if hasattr(ww, "verify_load") else ww.status()
    return {**snap, "session": tm.snapshot() if tm is not None else None}


@router.post("/voice/wakeword/calibrate")
async def calibrate_wakeword_noise(
    request: Request,
    reset: bool = Query(default=False),
) -> dict[str, object]:
    """Calibra il rumore ambientale di fondo per la Wake Word «Jarvis» e lo persiste in locale."""
    ww = getattr(request.app.state, "wake_word_engine", None)
    if ww is None or not hasattr(ww, "calibrate_noise"):
        return {
            "ok": False,
            "status": "unavailable",
            "message": "Motore wake word non inizializzato o calibrazione non supportata.",
        }
    pcm = b"" if reset else await request.body()
    result = ww.calibrate_noise(pcm, reset=reset)
    if result.get("ok") and result.get("noise_floor_rms") is not None:
        store = getattr(request.app.state, "app_settings_store", None)
        if store is not None and hasattr(store, "save"):
            try:
                store.save({"wake_word_noise_floor": float(result["noise_floor_rms"])})
            except RuntimeError:
                pass
    return {**result, "wake_word": ww.status()}


@router.get("/voice/wakeword/status")
async def get_wakeword_status(request: Request) -> dict[str, object]:
    """Restituisce stato reale del motore locale openWakeWord CPU («Jarvis»)."""
    ww = getattr(request.app.state, "wake_word_engine", None)
    tm = getattr(request.app.state, "voice_turn_manager", None)
    if ww is None:
        return {"available": False, "reason": "Motore wake word non inizializzato.", "provider": "openwakeword_cpu"}
    return {**ww.status(), "session": tm.snapshot() if tm is not None else None}


@router.post("/voice/wakeword/detect")
async def detect_wakeword_chunk(
    request: Request,
    sample_rate: int = Query(default=16000, ge=8000, le=48000),
) -> dict[str, object]:
    """Valuta un frame PCM s16le in memoria per la parola di attivazione «Jarvis»."""
    ww = getattr(request.app.state, "wake_word_engine", None)
    tm = getattr(request.app.state, "voice_turn_manager", None)
    ks = getattr(request.app.state, "kill_switch", None)
    if ks is not None and ks.is_active:
        return {"detected": False, "keyword": "Jarvis", "score": 0.0, "reason": "kill_switch_active"}
    if tm is not None:
        snap = tm.snapshot()
        blocked_by: list[str] = []
        if not snap["voice_enabled"]:
            blocked_by.append("voice_disabled")
        if not snap["mic_enabled"]:
            blocked_by.append("mic_disabled")
        if not snap["wake_word_enabled"]:
            blocked_by.append("wake_word_disabled")
        if blocked_by:
            labels = {
                "voice_disabled": "assistente vocale locale disattivo",
                "mic_disabled": "microfono disattivo nelle impostazioni privacy",
                "wake_word_disabled": "modalità Wake Word non attiva",
            }
            detail = "Wake Word bloccata: " + ", ".join(labels[k] for k in blocked_by) + "."
            return {
                "detected": False,
                "keyword": "Jarvis",
                "score": 0.0,
                "reason": "privacy_or_mic_disabled",
                "blocked_by": blocked_by,
                "detail": detail,
                "session": snap,
            }
    if ww is None:
        return {"detected": False, "keyword": "Jarvis", "score": 0.0, "reason": "wakeword_unavailable"}
    pcm = await request.body()
    det = ww.detect_pcm(pcm, sample_rate=sample_rate)
    session_state = tm.on_wake_word_detected() if (det.detected and tm is not None) else (tm.snapshot() if tm is not None else None)
    return {**det.to_dict(), "session": session_state}


@router.get("/voice/session/state")
async def get_voice_session_state(request: Request) -> dict[str, object]:
    """Stato corrente delle 3 modalità vocali (PTT, Wake Word «Jarvis», Continua)."""
    tm = getattr(request.app.state, "voice_turn_manager", None)
    ww = getattr(request.app.state, "wake_word_engine", None)
    if tm is None:
        return {"mode": "push_to_talk", "state": "idle", "ptt_always_available": True}
    return {**tm.snapshot(), "wake_word": ww.status() if ww is not None else None}


@router.post("/voice/mode")
async def set_voice_mode(request: Request) -> dict[str, object]:
    """Seleziona in qualsiasi momento una delle 3 modalità vocali e aggiorna privacy/microfono."""
    tm = getattr(request.app.state, "voice_turn_manager", None)
    ww = getattr(request.app.state, "wake_word_engine", None)
    vs = _get_voice_service(request)
    body = await request.json()
    mode = body.get("mode")
    voice_enabled = body.get("voice_enabled")
    mic_enabled = body.get("mic_enabled")
    push_to_talk_enabled = body.get("push_to_talk_enabled")
    wake_word_enabled = body.get("wake_word_enabled")
    follow_up_window_s = body.get("follow_up_window_s")
    threshold = body.get("wake_word_threshold")
    confirmation_frames = body.get("wake_word_confirmation_frames")
    noise_floor_rms = body.get("wake_word_noise_floor")

    if ww is not None and (
        threshold is not None or confirmation_frames is not None or noise_floor_rms is not None
    ):
        cfg_kwargs: dict[str, object] = {}
        if threshold is not None:
            cfg_kwargs["threshold"] = float(threshold)
        if confirmation_frames is not None:
            cfg_kwargs["confirmation_frames"] = max(1, min(5, int(confirmation_frames)))
        if noise_floor_rms is not None:
            cfg_kwargs["noise_floor_rms"] = max(0.001, min(0.25, float(noise_floor_rms)))
        ww.configure(**cfg_kwargs)

    vs_update_kwargs: dict[str, object] = {}
    if mode in {"push_to_talk", "wake_word", "continuous"}:
        vs_update_kwargs["mode"] = mode
    if voice_enabled is not None:
        vs_update_kwargs["enabled"] = bool(voice_enabled)
    if vs_update_kwargs:
        await vs.update_config(VoiceConfigUpdateRequest(**vs_update_kwargs))

    settings_patch: dict[str, object] = {}
    if voice_enabled is not None:
        settings_patch["voice"] = bool(voice_enabled)
    if mic_enabled is not None:
        settings_patch["microphone"] = bool(mic_enabled)
    if push_to_talk_enabled is not None:
        settings_patch["push_to_talk"] = bool(push_to_talk_enabled)
    if threshold is not None:
        settings_patch["wake_word_threshold"] = max(0.15, min(0.95, float(threshold)))
    if confirmation_frames is not None:
        settings_patch["wake_word_confirmation_frames"] = max(1, min(5, int(confirmation_frames)))
    if noise_floor_rms is not None:
        settings_patch["wake_word_noise_floor"] = max(0.001, min(0.25, float(noise_floor_rms)))
    if follow_up_window_s is not None:
        settings_patch["follow_up_window_s"] = max(5.0, min(120.0, float(follow_up_window_s)))
    if wake_word_enabled is not None:
        settings_patch["wake_word"] = bool(wake_word_enabled)
    elif mode == "wake_word":
        settings_patch["wake_word"] = True
    if settings_patch:
        store = getattr(request.app.state, "app_settings_store", None)
        if store is not None and hasattr(store, "save"):
            try:
                saved_settings = store.save(settings_patch)
                if hasattr(vs, "sync_from_app_settings") and not vs_update_kwargs:
                    await vs.sync_from_app_settings(saved_settings, settings_patch)
            except RuntimeError:
                pass

    resolved_voice_enabled: bool | None
    if voice_enabled is not None:
        resolved_voice_enabled = bool(voice_enabled)
    elif mode in {"push_to_talk", "wake_word", "continuous"} or wake_word_enabled is not None:
        resolved_voice_enabled = bool(getattr(vs, "_settings", None) and vs._settings.voice_enabled)
    else:
        resolved_voice_enabled = None

    resolved_wake_word_enabled: bool | None
    if wake_word_enabled is not None:
        resolved_wake_word_enabled = bool(wake_word_enabled)
    elif mode == "wake_word":
        resolved_wake_word_enabled = True
    else:
        resolved_wake_word_enabled = None

    if tm is not None:
        state = tm.configure(
            mode=mode if mode in {"push_to_talk", "wake_word", "continuous"} else None,
            voice_enabled=resolved_voice_enabled,
            mic_enabled=bool(mic_enabled) if mic_enabled is not None else None,
            push_to_talk_enabled=bool(push_to_talk_enabled) if push_to_talk_enabled is not None else None,
            wake_word_enabled=resolved_wake_word_enabled,
            follow_up_window_s=float(follow_up_window_s) if follow_up_window_s is not None else None,
        )
    else:
        state = {"mode": mode or "push_to_talk", "ptt_always_available": True}

    bus = getattr(request.app.state, "event_bus", None)
    if bus is not None:
        bus.publish("voice.mode_changed", state)
    return {**state, "wake_word": ww.status() if ww is not None else None}


@router.post("/voice/session/turn")
async def advance_voice_turn(request: Request) -> dict[str, object]:
    """Avanza la macchina a stati del turno continuo senza ripetere «Jarvis»."""
    tm = getattr(request.app.state, "voice_turn_manager", None)
    body = await request.json()
    event = str(body.get("event") or "").strip().lower()
    if tm is None:
        return {"state": "idle", "ptt_always_available": True}
    return tm.handle_event(event)


@router.get("/voice/stt/benchmark")
async def get_stt_benchmark_status() -> dict[str, object]:
    """Riporta stato reale dei candidati STT italiani locali (nessun benchmark fittizio)."""
    from app.voice.benchmark import inspect_stt_candidates

    return inspect_stt_candidates()
