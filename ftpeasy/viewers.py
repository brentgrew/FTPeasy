from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".svg"}
TEXT_EXTS = {
    ".txt", ".md", ".log", ".html", ".htm", ".css", ".scss", ".js", ".mjs", ".ts",
    ".jsx", ".tsx", ".json", ".xml", ".yml", ".yaml", ".py", ".php", ".sh", ".bat",
    ".ps1", ".sql", ".ini", ".cfg", ".conf", ".env", ".htaccess", ".csv", ".gitignore",
    ".gitattributes", ".spec",
}


class FileViewerDialog(QDialog):
    """Built-in viewer for images, text/code files, and binary hex previews."""

    def __init__(self, file_path: str, display_name: Optional[str] = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.file_path = file_path
        self.display_name = display_name or os.path.basename(file_path)
        self.setWindowTitle(f"View: {self.display_name}")
        self.resize(860, 600)

        self._pixmap: Optional[QPixmap] = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        ext = os.path.splitext(self.display_name.lower())[1]
        if self.display_name.lower() in (".htaccess", ".gitignore", ".gitattributes", ".env"):
            ext = self.display_name.lower()

        size_bytes = os.path.getsize(self.file_path) if os.path.exists(self.file_path) else 0

        if ext in IMAGE_EXTS:
            pm = QPixmap(self.file_path)
            if not pm.isNull():
                self._pixmap = pm
                info = QLabel(f"{self.display_name}  —  {pm.width()} × {pm.height()} px  ({size_bytes:,} bytes)")
                layout.addWidget(info)

                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._img_label = QLabel()
                self._img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._img_label.setPixmap(pm)
                scroll.setWidget(self._img_label)
                layout.addWidget(scroll, 1)

                btn_row = QHBoxLayout()
                self._chk_fit = QCheckBox("Fit to window")
                self._chk_fit.toggled.connect(self._update_image_scale)
                btn_row.addWidget(self._chk_fit)
                btn_row.addStretch(1)
                btn_close = QPushButton("Close")
                btn_close.clicked.connect(self.accept)
                btn_row.addWidget(btn_close)
                layout.addLayout(btn_row)
                return

        # Text / Code or Binary Hex fallback
        is_text = ext in TEXT_EXTS
        raw = b""
        with open(self.file_path, "rb") as f:
            raw = f.read(1024 * 1024)  # cap preview at 1 MB

        text_content: Optional[str] = None
        if is_text or b"\x00" not in raw[:4096]:
            try:
                text_content = raw.decode("utf-8")
            except UnicodeDecodeError:
                try:
                    text_content = raw.decode("latin-1") if is_text else None
                except Exception:
                    text_content = None

        if text_content is not None:
            top_bar = QHBoxLayout()
            top_bar.addWidget(QLabel(f"{self.display_name}  ({size_bytes:,} bytes)"))
            top_bar.addStretch(1)
            self._search_box = QLineEdit()
            self._search_box.setPlaceholderText("Find in file...")
            self._search_box.setFixedWidth(200)
            self._search_box.returnPressed.connect(self._find_next)
            btn_find = QPushButton("Find Next")
            btn_find.clicked.connect(self._find_next)
            top_bar.addWidget(self._search_box)
            top_bar.addWidget(btn_find)
            layout.addLayout(top_bar)

            self._editor = QPlainTextEdit()
            self._editor.setReadOnly(True)
            self._editor.setFont(QFont("Consolas", 10))
            self._editor.setPlainText(text_content)
            layout.addWidget(self._editor, 1)

            bottom = QHBoxLayout()
            chk_wrap = QCheckBox("Word wrap")
            chk_wrap.setChecked(True)
            chk_wrap.toggled.connect(
                lambda on: self._editor.setLineWrapMode(
                    QPlainTextEdit.LineWrapMode.WidgetWidth if on else QPlainTextEdit.LineWrapMode.NoWrap
                )
            )
            bottom.addWidget(chk_wrap)
            bottom.addStretch(1)
            btn_close = QPushButton("Close")
            btn_close.clicked.connect(self.accept)
            bottom.addWidget(btn_close)
            layout.addLayout(bottom)
        else:
            # Binary hex preview (first 4 KB)
            layout.addWidget(QLabel(f"Binary file: {self.display_name}  ({size_bytes:,} bytes) — showing first 4 KB"))
            hex_lines = []
            chunk = raw[:4096]
            for offset in range(0, len(chunk), 16):
                part = chunk[offset : offset + 16]
                hex_str = " ".join(f"{b:02x}" for b in part)
                ascii_str = "".join(chr(b) if 32 <= b < 127 else "." for b in part)
                hex_lines.append(f"{offset:08x}  {hex_str:<47}  {ascii_str}")

            editor = QPlainTextEdit()
            editor.setReadOnly(True)
            editor.setFont(QFont("Consolas", 10))
            editor.setPlainText("\n".join(hex_lines))
            layout.addWidget(editor, 1)

            btn_row = QHBoxLayout()
            btn_row.addStretch(1)
            btn_close = QPushButton("Close")
            btn_close.clicked.connect(self.accept)
            btn_row.addWidget(btn_close)
            layout.addLayout(btn_row)

    def _update_image_scale(self, fit: bool) -> None:
        if self._pixmap is None:
            return
        if fit:
            scaled = self._pixmap.scaled(
                self.width() - 60,
                self.height() - 100,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_label.setPixmap(scaled)
        else:
            self._img_label.setPixmap(self._pixmap)

    def _find_next(self) -> None:
        query = self._search_box.text()
        if not query:
            return
        if not self._editor.find(query):
            # Wrap around to top
            cursor = self._editor.textCursor()
            cursor.movePosition(cursor.MoveOperation.Start)
            self._editor.setTextCursor(cursor)
            self._editor.find(query)
