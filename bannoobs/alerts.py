"""Alertas nativas de Windows (sonido y parpadeo en barra de tareas) 100% locales."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading


class FLASHWINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("hwnd", wintypes.HWND),
        ("dwFlags", wintypes.DWORD),
        ("uCount", wintypes.UINT),
        ("dwTimeout", wintypes.DWORD),
    ]


def play_repeat_offender_alert() -> None:
    """Emite una alerta sonora distintiva en segundo plano (100% local en Windows)."""
    def _beep() -> None:
        try:
            import winsound
            winsound.Beep(880, 160)
            winsound.Beep(1175, 180)
            winsound.Beep(880, 220)
        except Exception:
            pass

    threading.Thread(target=_beep, daemon=True).start()


def flash_window_by_title(window_title: str = "BanNoobs") -> None:
    """Hace parpadear el ícono de BanNoobs en la barra de tareas de Windows al detectar un reincidente."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, window_title)
        if not hwnd:
            return
        FLASHW_ALL = 0x00000003
        FLASHW_TIMERNOFG = 0x0000000C
        info = FLASHWINFO(
            cbSize=ctypes.sizeof(FLASHWINFO),
            hwnd=hwnd,
            dwFlags=FLASHW_ALL | FLASHW_TIMERNOFG,
            uCount=5,
            dwTimeout=0,
        )
        user32.FlashWindowEx(ctypes.byref(info))
    except Exception:
        pass
