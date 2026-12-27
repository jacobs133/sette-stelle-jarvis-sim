"""Endpoint API v1 autenticati per Tool Ecosystem e Kill Switch globale (JARVIS v0.4.0 F3)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.tools.engine import ToolExecutionEngine

router = APIRouter(prefix="/tools", tags=["tools"])


class ToolInvokeRequest(BaseModel):
    tool_name: str = Field(..., min_length=2, max_length=80)
    args: dict[str, Any] = Field(default_factory=dict)
    approval_id: str | None = None
    task_id: str | None = None
    tainted: bool = False
    taint_sources: list[str] = Field(default_factory=list)
    timeout_s: float | None = Field(default=None, ge=1.0, le=300.0)
    reason: str = Field(default="", max_length=400)


class KillSwitchTriggerRequest(BaseModel):
    reason: str = Field(default="Arresto di emergenza attivato dall'utente", max_length=300)


def _get_engine(request: Request) -> ToolExecutionEngine:
    engine = getattr(request.app.state, "tool_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="ToolExecutionEngine non inizializzato.")
    return engine


@router.get("")
async def list_tools(request: Request) -> dict[str, Any]:
    engine = _get_engine(request)
    return {
        "tools": engine.registry.list_catalog(),
        "kill_switch": engine.kill_switch.status(),
    }


@router.post("/invoke")
async def invoke_tool(payload: ToolInvokeRequest, request: Request) -> dict[str, Any]:
    engine = _get_engine(request)
    res = await engine.invoke(
        payload.tool_name,
        payload.args,
        actor="user_ui",
        agent_id="user_ui",
        task_id=payload.task_id,
        approval_id=payload.approval_id,
        tainted=payload.tainted,
        taint_sources=tuple(payload.taint_sources),
        timeout_s=payload.timeout_s,
        reason=payload.reason,
    )
    return res.to_dict()


@router.get("/invocations")
async def list_invocations(
    request: Request,
    limit: int = Query(default=60, ge=1, le=200),
    tool_name: str | None = Query(default=None),
    task_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    ops = request.app.state.ops_store
    items = ops.list_tool_invocations(limit=limit, tool_name=tool_name, task_id=task_id, status=status)
    return {"items": items, "count": len(items)}


@router.get("/kill-switch")
async def kill_switch_status(request: Request) -> dict[str, Any]:
    engine = _get_engine(request)
    return engine.kill_switch.status()


@router.post("/kill-switch")
async def trigger_kill_switch(payload: KillSwitchTriggerRequest, request: Request) -> dict[str, Any]:
    engine = _get_engine(request)
    return await engine.kill_switch.trigger(reason=payload.reason, actor="user_ui")


@router.post("/kill-switch/reset")
async def reset_kill_switch(request: Request) -> dict[str, Any]:
    engine = _get_engine(request)
    return engine.kill_switch.reset(actor="user_ui")
