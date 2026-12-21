"""Inicio automático de BanNoobs al abrir el cliente de League of Legends (Windows)."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import psutil

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "BanNoobsWatcher"
WATCHER_FLAG = "--watch-lol"

MUTEX_MAIN_APP = "Local\\BanNoobsMainAppMutex"
MUTEX_WATCHER = "Local\\BanNoobsLolWatcherMutex"
ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000
CREATE_NO_WINDOW = 0x08000000


def _project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _resolve_pythonw() -> str:
    exe = Path(sys.executable).resolve()
    if exe.name.lower() == "python.exe":
        pw = exe.with_name("pythonw.exe")
        if pw.is_file():
            return str(pw)
    return str(exe)


def build_app_command(extra_args: list[str] | None = None) -> list[str]:
    """Construye el comando para lanzar BanNoobs tanto en modo .exe como en desarrollo Python."""
    args = list(extra_args or [])
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve()), *args]
    main_py = _project_root() / "main.py"
    return [_resolve_pythonw(), str(main_py), *args]


def build_watcher_registry_cmd() -> str:
    cmd = build_app_command([WATCHER_FLAG])
    return " ".join(f'"{part}"' if " " in part else part for part in cmd)


def acquire_mutex(name: str) -> tuple[Any, bool]:
    """
    Intenta adquirir un Mutex de Windows.
    Devuelve `(handle, acquired)` donde `acquired=False` si ya existía otra instancia.
    """
    if os.name != "nt":
        return None, True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None, True
    already = kernel32.GetLastError() == ERROR_ALREADY_EXISTS
    if already:
        kernel32.CloseHandle(handle)
        return None, False
    return handle, True


def is_mutex_active(name: str) -> bool:
    """Comprueba si existe una instancia activa que mantiene el Mutex dado."""
    if os.name != "nt":
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


def is_lol_client_running() -> bool:
    """Detecta si el cliente de League of Legends (`LeagueClientUx.exe`) está abierto."""
    for proc in psutil.process_iter(attrs=["name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name in ("leagueclientux.exe", "leagueclient.exe"):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def is_auto_launch_enabled() -> bool:
    """Devuelve True si el watcher está registrado en el inicio de Windows (HKCU Run)."""
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def start_watcher_background() -> bool:
    """Lanza el proceso vigilante `--watch-lol` en segundo plano si aún no está activo."""
    if is_mutex_active(MUTEX_WATCHER):
        return True
    try:
        cmd = build_app_command([WATCHER_FLAG])
        kwargs: dict[str, Any] = {
            "cwd": str(_project_root()),
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        subprocess.Popen(cmd, **kwargs)
        return True
    except Exception:
        return False


def stop_watcher_background() -> int:
    """Detiene cualquier proceso vigilante `--watch-lol` activo sin tocar la ventana principal."""
    stopped = 0
    my_pid = os.getpid()
    for proc in psutil.process_iter(attrs=["pid", "cmdline"]):
        try:
            if proc.info.get("pid") == my_pid:
                continue
            cmdline = proc.info.get("cmdline") or []
            if any(str(arg) == WATCHER_FLAG for arg in cmdline):
                proc.terminate()
                stopped += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return stopped


def set_auto_launch_with_lol(enabled: bool) -> dict[str, Any]:
    """Activa o desactiva el registro en Windows Startup y el proceso vigilante ligero."""
    if winreg is None:
        return {"ok": False, "enabled": False, "error": "Solo disponible en Windows"}

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, build_watcher_registry_cmd())
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        return {"ok": False, "enabled": is_auto_launch_enabled(), "error": str(exc)}

    if enabled:
        start_watcher_background()
    else:
        stop_watcher_background()

    return {"ok": True, "enabled": is_auto_launch_enabled()}


def run_lol_watcher(poll_interval: float = 5.0) -> None:
    """
    Proceso vigilante ultraligero (`--watch-lol`):
    Espera en segundo plano (~0% CPU) y abre BanNoobs automáticamente cada vez que se inicia LoL.
    """
    handle, acquired = acquire_mutex(MUTEX_WATCHER)
    if not acquired:
        return

    try:
        lol_was_running = is_lol_client_running()
        while True:
            time.sleep(poll_interval)
            if not is_auto_launch_enabled():
                break

            lol_now = is_lol_client_running()
            if lol_now and not lol_was_running:
                if not is_mutex_active(MUTEX_MAIN_APP):
                    try:
                        cmd = build_app_command()
                        kwargs: dict[str, Any] = {"cwd": str(_project_root()), "close_fds": True}
                        if os.name == "nt":
                            kwargs["creationflags"] = CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
                        subprocess.Popen(cmd, **kwargs)
                    except Exception:
                        pass
            lol_was_running = lol_now
    finally:
        if handle and os.name == "nt":
            try:
                ctypes.windll.kernel32.CloseHandle(handle)
            except Exception:
                pass
