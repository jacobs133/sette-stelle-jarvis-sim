"""Protezione centralizzata dei percorsi filesystem per JARVIS v0.4.0 (F2).

Progettata per Windows 11 con piena compatibilità POSIX (Linux/macOS).
Impedisce:
- accessi arbitrari fuori dalle directory esplicitamente autorizzate (deny-by-default),
- path traversal (``..``) e prefix confusion (verifica sempre separatore finale),
- percorsi UNC, device path (``\\\\.\\`` / ``\\\\?\\``) e Alternate Data Streams NTFS,
- symlink e junction/reparse point Windows lungo l'intera catena del percorso,
- accesso a directory di sistema, credenziali e database interni protetti,
- race condition di base (TOCTOU) tramite verifica opzionale dell'identità file.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

PathAccessMode = Literal["read", "write", "delete", "list"]

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_POSIX_DENY_PREFIXES: tuple[str, ...] = (
    "/etc",
    "/boot",
    "/sys",
    "/proc",
    "/dev",
    "/root",
    "/usr/bin",
    "/usr/sbin",
    "/bin",
    "/sbin",
    "/var/run",
)

_WINDOWS_DENY_SUBPATHS: tuple[str, ...] = (
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "system volume information",
    "$recycle.bin",
)

_SENSITIVE_USER_RELATIVE_PATHS: tuple[str, ...] = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".kube",
    "appdata/local/google/chrome/user data",
    "appdata/local/microsoft/edge/user data",
    "appdata/roaming/mozilla/firefox/profiles",
    "appdata/roaming/microsoft/credentials",
    "appdata/local/microsoft/credentials",
)

_SENSITIVE_FILENAMES = frozenset(
    {
        ".env",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "authorized_keys",
        "known_hosts",
        "shadow",
        "passwd",
        "sam",
        "ntuser.dat",
        "cookies",
        "login data",
        "web data",
    }
)


@dataclass(frozen=True, slots=True)
class FileIdentity:
    """Identità stabile di un file/cartella per rilevamento TOCTOU base."""

    dev: int
    ino: int
    size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class PathValidationResult:
    """Verdetto deterministico del Path Guard."""

    allowed: bool
    raw_path: str
    canonical_path: str | None
    mode: PathAccessMode
    reason: str
    violation_code: str | None = None
    matched_root: str | None = None
    identity: FileIdentity | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "raw_path": self.raw_path,
            "canonical_path": self.canonical_path,
            "mode": self.mode,
            "reason": self.reason,
            "violation_code": self.violation_code,
            "matched_root": self.matched_root,
            "warnings": list(self.warnings),
        }


def _normalize_separators(raw: str) -> str:
    return raw.replace("\\", "/")


def _is_unc_or_device_path(raw: str) -> bool:
    stripped = raw.strip()
    if stripped.startswith(("\\\\", "//")):
        return True
    lower = stripped.lower()
    if lower.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        return True
    return False


def _has_ntfs_ads(raw: str) -> bool:
    """Rileva Alternate Data Streams Windows (es. ``file.txt:hidden``)."""
    candidate = raw.strip()
    if _WINDOWS_DRIVE_RE.match(candidate):
        remainder = candidate[2:]
    else:
        remainder = candidate
    return ":" in remainder


def _has_reserved_windows_segment(raw: str) -> bool:
    norm = _normalize_separators(raw)
    for part in norm.split("/"):
        cleaned = part.strip()
        if not cleaned or cleaned in {".", ".."}:
            continue
        stem = cleaned.split(".", 1)[0].strip().upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            return True
    return False


def _has_traversal_segment(raw: str) -> bool:
    norm = _normalize_separators(raw)
    return any(part == ".." for part in norm.split("/"))


def _is_under_prefix(candidate: str, root: str, *, case_insensitive: bool) -> bool:
    c = candidate.lower() if case_insensitive else candidate
    r = root.lower() if case_insensitive else root
    sep = os.sep
    r_clean = r.rstrip("/\\")
    if not r_clean:
        return c.startswith(sep)
    if c == r_clean:
        return True
    return c.startswith(r_clean + "/") or c.startswith(r_clean + "\\")


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if isinstance(attrs, int) and (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _detect_reparse_in_chain(path: Path, *, stop_at: Path | None = None) -> Path | None:
    """Controlla symlink/junction lungo ogni componente del percorso fino alla root."""
    # Usa il percorso assoluto non risolto per individuare componenti symlink/junction reali.
    raw_abs = Path(os.path.abspath(str(path)))
    current = raw_abs
    stop_str = str(stop_at).rstrip("/\\").lower() if stop_at is not None else None
    visited: set[str] = set()
    while True:
        key = str(current)
        if key in visited:
            break
        visited.add(key)
        if _is_reparse_or_symlink(current):
            return current
        if stop_str is not None and key.rstrip("/\\").lower() == stop_str:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return None


def capture_file_identity(path: str | Path) -> FileIdentity | None:
    """Cattura dev/ino/size/mtime per verificare che il file non cambi tra check e uso."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return None
    return FileIdentity(
        dev=int(st.st_dev),
        ino=int(st.st_ino),
        size=int(st.st_size),
        mtime_ns=int(st.st_mtime_ns),
    )


