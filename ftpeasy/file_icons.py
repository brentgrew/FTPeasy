from __future__ import annotations

import os
from typing import Dict, Tuple

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap

# (color_hex, short_badge)
_EXT_STYLES: Dict[str, Tuple[str, str]] = {
    # Web / Frontend
    ".html": ("#e34c26", "HTML"),
    ".htm": ("#e34c26", "HTM"),
    ".css": ("#264de4", "CSS"),
    ".scss": ("#cd6799", "SCSS"),
    ".js": ("#f0db4f", "JS"),
    ".mjs": ("#f0db4f", "JS"),
    ".ts": ("#3178c6", "TS"),
    ".tsx": ("#3178c6", "TSX"),
    ".jsx": ("#61dafb", "JSX"),
    ".json": ("#cbcb41", "{}"),
    ".xml": ("#e37933", "XML"),
    ".svg": ("#ffb13b", "SVG"),
    # Backend / Scripts
    ".py": ("#3572a5", "PY"),
    ".php": ("#777bb4", "PHP"),
    ".sh": ("#4eaa25", "SH"),
    ".bat": ("#c1f12e", "BAT"),
    ".ps1": ("#012456", "PS1"),
    ".sql": ("#e38c00", "SQL"),
    # Config / Text / Docs
    ".md": ("#519aba", "MD"),
    ".txt": ("#8b949e", "TXT"),
    ".log": ("#8b949e", "LOG"),
    ".ini": ("#6d8086", "INI"),
    ".cfg": ("#6d8086", "CFG"),
    ".yml": ("#cb171e", "YML"),
    ".yaml": ("#cb171e", "YML"),
    ".env": ("#ecd53f", "ENV"),
    ".htaccess": ("#d22128", "HTA"),
    ".pdf": ("#e13f29", "PDF"),
    ".csv": ("#217346", "CSV"),
    # Images
    ".png": ("#a074c4", "PNG"),
    ".jpg": ("#a074c4", "JPG"),
    ".jpeg": ("#a074c4", "JPG"),
    ".gif": ("#a074c4", "GIF"),
    ".webp": ("#a074c4", "WEBP"),
    ".ico": ("#a074c4", "ICO"),
    ".bmp": ("#a074c4", "BMP"),
    # Archives
    ".zip": ("#e6a23c", "ZIP"),
    ".tar": ("#e6a23c", "TAR"),
    ".gz": ("#e6a23c", "GZ"),
    ".rar": ("#e6a23c", "RAR"),
    ".7z": ("#e6a23c", "7Z"),
    # Media
    ".mp3": ("#e91e63", "MP3"),
    ".wav": ("#e91e63", "WAV"),
    ".ogg": ("#e91e63", "OGG"),
    ".mp4": ("#9c27b0", "MP4"),
    ".webm": ("#9c27b0", "WEBM"),
    ".mov": ("#9c27b0", "MOV"),
}

_ICON_CACHE: Dict[str, QIcon] = {}


def _make_badge_icon(bg_hex: str, label: str) -> QIcon:
    size = 32
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # Document silhouette with folded corner
    doc_path = QPainterPath()
    doc_path.moveTo(5, 2)
    doc_path.lineTo(20, 2)
    doc_path.lineTo(27, 9)
    doc_path.lineTo(27, 30)
    doc_path.lineTo(5, 30)
    doc_path.closeSubpath()

    p.setBrush(QColor("#1f242c"))
    p.setPen(QColor("#484f58"))
    p.drawPath(doc_path)

    # Colored extension banner at bottom
    banner_rect = QRectF(3, 16, 26, 13)
    p.setBrush(QColor(bg_hex))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(banner_rect, 3, 3)

    # Contrasting text
    bg_color = QColor(bg_hex)
    lum = 0.299 * bg_color.red() + 0.587 * bg_color.green() + 0.114 * bg_color.blue()
    p.setPen(QColor("#111111") if lum > 165 else QColor("#ffffff"))
    font = QFont("Segoe UI", 7 if len(label) <= 3 else 6, QFont.Weight.Bold)
    p.setFont(font)
    p.drawText(banner_rect, Qt.AlignmentFlag.AlignCenter, label[:4])
    p.end()

    return QIcon(pm)


def get_file_type_icon(filename: str, fallback_icon: QIcon) -> QIcon:
    lower = filename.lower()
    if lower == ".htaccess":
        ext = ".htaccess"
    else:
        _, ext = os.path.splitext(lower)

    style = _EXT_STYLES.get(ext)
    if style is None:
        return fallback_icon

    cached = _ICON_CACHE.get(ext)
    if cached is not None:
        return cached

    icon = _make_badge_icon(style[0], style[1])
    _ICON_CACHE[ext] = icon
    return icon
