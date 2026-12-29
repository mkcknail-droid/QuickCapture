"""Fullscreen region selector overlay and click-through recording frame."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen, QPixmap
from PyQt5.QtWidgets import QAction, QApplication, QHBoxLayout, QLabel, QMenu, QPushButton, QWidget


class RegionSelector(QWidget):
    """Fullscreen overlay for selecting a rectangular region on the virtual desktop.

    Modes:
    - "screenshot": emits `screenshot_action(action, logical_rect, cropped_pixmap)`
      where action is one of "copy_save", "copy", "save".
    - "record": emits `record_selected(logical_rect, physical_rect)`
    """

    screenshot_action = pyqtSignal(str, QRect, QPixmap)
    record_selected = pyqtSignal(QRect, QRect)
    cancelled = pyqtSignal()

    def __init__(self, mode: str = "screenshot", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.mode = mode
        self._origin: Optional[QPoint] = None
        self._current: Optional[QPoint] = None
        self._selection = QRect()
        self._dragging = False

        # Capture full virtual desktop before showing the overlay
        screen = QApplication.primaryScreen()
        self._virtual_geo = screen.virtualGeometry()
        self._bg_pixmap = screen.grabWindow(
            0,
            self._virtual_geo.x(),
            self._virtual_geo.y(),
            self._virtual_geo.width(),
            self._virtual_geo.height(),
        )

        # Compute scale from logical overlay coordinates to physical screenshot pixels
        self._scale_x = (
            self._bg_pixmap.width() / self._virtual_geo.width()
            if self._virtual_geo.width() > 0
            else 1.0
        )
        self._scale_y = (
            self._bg_pixmap.height() / self._virtual_geo.height()
            if self._virtual_geo.height() > 0
            else 1.0
        )

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )
        self.setGeometry(self._virtual_geo)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

        self._toolbar = self._build_toolbar()
        self._toolbar.hide()

    def _build_toolbar(self) -> QWidget:
        bar = QWidget(self)
        bar.setCursor(Qt.ArrowCursor)
        bar.setStyleSheet(
            """
            QWidget {
                background-color: rgba(24, 26, 32, 240);
                border: 1px solid rgba(255, 255, 255, 35);
                border-radius: 8px;
            }
            QPushButton {
                background-color: rgba(255, 255, 255, 16);
                color: #F3F4F6;
                border: none;
                border-radius: 6px;
                padding: 6px 12px;
                font-size: 13px;
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 34);
            }
            QPushButton#primaryBtn {
                background-color: #2563EB;
                color: #FFFFFF;
                font-weight: 600;
            }
            QPushButton#primaryBtn:hover {
                background-color: #1D4ED8;
            }
            QPushButton#recordBtn {
                background-color: #DC2626;
                color: #FFFFFF;
                font-weight: 600;
            }
            QPushButton#recordBtn:hover {
                background-color: #B91C1C;
            }
            """
        )

        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        if self.mode == "screenshot":
            btn_copy_save = QPushButton("复制并保存")
            btn_copy_save.setObjectName("primaryBtn")
            btn_copy_save.clicked.connect(lambda: self._emit_screenshot("copy_save"))

            btn_copy = QPushButton("仅复制")
            btn_copy.clicked.connect(lambda: self._emit_screenshot("copy"))

            btn_save = QPushButton("仅保存")
            btn_save.clicked.connect(lambda: self._emit_screenshot("save"))

            btn_cancel = QPushButton("取消")
            btn_cancel.clicked.connect(self._cancel)

            layout.addWidget(btn_copy_save)
            layout.addWidget(btn_copy)
            layout.addWidget(btn_save)
            layout.addWidget(btn_cancel)
        else:
            btn_start = QPushButton("开始录制")
            btn_start.setObjectName("recordBtn")
            btn_start.clicked.connect(self._emit_record)

            btn_cancel = QPushButton("取消")
            btn_cancel.clicked.connect(self._cancel)

            layout.addWidget(btn_start)
            layout.addWidget(btn_cancel)

        bar.adjustSize()
        return bar

    def _physical_rect(self, local_rect: QRect) -> QRect:
        """Convert widget-local logical selection rect into physical desktop rect."""
        abs_x = self._virtual_geo.x() + local_rect.x()
        abs_y = self._virtual_geo.y() + local_rect.y()
        return QRect(
            round(abs_x * self._scale_x),
            round(abs_y * self._scale_y),
            max(2, round(local_rect.width() * self._scale_x)),
            max(2, round(local_rect.height() * self._scale_y)),
        )

    def _cropped_pixmap(self, local_rect: QRect) -> QPixmap:
        crop = QRect(
            round(local_rect.x() * self._scale_x),
            round(local_rect.y() * self._scale_y),
            max(1, round(local_rect.width() * self._scale_x)),
            max(1, round(local_rect.height() * self._scale_y)),
        )
        pix = self._bg_pixmap.copy(crop)
        pix.setDevicePixelRatio(1.0)
        return pix

    def _position_toolbar(self) -> None:
        if self._selection.isNull() or self._selection.width() < 8 or self._selection.height() < 8:
            self._toolbar.hide()
            return

        self._toolbar.adjustSize()
        tw = self._toolbar.width()
        th = self._toolbar.height()
        margin = 10

        x = self._selection.right() - tw + 1
        x = max(margin, min(x, self.width() - tw - margin))

        y = self._selection.bottom() + margin
        if y + th > self.height() - margin:
            y = self._selection.top() - th - margin
        if y < margin:
            y = self._selection.bottom() - th - margin

        self._toolbar.move(x, y)
        self._toolbar.show()
        self._toolbar.raise_()

    def _emit_screenshot(self, action: str) -> None:
        if self._selection.width() < 4 or self._selection.height() < 4:
            self._cancel()
            return
        logical_global = QRect(
            self._virtual_geo.x() + self._selection.x(),
            self._virtual_geo.y() + self._selection.y(),
            self._selection.width(),
            self._selection.height(),
        )
        pix = self._cropped_pixmap(self._selection)
        self.close()
        self.screenshot_action.emit(action, logical_global, pix)

    def _emit_record(self) -> None:
        if self._selection.width() < 16 or self._selection.height() < 16:
            self._cancel()
            return
        logical_global = QRect(
            self._virtual_geo.x() + self._selection.x(),
            self._virtual_geo.y() + self._selection.y(),
            self._selection.width(),
            self._selection.height(),
        )
        phys = self._physical_rect(self._selection)
        self.close()
        self.record_selected.emit(logical_global, phys)

    def _cancel(self) -> None:
        self.close()
        self.cancelled.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.RightButton:
            if not self._selection.isNull():
                # First right-click clears selection; second right-click cancels
                self._selection = QRect()
                self._origin = None
                self._current = None
                self._toolbar.hide()
                self.update()
            else:
                self._cancel()
            return

        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._origin = event.pos()
            self._current = event.pos()
            self._selection = QRect(self._origin, self._current).normalized()
            self._toolbar.hide()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and self._origin is not None:
            self._current = event.pos()
            self._selection = QRect(self._origin, self._current).normalized()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            if self._origin is not None:
                self._current = event.pos()
                self._selection = QRect(self._origin, self._current).normalized()
            if self._selection.width() < 8 or self._selection.height() < 8:
                self._selection = QRect()
                self._toolbar.hide()
            else:
                self._position_toolbar()
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and not self._selection.isNull():
            if self._selection.contains(event.pos()):
                if self.mode == "screenshot":
                    self._emit_screenshot("copy_save")
                else:
                    self._emit_record()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Escape:
            self._cancel()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter) and not self._selection.isNull():
            if self.mode == "screenshot":
                self._emit_screenshot("copy_save")
            else:
                self._emit_record()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # Draw frozen desktop background
        painter.drawPixmap(self.rect(), self._bg_pixmap)

        # Dim the whole screen
        dim = QColor(0, 0, 0, 120)
        if self._selection.isNull() or self._selection.width() < 2 or self._selection.height() < 2:
            painter.fillRect(self.rect(), dim)
            self._draw_hint_banner(painter)
            return

        # Dim around selection while revealing crisp original image inside selection
        sel = self._selection
        painter.fillRect(0, 0, self.width(), sel.top(), dim)
        painter.fillRect(0, sel.bottom() + 1, self.width(), self.height() - sel.bottom() - 1, dim)
        painter.fillRect(0, sel.top(), sel.left(), sel.height(), dim)
        painter.fillRect(sel.right() + 1, sel.top(), self.width() - sel.right() - 1, sel.height(), dim)

        accent = QColor("#3B82F6") if self.mode == "screenshot" else QColor("#EF4444")
        painter.setPen(QPen(accent, 2))
        painter.drawRect(sel)

        # Draw pixel dimensions badge above selection
        phys = self._physical_rect(sel)
        badge_text = f"{phys.width()} × {phys.height()}"
        font = QFont("Microsoft YaHei UI", 10)
        font.setBold(True)
        painter.setFont(font)
        fm = painter.fontMetrics()
        bw = fm.horizontalAdvance(badge_text) + 16
        bh = fm.height() + 8
        bx = sel.left()
        by = sel.top() - bh - 6
        if by < 6:
            by = sel.top() + 6
        badge_rect = QRect(bx, by, bw, bh)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(17, 24, 39, 225))
        painter.drawRoundedRect(badge_rect, 5, 5)
        painter.setPen(QColor("#F9FAFB"))
        painter.drawText(badge_rect, Qt.AlignCenter, badge_text)

    def _draw_hint_banner(self, painter: QPainter) -> None:
        hint = (
            "拖拽选择截屏区域  ·  Esc 或右键取消"
            if self.mode == "screenshot"
            else "拖拽选择录屏区域  ·  Esc 或右键取消"
        )
        font = QFont("Microsoft YaHei UI", 11)
        painter.setFont(font)
        fm = painter.fontMetrics()
        w = fm.horizontalAdvance(hint) + 32
        h = fm.height() + 16
        rect = QRect((self.width() - w) // 2, 28, w, h)
        painter.setPen(QPen(QColor(255, 255, 255, 40), 1))
        painter.setBrush(QColor(17, 24, 39, 220))
        painter.drawRoundedRect(rect, 8, 8)
        painter.setPen(QColor("#F9FAFB"))
        painter.drawText(rect, Qt.AlignCenter, hint)


class RecordingFrame(QWidget):
    """Click-through red outline drawn outside the active recording region."""

    BORDER = 3

    def __init__(self, logical_rect: QRect, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        # Expand outward so the red frame stays outside the captured region
        b = self.BORDER
        self.setGeometry(
            logical_rect.x() - b,
            logical_rect.y() - b,
            logical_rect.width() + b * 2,
            logical_rect.height() + b * 2,
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        pen = QPen(QColor("#EF4444"), self.BORDER, Qt.DashLine)
        painter.setPen(pen)
        half = self.BORDER // 2 + 1
        painter.drawRect(half, half, self.width() - self.BORDER - 1, self.height() - self.BORDER - 1)


class RecordingHUD(QWidget):
    """Minimal semi-transparent floating pill showing only recording status and timer."""

    stop_requested = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._drag_pos: Optional[QPoint] = None

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("拖动可移动位置 · 双击或右键可停止录制")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.setSpacing(8)

        self._dot = QLabel("●")
        self._dot.setStyleSheet(
            "color: rgba(239, 68, 68, 235); font-size: 12px; background: transparent;"
        )

        self._status = QLabel("录制中")
        self._status.setStyleSheet(
            """
            color: rgba(254, 226, 226, 230);
            font-size: 12px;
            font-weight: 600;
            font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
            background: transparent;
            """
        )

        self._timer = QLabel("00:00")
        self._timer.setStyleSheet(
            """
            color: rgba(255, 255, 255, 240);
            font-size: 13px;
            font-weight: 700;
            font-family: "Consolas", "Segoe UI", monospace;
            background: transparent;
            """
        )

        layout.addWidget(self._dot)
        layout.addWidget(self._status)
        layout.addWidget(self._timer)
        self.adjustSize()

    def set_time(self, text: str) -> None:
        self._timer.setText(text)
        self.adjustSize()

    def set_blink(self, visible: bool) -> None:
        color = "rgba(239, 68, 68, 235)" if visible else "rgba(239, 68, 68, 70)"
        self._dot.setStyleSheet(f"color: {color}; font-size: 12px; background: transparent;")

    def set_saving(self) -> None:
        self._dot.setStyleSheet("color: rgba(251, 191, 36, 230); font-size: 12px; background: transparent;")
        self._status.setText("保存中…")
        self.adjustSize()

    def place_for_region(self, region: Optional[QRect] = None) -> None:
        """Position outside a recorded region, or near top-right for fullscreen."""
        screen_geo = QApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        w, h = self.width(), self.height()

        if region is None:
            x = screen_geo.right() - w - 20
            y = screen_geo.top() + 18
            self.move(x, y)
            return

        candidates = [
            QPoint(region.left(), region.top() - h - 10),
            QPoint(region.left(), region.bottom() + 10),
            QPoint(region.right() - w, region.top() - h - 10),
            QPoint(region.right() + 10, region.top()),
            QPoint(region.left() - w - 10, region.top()),
        ]
        for pt in candidates:
            x = max(screen_geo.left() + 8, min(pt.x(), screen_geo.right() - w - 8))
            y = max(screen_geo.top() + 8, min(pt.y(), screen_geo.bottom() - h - 8))
            if not QRect(x, y, w, h).intersects(region):
                self.move(x, y)
                return

        self.move(screen_geo.right() - w - 20, screen_geo.top() + 18)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        radius = rect.height() / 2.0
        painter.setBrush(QColor(20, 22, 28, 155))
        painter.setPen(QPen(QColor(239, 68, 68, 125), 1.2))
        painter.drawRoundedRect(rect, radius, radius)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPos() - self.frameGeometry().topLeft()
            self.setCursor(Qt.ClosedHandCursor)
        elif event.button() == Qt.RightButton:
            menu = QMenu(self)
            menu.setStyleSheet(
                """
                QMenu {
                    background-color: #1B1E27;
                    color: #F3F4F6;
                    border: 1px solid #303647;
                    border-radius: 8px;
                    padding: 4px;
                    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                    font-size: 13px;
                }
                QMenu::item {
                    padding: 6px 16px;
                    border-radius: 5px;
                }
                QMenu::item:selected {
                    background-color: #DC2626;
                    color: #FFFFFF;
                }
                """
            )
            act_stop = QAction("停止录制并保存", menu)
            act_stop.triggered.connect(self.stop_requested.emit)
            menu.addAction(act_stop)
            menu.exec_(event.globalPos())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPos() - self._drag_pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        self.setCursor(Qt.OpenHandCursor)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.stop_requested.emit()
