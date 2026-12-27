"""Monitoraggio risorse locali vendor-agnostic (RAM, CPU, GPU/VRAM).

Funziona su Windows 11 e Linux senza dipendenze obbligatorie esterne:
- RAM/CPU: stdlib (``ctypes`` su Windows, ``/proc`` su Linux), con supporto
  automatico a ``psutil`` se presente nell'ambiente.
- GPU/VRAM: sonda ``nvidia-smi`` quando disponibile; restituisce ``None`` su
  hardware non NVIDIA o senza driver senza mai bloccare il router.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.routing.base import HardwareMonitor, HardwareSnapshot

_GIB = 1024.0**3


def _round_gb(value: float | None) -> float | None:
    if value is None or value < 0:
        return None
    return round(value, 2)


def _probe_ram_windows() -> tuple[float | None, float | None, float | None]:
    try:
        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            total = status.ullTotalPhys / _GIB
            avail = status.ullAvailPhys / _GIB
            return total, max(0.0, total - avail), avail
    except Exception:
        pass
    return None, None, None


def _probe_ram_linux() -> tuple[float | None, float | None, float | None]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None, None, None
    try:
        values: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                values[parts[0].rstrip(":")] = int(parts[1])  # kB
        total_kb = values.get("MemTotal")
        avail_kb = values.get("MemAvailable")
        if total_kb is None:
            return None, None, None
        total_gb = total_kb / (1024.0 * 1024.0)
        if avail_kb is None:
            free_kb = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
            avail_kb = free_kb
        avail_gb = avail_kb / (1024.0 * 1024.0)
        return total_gb, max(0.0, total_gb - avail_gb), avail_gb
    except Exception:
        return None, None, None


def _probe_cpu_linux_sample() -> tuple[int, int] | None:
    stat_path = Path("/proc/stat")
    if not stat_path.is_file():
        return None
    try:
        first = stat_path.read_text(encoding="utf-8", errors="ignore").splitlines()[0]
        parts = first.split()
        if parts[0] != "cpu" or len(parts) < 5:
            return None
        nums = [int(p) for p in parts[1:] if p.isdigit()]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        return idle, total
    except Exception:
        return None


def _probe_nvidia_smi() -> tuple[str | None, float | None, float | None, float | None, float | None]:
    binary = shutil.which("nvidia-smi")
    if not binary:
        return None, None, None, None, None
    kwargs: dict[str, object] = {
        "capture_output": True,
        "text": True,
        "timeout": 2.0,
        "check": False,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        result = subprocess.run(
            [
                binary,
                "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            **kwargs,  # type: ignore[arg-type]
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None, None, None, None, None
        # Sceglie la GPU con più VRAM totale (utile su sistemi multi-GPU).
        best: tuple[str | None, float | None, float | None, float | None, float | None] = (
            None,
            None,
            None,
            None,
            None,
        )
        best_total = -1.0
        for line in result.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                continue
            try:
                name = parts[0] or None
                total_gb = float(parts[1]) / 1024.0
                used_gb = float(parts[2]) / 1024.0
                free_gb = float(parts[3]) / 1024.0
                util = float(parts[4])
            except ValueError:
                continue
            if total_gb > best_total:
                best_total = total_gb
                best = (name, total_gb, used_gb, free_gb, max(0.0, min(100.0, util)))
        return best
    except Exception:
        return None, None, None, None, None


class LocalHardwareMonitor(HardwareMonitor):
    """Monitor locale con cache breve per mantenere il routing sotto pochi ms."""

    def __init__(self, *, cache_ttl_seconds: float = 3.0) -> None:
        self._ttl = max(0.5, cache_ttl_seconds)
        self._lock = threading.Lock()
        self._cached: HardwareSnapshot | None = None
        self._cached_at = 0.0
        self._prev_cpu_sample: tuple[int, int] | None = None
        self._has_psutil = False
        self._psutil_primed = False
        try:
            import psutil  # type: ignore[import-not-found]

            # Inizializza la baseline del contatore CPU così la prima lettura reale non è 0.0 fittizio.
            psutil.cpu_percent(interval=None)
            self._has_psutil = True
            self._psutil_primed = True
        except Exception:
            self._has_psutil = False

    def _probe_ram_and_cpu(self) -> tuple[float | None, float | None, float | None, float | None, str]:
        if self._has_psutil:
            try:
                import psutil  # type: ignore[import-not-found]

                vm = psutil.virtual_memory()
                cpu: float | None = float(psutil.cpu_percent(interval=None))
                if not self._psutil_primed:
                    # Alla prima chiamata psutil non ha un intervallo precedente: restituisce None onesto.
                    cpu = None
                    self._psutil_primed = True
                return (
                    vm.total / _GIB,
                    vm.used / _GIB,
                    vm.available / _GIB,
                    cpu,
                    "psutil",
                )
            except Exception:
                pass

        if sys.platform == "win32":
            total, used, avail = _probe_ram_windows()
            return total, used, avail, None, "win32" if total is not None else "unavailable"

        total, used, avail = _probe_ram_linux()
        cpu_pct: float | None = None
        sample = _probe_cpu_linux_sample()
        if sample is not None:
            if self._prev_cpu_sample is not None:
                d_idle = sample[0] - self._prev_cpu_sample[0]
                d_total = sample[1] - self._prev_cpu_sample[1]
                if d_total > 0:
                    cpu_pct = round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)
            self._prev_cpu_sample = sample
        if cpu_pct is None:
            try:
                load1 = os.getloadavg()[0]
                cores = os.cpu_count() or 1
                cpu_pct = round(max(0.0, min(100.0, (load1 / cores) * 100.0)), 1)
            except (AttributeError, OSError):
                pass
        return total, used, avail, cpu_pct, "procfs" if total is not None else "unavailable"

    def snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        now = time.monotonic()
        with self._lock:
            if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
                return self._cached

        notes: list[str] = []
        ram_total, ram_used, ram_avail, cpu_pct, ram_src = self._probe_ram_and_cpu()
        if ram_total is None:
            notes.append("RAM di sistema non rilevata")
        if cpu_pct is None:
            if sys.platform == "win32" and not self._has_psutil:
                notes.append("Utilizzo CPU su Windows non disponibile (psutil non installato)")
            else:
                notes.append("Utilizzo CPU non disponibile")

        gpu_name, vram_total, vram_used, vram_avail, gpu_pct = _probe_nvidia_smi()
        gpu_vendor: str | None = "nvidia" if gpu_name else None
        source = ram_src
        if gpu_name:
            source = f"{ram_src}+nvidia-smi" if ram_src != "unavailable" else "nvidia-smi"
        else:
            notes.append("GPU/VRAM non rilevata (nvidia-smi assente o GPU non NVIDIA)")

        snap = HardwareSnapshot(
            ram_total_gb=_round_gb(ram_total),
            ram_used_gb=_round_gb(ram_used),
            ram_available_gb=_round_gb(ram_avail),
            cpu_percent=round(cpu_pct, 1) if cpu_pct is not None else None,
            gpu_name=gpu_name,
            gpu_vendor=gpu_vendor,
            gpu_percent=round(gpu_pct, 1) if gpu_pct is not None else None,
            vram_total_gb=_round_gb(vram_total),
            vram_used_gb=_round_gb(vram_used),
            vram_available_gb=_round_gb(vram_avail),
            detection_source=source,
            notes=notes,
        )
        with self._lock:
            self._cached = snap
            self._cached_at = now
        return snap


class UnavailableHardwareMonitor(HardwareMonitor):
    """Implementazione di test / fallback quando il monitoraggio è disabilitato."""

    def snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        return HardwareSnapshot(
            detection_source="unavailable",
            notes=["Monitoraggio hardware non disponibile in questo ambiente."],
        )
