"""Risoluzione universale delle cartelle Windows (Known Folders API, Registry, OneDrive, env) (JARVIS v0.4.6).

Principi:
- Non presume che Downloads/Desktop/Documents siano sempre in ``%USERPROFILE%\\...``:
  su Windows 11 interroga prima ``SHGetKnownFolderPath``, poi il registro
  ``User Shell Folders``, poi variabili d'ambiente / OneDrive / ``Path.home()``.
- Integra pulitamente gli alias amichevoli con ``PathGuard`` restituendo sempre
  percorsi assoluti canonici (mai bypass della denylist o di directory sensibili).
- Traduce i codici interni di blocco in messaggi italiani naturali senza esporre
  dettagli tecnici inutili all'utente finale.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.security.path_guard import PathGuard

# GUID ufficiali Microsoft KNOWNFOLDERID
_KNOWN_FOLDER_GUIDS: dict[str, str] = {
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "appdata": "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}",
    "localappdata": "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}",
    "profile": "{5E6C858F-0E22-4760-9AFE-EA3317B67173}",
}

# Valori corrispondenti nel registro HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders
_REGISTRY_FOLDER_KEYS: dict[str, tuple[str, ...]] = {
    "downloads": ("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"),
    "desktop": ("Desktop",),
    "documents": ("Personal", "{F42EE2D3-909F-4907-8871-4C22FC0BF756}"),
    "pictures": ("My Pictures", "{0DDD015D-B06C-45D5-8C4C-F59713854639}"),
    "videos": ("My Video", "{35286A68-3C57-41A1-BBB1-0EAE73D76C95}"),
    "music": ("My Music", "{A0C69A99-21C8-4671-8703-7934162FCF1D}"),
    "appdata": ("AppData",),
    "localappdata": ("Local AppData",),
}

_ALIAS_TO_CANONICAL: dict[str, str] = {
    "download": "downloads",
    "downloads": "downloads",
    "scaricati": "downloads",
    "cartella download": "downloads",
    "cartella downloads": "downloads",
    "desktop": "desktop",
    "scrivania": "desktop",
    "documenti": "documents",
    "documents": "documents",
    "docs": "documents",
    "immagini": "pictures",
    "pictures": "pictures",
    "foto": "pictures",
    "images": "pictures",
    "video": "videos",
    "videos": "videos",
    "filmati": "videos",
    "musica": "music",
    "music": "music",
    "appdata": "appdata",
    "localappdata": "localappdata",
    "home": "profile",
    "profilo": "profile",
    "profile": "profile",
}

_RELATIVE_FALLBACKS: dict[str, tuple[str, ...]] = {
    "downloads": ("Downloads", "Download"),
    "desktop": ("Desktop", os.path.join("OneDrive", "Desktop")),
    "documents": ("Documents", "Documenti", os.path.join("OneDrive", "Documents")),
    "pictures": ("Pictures", "Immagini", os.path.join("OneDrive", "Pictures")),
    "videos": ("Videos", "Video", os.path.join("OneDrive", "Videos")),
    "music": ("Music", "Musica", os.path.join("OneDrive", "Music")),
    "appdata": (os.path.join("AppData", "Roaming"),),
    "localappdata": (os.path.join("AppData", "Local"),),
    "profile": ("",),
}

# Standard user folders sicure che possono essere incluse di default nella allowlist
DEFAULT_USER_ROOT_KEYS: tuple[str, ...] = (
    "downloads",
    "desktop",
    "documents",
    "pictures",
    "videos",
    "music",
)

_ENV_VAR_RE = re.compile(r"%([^%]+)%")


def _expand_windows_env(raw: str) -> str:
    """Espande sia variabili POSIX ``$VAR`` sia variabili Windows ``%VAR%``."""
    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        for env_k, env_v in os.environ.items():
            if env_k.lower() == key.lower():
                return env_v
        return match.group(0)

    expanded = _ENV_VAR_RE.sub(_repl, raw)
    return os.path.expanduser(os.path.expandvars(expanded))


def _sh_get_known_folder_path(folder_key: str) -> Path | None:
    """Chiama ``SHGetKnownFolderPath`` su Windows 11 per ottenere il percorso reale (anche reindirizzato)."""
    if sys.platform != "win32":
        return None
    guid_str = _KNOWN_FOLDER_GUIDS.get(folder_key)
    if not guid_str:
        return None
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        raw_guid = uuid.UUID(guid_str)
        guid = _GUID.from_buffer_copy(raw_guid.bytes_le)
        ptr = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr))
        if hr == 0 and ptr.value:
            resolved = Path(ptr.value)
            ole32.CoTaskMemFree(ptr)
            return resolved
        if ptr:
            ole32.CoTaskMemFree(ptr)
    except Exception:
        return None
    return None


def _registry_known_folder_path(folder_key: str) -> Path | None:
    """Fallback da registro utente ``User Shell Folders`` per directory spostate o OneDrive."""
    if sys.platform != "win32":
        return None
    keys = _REGISTRY_FOLDER_KEYS.get(folder_key)
    if not keys:
        return None
    try:
        import winreg  # type: ignore[import-not-found]

        subkey = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as reg:
            for val_name in keys:
                try:
                    raw_val, _ = winreg.QueryValueEx(reg, val_name)
                    if isinstance(raw_val, str) and raw_val.strip():
                        cand = Path(_expand_windows_env(raw_val.strip()))
                        if cand.is_absolute():
                            return cand
                except OSError:
                    continue
    except Exception:
        return None
    return None


def normalize_folder_alias(raw: str) -> str | None:
    cleaned = re.sub(r"^(?:la\s+cartella|cartella|the\s+folder|folder)\s+", "", (raw or "").strip(), flags=re.IGNORECASE)
    cleaned = cleaned.strip(" \"'.,;:/\\").lower()
    return _ALIAS_TO_CANONICAL.get(cleaned)


def resolve_known_folder(alias_or_key: str, *, must_exist: bool = False) -> Path | None:
    """Risolve una cartella standard Windows/POSIX in un percorso assoluto reale."""
    key = normalize_folder_alias(alias_or_key) or (alias_or_key or "").strip().lower()
    if key not in _RELATIVE_FALLBACKS:
        return None

    # 1. Windows SHGetKnownFolderPath (gestisce OneDrive e reindirizzamenti ufficiali)
    win_path = _sh_get_known_folder_path(key)
    if win_path is not None and (not must_exist or win_path.is_dir()):
        return win_path

    # 2. Registro Windows User Shell Folders
    reg_path = _registry_known_folder_path(key)
    if reg_path is not None and (not must_exist or reg_path.is_dir()):
        return reg_path

    # 3. Variabili d'ambiente esplicite
    env_map: dict[str, str | None] = {
        "appdata": os.environ.get("APPDATA"),
        "localappdata": os.environ.get("LOCALAPPDATA"),
        "profile": os.environ.get("USERPROFILE") or os.environ.get("HOME"),
    }
    env_direct = env_map.get(key)
    if env_direct:
        cand = Path(env_direct)
        if cand.is_absolute() and (not must_exist or cand.is_dir()):
            return cand

    # 4. Home / OneDrive fallback cross-platform
    home_env = os.environ.get("USERPROFILE") if sys.platform == "win32" else None
    home = Path(home_env) if home_env else Path.home()
    onedrive = os.environ.get("OneDrive") or os.environ.get("ONEDRIVE")
    candidates: list[Path] = []
    if onedrive and key in {"desktop", "documents", "pictures", "videos", "music"}:
        folder_name = _RELATIVE_FALLBACKS[key][0]
        candidates.append(Path(onedrive) / folder_name)
    for rel in _RELATIVE_FALLBACKS[key]:
        candidates.append(home / rel if rel else home)

    for cand in candidates:
        if cand.is_dir():
            return cand
    if must_exist:
        return None
    return candidates[0] if candidates else None


def default_user_allowed_roots() -> list[str]:
    """Restituisce le cartelle standard utente realmente esistenti da autorizzare di default in sicurezza."""
    roots: list[str] = []
    seen: set[str] = set()
    for key in DEFAULT_USER_ROOT_KEYS:
        path = resolve_known_folder(key, must_exist=True)
        if path is None:
            continue
        norm = str(path.resolve())
        dedupe = norm.lower() if sys.platform == "win32" else norm
        if dedupe not in seen:
            seen.add(dedupe)
            roots.append(norm)
    return roots


def resolve_path_or_alias(raw_path: str, path_guard: PathGuard | None = None) -> str:
    """Risolve alias amichevoli (es. 'Download', 'Desktop', '%USERPROFILE%\\Downloads') o sottocartelle relative.

    Non bypassa MAI ``PathGuard``: restituisce soltanto un percorso assoluto candidato che
    verrà poi validato rigorosamente da ``path_guard.validate()``.
    """
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return cleaned

    # Se contiene %VAR% o ~, espandi subito
    expanded = _expand_windows_env(cleaned)
    if os.path.isabs(expanded):
        return expanded

    # Alias esatto di cartella nota (es. "Download", "Downloads", "Scaricati", "Desktop")
    alias_path = resolve_known_folder(cleaned, must_exist=False)
    if alias_path is not None:
        return str(alias_path)

    # Pattern tipo "Downloads/report.pdf" o "Desktop\\file.txt"
    norm = cleaned.replace("\\", "/")
    if "/" in norm:
        head, tail = norm.split("/", 1)
        head_resolved = resolve_known_folder(head, must_exist=False)
        if head_resolved is not None and ".." not in tail.split("/"):
            return str(head_resolved / tail)

    # Controlla se corrisponde per nome a una delle cartelle già autorizzate in PathGuard
    if path_guard is not None:
        low = cleaned.lower().strip("/\\")
        for root_str in path_guard.allowed_roots:
            root_path = Path(root_str)
            if root_path.name.lower() == low:
                return str(root_path)

    return expanded


def friendly_path_error(violation_code: str | None, raw_path: str, fallback: str = "") -> str:
    """Traduce i codici di sicurezza interni in spiegazioni chiare e naturali in italiano."""
    code = (violation_code or "").strip().lower()
    target = (raw_path or "la risorsa richiesta").strip()
    if code == "not_found":
        return f"Non riesco a trovare '{target}' sul computer."
    if code == "relative_path_blocked":
        return f"Non riesco a individuare automaticamente la posizione esatta di '{target}'. Puoi indicarmi in quale cartella si trova?"
    if code == "outside_allowed_roots":
        return f"Non ho ancora il permesso di accedere a '{target}'. Puoi autorizzare quella cartella in Sistema -> Autonomia."
    if code == "no_allowed_roots":
        return "Non ci sono ancora cartelle autorizzate per questa operazione. Puoi abilitarle in Sistema -> Autonomia."
    if code == "denylist_blocked":
        return f"Per sicurezza non posso accedere a '{target}' perché è una posizione di sistema o sensibile."
    if code == "symlink_or_junction_blocked":
        return f"Ho bloccato l'accesso a '{target}' per sicurezza perché passa attraverso un collegamento di sistema."
    return fallback or f"Impossibile accedere a '{target}'."
