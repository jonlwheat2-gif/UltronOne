from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psutil


def active_window() -> dict[str, Any] | None:
    """Return the foreground window only on Windows and only when opted in."""
    if platform.system() != "Windows":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process_name = ""
    try:
        process_name = psutil.Process(pid.value).name()
    except (psutil.Error, ValueError):
        pass
    return {"title": buffer.value, "process": process_name, "pid": pid.value}


def snapshot(include_active_window: bool = False) -> dict[str, Any]:
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(str(Path.home().anchor))
    battery = None
    if hasattr(psutil, "sensors_battery"):
        try:
            value = psutil.sensors_battery()
            if value:
                battery = {"percent": round(value.percent, 1), "plugged_in": value.power_plugged, "seconds_left": value.secsleft}
        except (AttributeError, OSError):
            pass
    result = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "hostname": platform.node(),
        "cpu_percent": psutil.cpu_percent(interval=0.15),
        "cpu_count": psutil.cpu_count(logical=True),
        "memory": {"total": memory.total, "used": memory.used, "percent": memory.percent},
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free, "percent": disk.percent},
        "boot_time": psutil.boot_time(),
        "process_count": len(psutil.pids()),
        "battery": battery,
        "active_window": active_window() if include_active_window else None,
    }
    return result


def processes(limit: int = 40) -> list[dict[str, Any]]:
    items = []
    for process in psutil.process_iter(["pid", "name", "username", "memory_info", "cpu_percent"]):
        try:
            info = process.info
            items.append({
                "pid": info["pid"],
                "name": info["name"],
                "user": info["username"] or "",
                "memory": info["memory_info"].rss if info["memory_info"] else 0,
                "cpu_percent": info["cpu_percent"] or 0,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    items.sort(key=lambda item: item["memory"], reverse=True)
    return items[: max(1, min(limit, 100))]


_ALIASES: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad.exe", "notepad"),
    "calculator": ("calc.exe", "calc", "gnome-calculator"),
    "paint": ("mspaint.exe", "mspaint"),
    "explorer": ("explorer.exe", "nautilus", "finder"),
    "terminal": ("wt.exe", "WindowsTerminal.exe", "gnome-terminal", "terminal"),
    "vscode": ("code.cmd", "code", "Code.exe"),
    "edge": ("msedge.exe", "microsoft-edge"),
    "chrome": ("chrome.exe", "google-chrome", "chromium", "chromium-browser"),
    "firefox": ("firefox.exe", "firefox"),
}


def open_application(alias: str) -> dict[str, Any]:
    """Launch a fixed alias only; arbitrary paths and arguments are rejected."""
    clean = (alias or "").strip().lower()
    if clean not in _ALIASES:
        raise ValueError(f"Unknown app alias. Allowed: {', '.join(sorted(_ALIASES))}")
    candidates = _ALIASES[clean]
    executable = next((shutil.which(candidate) for candidate in candidates if shutil.which(candidate)), None)
    if not executable and platform.system() == "Windows":
        roots = [os.getenv("ProgramFiles", ""), os.getenv("ProgramFiles(x86)", ""), os.getenv("LOCALAPPDATA", "")]
        relative = {
            "vscode": ("Microsoft VS Code", "Code.exe"),
            "chrome": ("Google", "Chrome", "Application", "chrome.exe"),
            "edge": ("Microsoft", "Edge", "Application", "msedge.exe"),
        }.get(clean)
        if relative:
            for root in roots:
                candidate = Path(root, *relative)
                if candidate.exists():
                    executable = str(candidate)
                    break
    if not executable:
        raise RuntimeError(f"No installed executable was found for '{clean}'.")
    flags = 0
    if platform.system() == "Windows":
        flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
    process = subprocess.Popen([executable], close_fds=True, creationflags=flags)
    return {"alias": clean, "pid": process.pid, "executable": executable, "status": "launched"}
