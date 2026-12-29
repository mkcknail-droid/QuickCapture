"""Programmatic vector icon generator for QuickCapture."""

from __future__ import annotations

import os
from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)


def render_icon_pixmap(size: int = 64, recording: bool = False) -> QPixmap:
    """Render a crisp modern viewfinder capture icon at the requested pixel size."""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)

    s = float(size)
    pad = s * 0.06
    rect = QRectF(pad, pad, s - pad * 2, s - pad * 2)
    radius = s * 0.24

    # Rounded dark badge with subtle gradient
    bg_path = QPainterPath()
    bg_path.addRoundedRect(rect, radius, radius)

    grad = QLinearGradient(QPointF(0, pad), QPointF(s, s - pad))
    if recording:
        grad.setColorAt(0.0, QColor("#2D161A"))
        grad.setColorAt(1.0, QColor("#180D10"))
    else:
        grad.setColorAt(0.0, QColor("#1E293B"))
        grad.setColorAt(1.0, QColor("#0F172A"))
    p.fillPath(bg_path, QBrush(grad))

    # Crisp outer rim
    rim_color = QColor("#EF4444") if recording else QColor("#3B82F6")
    rim_color.setAlpha(155 if not recording else 210)
    p.setPen(QPen(rim_color, max(1.2, s * 0.045)))
    p.drawPath(bg_path)

    # Viewfinder corner brackets (4 crisp L-shapes)
    m = s * 0.24
    arm = s * 0.16
    stroke = max(1.8, s * 0.085)
    bracket_color = QColor("#FCA5A5") if recording else QColor("#60A5FA")
    pen = QPen(bracket_color, stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)

    x1, y1 = m, m
    x2, y2 = s - m, s - m

    # Top-left
    p.drawLine(QPointF(x1, y1 + arm), QPointF(x1, y1))
    p.drawLine(QPointF(x1, y1), QPointF(x1 + arm, y1))
    # Top-right
    p.drawLine(QPointF(x2 - arm, y1), QPointF(x2, y1))
    p.drawLine(QPointF(x2, y1), QPointF(x2, y1 + arm))
    # Bottom-left
    p.drawLine(QPointF(x1, y2 - arm), QPointF(x1, y2))
    p.drawLine(QPointF(x1, y2), QPointF(x1 + arm, y2))
    # Bottom-right
    p.drawLine(QPointF(x2 - arm, y2), QPointF(x2, y2))
    p.drawLine(QPointF(x2, y2), QPointF(x2, y2 - arm))

    # Center lens / record indicator dot
    center = QPointF(s / 2.0, s / 2.0)
    if recording:
        # Glowing red recording core
        p.setPen(Qt.NoPen)
        glow = QColor("#EF4444")
        glow.setAlpha(95)
        p.setBrush(glow)
        p.drawEllipse(center, s * 0.21, s * 0.21)

        p.setBrush(QColor("#EF4444"))
        p.drawEllipse(center, s * 0.135, s * 0.135)
    else:
        # Clean bright shutter/capture dot with subtle ring
        p.setPen(Qt.NoPen)
        ring = QColor("#38BDF8")
        ring.setAlpha(80)
        p.setBrush(ring)
        p.drawEllipse(center, s * 0.17, s * 0.17)

        p.setBrush(QColor("#F8FAFC"))
        p.drawEllipse(center, s * 0.095, s * 0.095)

    p.end()
    return pix


def build_app_icon(recording: bool = False) -> QIcon:
    """Build a multi-resolution QIcon so it stays sharp at every DPI scale."""
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_icon_pixmap(sz, recording=recording))
    return icon


def export_icon_assets(assets_dir: str) -> str:
    """Export PNG previews and a multi-size Windows .ico file into assets_dir."""
    os.makedirs(assets_dir, exist_ok=True)
    normal_png = os.path.join(assets_dir, "icon_normal.png")
    rec_png = os.path.join(assets_dir, "icon_recording.png")
    ico_path = os.path.join(assets_dir, "quickcapture.ico")

    render_icon_pixmap(256, recording=False).save(normal_png, "PNG")
    render_icon_pixmap(256, recording=True).save(rec_png, "PNG")

    try:
        from PIL import Image

        img = Image.open(normal_png).convert("RGBA")
        img.save(
            ico_path,
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
    except Exception:
        pass

    return ico_path
