from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QWidget


def get_icon_path() -> Path:
    """Resolve bundled icon path for both normal runs and PyInstaller --onefile."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(getattr(sys, "_MEIPASS"))
    else:
        base = Path(__file__).resolve().parent.parent
    return base / "assets" / "icon.ico"


def load_app_icon() -> QIcon:
    p = get_icon_path()
    if p.exists():
        return QIcon(str(p))
    return QIcon()


def apply_windows_titlebar_theme(window: QWidget, dark: bool) -> None:
    """Toggle native Windows 10/11 dark title bar via DwmSetWindowAttribute."""
    if sys.platform != "win32" or not window.isWindow():
        return
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        user32 = ctypes.windll.user32
        val = ctypes.c_int(1 if dark else 0)
        # Attribute 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 & Win10 20H1+), 19 = older Win10
        res = dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        if res != 0:
            dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
        # Force Windows to repaint the non-client title bar immediately
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass


class WindowsDarkTitleBarFilter(QObject):
    """App-wide event filter so all dialogs, message boxes, and windows match the dark/light title bar."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.dark: bool = False

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        app = QApplication.instance()
        if app is not None:
            for w in app.topLevelWidgets():
                if w.isVisible():
                    apply_windows_titlebar_theme(w, self.dark)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            apply_windows_titlebar_theme(obj, self.dark)
        return super().eventFilter(obj, event)
