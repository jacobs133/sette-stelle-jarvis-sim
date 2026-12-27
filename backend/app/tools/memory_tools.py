"""Adattatori Memoria Personale integrati con il vero MemoryManager (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from app.memory.base import MemoryManager, MemoryRetrievalRequest
from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec


class MemoryReadTool(ToolAdapter):
    def __init__(self, memory: MemoryManager) -> None:
        self._memory = memory
        self._spec = ToolSpec(
            name="memory.read",
            title="Cerca memoria personale",
            description="Recupera ricordi pertinenti dalla memoria personale locale SQLite.",
            category="memory",
            read_only=True,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["query"], "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if self._memory.persistent:
            return ToolAvailability(available=True)
        return ToolAvailability(available=False, reason="Memoria SQLite persistente non attiva.")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        if not str(args.get("query") or "").strip():
            raise ToolExecutionError("Parametro 'query' obbligatorio.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args["query"]).strip()
        limit = max(1, min(20, int(args.get("limit", 8))))
        mctx = await self._memory.retrieve_context(MemoryRetrievalRequest(conversation_id=ctx.task_id or "tool", query=query, limit=limit))
        items = [{"id": r.id, "kind": r.kind, "title": r.title, "content": r.content, "confidence": r.confidence, "status": r.status} for r in mctx.items]
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Trovati {len(items)} ricordi per '{query}'", data={"items": items, "count": len(items)})


class MemoryWriteTool(ToolAdapter):
    def __init__(self, memory: MemoryManager) -> None:
        self._memory = memory
        self._spec = ToolSpec(
            name="memory.write",
            title="Salva ricordo",
            description="Salva una nota strutturata nella memoria personale locale (mai in caso di taint critico non confermato).",
            category="memory",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["title", "content"], "properties": {"title": {"type": "string"}, "content": {"type": "string"}, "kind": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if self._memory.persistent and hasattr(self._memory, "add_memory"):
            return ToolAvailability(available=True)
        return ToolAvailability(available=False, reason="Memoria SQLite persistente non attiva.")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        if not str(args.get("title") or "").strip() or not str(args.get("content") or "").strip():
            raise ToolExecutionError("Parametri 'title' e 'content' obbligatori.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        add_fn = getattr(self._memory, "add_memory", None)
        if not callable(add_fn):
            return ToolResult(ok=False, tool_name=self.spec.name, status="unavailable", summary="Scrittura memoria non supportata dal backend attivo.")
        title = str(args["title"]).strip()[:180]
        content = str(args["content"]).strip()[:2000]
        kind = str(args.get("kind") or "semantic").strip().lower()
        try:
            rec = await asyncio.to_thread(
                add_fn,
                kind=kind,
                title=title,
                content=content,
                source=f"tool:{ctx.agent_id}",
                epistemic_status="inference" if ctx.tainted else "stated_fact",
            )
            rec_id = getattr(rec, "id", None) or (rec.get("id") if isinstance(rec, dict) else None)
            return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Ricordo salvato: {title}", data={"id": rec_id, "title": title, "kind": kind})
        except TypeError as exc:
            raise ToolExecutionError(f"Firma add_memory non compatibile: {exc}", code="memory_api_mismatch")


class MemoryDeleteTool(ToolAdapter):
    def __init__(self, memory: MemoryManager) -> None:
        self._memory = memory
        self._spec = ToolSpec(
            name="memory.delete",
            title="Elimina ricordo",
            description="Elimina un ricordo locale identificato da memory_id.",
            category="memory",
            read_only=False,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["memory_id"], "properties": {"memory_id": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if self._memory.persistent and hasattr(self._memory, "delete_memory"):
            return ToolAvailability(available=True)
        return ToolAvailability(available=False, reason="Memoria SQLite persistente non attiva.")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        if not str(args.get("memory_id") or "").strip():
            raise ToolExecutionError("Parametro 'memory_id' obbligatorio.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        del_fn = getattr(self._memory, "delete_memory", None)
        if not callable(del_fn):
            return ToolResult(ok=False, tool_name=self.spec.name, status="unavailable", summary="Eliminazione memoria non disponibile.")
        memory_id = str(args["memory_id"]).strip()
        deleted = bool(await asyncio.to_thread(del_fn, memory_id))
        return ToolResult(ok=deleted, tool_name=self.spec.name, status="succeeded" if deleted else "failed", summary="Ricordo eliminato" if deleted else "Ricordo non trovato", data={"memory_id": memory_id, "deleted": deleted})


def build_memory_tools(memory: MemoryManager) -> list[ToolAdapter]:
    return [MemoryReadTool(memory), MemoryWriteTool(memory), MemoryDeleteTool(memory)]
