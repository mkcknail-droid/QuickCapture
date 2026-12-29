"""Main floating window and system tray controller for QuickCapture."""

from __future__ import annotations

import ctypes
import os
from datetime import datetime
from typing import Optional

from PyQt5.QtCore import QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QCloseEvent, QMouseEvent, QPixmap
from PyQt5.QtWidgets import (
    QAction,
    QActionGroup,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from audio_capture import list_audio_devices
from autostart import is_autostart_enabled, set_autostart
from hotkey import GlobalHotkey, MOD_CONTROL, MOD_NOREPEAT, VK_F1
from icon_factory import build_app_icon, render_icon_pixmap
from overlay import RecordingFrame, RecordingHUD, RegionSelector
from recorder import RecordRegion, ScreenRecorder


class MainWindow(QWidget):
    """Minimal dark floating window with full Windows system tray integration."""

    def __init__(self, screenshot_dir: str, video_dir: str, main_script_path: str) -> None:
        super().__init__()
        self.screenshot_dir = screenshot_dir
        self.video_dir = video_dir
        self._main_script_path = main_script_path
        os.makedirs(self.screenshot_dir, exist_ok=True)
        os.makedirs(self.video_dir, exist_ok=True)

        self._icon_normal = build_app_icon(recording=False)
        self._icon_recording = build_app_icon(recording=True)

        self._recorder = ScreenRecorder(self)
        self._selector: Optional[RegionSelector] = None
        self._rec_frame: Optional[RecordingFrame] = None
        self._rec_hud: Optional[RecordingHUD] = None
        self._pending_rec_logical: Optional[QRect] = None
        self._selected_sys_dev: Optional[int] = None  # None = auto default output loopback
        self._selected_mic_dev: Optional[int] = None  # None = auto default mic/headset input
        self._last_file: Optional[str] = None
        self._drag_pos: Optional[QPoint] = None
        self._always_on_top = True
        self._elapsed_seconds = 0
        self._blink_on = True
        self._quitting = False
        self._tray_hint_shown = False
        self._restore_after_action = True

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._on_tick)

        self._setup_window()
        self._build_ui()
        self._setup_tray()
        self._setup_hotkey()
        self._connect_signals()

    def _setup_window(self) -> None:
        self.setWindowTitle("QuickCapture - 截屏与录屏")
        self.setWindowIcon(self._icon_normal)
        self.setFixedWidth(410)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)

        self._card = QFrame(self)
        self._card.setObjectName("card")
        outer.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(12)

        # --- Header bar ---
        header = QHBoxLayout()
        header.setSpacing(8)

        logo = QLabel()
        logo.setPixmap(render_icon_pixmap(22, recording=False))
        logo.setFixedSize(22, 22)

        title = QLabel("QuickCapture")
        title.setObjectName("titleLabel")
        subtitle = QLabel("截屏 · 录屏")
        subtitle.setObjectName("subtitleLabel")

        self._btn_pin = QPushButton("已置顶")
        self._btn_pin.setObjectName("pinBtn")
        self._btn_pin.setCheckable(True)
        self._btn_pin.setChecked(True)
        self._btn_pin.setCursor(Qt.PointingHandCursor)
        self._btn_pin.setToolTip("当前已置顶，点击取消置顶")

        btn_min = QPushButton("—")
        btn_min.setObjectName("winCtrlBtn")
        btn_min.setFixedSize(26, 24)
        btn_min.setToolTip("最小化到托盘")
        btn_min.clicked.connect(self.hide_to_tray)

        btn_close = QPushButton("×")
        btn_close.setObjectName("winCloseBtn")
        btn_close.setFixedSize(26, 24)
        btn_close.setToolTip("隐藏到托盘（右键托盘图标可退出）")
        btn_close.clicked.connect(self.close)

        header.addWidget(logo)
        header.addWidget(title)
        header.addWidget(subtitle)
        header.addStretch()
        header.addWidget(self._btn_pin)
        header.addWidget(btn_min)
        header.addWidget(btn_close)
        root.addLayout(header)

        # --- Stacked main content (Idle vs Recording) ---
        self._stack = QStackedWidget()
        root.addWidget(self._stack)

        # Page 0: Idle controls
        idle_page = QWidget()
        idle_layout = QVBoxLayout(idle_page)
        idle_layout.setContentsMargins(0, 0, 0, 0)
        idle_layout.setSpacing(10)

        # Screenshot group
        shot_box = QFrame()
        shot_box.setObjectName("sectionBox")
        shot_layout = QVBoxLayout(shot_box)
        shot_layout.setContentsMargins(12, 10, 12, 12)
        shot_layout.setSpacing(8)

        shot_hdr = QLabel("截屏")
        shot_hdr.setObjectName("sectionTitle")
        shot_layout.addWidget(shot_hdr)

        shot_btns = QHBoxLayout()
        shot_btns.setSpacing(8)

        self._btn_shot_region = QPushButton("区域截屏")
        self._btn_shot_region.setObjectName("primaryBlueBtn")
        self._btn_shot_region.setMinimumHeight(38)

        self._btn_shot_full = QPushButton("全屏截屏")
        self._btn_shot_full.setObjectName("secondaryBtn")
        self._btn_shot_full.setMinimumHeight(38)

        shot_btns.addWidget(self._btn_shot_region, 1)
        shot_btns.addWidget(self._btn_shot_full, 1)
        shot_layout.addLayout(shot_btns)
        idle_layout.addWidget(shot_box)

        # Recording group
        rec_box = QFrame()
        rec_box.setObjectName("sectionBox")
        rec_layout = QVBoxLayout(rec_box)
        rec_layout.setContentsMargins(12, 10, 12, 12)
        rec_layout.setSpacing(8)

        rec_hdr_row = QHBoxLayout()
        rec_hdr = QLabel("录屏 (MP4)")
        rec_hdr.setObjectName("sectionTitle")

        fps_label = QLabel("帧率")
        fps_label.setObjectName("mutedLabel")
        self._fps_combo = QComboBox()
        self._fps_combo.setObjectName("fpsCombo")
        self._fps_combo.addItems(["24 FPS", "30 FPS", "60 FPS"])
        self._fps_combo.setCurrentText("30 FPS")
        self._fps_combo.setFixedWidth(84)

        rec_hdr_row.addWidget(rec_hdr)
        rec_hdr_row.addStretch()
        rec_hdr_row.addWidget(fps_label)
        rec_hdr_row.addWidget(self._fps_combo)
        rec_layout.addLayout(rec_hdr_row)

        rec_btns = QHBoxLayout()
        rec_btns.setSpacing(8)

        self._btn_rec_region = QPushButton("区域录屏")
        self._btn_rec_region.setObjectName("primaryRedBtn")
        self._btn_rec_region.setMinimumHeight(38)

        self._btn_rec_full = QPushButton("全屏录屏")
        self._btn_rec_full.setObjectName("secondaryBtn")
        self._btn_rec_full.setMinimumHeight(38)

        rec_btns.addWidget(self._btn_rec_region, 1)
        rec_btns.addWidget(self._btn_rec_full, 1)
        rec_layout.addLayout(rec_btns)
        idle_layout.addWidget(rec_box)

        self._stack.addWidget(idle_page)

        # Page 1: Active recording panel
        rec_active_page = QWidget()
        rec_active_layout = QVBoxLayout(rec_active_page)
        rec_active_layout.setContentsMargins(0, 0, 0, 0)

        active_box = QFrame()
        active_box.setObjectName("recordingBox")
        ab_layout = QVBoxLayout(active_box)
        ab_layout.setContentsMargins(14, 14, 14, 14)
        ab_layout.setSpacing(12)

        status_row = QHBoxLayout()
        self._rec_dot = QLabel("●")
        self._rec_dot.setObjectName("recDot")
        self._rec_status_lbl = QLabel("正在录制")
        self._rec_status_lbl.setObjectName("recTitle")
        self._rec_timer_lbl = QLabel("00:00")
        self._rec_timer_lbl.setObjectName("recTimer")

        status_row.addWidget(self._rec_dot)
        status_row.addWidget(self._rec_status_lbl)
        status_row.addStretch()
        status_row.addWidget(self._rec_timer_lbl)
        ab_layout.addLayout(status_row)

        self._rec_info_lbl = QLabel("全屏 · 30 FPS")
        self._rec_info_lbl.setObjectName("mutedLabel")
        ab_layout.addWidget(self._rec_info_lbl)

        self._btn_stop_rec = QPushButton("停止录制并保存")
        self._btn_stop_rec.setObjectName("stopBtn")
        self._btn_stop_rec.setMinimumHeight(40)
        ab_layout.addWidget(self._btn_stop_rec)

        rec_active_layout.addWidget(active_box)
        self._stack.addWidget(rec_active_page)

        # --- Footer ---
        footer = QHBoxLayout()
        footer.setSpacing(6)

        self._status_btn = QPushButton("就绪 · 截屏自动复制到剪贴板")
        self._status_btn.setObjectName("statusBtn")
        self._status_btn.setCursor(Qt.PointingHandCursor)
        self._status_btn.setToolTip("点击打开最近保存的文件")

        btn_open_pic = QPushButton("图片目录")
        btn_open_pic.setObjectName("footerBtn")
        btn_open_pic.setToolTip(f"打开截图保存目录：{self.screenshot_dir}")
        btn_open_pic.clicked.connect(self._open_screenshot_dir)

        btn_open_vid = QPushButton("视频目录")
        btn_open_vid.setObjectName("footerBtn")
        btn_open_vid.setToolTip(f"打开录屏保存目录：{self.video_dir}")
        btn_open_vid.clicked.connect(self._open_video_dir)

        footer.addWidget(self._status_btn, 1)
        footer.addWidget(btn_open_pic)
        footer.addWidget(btn_open_vid)
        root.addLayout(footer)

        self._apply_styles()

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(self._icon_normal, self)
        self._tray.setToolTip("QuickCapture · 截屏与录屏 (Ctrl+F1)")

        menu = QMenu()
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #1B1E27;
                color: #F3F4F6;
                border: 1px solid #303647;
                border-radius: 8px;
                padding: 6px 4px;
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                font-size: 13px;
            }
            QMenu::item {
                padding: 6px 24px 6px 14px;
                border-radius: 5px;
            }
            QMenu::item:selected {
                background-color: #2563EB;
                color: #FFFFFF;
            }
            QMenu::item:disabled {
                color: #6B7280;
            }
            QMenu::separator {
                height: 1px;
                background: #2C3140;
                margin: 5px 8px;
            }
            """
        )

        self._act_toggle_win = QAction("显示主面板 (Ctrl+F1)", self)
        self._act_toggle_win.triggered.connect(self.toggle_window)

        self._act_stop_rec = QAction("停止录制并保存", self)
        self._act_stop_rec.triggered.connect(self._stop_recording)
        self._act_stop_rec.setVisible(False)

        self._act_shot_region = QAction("区域截屏", self)
        self._act_shot_region.triggered.connect(lambda: self._start_region_screenshot(from_tray=True))

        self._act_shot_full = QAction("全屏截屏", self)
        self._act_shot_full.triggered.connect(lambda: self._capture_fullscreen(from_tray=True))

        self._act_rec_region = QAction("区域录屏", self)
        self._act_rec_region.triggered.connect(self._start_region_record)

        self._act_rec_full = QAction("全屏录屏", self)
        self._act_rec_full.triggered.connect(self._start_fullscreen_record)

        self._audio_menu = QMenu("音频设备", menu)
        self._audio_menu.setStyleSheet(menu.styleSheet())

        self._sys_dev_menu = QMenu("系统声音来源", self._audio_menu)
        self._sys_dev_menu.setStyleSheet(menu.styleSheet())
        self._mic_dev_menu = QMenu("耳机/麦克风设备", self._audio_menu)
        self._mic_dev_menu.setStyleSheet(menu.styleSheet())

        self._audio_menu.addMenu(self._sys_dev_menu)
        self._audio_menu.addMenu(self._mic_dev_menu)

        act_open_pic = QAction("打开图片目录", self)
        act_open_pic.triggered.connect(self._open_screenshot_dir)

        act_open_vid = QAction("打开视频目录", self)
        act_open_vid.triggered.connect(self._open_video_dir)

        self._act_autostart = QAction("开机自启动", self)
        self._act_autostart.setCheckable(True)
        self._act_autostart.setChecked(is_autostart_enabled())
        self._act_autostart.toggled.connect(self._on_toggle_autostart)

        act_quit = QAction("退出 QuickCapture", self)
        act_quit.triggered.connect(self.quit_app)

        menu.addAction(self._act_toggle_win)
        menu.addAction(self._act_stop_rec)
        menu.addSeparator()
        menu.addAction(self._act_shot_region)
        menu.addAction(self._act_shot_full)
        menu.addSeparator()
        menu.addAction(self._act_rec_region)
        menu.addAction(self._act_rec_full)
        menu.addMenu(self._audio_menu)
        menu.addSeparator()
        menu.addAction(act_open_pic)
        menu.addAction(act_open_vid)
        menu.addAction(self._act_autostart)
        menu.addSeparator()
        menu.addAction(act_quit)

        menu.aboutToShow.connect(self._refresh_tray_menu)
        self._tray_menu = menu
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _setup_hotkey(self) -> None:
        self._hotkey = GlobalHotkey(
            hotkey_id=1001,
            modifiers=MOD_CONTROL | MOD_NOREPEAT,
            vk=VK_F1,
            label="Ctrl+F1",
            parent=self,
        )
        self._hotkey.triggered.connect(self.summon_or_toggle)
        if not self._hotkey.register():
            self._tray.showMessage(
                "QuickCapture",
                "全局快捷键 Ctrl+F1 注册失败，可能被其他软件占用。",
                QSystemTrayIcon.Warning,
                3000,
            )

    def _refresh_tray_menu(self) -> None:
        self._act_toggle_win.setText(
            "隐藏主面板 (Ctrl+F1)" if self.isVisible() else "显示主面板 (Ctrl+F1)"
        )
        recording = self._recorder.is_recording
        self._act_stop_rec.setVisible(recording)
        self._act_rec_region.setEnabled(not recording)
        self._act_rec_full.setEnabled(not recording)
        self._audio_menu.setEnabled(not recording)

        self._populate_audio_device_menus()

        self._act_autostart.blockSignals(True)
        self._act_autostart.setChecked(is_autostart_enabled())
        self._act_autostart.blockSignals(False)

    def _populate_audio_device_menus(self) -> None:
        loopbacks, mics = list_audio_devices()

        self._sys_dev_menu.clear()
        sys_group = QActionGroup(self._sys_dev_menu)
        sys_group.setExclusive(True)
        act_auto_sys = QAction("自动跟随默认输出（推荐）", self._sys_dev_menu)
        act_auto_sys.setCheckable(True)
        act_auto_sys.setChecked(self._selected_sys_dev is None)
        act_auto_sys.triggered.connect(lambda: setattr(self, "_selected_sys_dev", None))
        sys_group.addAction(act_auto_sys)
        self._sys_dev_menu.addAction(act_auto_sys)
        if loopbacks:
            self._sys_dev_menu.addSeparator()
            for dev in loopbacks:
                label = dev.name.replace(" [Loopback]", "")
                act = QAction(label, self._sys_dev_menu)
                act.setCheckable(True)
                act.setChecked(self._selected_sys_dev == dev.index)
                act.triggered.connect(lambda _checked, idx=dev.index: setattr(self, "_selected_sys_dev", idx))
                sys_group.addAction(act)
                self._sys_dev_menu.addAction(act)

        self._mic_dev_menu.clear()
        mic_group = QActionGroup(self._mic_dev_menu)
        mic_group.setExclusive(True)
        act_auto_mic = QAction("自动跟随默认输入（推荐）", self._mic_dev_menu)
        act_auto_mic.setCheckable(True)
        act_auto_mic.setChecked(self._selected_mic_dev is None)
        act_auto_mic.triggered.connect(lambda: setattr(self, "_selected_mic_dev", None))
        mic_group.addAction(act_auto_mic)
        self._mic_dev_menu.addAction(act_auto_mic)
        if mics:
            self._mic_dev_menu.addSeparator()
            for dev in mics:
                act = QAction(dev.name, self._mic_dev_menu)
                act.setCheckable(True)
                act.setChecked(self._selected_mic_dev == dev.index)
                act.triggered.connect(lambda _checked, idx=dev.index: setattr(self, "_selected_mic_dev", idx))
                mic_group.addAction(act)
                self._mic_dev_menu.addAction(act)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.toggle_window()

    def _on_toggle_autostart(self, enabled: bool) -> None:
        ok = set_autostart(enabled, self._main_script_path)
        if not ok:
            self._act_autostart.blockSignals(True)
            self._act_autostart.setChecked(is_autostart_enabled())
            self._act_autostart.blockSignals(False)
            self._tray.showMessage(
                "QuickCapture",
                "修改开机自启动失败。",
                QSystemTrayIcon.Warning,
                2500,
            )

    def show_panel(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if os.name == "nt":
            try:
                ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
            except Exception:
                pass

    def toggle_window(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_panel()

    def summon_or_toggle(self) -> None:
        """Called by global hotkey Ctrl+F1: bring to front or hide if already active."""
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            self.hide()
        else:
            self.show_panel()

    def hide_to_tray(self) -> None:
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self._tray.showMessage(
                "QuickCapture",
                "已收起到系统托盘，单击托盘图标可随时唤出，右键可使用快捷截屏与录屏。",
                self._icon_normal,
                2800,
            )

    def quit_app(self) -> None:
        self._quitting = True
        self._hotkey.unregister()
        if self._recorder.is_recording:
            self._recorder.stop()
        self._clear_rec_overlays()
        if self._selector is not None:
            self._selector.close()
        self._tray.hide()
        QApplication.quit()

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                color: #F3F4F6;
            }
            QFrame#card {
                background-color: #16181F;
                border: 1px solid #2A2E3B;
                border-radius: 14px;
            }
            QLabel#titleLabel {
                font-size: 15px;
                font-weight: 700;
                color: #FFFFFF;
            }
            QLabel#subtitleLabel {
                font-size: 12px;
                color: #8B93A7;
            }
            QLabel#sectionTitle {
                font-size: 12px;
                font-weight: 600;
                color: #A7B0C4;
            }
            QLabel#mutedLabel {
                font-size: 12px;
                color: #8B93A7;
            }
            QFrame#sectionBox {
                background-color: #1E212B;
                border: 1px solid #2A2F3D;
                border-radius: 10px;
            }
            QFrame#recordingBox {
                background-color: #25191C;
                border: 1px solid #5C262B;
                border-radius: 10px;
            }
            QLabel#recDot {
                font-size: 14px;
                color: #EF4444;
            }
            QLabel#recTitle {
                font-size: 14px;
                font-weight: 600;
                color: #FCA5A5;
            }
            QLabel#recTimer {
                font-size: 18px;
                font-weight: 700;
                color: #FFFFFF;
                font-family: "Consolas", "Segoe UI", monospace;
            }
            QPushButton#primaryBlueBtn {
                background-color: #2563EB;
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 600;
            }
            QPushButton#primaryBlueBtn:hover {
                background-color: #1D4ED8;
            }
            QPushButton#primaryRedBtn {
                background-color: #DC2626;
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 600;
            }
            QPushButton#primaryRedBtn:hover {
                background-color: #B91C1C;
            }
            QPushButton#secondaryBtn {
                background-color: #2B3040;
                color: #E5E7EB;
                border: 1px solid #383E52;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 500;
            }
            QPushButton#secondaryBtn:hover {
                background-color: #353B4E;
            }
            QPushButton#stopBtn {
                background-color: #EF4444;
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                font-size: 14px;
                font-weight: 700;
            }
            QPushButton#stopBtn:hover {
                background-color: #DC2626;
            }
            QPushButton#stopBtn:disabled {
                background-color: #7F1D1D;
                color: #FCA5A5;
            }
            QPushButton#pinBtn {
                background-color: #232735;
                color: #9CA3AF;
                border: 1px solid #32384A;
                border-radius: 6px;
                padding: 3px 9px;
                font-size: 11px;
                font-weight: 500;
            }
            QPushButton#pinBtn:hover {
                background-color: #2F3548;
                color: #E5E7EB;
            }
            QPushButton#pinBtn:checked {
                background-color: #2563EB;
                color: #FFFFFF;
                border-color: #3B82F6;
                font-weight: 600;
            }
            QPushButton#pinBtn:checked:hover {
                background-color: #1D4ED8;
            }
            QPushButton#winCtrlBtn, QPushButton#winCloseBtn {
                background-color: transparent;
                color: #9CA3AF;
                border: none;
                border-radius: 6px;
                font-size: 14px;
            }
            QPushButton#winCtrlBtn:hover {
                background-color: #2A2F3E;
                color: #FFFFFF;
            }
            QPushButton#winCloseBtn:hover {
                background-color: #DC2626;
                color: #FFFFFF;
            }
            QComboBox#fpsCombo {
                background-color: #262A38;
                color: #E5E7EB;
                border: 1px solid #363C4F;
                border-radius: 6px;
                padding: 3px 10px 3px 8px;
                font-size: 12px;
            }
            QComboBox#fpsCombo::drop-down {
                border: none;
                width: 18px;
            }
            QComboBox#fpsCombo::down-arrow {
                width: 0px;
                height: 0px;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 5px solid #9CA3AF;
                margin-right: 6px;
            }
            QComboBox#fpsCombo QAbstractItemView {
                background-color: #1E212B;
                color: #F3F4F6;
                selection-background-color: #2563EB;
                border: 1px solid #363C4F;
            }
            QPushButton#statusBtn {
                background-color: transparent;
                color: #9CA3AF;
                border: none;
                text-align: left;
                font-size: 11px;
                padding: 2px 0;
            }
            QPushButton#statusBtn:hover {
                color: #93C5FD;
            }
            QPushButton#footerBtn {
                background-color: #232735;
                color: #D1D5DB;
                border: 1px solid #32384A;
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 11px;
            }
            QPushButton#footerBtn:hover {
                background-color: #2E3446;
            }
            """
        )

    def _connect_signals(self) -> None:
        self._btn_pin.toggled.connect(self._toggle_pin)
        self._btn_shot_region.clicked.connect(lambda: self._start_region_screenshot(from_tray=False))
        self._btn_shot_full.clicked.connect(lambda: self._capture_fullscreen(from_tray=False))
        self._btn_rec_region.clicked.connect(self._start_region_record)
        self._btn_rec_full.clicked.connect(self._start_fullscreen_record)
        self._btn_stop_rec.clicked.connect(self._stop_recording)
        self._status_btn.clicked.connect(self._open_last_file)

        self._recorder.started.connect(self._on_record_started)
        self._recorder.stopped.connect(self._on_record_stopped)
        self._recorder.error.connect(self._on_record_error)
        self._recorder.warning.connect(self._on_record_warning)

    # --- Window dragging & pin ---
    def _apply_topmost_win32(self, topmost: bool) -> None:
        if os.name != "nt":
            return
        try:
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            user32.SetWindowPos.restype = wintypes.BOOL

            HWND_TOPMOST = wintypes.HWND(-1)
            HWND_NOTOPMOST = wintypes.HWND(-2)
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_NOACTIVATE = 0x0010

            hwnd = wintypes.HWND(int(self.winId()))
            user32.SetWindowPos(
                hwnd,
                HWND_TOPMOST if topmost else HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        except Exception:
            pass

    def _toggle_pin(self, checked: bool) -> None:
        self._always_on_top = checked
        if checked:
            self._btn_pin.setText("已置顶")
            self._btn_pin.setToolTip("当前已置顶，点击取消置顶")
            self._set_status("已开启窗口置顶")
        else:
            self._btn_pin.setText("置顶")
            self._btn_pin.setToolTip("当前未置顶，点击固定在最前")
            self._set_status("已取消窗口置顶")

        # Update native Win32 Z-order immediately without flickering/recreating HWND
        self._apply_topmost_win32(checked)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_topmost_win32(self._always_on_top)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPos() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPos() - self._drag_pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None

    # --- Helpers ---
    def _selected_fps(self) -> int:
        text = self._fps_combo.currentText().split()[0]
        try:
            return int(text)
        except ValueError:
            return 30

    def _timestamp(self) -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S")

    def _set_status(self, text: str, file_path: Optional[str] = None) -> None:
        if file_path is not None:
            self._last_file = file_path
        shown = text if len(text) <= 34 else text[:33] + "…"
        self._status_btn.setText(shown)
        self._status_btn.setToolTip(file_path or text)

    def _open_screenshot_dir(self) -> None:
        os.makedirs(self.screenshot_dir, exist_ok=True)
        os.startfile(self.screenshot_dir)

    def _open_video_dir(self) -> None:
        os.makedirs(self.video_dir, exist_ok=True)
        os.startfile(self.video_dir)

    def _open_last_file(self) -> None:
        if self._last_file and os.path.exists(self._last_file):
            os.startfile(self._last_file)

    def _move_outside_region(self, region: QRect) -> None:
        """Keep the floating bar from overlapping the selected recording region when possible."""
        screen_geo = QApplication.primaryScreen().availableGeometry()
        win_rect = self.frameGeometry()
        if not win_rect.intersects(region):
            return

        candidates = [
            QPoint(region.right() - win_rect.width(), region.top() - win_rect.height() - 12),
            QPoint(region.right() - win_rect.width(), region.bottom() + 12),
            QPoint(region.right() + 12, region.top()),
            QPoint(region.left() - win_rect.width() - 12, region.top()),
        ]
        for pt in candidates:
            x = max(screen_geo.left() + 8, min(pt.x(), screen_geo.right() - win_rect.width() - 8))
            y = max(screen_geo.top() + 8, min(pt.y(), screen_geo.bottom() - win_rect.height() - 8))
            test_rect = QRect(x, y, win_rect.width(), win_rect.height())
            if not test_rect.intersects(region):
                self.move(x, y)
                return

    # --- Screenshot actions ---
    def _capture_fullscreen(self, from_tray: bool = False) -> None:
        self._restore_after_action = self.isVisible() and not from_tray
        self.hide()
        QApplication.processEvents()
        QTimer.singleShot(200, self._do_fullscreen_capture)

    def _do_fullscreen_capture(self) -> None:
        screen = QApplication.primaryScreen()
        geo = screen.geometry()
        pix = screen.grabWindow(0, geo.x(), geo.y(), geo.width(), geo.height())
        pix.setDevicePixelRatio(1.0)

        out_path = os.path.join(self.screenshot_dir, f"screenshot_{self._timestamp()}.png")
        os.makedirs(self.screenshot_dir, exist_ok=True)
        saved = pix.save(out_path, "PNG")
        QApplication.clipboard().setPixmap(pix)

        if saved:
            msg = f"已截屏并复制：{os.path.basename(out_path)}"
            self._set_status(msg, out_path)
        else:
            msg = "全屏截屏保存失败"
            self._set_status(msg)

        if self._restore_after_action:
            self.show_panel()
        else:
            self._tray.showMessage("截屏完成", msg, self._icon_normal, 2200)

    def _start_region_screenshot(self, from_tray: bool = False) -> None:
        self._restore_after_action = self.isVisible() and not from_tray
        self.hide()
        QApplication.processEvents()
        QTimer.singleShot(200, lambda: self._open_selector("screenshot"))

    def _open_selector(self, mode: str) -> None:
        self._selector = RegionSelector(mode=mode)
        self._selector.screenshot_action.connect(self._on_region_screenshot)
        self._selector.record_selected.connect(self._on_region_record_selected)
        self._selector.cancelled.connect(self._on_selector_cancelled)
        self._selector.show()
        self._selector.activateWindow()

    def _on_selector_cancelled(self) -> None:
        self._selector = None
        if self._restore_after_action:
            self.show_panel()

    def _on_region_screenshot(self, action: str, _rect: QRect, pixmap: QPixmap) -> None:
        self._selector = None
        saved_path: Optional[str] = None

        if action in ("copy", "copy_save"):
            QApplication.clipboard().setPixmap(pixmap)

        if action in ("save", "copy_save"):
            os.makedirs(self.screenshot_dir, exist_ok=True)
            saved_path = os.path.join(self.screenshot_dir, f"screenshot_{self._timestamp()}.png")
            pixmap.save(saved_path, "PNG")

        if action == "copy_save" and saved_path:
            msg = f"已复制并保存：{os.path.basename(saved_path)}"
            self._set_status(msg, saved_path)
        elif action == "copy":
            msg = f"已复制到剪贴板 ({pixmap.width()}×{pixmap.height()})"
            self._set_status(msg)
        elif action == "save" and saved_path:
            msg = f"已保存：{os.path.basename(saved_path)}"
            self._set_status(msg, saved_path)
        else:
            msg = "截屏完成"

        if self._restore_after_action:
            self.show_panel()
        else:
            self._tray.showMessage("截屏完成", msg, self._icon_normal, 2200)

    # --- Screen recording actions ---
    def _start_region_record(self) -> None:
        if not ScreenRecorder.find_ffmpeg():
            QMessageBox.warning(self, "缺少 FFmpeg", "未在系统 PATH 中找到 ffmpeg，无法录屏。")
            return
        self._restore_after_action = self.isVisible()
        self.hide()
        QApplication.processEvents()
        QTimer.singleShot(200, lambda: self._open_selector("record"))

    def _start_fullscreen_record(self) -> None:
        if not ScreenRecorder.find_ffmpeg():
            QMessageBox.warning(self, "缺少 FFmpeg", "未在系统 PATH 中找到 ffmpeg，无法录屏。")
            return

        screen = QApplication.primaryScreen()
        geo = screen.geometry()
        dpr = screen.devicePixelRatio()
        region = RecordRegion(
            x=round(geo.x() * dpr),
            y=round(geo.y() * dpr),
            width=round(geo.width() * dpr),
            height=round(geo.height() * dpr),
        ).normalized_even()

        fps = self._selected_fps()
        out_path = os.path.join(self.video_dir, f"recording_{self._timestamp()}.mp4")
        self._rec_info_lbl.setText(f"全屏 ({region.width}×{region.height}) · {fps} FPS · 系统声+耳机")
        self._pending_rec_logical = None
        self.hide()
        QApplication.processEvents()
        self._recorder.start(
            output_path=out_path,
            fps=fps,
            region=region,
            record_system_audio=True,
            record_mic_audio=True,
            system_device_index=self._selected_sys_dev,
            mic_device_index=self._selected_mic_dev,
        )

    def _on_region_record_selected(self, logical_rect: QRect, phys_rect: QRect) -> None:
        self._selector = None
        region = RecordRegion(
            x=phys_rect.x(),
            y=phys_rect.y(),
            width=phys_rect.width(),
            height=phys_rect.height(),
        ).normalized_even()

        fps = self._selected_fps()
        out_path = os.path.join(self.video_dir, f"recording_{self._timestamp()}.mp4")

        self._rec_frame = RecordingFrame(logical_rect)
        self._rec_frame.show()

        self._rec_info_lbl.setText(f"区域 ({region.width}×{region.height}) · {fps} FPS · 系统声+耳机")
        self._pending_rec_logical = logical_rect
        self.hide()
        QApplication.processEvents()

        self._recorder.start(
            output_path=out_path,
            fps=fps,
            region=region,
            record_system_audio=True,
            record_mic_audio=True,
            system_device_index=self._selected_sys_dev,
            mic_device_index=self._selected_mic_dev,
        )

    def _on_record_warning(self, message: str) -> None:
        self._set_status(message)

    def _stop_recording(self) -> None:
        self._btn_stop_rec.setEnabled(False)
        self._btn_stop_rec.setText("正在保存视频…")
        if self._rec_hud is not None:
            self._rec_hud.set_saving()
        self._recorder.stop()

    def _on_record_started(self, _path: str) -> None:
        self._elapsed_seconds = 0
        self._blink_on = True
        self._rec_timer_lbl.setText("00:00")
        self._btn_stop_rec.setEnabled(True)
        self._btn_stop_rec.setText("停止录制并保存")
        self._stack.setCurrentIndex(1)
        self._show_rec_hud(self._pending_rec_logical)
        self._timer.start()
        self._tray.setIcon(self._icon_recording)
        self.setWindowIcon(self._icon_recording)
        self._tray.setToolTip("QuickCapture · 正在录制 00:00")
        self._set_status("正在录屏…")

    def _on_record_stopped(self, output_path: str) -> None:
        self._timer.stop()
        self._clear_rec_overlays()
        self._stack.setCurrentIndex(0)
        self._btn_stop_rec.setEnabled(True)
        self._btn_stop_rec.setText("停止录制并保存")
        self._tray.setIcon(self._icon_normal)
        self.setWindowIcon(self._icon_normal)
        self._tray.setToolTip("QuickCapture · 截屏与录屏 (Ctrl+F1)")
        msg = f"录屏已保存：{os.path.basename(output_path)}"
        self._set_status(msg, output_path)
        if not self.isVisible():
            self._tray.showMessage("录屏完成", msg, self._icon_normal, 2600)

    def _on_record_error(self, message: str) -> None:
        self._timer.stop()
        self._clear_rec_overlays()
        self._stack.setCurrentIndex(0)
        self._btn_stop_rec.setEnabled(True)
        self._btn_stop_rec.setText("停止录制并保存")
        self._tray.setIcon(self._icon_normal)
        self.setWindowIcon(self._icon_normal)
        self._tray.setToolTip("QuickCapture · 截屏与录屏 (Ctrl+F1)")
        self._set_status("录屏出错")
        QMessageBox.critical(self, "录屏失败", message)

    def _show_rec_hud(self, logical_rect: Optional[QRect]) -> None:
        if self._rec_hud is not None:
            self._rec_hud.close()
        self._rec_hud = RecordingHUD()
        self._rec_hud.stop_requested.connect(self._stop_recording)
        self._rec_hud.place_for_region(logical_rect)
        self._rec_hud.show()

    def _clear_rec_overlays(self) -> None:
        if self._rec_frame is not None:
            self._rec_frame.close()
            self._rec_frame = None
        if self._rec_hud is not None:
            self._rec_hud.close()
            self._rec_hud = None
        self._pending_rec_logical = None

    def _on_tick(self) -> None:
        self._blink_on = not self._blink_on
        self._rec_dot.setStyleSheet(
            "color: #EF4444;" if self._blink_on else "color: #5C262B;"
        )
        if self._rec_hud is not None:
            self._rec_hud.set_blink(self._blink_on)
        if self._blink_on:
            self._elapsed_seconds += 1
            mins, secs = divmod(self._elapsed_seconds, 60)
            hrs, mins = divmod(mins, 60)
            ts = f"{hrs:02d}:{mins:02d}:{secs:02d}" if hrs > 0 else f"{mins:02d}:{secs:02d}"
            self._rec_timer_lbl.setText(ts)
            if self._rec_hud is not None:
                self._rec_hud.set_time(ts)
            self._tray.setToolTip(f"QuickCapture · 正在录制 {ts}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._quitting:
            # Close button minimizes to system tray instead of exiting
            event.ignore()
            self.hide_to_tray()
            return
        super().closeEvent(event)
