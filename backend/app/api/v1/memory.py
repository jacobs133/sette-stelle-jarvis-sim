"""Endpoint REST per JARVIS Advanced Personal Memory (V4).

Espone CRUD completo, ricerca ibrida FTS5 + semantica, collegamenti nel grafo,
cronologia conversazioni separata, policy di auto-apprendimento, backup/ripristino,
verifica integrità ed export/import JSON.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.memory.base import ALL_MEMORY_KINDS, MemoryKind, MemoryRecord, MemoryStatus
from app.memory.experience_store import ALL_EXPERIENCE_KINDS, ALL_SCOPE_TYPES
from app.memory.sqlite_manager import SQLiteMemoryManager
from app.schemas.memory import (
    MemoryCreateRequest,
    MemoryImportRequest,
    MemoryItemDto,
    MemoryLinkCreateRequest,
    MemoryLinkDto,
    MemoryPolicyUpdateRequest,
    MemoryRestoreRequest,
    MemoryUpdateRequest,
)

router = APIRouter(prefix="/memory", tags=["memory"])


def _get_manager(request: Request) -> SQLiteMemoryManager:
    manager = getattr(request.app.state, "memory_manager", None)
    if not isinstance(manager, SQLiteMemoryManager):
        raise HTTPException(
            status_code=503,
            detail="La memoria personale persistente non è attiva in questa configurazione.",
        )
    return manager


def _to_dto(record: MemoryRecord) -> MemoryItemDto:
    return MemoryItemDto(
        id=record.id,
        kind=record.kind,
        title=record.title,
        content=record.content,
        source=record.source,
        epistemic_status=record.epistemic_status,
        confidence=record.confidence,
        importance=record.importance,
        sensitivity=record.sensitivity,
        status=record.status,
        project_id=record.project_id,
        conversation_id=record.conversation_id,
        source_message_id=record.source_message_id,
        supersedes_id=record.supersedes_id,
        superseded_by_id=record.superseded_by_id,
        valid_from=record.valid_from,
        valid_until=record.valid_until,
        event_date=record.event_date,
        tags=list(record.tags),
        access_count=record.access_count,
        last_accessed_at=record.last_accessed_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
        score=record.score,
        match_reason=record.match_reason,
    )


@router.get("/stats")
async def get_memory_stats(request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    return manager.get_stats()


@router.get("/items", response_model=list[MemoryItemDto])
async def list_memory_items(
    request: Request,
    q: str = Query(default=""),
    kind: MemoryKind | None = Query(default=None),
    status: MemoryStatus | None = Query(default=None),
    project_id: str | None = Query(default=None),
    include_superseded: bool = Query(default=True),
    include_sensitive: bool = Query(default=True),
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[MemoryItemDto]:
    manager = _get_manager(request)
    if q.strip():
        kinds = (kind,) if kind is not None else ALL_MEMORY_KINDS
        items = await manager.search_hybrid(
            q,
            project_id=project_id,
            kinds=kinds,
            limit=limit,
            include_sensitive=include_sensitive,
            include_superseded=include_superseded,
        )
        if status is not None:
            items = [m for m in items if m.status == status]
        return [_to_dto(m) for m in items]

    items = manager.list_memories(
        kind=kind,
        status=status,
        project_id=project_id,
        include_superseded=include_superseded,
        include_sensitive=include_sensitive,
        limit=limit,
    )
    return [_to_dto(m) for m in items]


@router.get("/recall")
async def recall_topic(
    request: Request,
    topic: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=12, ge=1, le=40),
) -> dict[str, object]:
    manager = _get_manager(request)
    items = await manager.search_hybrid(
        topic,
        limit=limit,
        include_sensitive=False,
        include_superseded=True,
    )
    return {"topic": topic, "count": len(items), "items": [_to_dto(m).model_dump() for m in items]}


@router.get("/items/{memory_id}", response_model=MemoryItemDto)
async def get_memory_item(memory_id: str, request: Request) -> MemoryItemDto:
    manager = _get_manager(request)
    item = manager.get_memory(memory_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Ricordo non trovato.")
    return _to_dto(item)


@router.post("/items", response_model=MemoryItemDto, status_code=201)
async def create_memory_item(payload: MemoryCreateRequest, request: Request) -> MemoryItemDto:
    manager = _get_manager(request)
    try:
        record = await manager.create_memory(
            kind=payload.kind,
            title=payload.title,
            content=payload.content,
            source=payload.source,
            epistemic_status=payload.epistemic_status,
            confidence=payload.confidence,
            importance=payload.importance,
            sensitivity=payload.sensitivity,
            project_id=payload.project_id,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            event_date=payload.event_date,
            tags=payload.tags,
            supersedes_id=payload.supersedes_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_dto(record)


@router.patch("/items/{memory_id}", response_model=MemoryItemDto)
async def update_memory_item(
    memory_id: str,
    payload: MemoryUpdateRequest,
    request: Request,
) -> MemoryItemDto:
    manager = _get_manager(request)
    fields = payload.model_dump(exclude_unset=True)
    updated = manager.update_memory(memory_id, **fields)
    if updated is None:
        raise HTTPException(status_code=404, detail="Ricordo non trovato.")
    return _to_dto(updated)


@router.delete("/items/{memory_id}")
async def delete_memory_item(memory_id: str, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    if not manager.delete_memory(memory_id):
        raise HTTPException(status_code=404, detail="Ricordo non trovato.")
    return {"deleted": True, "id": memory_id}


@router.delete("/categories/{kind}")
async def delete_memory_category(kind: MemoryKind, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    count = manager.delete_category(kind)
    return {"deleted": count, "kind": kind}


@router.delete("/all")
async def wipe_all_memory(
    request: Request,
    confirm: bool = Query(default=False),
    include_conversations: bool = Query(default=False),
) -> dict[str, object]:
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Conferma esplicita richiesta (confirm=true) per cancellare la memoria.",
        )
    manager = _get_manager(request)
    return manager.wipe_all(include_conversations=include_conversations)


@router.get("/links", response_model=list[MemoryLinkDto])
async def list_memory_links(
    request: Request,
    memory_id: str | None = Query(default=None),
) -> list[MemoryLinkDto]:
    manager = _get_manager(request)
    links = manager.get_links_for_memory(memory_id) if memory_id else manager.list_all_links()
    return [
        MemoryLinkDto(
            id=lnk.id,
            source_id=lnk.source_id,
            target_id=lnk.target_id,
            relation=lnk.relation,
            weight=lnk.weight,
            reason=lnk.reason,
            created_at=lnk.created_at,
        )
        for lnk in links
    ]


@router.post("/links", response_model=MemoryLinkDto, status_code=201)
async def create_memory_link(payload: MemoryLinkCreateRequest, request: Request) -> MemoryLinkDto:
    manager = _get_manager(request)
    lnk = manager.create_link(
        source_id=payload.source_id,
        target_id=payload.target_id,
        relation=payload.relation,
        weight=payload.weight,
        reason=payload.reason,
    )
    if lnk is None:
        raise HTTPException(status_code=400, detail="Impossibile creare il collegamento richiesto.")
    return MemoryLinkDto(
        id=lnk.id,
        source_id=lnk.source_id,
        target_id=lnk.target_id,
        relation=lnk.relation,
        weight=lnk.weight,
        reason=lnk.reason,
        created_at=lnk.created_at,
    )


@router.delete("/links/{link_id}")
async def delete_memory_link(link_id: str, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    if not manager.delete_link(link_id):
        raise HTTPException(status_code=404, detail="Collegamento non trovato.")
    return {"deleted": True, "id": link_id}


@router.get("/policy")
async def get_memory_policy(request: Request) -> dict[str, object]:
    return _get_manager(request).get_policy()


@router.post("/policy")
async def update_memory_policy(
    payload: MemoryPolicyUpdateRequest,
    request: Request,
) -> dict[str, object]:
    manager = _get_manager(request)
    patch = payload.model_dump(exclude_unset=True)
    return manager.update_policy(patch)


@router.get("/backups")
async def list_backups(request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    return {"backups_dir": str(manager.backups_dir), "items": manager.list_backups()}


@router.post("/backups")
async def create_backup(request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    path = manager.create_backup(reason="manual")
    return {"created": path.name, "items": manager.list_backups()}


@router.post("/backups/restore")
async def restore_backup(payload: MemoryRestoreRequest, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    try:
        return manager.restore_backup(payload.backup_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/integrity")
async def check_memory_integrity(request: Request) -> dict[str, object]:
    return _get_manager(request).check_integrity()


@router.get("/export")
async def export_memory(
    request: Request,
    include_conversations: bool = Query(default=True),
) -> dict[str, object]:
    return _get_manager(request).export_data(include_conversations=include_conversations)


@router.post("/import")
async def import_memory(payload: MemoryImportRequest, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    try:
        return manager.import_data(payload.payload, replace=payload.replace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/extractions/status")
async def get_extraction_status(request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    stats = manager.conversations.get_extraction_stats()
    pending = manager.conversations.list_pending_extractions(limit=20)
    return {
        "stats": stats,
        "pending_preview": [
            {
                "id": m.id,
                "conversation_id": m.conversation_id,
                "status": m.extraction_status,
                "attempts": m.extraction_attempts,
                "error": m.extraction_error,
                "created_at": m.created_at,
                "content_length": len(m.content),
            }
            for m in pending
        ],
    }


@router.post("/extractions/retry")
async def retry_failed_extractions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, int]:
    manager = _get_manager(request)
    return manager.retry_pending_extractions(limit=limit)


@router.get("/messages/{message_id}")
async def get_archived_message(message_id: str, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    msg = manager.conversations.get_message(message_id)
    if msg is None:
        raise HTTPException(status_code=404, detail="Messaggio archiviato non trovato.")
    return {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "role": msg.role,
        "content": msg.content,
        "provider": msg.provider,
        "model": msg.model,
        "input_mode": msg.input_mode,
        "seq": msg.seq,
        "metadata": msg.metadata or {},
        "extraction_status": msg.extraction_status,
        "extraction_attempts": msg.extraction_attempts,
        "extraction_error": msg.extraction_error,
        "extracted_count": msg.extracted_count,
        "extracted_at": msg.extracted_at,
        "created_at": msg.created_at,
    }


@router.get("/conversations")
async def list_stored_conversations(
    request: Request,
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[dict[str, object]]:
    manager = _get_manager(request)
    return [
        {
            "id": c.id,
            "title": c.title,
            "project_id": c.project_id,
            "topics": list(c.topics),
            "message_count": c.message_count,
            "created_at": c.created_at,
            "updated_at": c.updated_at,
        }
        for c in manager.conversations.list_conversations(limit=limit)
    ]


@router.get("/conversations/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: str,
    request: Request,
    limit: int | None = Query(default=None, ge=1, le=10000),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, object]]:
    manager = _get_manager(request)
    return [
        {
            "id": m.id,
            "conversation_id": m.conversation_id,
            "role": m.role,
            "content": m.content,
            "provider": m.provider,
            "model": m.model,
            "input_mode": m.input_mode,
            "seq": m.seq,
            "metadata": m.metadata or {},
            "extraction_status": m.extraction_status,
            "extraction_attempts": m.extraction_attempts,
            "extraction_error": m.extraction_error,
            "extracted_count": m.extracted_count,
            "extracted_at": m.extracted_at,
            "created_at": m.created_at,
        }
        for m in manager.conversations.get_messages(conversation_id, limit=limit, offset=offset)
    ]


@router.delete("/conversations/{conversation_id}")
async def delete_stored_conversation(conversation_id: str, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    if not manager.conversations.delete_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="Conversazione non trovata.")
    return {"deleted": True, "id": conversation_id}


# --- Esperienze operative e apprendimento continuo (v0.5.2) ---


class ExperienceCreateRequest(BaseModel):
    kind: str = Field(default="workaround", max_length=32)
    situation: str = Field(default="", max_length=1000)
    goal: str = Field(..., min_length=2, max_length=600)
    solution: str = Field(default="", max_length=800)
    error_summary: str = Field(default="", max_length=800)
    identified_cause: str = Field(default="", max_length=600)
    component: str = Field(default="general", max_length=80)
    environment_scope: str = Field(default="windows_local", max_length=80)
    limitations: str = Field(default="", max_length=500)
    scope_type: str = Field(default="situational", max_length=32)
    tools_used: list[str] = Field(default_factory=list, max_length=15)


class ExperienceUpdateRequest(BaseModel):
    solution: str | None = Field(default=None, max_length=800)
    limitations: str | None = Field(default=None, max_length=500)
    identified_cause: str | None = Field(default=None, max_length=600)
    scope_type: str | None = Field(default=None, max_length=32)
    status: str | None = Field(default=None, max_length=32)


class ExperienceFeedbackRequest(BaseModel):
    text: str = Field(..., min_length=2, max_length=1000)
    goal_context: str = Field(default="", max_length=400)
    related_tool: str = Field(default="", max_length=120)
    environment_scope: str = Field(default="windows_local", max_length=80)
    override_scope_type: str | None = Field(default=None, max_length=32)


@router.get("/experiences/stats")
async def get_experience_stats(request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    return manager.experiences.get_stats()


@router.get("/experiences/strategies")
async def list_experience_strategies(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, object]]:
    manager = _get_manager(request)
    return [s.to_dict() for s in manager.experiences.list_strategy_stats(limit=limit)]


@router.get("/experiences/proposals")
async def list_improvement_proposals(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, object]]:
    manager = _get_manager(request)
    return manager.experiences.list_proposals(limit=limit)


@router.delete("/experiences/proposals/{prop_id}")
async def delete_improvement_proposal(prop_id: str, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    if not manager.experiences.delete_proposal(prop_id):
        raise HTTPException(status_code=404, detail="Proposta non trovata.")
    return {"deleted": True, "id": prop_id}


@router.get("/experiences")
async def list_experiences(
    request: Request,
    q: str = Query(default=""),
    kind: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, object]]:
    manager = _get_manager(request)
    if kind is not None and kind not in ALL_EXPERIENCE_KINDS:
        raise HTTPException(status_code=400, detail="Tipo esperienza non valido.")
    if q.strip() and kind is None:
        items = manager.experiences.retrieve_relevant(q.strip(), limit=min(limit, 50), min_similarity=0.14)
        if items:
            return [r.to_dict() for r in items]
    return [
        r.to_dict()
        for r in manager.experiences.list_experiences(
            kind=kind,
            search=q.strip() or None,
            include_archived=include_archived,
            limit=limit,
        )
    ]


@router.post("/experiences")
async def create_experience(payload: ExperienceCreateRequest, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    safe_kind = payload.kind if payload.kind in ALL_EXPERIENCE_KINDS else "workaround"
    safe_scope = payload.scope_type if payload.scope_type in ALL_SCOPE_TYPES else "situational"
    rec = manager.experiences.record_experience(
        kind=safe_kind,  # type: ignore[arg-type]
        situation=payload.situation or payload.goal,
        goal=payload.goal,
        tools_used=tuple(payload.tools_used),
        outcome_status="user_recorded",
        solution=payload.solution,
        error_summary=payload.error_summary,
        identified_cause=payload.identified_cause,
        component=payload.component,
        environment_scope=payload.environment_scope,
        limitations=payload.limitations,
        scope_type=safe_scope,  # type: ignore[arg-type]
        epistemic_status="user_correction",
    )
    if rec is None:
        raise HTTPException(
            status_code=400,
            detail="Esperienza bloccata: contiene credenziali o dati sensibili ristretti.",
        )
    return rec.to_dict()


@router.post("/experiences/feedback")
async def submit_experience_feedback(
    payload: ExperienceFeedbackRequest,
    request: Request,
) -> dict[str, object]:
    manager = _get_manager(request)
    override = payload.override_scope_type if payload.override_scope_type in ALL_SCOPE_TYPES else None
    return manager.experiences.record_user_feedback(
        payload.text,
        goal_context=payload.goal_context,
        related_tool=payload.related_tool,
        environment_scope=payload.environment_scope,
        override_scope_type=override,  # type: ignore[arg-type]
    )


@router.patch("/experiences/{exp_id}")
async def update_experience(
    exp_id: str,
    payload: ExperienceUpdateRequest,
    request: Request,
) -> dict[str, object]:
    manager = _get_manager(request)
    scope = payload.scope_type if payload.scope_type in ALL_SCOPE_TYPES else None
    status = payload.status if payload.status in ("active", "superseded", "archived", "deleted") else None
    try:
        updated = manager.experiences.update_experience(
            exp_id,
            solution=payload.solution,
            limitations=payload.limitations,
            identified_cause=payload.identified_cause,
            scope_type=scope,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Esperienza non trovata.")
    return updated.to_dict()


@router.delete("/experiences/{exp_id}")
async def delete_experience(exp_id: str, request: Request) -> dict[str, object]:
    manager = _get_manager(request)
    if not manager.experiences.delete_experience(exp_id):
        raise HTTPException(status_code=404, detail="Esperienza non trovata.")
    return {"deleted": True, "id": exp_id}