def verify_file_identity(path: str | Path, expected: FileIdentity) -> bool:
    """Restituisce ``True`` solo se il target punta ancora allo stesso inode/dispositivo."""
    current = capture_file_identity(path)
    if current is None:
        return False
    return current.dev == expected.dev and current.ino == expected.ino


def default_protected_paths(data_dir: Path | None = None) -> list[str]:
    """Restituisce la denylist minima di sicurezza indipendente dalla configurazione utente."""
    denied: list[str] = []
    if data_dir is not None:
        # I database interni, i backup e i log di sicurezza non sono mai accessibili come target generici.
        resolved_data = data_dir.expanduser()
        denied.append(str(resolved_data / "database"))
        denied.append(str(resolved_data / "logs"))
    return denied


class PathGuard:
    """Valida in modo deterministico ogni accesso futuro al filesystem locale."""

    def __init__(
        self,
        *,
        allowed_roots: Iterable[str | Path] = (),
        denied_paths: Iterable[str | Path] = (),
        allow_unc: bool = False,
        allow_symlinks: bool = False,
        is_windows: bool | None = None,
    ) -> None:
        self._is_windows = sys.platform == "win32" if is_windows is None else is_windows
        self._allow_unc = allow_unc
        self._allow_symlinks = allow_symlinks
        self._allowed_roots: tuple[Path, ...] = tuple(self._canonicalize_roots(allowed_roots))
        self._denied_paths: tuple[Path, ...] = tuple(self._canonicalize_roots(denied_paths))

    @staticmethod
    def _canonicalize_roots(paths: Iterable[str | Path]) -> list[Path]:
        result: list[Path] = []
        seen: set[str] = set()
        for raw in paths:
            text = str(raw).strip()
            if not text or "\x00" in text:
                continue
            try:
                resolved = Path(os.path.realpath(os.path.expanduser(text)))
            except OSError:
                continue
            key = str(resolved).lower() if sys.platform == "win32" else str(resolved)
            if key not in seen:
                seen.add(key)
                result.append(resolved)
        return result

    @property
    def allowed_roots(self) -> list[str]:
        return [str(p) for p in self._allowed_roots]

    @property
    def denied_paths(self) -> list[str]:
        return [str(p) for p in self._denied_paths]

    def update_allowed_roots(self, allowed_roots: Iterable[str | Path]) -> None:
        self._allowed_roots = tuple(self._canonicalize_roots(allowed_roots))

    def _matches_hard_denylist(self, canonical_str: str) -> str | None:
        norm = _normalize_separators(canonical_str).lower()
        name = os.path.basename(norm)

        if name in _SENSITIVE_FILENAMES:
            return f"File sensibile protetto ({name})."

        for rel in _SENSITIVE_USER_RELATIVE_PATHS:
            if f"/{rel}" in norm or norm.endswith(rel):
                return f"Directory credenziali o profilo browser protetta ({rel})."

        if self._is_windows:
            # Estrae il path relativo alla lettera di unità (es. C:/Windows/... -> windows/...)
            win_rel = norm[3:] if _WINDOWS_DRIVE_RE.match(norm) and len(norm) >= 3 else norm.lstrip("/")
            for sub in _WINDOWS_DENY_SUBPATHS:
                if win_rel == sub or win_rel.startswith(f"{sub}/"):
                    return f"Directory di sistema Windows protetta ({sub})."
        else:
            for prefix in _POSIX_DENY_PREFIXES:
                if norm == prefix or norm.startswith(f"{prefix}/"):
                    return f"Directory di sistema protetta ({prefix})."

        for denied in self._denied_paths:
            if _is_under_prefix(canonical_str, str(denied), case_insensitive=self._is_windows):
                return f"Percorso protetto dalla denylist interna ({denied})."
        return None

    def validate(
        self,
        raw_path: str,
        *,
        mode: PathAccessMode = "read",
        must_exist: bool = False,
        expected_identity: FileIdentity | None = None,
    ) -> PathValidationResult:
        """Verifica se ``raw_path`` è sicuro, canonicalizzabile e nell'ambito autorizzato."""
        if not isinstance(raw_path, str):
            return PathValidationResult(
                allowed=False,
                raw_path="",
                canonical_path=None,
                mode=mode,
                reason="Percorso non valido.",
                violation_code="invalid_path_type",
            )

        cleaned = raw_path.strip()
        if not cleaned:
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=None,
                mode=mode,
                reason="Percorso vuoto non consentito.",
                violation_code="empty_path",
            )

        if "\x00" in cleaned or _CONTROL_CHAR_RE.search(cleaned):
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=None,
                mode=mode,
                reason="Il percorso contiene caratteri di controllo non consentiti.",
                violation_code="control_chars",
            )

        if not self._allow_unc and _is_unc_or_device_path(cleaned):
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=None,
                mode=mode,
                reason="Percorsi UNC di rete e device path Windows non sono consentiti.",
                violation_code="unc_or_device_path_blocked",
            )

        if self._is_windows or _WINDOWS_DRIVE_RE.match(cleaned):
            if _has_ntfs_ads(cleaned):
                return PathValidationResult(
                    allowed=False,
                    raw_path=raw_path,
                    canonical_path=None,
                    mode=mode,
                    reason="Alternate Data Streams NTFS (:) non consentiti.",
                    violation_code="ntfs_ads_blocked",
                )
            if _has_reserved_windows_segment(cleaned):
                return PathValidationResult(
                    allowed=False,
                    raw_path=raw_path,
                    canonical_path=None,
                    mode=mode,
                    reason="Nome dispositivo riservato Windows non consentito.",
                    violation_code="windows_reserved_name",
                )

        if _has_traversal_segment(cleaned):
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=None,
                mode=mode,
                reason="Sequenze di path traversal ('..') non consentite.",
                violation_code="path_traversal_detected",
            )

        expanded = os.path.expanduser(cleaned)
        if not os.path.isabs(expanded):
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=None,
                mode=mode,
                reason="Sono consentiti solo percorsi assoluti espliciti.",
                violation_code="relative_path_blocked",
            )

        # Controlla symlink / junction prima di seguire il link con realpath.
        if not self._allow_symlinks:
            reparse_hit = _detect_reparse_in_chain(Path(expanded))
            if reparse_hit is not None:
                return PathValidationResult(
                    allowed=False,
                    raw_path=raw_path,
                    canonical_path=None,
                    mode=mode,
                    reason=f"Symlink o junction rilevati e bloccati ({reparse_hit}).",
                    violation_code="symlink_or_junction_blocked",
                )

        try:
            canonical = os.path.realpath(expanded)
        except OSError as exc:
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=None,
                mode=mode,
                reason=f"Impossibile canonicalizzare il percorso: {exc}",
                violation_code="canonicalization_failed",
            )

        # Denylist assoluta (anche se il percorso rientrasse in una allowlist troppo ampia).
        deny_reason = self._matches_hard_denylist(canonical)
        if deny_reason is not None:
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=canonical,
                mode=mode,
                reason=deny_reason,
                violation_code="denylist_blocked",
            )

        # Deny-by-default: nessuna root autorizzata = nessun accesso arbitrario al filesystem.
        if not self._allowed_roots:
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=canonical,
                mode=mode,
                reason="Nessuna cartella autorizzata configurata nella allowlist del Path Guard.",
                violation_code="no_allowed_roots",
            )

        matched_root: str | None = None
        for root in self._allowed_roots:
            root_str = str(root)
            if _is_under_prefix(canonical, root_str, case_insensitive=self._is_windows):
                matched_root = root_str
                break

        if matched_root is None:
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=canonical,
                mode=mode,
                reason="Il percorso si trova fuori dalle cartelle autorizzate.",
                violation_code="outside_allowed_roots",
            )

        # Protezione extra per operazioni distruttive sulla radice stessa della allowlist.
        if mode == "delete" and canonical.rstrip("/\\").lower() == matched_root.rstrip("/\\").lower():
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=canonical,
                mode=mode,
                reason="Eliminazione diretta di una cartella radice autorizzata non consentita.",
                violation_code="delete_root_blocked",
                matched_root=matched_root,
            )

        canonical_path_obj = Path(canonical)
        exists = canonical_path_obj.exists()
        if must_exist and not exists:
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=canonical,
                mode=mode,
                reason="Il file o la cartella richiesta non esiste.",
                violation_code="not_found",
                matched_root=matched_root,
            )

        identity = capture_file_identity(canonical_path_obj) if exists else None
        if expected_identity is not None and not verify_file_identity(canonical_path_obj, expected_identity):
            return PathValidationResult(
                allowed=False,
                raw_path=raw_path,
                canonical_path=canonical,
                mode=mode,
                reason="Il file è cambiato tra la verifica e l'utilizzo (protezione TOCTOU).",
                violation_code="toctou_identity_mismatch",
                matched_root=matched_root,
            )

        return PathValidationResult(
            allowed=True,
            raw_path=raw_path,
            canonical_path=canonical,
            mode=mode,
            reason="Percorso verificato e confinato nell'ambito autorizzato.",
            matched_root=matched_root,
            identity=identity,
        )
