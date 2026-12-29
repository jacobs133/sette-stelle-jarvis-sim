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


class OrchestrateGoalRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=4000)
    title: str | None = Field(default=None, max_length=180)
    priority: str = Field(default="medium", pattern="^(low|medium|high)$")
    conversation_id: str | None = None
    auto_run: bool = True


class PreviewStrategyRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=4000)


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


@router.post("/agents/preview-strategy")
async def preview_strategy(payload: PreviewStrategyRequest, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    return {"strategy": orch.preview_strategy(payload.goal, origin="user_ui")}


@router.post("/agents/orchestrate")
async def orchestrate_goal(payload: OrchestrateGoalRequest, request: Request) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    created = orch.plan_and_create_task(
        goal=payload.goal,
        title=payload.title,
        priority=payload.priority,
        origin="user_ui",
        conversation_id=payload.conversation_id,
    )
    if payload.auto_run:
        executed = await orch.execute_task(created["task"]["id"])
        return {**executed, "strategy": created["strategy"]}
    return created


@router.get("/agents/history")
async def list_agent_history(
    request: Request,
    agent_id: str | None = Query(default=None),
    limit: int = Query(default=80, ge=1, le=200),
) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    items = orch.list_agent_history(agent_id=agent_id, limit=limit)
    return {"history": items, "count": len(items)}


@router.get("/agents/messages")
async def list_agent_messages(
    request: Request,
    task_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
) -> dict[str, Any]:
    orch = _get_orchestrator(request)
    items = orch.list_agent_messages(task_id=task_id, limit=limit)
    return {"messages": items, "count": len(items)}


@router.get("/computer/status")
async def computer_status(request: Request) -> dict[str, Any]:
    import sys

    launcher = getattr(request.app.state, "app_launcher", None)
    registry = getattr(request.app.state, "tool_registry", None)
    browser = getattr(request.app.state, "browser_adapter", None)
    pm = getattr(request.app.state, "permission_manager", None)
    ks = getattr(request.app.state, "kill_switch", None)
    perception = getattr(request.app.state, "perception_engine", None)
    proactive = getattr(request.app.state, "proactive_engine", None)

    discovered: list[dict[str, Any]] = []
    if launcher is not None:
        try:
            apps = launcher.discover_apps()
            discovered = [a.to_dict() for a in apps[:24]]
            total_apps = len(apps)
        except Exception:
            total_apps = 0
    else:
        total_apps = 0

    tools_info: list[dict[str, Any]] = []
    if registry is not None:
        for t in registry.list_all():
            avail = t.availability()
            tools_info.append(
                {
                    "name": t.spec.name,
                    "title": t.spec.title,
                    "category": t.spec.category,
                    "read_only": t.spec.read_only,
                    "platform": t.spec.platform,
                    "available": avail.available,
                    "reason": avail.reason,
                }
            )

    browser_status: dict[str, Any] = {"available": False, "reason": "Browser adapter non inizializzato."}
    if browser is not None:
        status_fn = getattr(browser, "status", None)
        if callable(status_fn):
            try:
                browser_status = dict(status_fn())
            except Exception as exc:
                browser_status = {"available": False, "reason": str(exc)}

    pending_approvals = 0
    if pm is not None:
        list_fn = getattr(pm, "list_approvals", None)
        if callable(list_fn):
            try:
                pending_approvals = len(list_fn(status="pending", limit=100))
            except Exception:
                pending_approvals = 0

    scheduled_count = 0
    if proactive is not None:
        list_sched = getattr(proactive, "list_scheduled", None)
        if callable(list_sched):
            try:
                scheduled_count = len(list_sched(status="pending", limit=200))
            except Exception:
                scheduled_count = 0

    return {
        "platform": sys.platform,
        "kill_switch_active": bool(getattr(ks, "is_active", False)),
        "discovered_apps_count": total_apps,
        "discovered_apps_sample": discovered,
        "browser": browser_status,
        "tools": tools_info,
        "pending_approvals": pending_approvals,
        "perception_available": sys.platform == "win32" and perception is not None,
        "scheduled_count": scheduled_count,
    }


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
