"""Endpoint API v1 autenticati per sistema Multi-Agente e Task Engine (JARVIS v0.4.0 F5)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.agents.orchestrator import TaskOrchestrator

router = APIRouter(tags=["agents"])


class TaskStepInput(BaseModel):
    id: str | None = None
    seq: int | None = Field(default=None, ge=1, le=50)
    agent_id: str = Field(default="personal_assistant", max_length=60)
    description: str = Field(..., min_length=1, max_length=600)
    tool_name: str | None = Field(default=None, max_length=80)
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    idempotent: bool = True
    max_retries: int = Field(default=1, ge=0, le=3)


class TaskCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=180)
    goal: str = Field(..., min_length=1, max_length=4000)
    priority: str = Field(default="medium", pattern="^(low|medium|high)$")
    conversation_id: str | None = None
    steps: list[TaskStepInput] | None = None
    auto_run: bool = False


class TaskResumeRequest(BaseModel):
    approval_id: str | None = None


def _get_orchestrator(request: Request) -> TaskOrchestrator:
    orch = getattr(request.app.state, "task_orchestrator", None)
    if orch is None:
        raise HTTPException(status_code=503, detail="TaskOrchestrator non inizializzato.")
    return orch


@router.get("/agents")
async def list_agents(request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    agents = orch.list_agents()
    return {"agents": agents, "count": len(agents)}


@router.get("/tasks")
async def list_tasks(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    tasks = orch.list_tasks(status=status, limit=limit)
    return {"tasks": tasks, "count": len(tasks)}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    detail = orch.get_task_detail(task_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Task non trovato.")
    return detail


@router.post("/tasks")
async def create_task(payload: TaskCreateRequest, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    raw_steps = [s.model_dump() for s in payload.steps] if payload.steps else None
    created = orch.create_task(
        title=payload.title,
        goal=payload.goal,
        priority=payload.priority,
        origin="user_ui",
        conversation_id=payload.conversation_id,
        steps=raw_steps,
    )
    if payload.auto_run:
        return await orch.execute_task(created["task"]["id"])
    return created


@router.post("/tasks/{task_id}/run")
async def run_task(task_id: str, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    try:
        return await orch.execute_task(task_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/tasks/{task_id}/pause")
async def pause_task(task_id: str, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    updated = orch.pause_task(task_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="Task non trovato.")
    return {"task": updated}


@router.post("/tasks/{task_id}/resume")
async def resume_task(task_id: str, payload: TaskResumeRequest, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    try:
        return await orch.execute_task(task_id, approval_id=payload.approval_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    updated = orch.cancel_task(task_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="Task non trovato.")
    return {"task": updated}
