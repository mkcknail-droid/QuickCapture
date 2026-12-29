"""Native Windows global hotkey registration for PyQt5 (zero third-party deps)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Optional

from PyQt5.QtCore import QAbstractNativeEventFilter, QObject, pyqtSignal
from PyQt5.QtWidgets import QApplication

WM_HOTKEY = 0x0312

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

VK_F1 = 0x70


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    """Intercepts Windows WM_HOTKEY messages on the Qt GUI thread."""

    def __init__(self, hotkey_id: int, callback) -> None:
        super().__init__()
        self._hotkey_id = hotkey_id
        self._callback = callback

    def nativeEventFilter(self, eventType, message):  # type: ignore[override]
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == self._hotkey_id:
                    self._callback()
                    return True, 0
            except Exception:
                pass
        return False, 0


class GlobalHotkey(QObject):
    """Registers a thread-level Windows global hotkey that works even when hidden in tray."""

    triggered = pyqtSignal()

    def __init__(
        self,
        hotkey_id: int = 1001,
        modifiers: int = MOD_CONTROL | MOD_NOREPEAT,
        vk: int = VK_F1,
        label: str = "Ctrl+F1",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.hotkey_id = hotkey_id
        self.modifiers = modifiers
        self.vk = vk
        self.label = label
        self._registered = False
        self._filter: Optional[_WinHotkeyFilter] = None

    @property
    def is_registered(self) -> bool:
        return self._registered

    def register(self) -> bool:
        if os.name != "nt":
            return False
        if self._registered:
            return True

        app = QApplication.instance()
        if app is None:
            return False

        ok = bool(
            ctypes.windll.user32.RegisterHotKey(
                None,
                self.hotkey_id,
                self.modifiers,
                self.vk,
            )
        )
        if not ok:
            return False

        self._filter = _WinHotkeyFilter(self.hotkey_id, self.triggered.emit)
        app.installNativeEventFilter(self._filter)
        self._registered = True
        return True

    def unregister(self) -> None:
        if not self._registered:
            return
        app = QApplication.instance()
        if app is not None and self._filter is not None:
            app.removeNativeEventFilter(self._filter)
        self._filter = None
        if os.name == "nt":
            try:
                ctypes.windll.user32.UnregisterHotKey(None, self.hotkey_id)
            except Exception:
                pass
        self._registered = False
