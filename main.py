"""Entry point for QuickCapture (with single-instance guard & tray support)."""

from __future__ import annotations

import ctypes
import os
import sys

from PyQt5.QtCore import QStandardPaths, Qt
from PyQt5.QtNetwork import QLocalServer, QLocalSocket
from PyQt5.QtWidgets import QApplication

from icon_factory import build_app_icon, export_icon_assets
from ui_main import MainWindow

SERVER_NAME = "QuickCapture_SingleInstance_v1"


def _set_windows_app_id() -> None:
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("QuickCapture.TrayApp.1")
        except Exception:
            pass


def _notify_existing_instance(show_window: bool) -> bool:
    """Return True if an existing QuickCapture instance was found and notified."""
    socket = QLocalSocket()
    socket.connectToServer(SERVER_NAME)
    if socket.waitForConnected(250):
        cmd = b"SHOW" if show_window else b"PING"
        socket.write(cmd)
        socket.flush()
        socket.waitForBytesWritten(250)
        socket.disconnectFromServer()
        return True
    return False


def main() -> int:
    start_in_tray = "--tray" in sys.argv

    _set_windows_app_id()
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("QuickCapture")
    app.setQuitOnLastWindowClosed(False)

    if _notify_existing_instance(show_window=not start_in_tray):
        return 0

    if not getattr(sys, "frozen", False):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        ico_file = os.path.join(base_dir, "assets", "quickcapture.ico")
        if not os.path.exists(ico_file):
            export_icon_assets(os.path.join(base_dir, "assets"))
    app.setWindowIcon(build_app_icon(recording=False))

    screenshot_dir = os.path.normpath(
        QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        or os.path.join(os.path.expanduser("~"), "Pictures")
    )
    video_dir = os.path.normpath(
        QStandardPaths.writableLocation(QStandardPaths.MoviesLocation)
        or os.path.join(os.path.expanduser("~"), "Videos")
    )
    window = MainWindow(
        screenshot_dir=screenshot_dir,
        video_dir=video_dir,
        main_script_path=os.path.abspath(__file__),
    )

    # Start single-instance listener
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer(app)
    server.listen(SERVER_NAME)

    def _on_new_connection() -> None:
        conn = server.nextPendingConnection()
        if conn is None:
            return
        if conn.waitForReadyRead(250):
            data = bytes(conn.readAll()).strip()
            if data == b"SHOW":
                window.show_panel()
        conn.close()

    server.newConnection.connect(_on_new_connection)

    if not start_in_tray:
        window.show_panel()

    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
