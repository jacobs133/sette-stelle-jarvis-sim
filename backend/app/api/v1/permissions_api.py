"""Endpoint REST autenticati per il Permission Manager & Path Guard (JARVIS v0.4.0 F2)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.security.permissions import (
    PermissionError as JarvisPermissionError,
    PermissionManager,
    PermissionRequest,
)

router = APIRouter(prefix="/permissions", tags=["permissions"])


def _get_manager(request: Request) -> PermissionManager:
    mgr = getattr(request.app.state, "permission_manager", None)
    if not isinstance(mgr, PermissionManager):
        raise HTTPException(status_code=503, detail="Permission Manager non inizializzato.")
    return mgr


class PolicyUpdatePayload(BaseModel):
    decision: Literal["allow", "ask", "deny"]
    requires_confirmation: bool | None = None
    rate_limit_per_min: int | None = Field(default=None, ge=1, le=6000)
    allowlist: list[str] | None = None
    description: str | None = Field(default=None, max_length=300)
    agent_id: str | None = Field(default=None, max_length=80)


class GrantCreatePayload(BaseModel):
    scope: str = Field(..., min_length=1, max_length=64)
    target_pattern: str = Field(..., min_length=1, max_length=512)
    risk_level: Literal["low", "medium", "high"] = "low"
    agent_id: str | None = Field(default=None, max_length=80)
    expires_in_seconds: int | None = Field(default=None, ge=1, le=30 * 86400)
    persistent: bool = False
    max_uses: int | None = Field(default=None, ge=1, le=10000)
    note: str | None = Field(default=None, max_length=300)


class ApprovalDecisionPayload(BaseModel):
    approve: bool
    channel: Literal["ui", "voice", "agent", "api_auto"] = "ui"
    allow_always: bool = False
    note: str | None = Field(default=None, max_length=300)


class PermissionEvaluatePayload(BaseModel):
    operation: str = Field(..., min_length=1, max_length=120)
    target_summary: str = Field(..., min_length=1, max_length=512)
    target_path: str | None = Field(default=None, max_length=1024)
    agent_id: str = Field(default="jarvis", max_length=80)
    tainted: bool = False
    taint_sources: list[str] = Field(default_factory=list)
    claimed_risk: str | None = Field(default=None, max_length=16)


class PathCheckPayload(BaseModel):
    path: str = Field(..., min_length=1, max_length=1024)
    mode: Literal["read", "write", "delete", "list"] = "read"


@router.get("/status")
async def get_permissions_status(request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    return mgr.status_snapshot()


@router.get("/policies")
async def list_policies(request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    policies = mgr.list_policies()
    return {"policies": policies, "total": len(policies)}


@router.put("/policies/{scope}")
async def update_policy(scope: str, payload: PolicyUpdatePayload, request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    try:
        saved = mgr.update_policy(
            scope=scope,
            decision=payload.decision,
            requires_confirmation=payload.requires_confirmation,
            rate_limit_per_min=payload.rate_limit_per_min,
            allowlist=payload.allowlist,
            description=payload.description,
            agent_id=payload.agent_id,
            actor="user_ui",
            tainted=False,
        )
    except JarvisPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"policy": saved}


@router.get("/grants")
async def list_grants(
    request: Request,
    include_inactive: bool = Query(default=False),
) -> dict[str, Any]:
    mgr = _get_manager(request)
    grants = mgr.list_grants(include_inactive=include_inactive)
    return {"grants": grants, "total": len(grants)}


@router.post("/grants")
async def create_grant(payload: GrantCreatePayload, request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    try:
        created = mgr.create_grant(
            scope=payload.scope,
            target_pattern=payload.target_pattern,
            risk_level=payload.risk_level,
            agent_id=payload.agent_id,
            expires_in_seconds=payload.expires_in_seconds,
            persistent=payload.persistent,
            max_uses=payload.max_uses,
            note=payload.note,
            granted_by="user_ui",
            tainted=False,
        )
    except JarvisPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"grant": created}


@router.delete("/grants/{grant_id}")
async def revoke_grant(grant_id: str, request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    ok = mgr.revoke_grant(grant_id, actor="user_ui")
    if not ok:
        raise HTTPException(status_code=404, detail="Grant non trovato o già revocato.")
    return {"revoked": True, "grant_id": grant_id}


@router.post("/grants/revoke-all")
async def revoke_all_grants(request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    count = mgr.revoke_all_grants(actor="user_ui")
    return {"revoked_count": count}


@router.get("/approvals")
async def list_approvals(
    request: Request,
    status: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=100, ge=1, le=300),
) -> dict[str, Any]:
    mgr = _get_manager(request)
    approvals = mgr.list_approvals(status=status, limit=limit)
    return {"approvals": approvals, "total": len(approvals)}


@router.post("/approvals/{approval_id}/decision")
async def decide_approval(
    approval_id: str,
    payload: ApprovalDecisionPayload,
    request: Request,
) -> dict[str, Any]:
    mgr = _get_manager(request)
    decided_by = "user_ui" if payload.channel == "ui" else f"channel:{payload.channel}"
    try:
        updated = mgr.decide_approval(
            approval_id,
            approve=payload.approve,
            channel=payload.channel,
            decided_by=decided_by,
            allow_always=payload.allow_always,
            note=payload.note,
        )
    except JarvisPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"approval": updated}


@router.post("/evaluate")
async def evaluate_permission_dry_run(
    payload: PermissionEvaluatePayload,
    request: Request,
) -> dict[str, Any]:
    """Simula la valutazione deterministica del backend senza eseguire alcuna operazione."""
    mgr = _get_manager(request)
    result = mgr.evaluate(
        PermissionRequest(
            operation=payload.operation,
            target_summary=payload.target_summary,
            target_path=payload.target_path,
            actor="ui_preview",
            agent_id=payload.agent_id,
            tainted=payload.tainted,
            taint_sources=tuple(payload.taint_sources),
            claimed_risk=payload.claimed_risk,
            create_approval_if_needed=False,
        )
    )
    return result.to_dict()


@router.post("/path-check")
async def check_path_guard(payload: PathCheckPayload, request: Request) -> dict[str, Any]:
    """Verifica un percorso tramite il Path Guard senza accedere ai contenuti su disco."""
    mgr = _get_manager(request)
    verdict = mgr.path_guard.validate(payload.path, mode=payload.mode)
    return verdict.to_dict()


class AllowedRootsPayload(BaseModel):
    roots: list[str] = Field(default_factory=list, max_length=32)


@router.get("/allowed-roots")
async def get_allowed_roots(request: Request) -> dict[str, Any]:
    mgr = _get_manager(request)
    return {"allowed_roots": mgr.path_guard.allowed_roots}


@router.put("/allowed-roots")
async def set_allowed_roots(payload: AllowedRootsPayload, request: Request) -> dict[str, Any]:
    """Aggiorna e persiste le cartelle locali autorizzate dal Path Guard."""
    mgr = _get_manager(request)
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in payload.roots:
        item = raw.strip()
        if item and "\x00" not in item and item not in seen:
            seen.add(item)
            cleaned.append(item)
    mgr.configure(allowed_roots=cleaned)
    settings_store = getattr(request.app.state, "app_settings_store", None)
    if settings_store is not None and hasattr(settings_store, "save"):
        try:
            settings_store.save({"security": {"allowed_roots": cleaned}})
        except Exception:
            pass
    audit = getattr(request.app.state, "audit_service", None)
    if audit is not None:
        audit.record(
            event_type="security.allowed_roots_updated",
            outcome="updated",
            actor="user_ui",
            severity="info",
            target_summary="security.allowed_roots",
            metadata={"count": len(cleaned)},
        )
    return {"allowed_roots": mgr.path_guard.allowed_roots}
