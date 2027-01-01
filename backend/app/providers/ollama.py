"""Implementazione concreta di ModelProvider per Ollama locale.

Comunica esclusivamente con l'URL configurato lato server tramite HTTP REST
(nessun URL fornito dal client, nessun redirect automatico, nessun comando OS).
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

import httpx

from app.errors import (
    ModelNotFoundError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.observability.tracing import record_trace_event
from app.providers.base import (
    GenerationRequest,
    GenerationResult,
    ModelCapabilities,
    ModelProvider,
    ProviderHealth,
    ProviderStreamEvent,
    ProviderToolCall,
)

_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


class _ThinkingTagFilter:
    """Filtra blocchi ``<think>...</think>`` anche quando spezzati tra più chunk."""

    def __init__(self) -> None:
        self._in_think = False
        self._buffer = ""

    def _trailing_prefix_len(self, text: str, tag: str) -> int:
        lower = text.lower()
        max_len = min(len(text), len(tag) - 1)
        for length in range(max_len, 0, -1):
            if tag.startswith(lower[-length:]):
                return length
        return 0

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buffer += chunk
        output: list[str] = []

        while self._buffer:
            lower = self._buffer.lower()
            if self._in_think:
                close_idx = lower.find(_THINK_CLOSE)
                if close_idx != -1:
                    self._buffer = self._buffer[close_idx + len(_THINK_CLOSE) :]
                    self._in_think = False
                    continue
                keep = self._trailing_prefix_len(self._buffer, _THINK_CLOSE)
                self._buffer = self._buffer[-keep:] if keep else ""
                break

            open_idx = lower.find(_THINK_OPEN)
            if open_idx != -1:
                if open_idx > 0:
                    output.append(self._buffer[:open_idx])
                self._buffer = self._buffer[open_idx + len(_THINK_OPEN) :]
                self._in_think = True
                continue

            keep = self._trailing_prefix_len(self._buffer, _THINK_OPEN)
            if keep:
                output.append(self._buffer[:-keep])
                self._buffer = self._buffer[-keep:]
                break

            output.append(self._buffer)
            self._buffer = ""

        return "".join(output)

    def flush(self) -> str:
        if self._in_think:
            self._buffer = ""
            return ""
        remaining = self._buffer
        self._buffer = ""
        return remaining


def _strip_thinking_tags(text: str) -> str:
    flt = _ThinkingTagFilter()
    return flt.feed(text) + flt.flush()


def _model_matches(configured: str, installed: list[str]) -> bool:
    """Confronta il nome modello tollerando il tag implicito ``:latest``."""
    target = configured.strip()
    if target in installed:
        return True
    if ":" not in target and f"{target}:latest" in installed:
        return True
    if target.endswith(":latest") and target[: -len(":latest")] in installed:
        return True
    return False


class OllamaProvider(ModelProvider):
    """Adapter REST locale per Ollama (``GET /api/tags`` e ``POST /api/chat``)."""

    def __init__(
        self,
        *,
        base_url: str,
        default_model: str,
        health_timeout_seconds: float = 2.5,
        chat_timeout_seconds: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._default_model = default_model.strip()
        self._health_timeout = health_timeout_seconds
        self._chat_timeout = chat_timeout_seconds
        self._transport = transport

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def default_model(self) -> str:
        return self._default_model

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            follow_redirects=False,
            transport=self._transport,
        )

    @staticmethod
    def _serialize_message(m: object) -> dict[str, object]:
        role = getattr(m, "role", "user")
        content = getattr(m, "content", "")
        item: dict[str, object] = {"role": role, "content": content}
        images = tuple(getattr(m, "images", ()) or ())
        if images:
            item["images"] = [img for img in images if isinstance(img, str) and img.strip()]
        tool_calls = tuple(getattr(m, "tool_calls", ()) or ())
        if tool_calls:
            serialized_calls: list[dict[str, object]] = []
            for tc in tool_calls:
                serialized_calls.append(
                    {
                        "function": {
                            "name": tc.name,
                            "arguments": dict(tc.arguments or {}),
                        }
                    }
                )
            item["tool_calls"] = serialized_calls
        tool_name = getattr(m, "tool_name", None)
        if tool_name:
            item["tool_name"] = str(tool_name)
        return item

    @staticmethod
    def _parse_tool_calls(message_obj: dict[str, object]) -> tuple[ProviderToolCall, ...]:
        raw_calls = message_obj.get("tool_calls")
        if not isinstance(raw_calls, list):
            return ()
        parsed: list[ProviderToolCall] = []
        for idx, entry in enumerate(raw_calls):
            if not isinstance(entry, dict):
                continue
            fn = entry.get("function")
            if not isinstance(fn, dict):
                continue
            name = str(fn.get("name") or "").strip()
            if not name:
                continue
            raw_args = fn.get("arguments")
            if isinstance(raw_args, str):
                try:
                    loaded = json.loads(raw_args)
                    args = loaded if isinstance(loaded, dict) else {}
                except ValueError:
                    args = {}
            elif isinstance(raw_args, dict):
                args = dict(raw_args)
            else:
                args = {}
            call_id = entry.get("id")
            parsed.append(
                ProviderToolCall(
                    name=name,
                    arguments=args,
                    call_id=str(call_id) if call_id is not None else f"call_{idx}",
                )
            )
        return tuple(parsed)

    def _chat_payload(
        self, request: GenerationRequest, *, stream: bool
    ) -> tuple[str, dict[str, object]]:
        model_name = (request.model or self._default_model).strip()
        payload: dict[str, object] = {
            "model": model_name,
            "stream": stream,
            "messages": [self._serialize_message(m) for m in request.messages],
        }
        if request.tools:
            payload["tools"] = list(request.tools)
        if request.response_format is not None:
            payload["format"] = request.response_format
        if request.think is not None:
            payload["think"] = bool(request.think)
        options: dict[str, object] = {}
        if request.temperature is not None:
            options["temperature"] = max(0.0, min(2.0, float(request.temperature)))
        if request.num_ctx is not None:
            options["num_ctx"] = max(256, min(262_144, int(request.num_ctx)))
        if options:
            payload["options"] = options
        return model_name, payload

    async def show_model(self, model_name: str) -> ModelCapabilities:
        """Interroga POST /api/show su Ollama per rilevare capacità reali (vision, tools, thinking)."""
        clean = (model_name or self._default_model).strip()
        if not clean:
            return ModelCapabilities(model="", source="unavailable")
        try:
            async with self._client(self._health_timeout) as client:
                response = await client.post("/api/show", json={"model": clean})
        except httpx.HTTPError:
            return ModelCapabilities(model=clean, source="ollama_unreachable")
        if response.status_code != 200:
            return ModelCapabilities(model=clean, source=f"http_{response.status_code}")
        try:
            data = response.json()
        except ValueError:
            return ModelCapabilities(model=clean, source="invalid_json")
        if not isinstance(data, dict):
            return ModelCapabilities(model=clean, source="invalid_payload")

        caps_raw = data.get("capabilities")
        caps = tuple(str(c).strip().lower() for c in caps_raw if isinstance(c, str) and c.strip()) if isinstance(caps_raw, list) else ()
        details = data.get("details") if isinstance(data.get("details"), dict) else {}
        model_info = data.get("model_info") if isinstance(data.get("model_info"), dict) else {}
        family = str(details.get("family") or "unknown").strip().lower() or "unknown"
        param_size = str(details.get("parameter_size") or "").strip() or None

        ctx_len: int | None = None
        for k, v in model_info.items():
            if isinstance(k, str) and k.endswith(".context_length") and isinstance(v, (int, float)) and v > 0:
                ctx_len = int(v)
                break

        has_vision = "vision" in caps or any(
            isinstance(k, str) and ("vision" in k.lower() or "mmproj" in k.lower())
            for k in model_info.keys()
        )
        has_tools = "tools" in caps
        has_thinking = "thinking" in caps
        return ModelCapabilities(
            model=clean,
            capabilities=caps,
            supports_vision=has_vision,
            supports_tools=has_tools,
            supports_thinking=has_thinking,
            family=family,
            parameter_size=param_size,
            context_length=ctx_len,
            source="ollama_show",
        )

    async def list_models(self) -> list[str]:
        try:
            async with self._client(self._health_timeout) as client:
                response = await client.get("/api/tags")
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                "Ollama non ha risposto entro il tempo limite durante la verifica dei modelli."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                "Ollama non è raggiungibile. Assicurati che il servizio sia avviato in locale."
            ) from exc

        if response.status_code != 200:
            raise ProviderResponseError(
                f"Ollama ha restituito uno stato inatteso ({response.status_code})."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Risposta JSON non valida da Ollama (/api/tags).") from exc

        raw_models = payload.get("models")
        if not isinstance(raw_models, list):
            raise ProviderResponseError("Formato elenco modelli non valido da Ollama.")

        names: list[str] = []
        for item in raw_models:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                name = item["name"].strip()
                if name:
                    names.append(name)
        return names

    async def check_health(self) -> ProviderHealth:
        try:
            installed = await self.list_models()
        except (ProviderUnavailableError, ProviderTimeoutError):
            return ProviderHealth(
                provider=self.name,
                status="ollama_unreachable",
                available=False,
                model_available=False,
                configured_model=self._default_model,
                installed_models=[],
                message=(
                    "Backend operativo, ma Ollama non è raggiungibile. "
                    "Avvia Ollama sul computer e riprova."
                ),
            )
        except ProviderResponseError as exc:
            return ProviderHealth(
                provider=self.name,
                status="ollama_unreachable",
                available=False,
                model_available=False,
                configured_model=self._default_model,
                installed_models=[],
                message=f"Backend operativo, ma Ollama ha risposto in modo anomalo: {exc.message}",
            )

        if not _model_matches(self._default_model, installed):
            hint = (
                f"Modelli disponibili: {', '.join(installed)}."
                if installed
                else "Nessun modello installato al momento."
            )
            return ProviderHealth(
                provider=self.name,
                status="model_missing",
                available=True,
                model_available=False,
                configured_model=self._default_model,
                installed_models=installed,
                message=(
                    f"Ollama è attivo, ma il modello configurato '{self._default_model}' "
                    f"non è installato. {hint}"
                ),
            )

        return ProviderHealth(
            provider=self.name,
            status="model_ready",
            available=True,
            model_available=True,
            configured_model=self._default_model,
            installed_models=installed,
            message=f"Ollama operativo e modello '{self._default_model}' pronto.",
        )

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        model_name, payload = self._chat_payload(request, stream=False)
        image_count = sum(len(getattr(m, "images", ()) or ()) for m in request.messages)
        tool_count = len(request.tools or [])
        started = time.perf_counter()

        try:
            async with self._client(self._chat_timeout) as client:
                response = await client.post("/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            record_trace_event(
                event_type="observation",
                component="ollama",
                status="error",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                summary=f"Timeout chiamata Ollama ({model_name})",
                data={"model": model_name, "image_count": image_count, "tool_count": tool_count},
            )
            raise ProviderTimeoutError(
                "Ollama ha superato il tempo limite durante la generazione della risposta."
            ) from exc
        except httpx.HTTPError as exc:
            record_trace_event(
                event_type="observation",
                component="ollama",
                status="error",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                summary=f"Ollama non raggiungibile ({model_name})",
                data={"model": model_name, "image_count": image_count, "tool_count": tool_count},
            )
            raise ProviderUnavailableError(
                "Ollama non è raggiungibile. Avvia Ollama sul computer e riprova."
            ) from exc

        if response.status_code == 404:
            raise ModelNotFoundError(
                f"Il modello '{model_name}' non è installato in Ollama."
            )
        if response.status_code != 200:
            record_trace_event(
                event_type="observation",
                component="ollama",
                status="error",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                summary=f"Ollama HTTP {response.status_code} ({model_name})",
                data={"model": model_name, "status_code": response.status_code, "image_count": image_count},
            )
            raise ProviderResponseError(
                f"Errore di Ollama durante la generazione (HTTP {response.status_code})."
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Risposta JSON non valida da Ollama (/api/chat).") from exc

        message_obj = data.get("message")
        if not isinstance(message_obj, dict):
            raise ProviderResponseError("Ollama ha restituito una risposta vuota o inattesa.")

        tool_calls = self._parse_tool_calls(message_obj)
        raw_content = message_obj.get("content")
        content = _strip_thinking_tags(raw_content).strip() if isinstance(raw_content, str) else ""

        if not content and not tool_calls:
            raise ProviderResponseError("Ollama ha restituito una risposta vuota o inattesa.")

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        resolved_model = data.get("model") if isinstance(data.get("model"), str) else model_name
        record_trace_event(
            event_type="observation",
            component="ollama",
            status="ok",
            duration_ms=float(elapsed_ms),
            summary=f"Risposta Ollama ({resolved_model}, tool_calls={len(tool_calls)}, imgs={image_count})",
            data={
                "model": resolved_model,
                "duration_ms": elapsed_ms,
                "tool_calls": [tc.name for tc in tool_calls],
                "image_count": image_count,
                "response_format": "json" if request.response_format is not None else "text",
            },
        )
        return GenerationResult(
            text=content,
            provider=self.name,
            model=resolved_model,
            duration_ms=elapsed_ms,
            tool_calls=tool_calls,
        )

    @staticmethod
    def _accumulate_stream_tool_calls(
        acc: list[dict[str, object]],
        raw_calls: object,
    ) -> None:
        """Accumula frammenti incrementali di ``message.tool_calls`` ricevuti in streaming NDJSON."""
        if not isinstance(raw_calls, list):
            return
        for pos, entry in enumerate(raw_calls):
            if not isinstance(entry, dict):
                continue
            raw_idx = entry.get("index")
            idx = int(raw_idx) if isinstance(raw_idx, int) and raw_idx >= 0 else pos
            while len(acc) <= idx:
                acc.append({"name": "", "args_str": "", "args_dict": {}, "has_dict": False, "call_id": None})
            slot = acc[idx]
            if entry.get("id") is not None:
                slot["call_id"] = str(entry["id"])
            fn = entry.get("function")
            if not isinstance(fn, dict):
                continue
            fn_name = fn.get("name")
            if isinstance(fn_name, str) and fn_name.strip():
                existing = str(slot.get("name") or "")
                # Se il modello invia il nome completo ripetuto non concatenare due volte.
                if not existing or existing == fn_name.strip():
                    slot["name"] = fn_name.strip()
                elif fn_name.startswith(existing):
                    slot["name"] = fn_name.strip()
                else:
                    slot["name"] = (existing + fn_name).strip()
            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):
                merged = dict(slot.get("args_dict") or {})  # type: ignore[arg-type]
                merged.update(raw_args)
                slot["args_dict"] = merged
                slot["has_dict"] = True
            elif isinstance(raw_args, str):
                slot["args_str"] = str(slot.get("args_str") or "") + raw_args

    @staticmethod
    def _finalize_stream_tool_calls(acc: list[dict[str, object]]) -> tuple[ProviderToolCall, ...]:
        parsed: list[ProviderToolCall] = []
        for idx, slot in enumerate(acc):
            name = str(slot.get("name") or "").strip()
            if not name:
                continue
            if slot.get("has_dict"):
                args = dict(slot.get("args_dict") or {})  # type: ignore[arg-type]
            else:
                raw_str = str(slot.get("args_str") or "").strip()
                if raw_str:
                    try:
                        loaded = json.loads(raw_str)
                        args = loaded if isinstance(loaded, dict) else {}
                    except ValueError:
                        args = {}
                else:
                    args = {}
            call_id = slot.get("call_id")
            parsed.append(
                ProviderToolCall(
                    name=name,
                    arguments=args,
                    call_id=str(call_id) if call_id is not None else f"call_{idx}",
                )
            )
        return tuple(parsed)

    def stream_events(self, request: GenerationRequest) -> AsyncIterator[ProviderStreamEvent]:
        """Streaming NDJSON reale che emette testo visibile e ``tool_calls`` accumulati."""
        model_name, payload = self._chat_payload(request, stream=True)

        async def _event_stream() -> AsyncIterator[ProviderStreamEvent]:
            thinking_filter = _ThinkingTagFilter()
            emitted_visible = False
            saw_done = False
            resolved_model = model_name
            tool_acc: list[dict[str, object]] = []

            try:
                async with (
                    self._client(self._chat_timeout) as client,
                    client.stream("POST", "/api/chat", json=payload) as response,
                ):
                    if response.status_code == 404:
                        raise ModelNotFoundError(
                            f"Il modello '{model_name}' non è installato in Ollama."
                        )
                    if response.status_code != 200:
                        raise ProviderResponseError(
                            "Errore di Ollama durante lo streaming "
                            f"(HTTP {response.status_code})."
                        )

                    async for line in response.aiter_lines():
                        cleaned = line.strip()
                        if not cleaned:
                            continue

                        try:
                            data = json.loads(cleaned)
                        except ValueError as exc:
                            raise ProviderResponseError(
                                "Chunk NDJSON non valido ricevuto da Ollama.",
                                code="invalid_stream_chunk",
                            ) from exc

                        if not isinstance(data, dict):
                            raise ProviderResponseError(
                                "Formato chunk non valido ricevuto da Ollama.",
                                code="invalid_stream_chunk",
                            )

                        error_text = data.get("error")
                        if isinstance(error_text, str) and error_text.strip():
                            lower_error = error_text.lower()
                            if "not found" in lower_error:
                                raise ModelNotFoundError(
                                    f"Il modello '{model_name}' non è installato in Ollama."
                                )
                            raise ProviderResponseError(
                                "Ollama ha segnalato un errore durante la generazione.",
                                code="provider_stream_error",
                            )

                        chunk_model = data.get("model")
                        if isinstance(chunk_model, str) and chunk_model.strip():
                            resolved_model = chunk_model.strip()

                        message_obj = data.get("message")
                        if isinstance(message_obj, dict):
                            if "tool_calls" in message_obj and message_obj.get("tool_calls"):
                                self._accumulate_stream_tool_calls(tool_acc, message_obj.get("tool_calls"))
                            raw_delta = message_obj.get("content")
                            if isinstance(raw_delta, str) and raw_delta:
                                visible = thinking_filter.feed(raw_delta)
                                if visible:
                                    if not emitted_visible and not visible.strip():
                                        continue
                                    emitted_visible = True
                                    yield ProviderStreamEvent(kind="text", text=visible, model=resolved_model)

                        if data.get("done") is True:
                            saw_done = True
                            break
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(
                    "Ollama ha superato il tempo limite durante lo streaming della risposta."
                ) from exc
            except httpx.HTTPError as exc:
                raise ProviderUnavailableError(
                    "Connessione interrotta o Ollama non raggiungibile durante lo streaming."
                ) from exc

            if not saw_done:
                raise ProviderResponseError(
                    "Lo streaming di Ollama si è interrotto prima del completamento.",
                    code="incomplete_stream",
                )

            tail = thinking_filter.flush()
            if tail and (emitted_visible or tail.strip()):
                emitted_visible = True
                yield ProviderStreamEvent(kind="text", text=tail, model=resolved_model)

            final_calls = self._finalize_stream_tool_calls(tool_acc)
            if final_calls:
                yield ProviderStreamEvent(kind="tool_calls", tool_calls=final_calls, model=resolved_model)
            elif not emitted_visible:
                raise ProviderResponseError(
                    "Ollama ha restituito una risposta vuota.",
                    code="empty_stream_response",
                )
            yield ProviderStreamEvent(kind="done", model=resolved_model)

        return _event_stream()

    def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        inner = self.stream_events(request)

        async def _text_only() -> AsyncIterator[str]:
            emitted = False
            saw_tool_calls = False
            try:
                async for ev in inner:
                    if ev.kind == "text" and ev.text:
                        emitted = True
                        yield ev.text
                    elif ev.kind == "tool_calls" and ev.tool_calls:
                        saw_tool_calls = True
                if not emitted and saw_tool_calls:
                    return
            finally:
                aclose = getattr(inner, "aclose", None)
                if callable(aclose):
                    await aclose()

        return _text_only()
