"""Rilevamento dinamico dei modelli disponibili tramite Ollama (/api/tags e /api/ps).

Non assume una lista fissa di modelli: inferisce famiglia, dimensione stimata in
VRAM, quantization e capability dai metadati restituiti da Ollama e aggiorna il
catalogo dinamicamente ogni volta che modelli vengono aggiunti o rimossi.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

from app.routing.base import DiscoverySnapshot, ModelCapability, ModelDiscoveryProvider, ModelProfile

_PARAM_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*([bmBM])(?![A-Za-z])")
_QUANT_RE = re.compile(r"\b(Q\d(?:_[A-Z0-9]+)+|FP16|FP32|BF16|INT[48]|F16|F32)\b", re.IGNORECASE)
_EMBED_HINTS = ("embed", "bge-", "minilm", "nomic-embed", "mxbai-embed", "e5-")

_CODING_HINTS = ("coder", "codellama", "starcoder", "deepseek-coder", "devstral", "codegemma", "codestral", "code")
_REASONING_HINTS = ("r1", "qwq", "reasoning", "think", "o1", "o3", "deepseek-r1", "qwen3", "phi4", "phi-4")
_MULTIMODAL_HINTS = ("vl", "vision", "llava", "bakllava", "minicpm-v", "pixtral", "moondream", "gemma3")
_TOOLS_HINTS = ("qwen2.5", "qwen3", "llama3.1", "llama3.2", "llama3.3", "mistral", "command-r", "hermes", "granite")


def _parse_parameter_billions(raw_param_size: str | None, model_name: str) -> float | None:
    for source in (raw_param_size or "", model_name):
        match = _PARAM_RE.search(source)
        if not match:
            continue
        value = float(match.group(1))
        unit = match.group(2).lower()
        return value / 1000.0 if unit == "m" else value
    return None


def _is_embedding_model(name: str, family: str) -> bool:
    combined = f"{name} {family}".lower()
    return any(hint in combined for hint in _EMBED_HINTS)


def _infer_profile(
    raw: dict[str, Any],
    *,
    loaded_names: set[str],
    provider_name: str = "ollama",
    show_caps: dict[str, Any] | None = None,
) -> ModelProfile | None:
    name = str(raw.get("name") or raw.get("model") or "").strip()
    if not name:
        return None
    details = raw.get("details") if isinstance(raw.get("details"), dict) else {}
    family = str(details.get("family") or "unknown").strip().lower() or "unknown"

    # Esclude modelli dedicati solo agli embedding dalla selezione conversazionale.
    if _is_embedding_model(name, family):
        return None

    size_bytes_raw = raw.get("size")
    size_bytes = int(size_bytes_raw) if isinstance(size_bytes_raw, (int, float)) and size_bytes_raw > 0 else None
    param_b = _parse_parameter_billions(
        str(details.get("parameter_size")) if details.get("parameter_size") else None,
        name,
    )
    quant_raw = str(details.get("quantization_level") or "").strip()
    if not quant_raw:
        q_match = _QUANT_RE.search(name)
        quant_raw = q_match.group(1).upper() if q_match else ""
    quant = quant_raw or None

    # Stima VRAM realistica: peso file + overhead KV cache (~1.2x + 0.8 GB minimo).
    if size_bytes is not None:
        disk_gb = size_bytes / (1024.0**3)
        estimated_vram_gb = round(max(1.2, disk_gb * 1.18 + 0.6), 2)
    elif param_b is not None:
        estimated_vram_gb = round(max(1.5, param_b * 0.65 + 0.8), 2)
    else:
        estimated_vram_gb = 6.0

    lower = f"{name} {family}".lower()
    is_coding = any(h in lower for h in _CODING_HINTS)
    is_reasoning = any(h in lower for h in _REASONING_HINTS)
    # Se /api/show è disponibile usiamo le capacità REALI dichiarate da Ollama (mai indovinate).
    if isinstance(show_caps, dict) and show_caps.get("verified"):
        is_multimodal = bool(show_caps.get("supports_vision", False))
        supports_tools = bool(show_caps.get("supports_tools", False))
    else:
        is_multimodal = any(h in lower for h in _MULTIMODAL_HINTS)
        supports_tools = any(h in lower for h in _TOOLS_HINTS)

    # Qualità e velocità stimate sulla dimensione + famiglia (non solo parametri!).
    if param_b is None:
        quality, speed, reasoning = 0.62, 0.62, 0.58
    elif param_b <= 3.5:
        quality, speed, reasoning = 0.44, 0.96, 0.38
    elif param_b <= 9.0:
        quality, speed, reasoning = 0.66, 0.82, 0.60
    elif param_b <= 16.0:
        quality, speed, reasoning = 0.78, 0.67, 0.74
    elif param_b <= 34.0:
        quality, speed, reasoning = 0.90, 0.48, 0.88
    elif param_b <= 72.0:
        quality, speed, reasoning = 0.96, 0.25, 0.94
    else:
        quality, speed, reasoning = 0.98, 0.16, 0.96

    coding = min(0.99, quality + (0.18 if is_coding else 0.04 if "qwen" in lower or "claude" in lower else 0.0))
    if is_reasoning:
        reasoning = min(0.99, reasoning + 0.14)
        quality = min(0.99, quality + 0.06)
        # I modelli reasoning tendono ad avere latenza Slightly più alta a parità di parametri.
        speed = max(0.10, speed - 0.06)

    # Stima lunghezza contesto supportata (utile per prompt lunghi + memoria).
    if "qwen2.5" in lower or "qwen3" in lower or "llama3.1" in lower or "llama3.3" in lower:
        context_length = 32768
    elif "deepseek" in lower or "mistral" in lower or "gemma" in lower:
        context_length = 16384
    else:
        context_length = 8192

    caps: list[ModelCapability] = ["general", "summarization"]
    if speed >= 0.78:
        caps.append("fast")
    if is_reasoning or reasoning >= 0.78:
        caps.append("reasoning")
    if is_coding or coding >= 0.82:
        caps.append("coding")
    if is_reasoning or (param_b is not None and param_b >= 12.0):
        caps.append("math")
    if quality >= 0.65:
        caps.append("writing")
    if is_multimodal:
        caps.append("multimodal")
    if supports_tools:
        caps.append("tools")

    normalized_loaded = name in loaded_names or (
        ":" not in name and f"{name}:latest" in loaded_names
    ) or (name.endswith(":latest") and name[: -len(":latest")] in loaded_names)

    digest = raw.get("digest")
    model_id = str(digest)[:12] if isinstance(digest, str) and digest.strip() else None

    return ModelProfile(
        name=name,
        provider=provider_name,
        model_id=model_id,
        family=family,
        size_bytes=size_bytes,
        parameter_billions=round(param_b, 2) if param_b is not None else None,
        quantization=quant,
        estimated_vram_gb=estimated_vram_gb,
        context_length=context_length,
        loaded_in_vram=normalized_loaded,
        available=True,
        capabilities=tuple(dict.fromkeys(caps)),
        quality_tier=round(max(0.1, min(1.0, quality)), 3),
        speed_tier=round(max(0.1, min(1.0, speed)), 3),
        reasoning_tier=round(max(0.1, min(1.0, reasoning)), 3),
        coding_tier=round(max(0.1, min(1.0, coding)), 3),
        multimodal=is_multimodal,
        supports_tools=supports_tools,
    )


class OllamaModelDiscovery(ModelDiscoveryProvider):
    """Scopre automaticamente i modelli installati e attivi in VRAM su Ollama."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = 2.5,
        cache_ttl_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._ttl = max(1.0, cache_ttl_seconds)
        self._transport = transport
        self._lock = asyncio.Lock()
        self._cached: DiscoverySnapshot | None = None
        self._cached_at = 0.0
        self._caps_cache: dict[str, dict[str, Any]] = {}

    @property
    def provider_name(self) -> str:
        return "ollama"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            follow_redirects=False,
            transport=self._transport,
        )

    async def discover(self, *, force_refresh: bool = False) -> DiscoverySnapshot:
        now = time.monotonic()
        if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
            return self._cached

        async with self._lock:
            now = time.monotonic()
            if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
                return self._cached

            try:
                async with self._client() as client:
                    tags_resp = await client.get("/api/tags")
                    if tags_resp.status_code != 200:
                        snap = DiscoverySnapshot(
                            ollama_available=False,
                            models=[],
                            error=f"Ollama ha restituito HTTP {tags_resp.status_code} su /api/tags.",
                        )
                        self._cached = snap
                        self._cached_at = time.monotonic()
                        return snap
                    tags_data = tags_resp.json()

                    # /api/ps opzionale: indica i modelli attualmente caricati in VRAM.
                    loaded_names: set[str] = set()
                    try:
                        ps_resp = await client.get("/api/ps")
                        if ps_resp.status_code == 200:
                            ps_data = ps_resp.json()
                            for item in ps_data.get("models", []) or []:
                                if isinstance(item, dict):
                                    nm = str(item.get("name") or item.get("model") or "").strip()
                                    if nm:
                                        loaded_names.add(nm)
                    except (httpx.HTTPError, ValueError):
                        pass
            except httpx.TimeoutException:
                snap = DiscoverySnapshot(
                    ollama_available=False,
                    models=[],
                    error="Timeout durante il rilevamento dei modelli su Ollama.",
                )
                self._cached = snap
                self._cached_at = time.monotonic()
                return snap
            except httpx.HTTPError:
                snap = DiscoverySnapshot(
                    ollama_available=False,
                    models=[],
                    error="Ollama non raggiungibile. Assicurati che sia avviato in locale.",
                )
                self._cached = snap
                self._cached_at = time.monotonic()
                return snap
            except ValueError:
                snap = DiscoverySnapshot(
                    ollama_available=False,
                    models=[],
                    error="Risposta JSON non valida ricevuta da Ollama (/api/tags).",
                )
                self._cached = snap
                self._cached_at = time.monotonic()
                return snap

            raw_models = tags_data.get("models")
            if not isinstance(raw_models, list):
                snap = DiscoverySnapshot(
                    ollama_available=False,
                    models=[],
                    error="Formato elenco modelli non valido ricevuto da Ollama.",
                )
                self._cached = snap
                self._cached_at = time.monotonic()
                return snap

            profiles: list[ModelProfile] = []
            seen: set[str] = set()
            async with self._client() as show_client:
                for item in raw_models:
                    if not isinstance(item, dict):
                        continue
                    raw_name = str(item.get("name") or item.get("model") or "").strip()
                    raw_digest = str(item.get("digest") or "")[:12]
                    cache_key = f"{raw_name}@{raw_digest}"
                    show_caps = self._caps_cache.get(cache_key)
                    if show_caps is None and raw_name and not _is_embedding_model(raw_name, str((item.get("details") or {}).get("family") or "")):
                        try:
                            sr = await show_client.post("/api/show", json={"model": raw_name})
                            if sr.status_code == 200:
                                sdata = sr.json()
                                if isinstance(sdata, dict):
                                    scaps = sdata.get("capabilities")
                                    scaps_l = [str(c).strip().lower() for c in scaps if isinstance(c, str)] if isinstance(scaps, list) else []
                                    sinfo = sdata.get("model_info") if isinstance(sdata.get("model_info"), dict) else {}
                                    show_caps = {
                                        "verified": True,
                                        "capabilities": scaps_l,
                                        "supports_vision": "vision" in scaps_l or any(
                                            isinstance(k, str) and ("vision" in k.lower() or "mmproj" in k.lower())
                                            for k in sinfo.keys()
                                        ),
                                        "supports_tools": "tools" in scaps_l,
                                        "supports_thinking": "thinking" in scaps_l,
                                    }
                                    self._caps_cache[cache_key] = show_caps
                        except (httpx.HTTPError, ValueError):
                            pass
                    profile = _infer_profile(
                        item,
                        loaded_names=loaded_names,
                        provider_name="ollama",
                        show_caps=show_caps,
                    )
                    if profile is None or profile.name in seen:
                        continue
                    seen.add(profile.name)
                    profiles.append(profile)

            snap = DiscoverySnapshot(
                ollama_available=True,
                models=profiles,
                error=None,
            )
            self._cached = snap
            self._cached_at = time.monotonic()
            return snap
