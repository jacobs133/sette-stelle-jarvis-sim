"""Adattatori Filesystem confinati da PathGuard + TOCTOU check (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.security.path_guard import PathGuard, capture_file_identity, verify_file_identity
from app.tools.base import ToolAdapter, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.windows_paths import friendly_path_error, resolve_path_or_alias

_MAX_READ_BYTES = 512 * 1024
_MAX_LIST_ENTRIES = 500
_MAX_SEARCH_MATCHES = 100


def _require_path(args: Mapping[str, Any], key: str = "path") -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolExecutionError(f"Parametro '{key}' obbligatorio.", code="missing_arg")
    return val.strip()


def _guard_path(path_guard: PathGuard, raw: str, *, mode: str, must_exist: bool = False) -> Path:
    resolved_candidate = resolve_path_or_alias(raw, path_guard)
    res = path_guard.validate(resolved_candidate, mode=mode, must_exist=must_exist)  # type: ignore[arg-type]
    if not res.allowed or not res.canonical_path:
        raise ToolExecutionError(
            friendly_path_error(res.violation_code, raw, fallback=res.reason),
            code=res.violation_code or "path_blocked",
        )
    return Path(res.canonical_path)


class FsListTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.list",
            title="Elenca cartella",
            description="Elenca file e sottocartelle in una directory autorizzata.",
            category="filesystem",
            read_only=True,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}, "max_entries": {"type": "integer"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw = _require_path(args)
        limit = max(1, min(_MAX_LIST_ENTRIES, int(args.get("max_entries", 200))))

        def _run() -> dict[str, Any]:
            target = _guard_path(self._guard, raw, mode="list", must_exist=True)
            if not target.is_dir():
                raise ToolExecutionError("Il percorso indicato non è una directory.", code="not_a_directory")
            entries: list[dict[str, Any]] = []
            for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if len(entries) >= limit:
                    break
                try:
                    st = entry.lstat()
                    entries.append(
                        {
                            "name": entry.name,
                            "path": str(entry),
                            "is_dir": entry.is_dir(),
                            "is_symlink": entry.is_symlink(),
                            "size_bytes": int(st.st_size) if not entry.is_dir() else 0,
                        }
                    )
                except OSError:
                    continue
            return {"path": str(target), "count": len(entries), "entries": entries}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"{data['count']} elementi in {data['path']}", data=data, canonical_path=data["path"])


class FsReadTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.read",
            title="Leggi file",
            description="Legge contenuto testuale limitato da un file autorizzato (output marcato tainted).",
            category="filesystem",
            read_only=True,
            idempotent=True,
            produces_taint=("file",),
            parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}, "max_bytes": {"type": "integer"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw = _require_path(args)
        max_bytes = max(256, min(_MAX_READ_BYTES, int(args.get("max_bytes", 131072))))

        def _run() -> dict[str, Any]:
            target = _guard_path(self._guard, raw, mode="read", must_exist=True)
            if not target.is_file():
                raise ToolExecutionError("Il percorso indicato non è un file regolare.", code="not_a_file")
            identity = capture_file_identity(target)
            if identity is None:
                raise ToolExecutionError("Impossibile verificare l'identità del file (possibile symlink).", code="toctou_blocked")
            with open(target, "rb") as fh:
                if not verify_file_identity(target, identity):
                    raise ToolExecutionError("File modificato durante la lettura (TOCTOU).", code="toctou_mismatch")
                blob = fh.read(max_bytes + 1)
            truncated = len(blob) > max_bytes
            text = blob[:max_bytes].decode("utf-8", errors="replace")
            return {
                "path": str(target),
                "size_bytes": identity.size,
                "truncated": truncated,
                "content": text,
            }

        data = await asyncio.to_thread(_run)
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"Letto {data['path']} ({len(data['content'])} caratteri{' - troncato' if data['truncated'] else ''})",
            data=data,
            canonical_path=data["path"],
            tainted=True,
            taint_sources=("file",),
        )


class FsSearchTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.search",
            title="Cerca nei file",
            description="Cerca per nome o testo dentro una cartella autorizzata.",
            category="filesystem",
            read_only=True,
            idempotent=True,
            produces_taint=("file",),
            parameters_schema={"type": "object", "required": ["path", "query"], "properties": {"path": {"type": "string"}, "query": {"type": "string"}, "content": {"type": "boolean"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args)
        q = args.get("query")
        if not isinstance(q, str) or not q.strip():
            raise ToolExecutionError("Parametro 'query' obbligatorio.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw = _require_path(args)
        query = str(args["query"]).strip().lower()
        search_content = bool(args.get("content", False))

        def _run() -> dict[str, Any]:
            root = _guard_path(self._guard, raw, mode="list", must_exist=True)
            if not root.is_dir():
                raise ToolExecutionError("Il percorso deve essere una directory.", code="not_a_directory")
            matches: list[dict[str, Any]] = []
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                if ctx.cancel_event is not None and ctx.cancel_event.is_set():
                    break
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
                for fname in filenames:
                    if len(matches) >= _MAX_SEARCH_MATCHES:
                        break
                    fpath = Path(dirpath) / fname
                    if fpath.is_symlink():
                        continue
                    if query in fname.lower():
                        matches.append({"path": str(fpath), "match": "filename"})
                    elif search_content:
                        pg = self._guard.validate(str(fpath), mode="read")
                        if not pg.allowed:
                            continue
                        try:
                            if fpath.stat().st_size > 256 * 1024:
                                continue
                            text = fpath.read_text(encoding="utf-8", errors="ignore")
                            idx = text.lower().find(query)
                            if idx >= 0:
                                snippet = text[max(0, idx - 40) : idx + len(query) + 60].replace("\n", " ")
                                matches.append({"path": str(fpath), "match": "content", "snippet": snippet})
                        except OSError:
                            continue
                if len(matches) >= _MAX_SEARCH_MATCHES:
                    break
            return {"root": str(root), "query": query, "count": len(matches), "matches": matches}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"{data['count']} corrispondenze per '{query}'", data=data, canonical_path=data["root"], tainted=True, taint_sources=("file",))


class FsWriteTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.write",
            title="Scrivi file",
            description="Crea o sovrascrive un file testuale in una directory autorizzata.",
            category="filesystem",
            read_only=False,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["path", "content"], "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args)
        if not isinstance(args.get("content"), str):
            raise ToolExecutionError("Parametro 'content' testuale obbligatorio.", code="missing_arg")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw = _require_path(args)
        content = str(args["content"])
        append = bool(args.get("append", False))

        def _run() -> dict[str, Any]:
            target = _guard_path(self._guard, raw, mode="write", must_exist=False)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                identity = capture_file_identity(target)
                if identity is None or not verify_file_identity(target, identity):
                    raise ToolExecutionError("Verifica integrità file fallita (TOCTOU).", code="toctou_mismatch")
            mode = "a" if append else "w"
            with open(target, mode, encoding="utf-8") as fh:
                fh.write(content)
            return {"path": str(target), "bytes_written": len(content.encode("utf-8")), "append": append}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Scritto {data['bytes_written']} byte in {data['path']}", data=data, canonical_path=data["path"])


class FsMkdirTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.mkdir",
            title="Crea cartella",
            description="Crea una cartella dentro un percorso autorizzato.",
            category="filesystem",
            read_only=False,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw = _require_path(args)

        def _run() -> dict[str, Any]:
            target = _guard_path(self._guard, raw, mode="write", must_exist=False)
            target.mkdir(parents=True, exist_ok=True)
            return {"path": str(target), "created": True}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Cartella pronta: {data['path']}", data=data, canonical_path=data["path"])


class FsCopyTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.copy",
            title="Copia file",
            description="Copia un file tra due percorsi autorizzati dal Path Guard.",
            category="filesystem",
            read_only=False,
            idempotent=True,
            parameters_schema={"type": "object", "required": ["source", "target"], "properties": {"source": {"type": "string"}, "target": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def target_path(self, args: Mapping[str, Any]) -> str | None:
        val = args.get("source")
        return val.strip() if isinstance(val, str) and val.strip() else None

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args, "source")
        _require_path(args, "target")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        src_raw = _require_path(args, "source")
        dst_raw = _require_path(args, "target")

        def _run() -> dict[str, Any]:
            src = _guard_path(self._guard, src_raw, mode="read", must_exist=True)
            dst = _guard_path(self._guard, dst_raw, mode="write", must_exist=False)
            if not src.is_file():
                raise ToolExecutionError("La sorgente deve essere un file regolare.", code="not_a_file")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            return {"source": str(src), "target": str(dst)}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Copiato {data['source']} -> {data['target']}", data=data, canonical_path=data["target"])


class FsMoveTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.move",
            title="Sposta file",
            description="Sposta o rinomina un file tra percorsi autorizzati dal Path Guard.",
            category="filesystem",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["source", "target"], "properties": {"source": {"type": "string"}, "target": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def target_path(self, args: Mapping[str, Any]) -> str | None:
        val = args.get("source")
        return val.strip() if isinstance(val, str) and val.strip() else None

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args, "source")
        _require_path(args, "target")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        src_raw = _require_path(args, "source")
        dst_raw = _require_path(args, "target")

        def _run() -> dict[str, Any]:
            src = _guard_path(self._guard, src_raw, mode="delete", must_exist=True)
            dst = _guard_path(self._guard, dst_raw, mode="write", must_exist=False)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            return {"source": str(src), "target": str(dst)}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Spostato {data['source']} -> {data['target']}", data=data, canonical_path=data["target"])


class FsRenameTool(FsMoveTool):
    def __init__(self, path_guard: PathGuard) -> None:
        super().__init__(path_guard)
        self._spec = ToolSpec(
            name="fs.rename",
            title="Rinomina file o cartella",
            description="Rinomina un elemento all'interno di una cartella autorizzata.",
            category="filesystem",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["source", "target"], "properties": {"source": {"type": "string"}, "target": {"type": "string"}}},
        )


class FsDeleteTool(ToolAdapter):
    def __init__(self, path_guard: PathGuard) -> None:
        self._guard = path_guard
        self._spec = ToolSpec(
            name="fs.delete",
            title="Elimina file o cartella",
            description="Elimina definitivamente un file o una cartella vuota/autorizzata (sempre HIGH).",
            category="filesystem",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}, "recursive": {"type": "boolean"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        _require_path(args)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        raw = _require_path(args)
        recursive = bool(args.get("recursive", False))

        def _run() -> dict[str, Any]:
            target = _guard_path(self._guard, raw, mode="delete", must_exist=True)
            identity = capture_file_identity(target)
            if identity is None or not verify_file_identity(target, identity):
                raise ToolExecutionError("Impossibile verificare l'identità del file prima dell'eliminazione.", code="toctou_mismatch")
            if target.is_dir():
                if recursive:
                    shutil.rmtree(target)
                else:
                    target.rmdir()
            else:
                target.unlink()
            return {"deleted": str(target), "recursive": recursive}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Eliminato {data['deleted']}", data=data, canonical_path=data["deleted"])


def build_fs_tools(path_guard: PathGuard) -> list[ToolAdapter]:
    return [
        FsListTool(path_guard),
        FsReadTool(path_guard),
        FsSearchTool(path_guard),
        FsWriteTool(path_guard),
        FsMkdirTool(path_guard),
        FsCopyTool(path_guard),
        FsMoveTool(path_guard),
        FsRenameTool(path_guard),
        FsDeleteTool(path_guard),
    ]
