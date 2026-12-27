"""Adattatori Developer & Git locali confinati da PathGuard (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.security.path_guard import PathGuard
from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.lifecycle import KillSwitchController, terminate_process_tree


def _validate_repo(path_guard: PathGuard, raw: Any) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ToolExecutionError("Parametro 'path' del repository obbligatorio.", code="missing_arg")
    res = path_guard.validate(raw.strip(), mode="read", must_exist=True)
    if not res.allowed or not res.canonical_path:
        raise ToolExecutionError(f"Path Guard: {res.reason}", code=res.violation_code or "path_blocked")
    p = Path(res.canonical_path)
    if not p.is_dir():
        raise ToolExecutionError("Il percorso del repository deve essere una directory.", code="not_a_directory")
    return p


async def _run_argv(
    argv: list[str],
    *,
    cwd: Path,
    timeout_s: float,
    kill_switch: KillSwitchController,
) -> dict[str, Any]:
    def _exec() -> dict[str, Any]:
        proc = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False)
        kill_switch.register_subprocess(proc)
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
            return {"exit_code": int(proc.returncode or 0), "stdout": (stdout or "")[:16000], "stderr": (stderr or "")[:8000]}
        except subprocess.TimeoutExpired:
            terminate_process_tree(proc)
            raise ToolExecutionError(f"Comando interrotto per timeout ({timeout_s:.1f}s).", code="dev_timeout")
        finally:
            kill_switch.unregister_subprocess(proc)

    return await asyncio.to_thread(_exec)


class DevInspectTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="dev.inspect",
            title="Ispeziona progetto",
            description="Rileva struttura e file di configurazione principali di un progetto autorizzato.",
            category="dev",
            read_only=True,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        if not isinstance(args.get("path"), str) or not str(args.get("path")).strip():
            raise ToolExecutionError("Parametro 'path' obbligatorio.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        repo = _validate_repo(self._guard, args.get("path"))
        markers = [name for name in ("package.json", "pyproject.toml", "Cargo.toml", "README.md", ".git", "vite.config.ts") if (repo / name).exists()]
        top_entries = sorted(p.name for p in list(repo.iterdir())[:60])
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Progetto {repo.name}: {len(markers)} marker rilevati", data={"path": str(repo), "markers": markers, "top_entries": top_entries}, canonical_path=str(repo))


class _BaseGitTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController, spec: ToolSpec) -> None:
        self._guard = path_guard
        self._kill_switch = kill_switch
        self._spec = spec

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if shutil.which("git"):
            return ToolAvailability(available=True)
        return ToolAvailability(available=False, reason="git non è installato su questo sistema.")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        if not isinstance(args.get("path"), str) or not str(args.get("path")).strip():
            raise ToolExecutionError("Parametro 'path' obbligatorio.", code="missing_arg")


class DevGitStatusTool(_BaseGitTool):
    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController) -> None:
        super().__init__(
            path_guard,
            kill_switch,
            ToolSpec(name="dev.git_status", title="Git Status", description="Mostra lo stato git del repository autorizzato.", category="dev", read_only=True, idempotent=True, parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}),
        )

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        repo = _validate_repo(self._guard, args.get("path"))
        out = await _run_argv(["git", "status", "--short", "--branch"], cwd=repo, timeout_s=ctx.timeout_s, kill_switch=self._kill_switch)
        ok = out["exit_code"] == 0
        return ToolResult(ok=ok, tool_name=self.spec.name, status="succeeded" if ok else "failed", summary="Git status completato" if ok else "Git status fallito", data=out, error=out["stderr"].strip() if not ok else None, canonical_path=str(repo))


class DevGitDiffTool(_BaseGitTool):
    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController) -> None:
        super().__init__(
            path_guard,
            kill_switch,
            ToolSpec(name="dev.git_diff", title="Git Diff", description="Mostra il diff locale non ancora committato.", category="dev", read_only=True, idempotent=True, produces_taint=("file",), parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}),
        )

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        repo = _validate_repo(self._guard, args.get("path"))
        out = await _run_argv(["git", "diff", "--stat"], cwd=repo, timeout_s=ctx.timeout_s, kill_switch=self._kill_switch)
        ok = out["exit_code"] == 0
        return ToolResult(ok=ok, tool_name=self.spec.name, status="succeeded" if ok else "failed", summary="Git diff completato" if ok else "Git diff fallito", data=out, error=out["stderr"].strip() if not ok else None, canonical_path=str(repo), tainted=True, taint_sources=("file",))


class DevGitCommitTool(_BaseGitTool):
    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController) -> None:
        super().__init__(
            path_guard,
            kill_switch,
            ToolSpec(name="dev.git_commit", title="Git Commit", description="Crea un commit locale con i file staged.", category="dev", read_only=False, idempotent=False, parameters_schema={"type": "object", "required": ["path", "message"], "properties": {"path": {"type": "string"}, "message": {"type": "string"}}}),
        )

    def validate_args(self, args: Mapping[str, Any]) -> None:
        super().validate_args(args)
        msg = str(args.get("message") or "").strip()
        if not msg:
            raise ToolExecutionError("Parametro 'message' obbligatorio.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        repo = _validate_repo(self._guard, args.get("path"))
        msg = str(args["message"]).strip()[:300]
        out = await _run_argv(["git", "commit", "-m", msg], cwd=repo, timeout_s=ctx.timeout_s, kill_switch=self._kill_switch)
        ok = out["exit_code"] == 0
        return ToolResult(ok=ok, tool_name=self.spec.name, status="succeeded" if ok else "failed", summary="Commit locale eseguito" if ok else "Commit locale fallito", data=out, error=out["stderr"].strip() if not ok else None, canonical_path=str(repo))


class DevGitPushTool(_BaseGitTool):
    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController) -> None:
        super().__init__(
            path_guard,
            kill_switch,
            ToolSpec(name="dev.git_push", title="Git Push", description="Push verso remote (sempre HIGH, --force bloccato).", category="dev", read_only=False, idempotent=False, parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}, "remote": {"type": "string"}, "branch": {"type": "string"}}}),
        )

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        repo = _validate_repo(self._guard, args.get("path"))
        remote = str(args.get("remote") or "origin").strip()
        branch = str(args.get("branch") or "").strip()
        if remote.startswith("-") or branch.startswith("-"):
            raise ToolExecutionError("Flag non consentiti su git push.", code="invalid_arg")
        argv = ["git", "push", remote] + ([branch] if branch else [])
        out = await _run_argv(argv, cwd=repo, timeout_s=ctx.timeout_s, kill_switch=self._kill_switch)
        ok = out["exit_code"] == 0
        return ToolResult(ok=ok, tool_name=self.spec.name, status="succeeded" if ok else "failed", summary="Git push eseguito" if ok else "Git push fallito", data=out, error=out["stderr"].strip() if not ok else None, canonical_path=str(repo))


class DevBuildTool(ToolAdapter):
    _ALLOWED_SCRIPTS = frozenset({"build", "test", "lint", "typecheck"})

    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController) -> None:
        self._guard = path_guard
        self._kill_switch = kill_switch
        self._spec = ToolSpec(
            name="dev.build",
            title="Build / Test progetto",
            description="Esegue script sicuri di build/test/lint (npm/pytest) in un progetto autorizzato.",
            category="dev",
            read_only=False,
            idempotent=True,
            default_timeout_s=120.0,
            parameters_schema={"type": "object", "required": ["path", "script"], "properties": {"path": {"type": "string"}, "script": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        if not isinstance(args.get("path"), str) or not str(args.get("path")).strip():
            raise ToolExecutionError("Parametro 'path' obbligatorio.", code="missing_arg")
        script = str(args.get("script") or "").strip().lower()
        if script not in self._ALLOWED_SCRIPTS:
            raise ToolExecutionError(f"Script non consentito. Valori permessi: {', '.join(sorted(self._ALLOWED_SCRIPTS))}", code="invalid_script")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        repo = _validate_repo(self._guard, args.get("path"))
        script = str(args["script"]).strip().lower()
        npm = shutil.which("npm")
        if (repo / "package.json").is_file() and npm:
            argv = [npm, "run", script]
        elif script == "test" and shutil.which("pytest"):
            argv = [shutil.which("pytest") or "pytest"]
        else:
            return ToolResult(ok=False, tool_name=self.spec.name, status="unavailable", summary="Runner build/test non disponibile.", error="npm o pytest non trovati per questo progetto.", error_code="runner_missing")
        out = await _run_argv(argv, cwd=repo, timeout_s=ctx.timeout_s, kill_switch=self._kill_switch)
        ok = out["exit_code"] == 0
        return ToolResult(ok=ok, tool_name=self.spec.name, status="succeeded" if ok else "failed", summary=f"Script '{script}' exit {out['exit_code']}", data=out, error=out["stderr"].strip()[:400] if not ok else None, canonical_path=str(repo))


def build_dev_tools(path_guard: PathGuard, kill_switch: KillSwitchController) -> list[ToolAdapter]:
    return [
        DevInspectTool(path_guard),
        DevGitStatusTool(path_guard, kill_switch),
        DevGitDiffTool(path_guard, kill_switch),
        DevBuildTool(path_guard, kill_switch),
        DevGitCommitTool(path_guard, kill_switch),
        DevGitPushTool(path_guard, kill_switch),
    ]
