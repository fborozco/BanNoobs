"""Punto de entrada principal de la aplicación de escritorio BanNoobs."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from pathlib import Path

from bannoobs.autostart import (
    MUTEX_MAIN_APP,
    WATCHER_FLAG,
    acquire_mutex,
    run_lol_watcher,
)


def get_centered_geometry(pref_w: int = 1360, pref_h: int = 860) -> tuple[int, int, int, int]:
    """Calcula tamaño y posición (x, y) centrados en el área útil de la pantalla (sin barra de tareas)."""
    work = wintypes.RECT()
    ok = ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
    if ok:
        work_x, work_y = work.left, work.top
        work_w = max(800, work.right - work.left)
        work_h = max(600, work.bottom - work.top)
    else:
        work_x, work_y = 0, 0
        work_w = 1440
        work_h = 852

    win_w = min(pref_w, work_w - 36)
    win_h = min(pref_h, work_h - 28)
    pos_x = work_x + max(0, (work_w - win_w) // 2)
    pos_y = work_y + max(0, (work_h - win_h) // 2)
    return win_w, win_h, pos_x, pos_y


def resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resolve_ui_index() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")) / "bannoobs" / "ui" / "index.html"
    return Path(__file__).resolve().parent / "bannoobs" / "ui" / "index.html"


def main() -> None:
    if WATCHER_FLAG in sys.argv[1:]:
        run_lol_watcher()
        return

    mutex_handle, acquired = acquire_mutex(MUTEX_MAIN_APP)
    if not acquired:
        return

    import webview
    from bannoobs.engine import AppEngine, DesktopAPI, WINDOW_TITLE

    base_dir = resolve_base_dir()
    engine = AppEngine(base_dir=base_dir)
    api = DesktopAPI(engine)
    engine.start()

    ui_path = resolve_ui_index()
    win_w, win_h, pos_x, pos_y = get_centered_geometry(1360, 860)
    window = webview.create_window(
        title=WINDOW_TITLE,
        url=ui_path.as_uri(),
        js_api=api,
        width=win_w,
        height=win_h,
        x=pos_x,
        y=pos_y,
        resizable=False,
        background_color="#090d16",
        text_select=True,
    )

    def _on_shown() -> None:
        try:
            window.move(pos_x, pos_y)
        except Exception:
            pass

    def _on_closed() -> None:
        engine.stop()

    window.events.shown += _on_shown
    window.events.closed += _on_closed
    try:
        webview.start(debug=False)
    finally:
        if mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass


if __name__ == "__main__":
    main()
