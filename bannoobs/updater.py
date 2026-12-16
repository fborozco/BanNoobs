"""Auto-actualizador seguro contra GitHub Releases (solo lectura, sin tocar datos locales)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__

GITHUB_REPO = "fborozco/BanNoobs"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def parse_version(tag: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(tag or ""))
    return tuple(int(n) for n in nums) if nums else (0,)


def is_newer_version(latest_tag: str, current_version: str = __version__) -> bool:
    return parse_version(latest_tag) > parse_version(current_version)


def check_for_updates(current_version: str = __version__, timeout: float = 4.0) -> dict[str, Any]:
    """Consulta GitHub Releases en solo lectura. Si no hay internet, falla en silencio sin afectar la app."""
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"BanNoobs/{current_version}",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {
            "checked": False,
            "available": False,
            "current": current_version,
            "latest": current_version,
            "error": str(exc),
        }

    tag = str(data.get("tag_name") or "").strip()
    release_url = str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest")
    notes = str(data.get("body") or "").strip()
    exe_url = ""
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        if name == "bannoobs.exe":
            exe_url = str(asset.get("browser_download_url") or "")
            break

    available = bool(tag and is_newer_version(tag, current_version))
    return {
        "checked": True,
        "available": available,
        "current": current_version,
        "latest": tag.lstrip("v") if tag else current_version,
        "tag": tag,
        "download_url": exe_url,
        "release_url": release_url,
        "notes": notes[:400],
        "is_frozen": bool(getattr(sys, "frozen", False)),
    }


def download_and_schedule_replace(download_url: str) -> dict[str, Any]:
    """
    Descarga el nuevo BanNoobs.exe a %TEMP%, valida encabezado PE ('MZ') y prepara un script
    que espera a que cierre el proceso actual, reemplaza el .exe (sin tocar data/) y relanza la app.
    """
    if not getattr(sys, "frozen", False):
        return {
            "ok": False,
            "reason": "source_mode",
            "message": "Estás ejecutando BanNoobs desde código Python; usa BanNoobs.exe instalado para auto-actualizar.",
        }

    if not download_url or not download_url.startswith("https://"):
        return {"ok": False, "reason": "invalid_url", "message": "URL de descarga no válida."}

    current_exe = Path(sys.executable).resolve()
    tmp_dir = Path(tempfile.gettempdir())
    new_exe = tmp_dir / "BanNoobs_update_new.exe"
    updater_bat = tmp_dir / "bannoobs_apply_update.bat"

    req = urllib.request.Request(download_url, headers={"User-Agent": f"BanNoobs/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            content = resp.read()
        if len(content) < 1_000_000 or not content.startswith(b"MZ"):
            return {"ok": False, "reason": "corrupt_download", "message": "El archivo descargado no es un ejecutable válido."}
        new_exe.write_bytes(content)
    except Exception as exc:
        return {"ok": False, "reason": "download_failed", "message": f"Error descargando actualización: {exc}"}

    pid = os.getpid()
    bat_content = f"""@echo off
setlocal
:waitloop
tasklist /FI "PID eq {pid}" 2>NUL | find /I "{pid}" >NUL
if "%ERRORLEVEL%"=="0" (
    timeout /t 1 /nobreak >NUL
    goto waitloop
)
move /Y "{new_exe}" "{current_exe}" >NUL
start "" "{current_exe}"
del "%~f0" >NUL 2>&1
"""
    updater_bat.write_text(bat_content, encoding="utf-8")

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
        subprocess, "DETACHED_PROCESS", 0x00000008
    )
    subprocess.Popen(
        ["cmd.exe", "/c", str(updater_bat)],
        creationflags=creation_flags,
        close_fds=True,
    )
    return {"ok": True, "restarting": True}
