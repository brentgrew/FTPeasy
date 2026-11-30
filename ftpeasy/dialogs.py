from __future__ import annotations

from copy import deepcopy
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .models import AppSettings, SiteProfile


class SiteManagerDialog(QDialog):
    def __init__(
        self,
        profiles: List[SiteProfile],
        initial_site_name: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Site Manager")
        self.resize(700, 460)
        self._profiles: List[SiteProfile] = [deepcopy(p) for p in profiles]
        self._current_index: int = -1
        self.selected_profile: Optional[SiteProfile] = None

        self._build_ui()
        self._refresh_list()
        if self._profiles:
            start_row = 0
            if initial_site_name:
                for i, p in enumerate(self._profiles):
                    if p.name == initial_site_name:
                        start_row = i
                        break
            self.site_list.setCurrentRow(start_row)
        else:
            self._set_form_enabled(False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        body = QHBoxLayout()
        root.addLayout(body, 1)

        # Left column: saved sites list + buttons
        left_col = QVBoxLayout()
        left_col.addWidget(QLabel("Saved Sites:"))
        self.site_list = QListWidget()
        self.site_list.setMinimumWidth(200)
        self.site_list.currentRowChanged.connect(self._on_row_changed)
        self.site_list.itemDoubleClicked.connect(lambda _: self._on_connect())
        left_col.addWidget(self.site_list, 1)

        btn_row = QHBoxLayout()
        self.btn_new = QPushButton("New Site")
        self.btn_delete = QPushButton("Delete")
        self.btn_new.clicked.connect(self._on_new_site)
        self.btn_delete.clicked.connect(self._on_delete_site)
        btn_row.addWidget(self.btn_new)
        btn_row.addWidget(self.btn_delete)
        left_col.addLayout(btn_row)
        body.addLayout(left_col, 1)

        # Right column: profile form
        self.form_widget = QWidget()
        form = QFormLayout(self.form_widget)

        self.ed_name = QLineEdit()
        self.cb_protocol = QComboBox()
        self.cb_protocol.addItems(["SFTP", "FTP", "FTPS"])
        self.cb_protocol.currentTextChanged.connect(self._on_protocol_changed)

        self.ed_host = QLineEdit()
        self.ed_host.setPlaceholderText("e.g. ftp.mywebsite.com or 192.168.1.10")
        self.sp_port = QSpinBox()
        self.sp_port.setRange(1, 65535)
        self.sp_port.setValue(22)

        self.ed_user = QLineEdit()
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)

        key_row = QHBoxLayout()
        self.ed_key = QLineEdit()
        self.ed_key.setPlaceholderText("Optional SSH private key (.pem / id_rsa)")
        self.btn_browse_key = QPushButton("Browse...")
        self.btn_browse_key.clicked.connect(self._browse_key)
        key_row.addWidget(self.ed_key, 1)
        key_row.addWidget(self.btn_browse_key)

        local_row = QHBoxLayout()
        self.ed_local_dir = QLineEdit()
        self.ed_local_dir.setPlaceholderText("Optional default local folder")
        self.btn_browse_local = QPushButton("Browse...")
        self.btn_browse_local.clicked.connect(self._browse_local_dir)
        local_row.addWidget(self.ed_local_dir, 1)
        local_row.addWidget(self.btn_browse_local)

        self.ed_remote_dir = QLineEdit()
        self.ed_remote_dir.setPlaceholderText("Leave blank for home folder (or e.g. public_html)")
        self.chk_passive = QCheckBox("Use Passive Mode (FTP / FTPS)")
        self.chk_passive.setChecked(True)

        form.addRow("Site Name:", self.ed_name)
        form.addRow("Protocol:", self.cb_protocol)
        form.addRow("Host:", self.ed_host)
        form.addRow("Port:", self.sp_port)
        form.addRow("Username:", self.ed_user)
        form.addRow("Password:", self.ed_pass)
        form.addRow("Private Key (SFTP):", key_row)
        form.addRow("Local Folder:", local_row)
        form.addRow("Remote Folder:", self.ed_remote_dir)
        form.addRow("", self.chk_passive)

        body.addWidget(self.form_widget, 2)

        # Bottom dialog buttons
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_connect = QPushButton("Connect")
        self.btn_connect.setDefault(True)
        self.btn_save = QPushButton("Save && Close")
        self.btn_cancel = QPushButton("Cancel")

        self.btn_connect.clicked.connect(self._on_connect)
        self.btn_save.clicked.connect(self._on_save_close)
        self.btn_cancel.clicked.connect(self.reject)

        bottom.addWidget(self.btn_connect)
        bottom.addWidget(self.btn_save)
        bottom.addWidget(self.btn_cancel)
        root.addLayout(bottom)

    def _set_form_enabled(self, enabled: bool) -> None:
        self.form_widget.setEnabled(enabled)
        self.btn_delete.setEnabled(enabled)
        self.btn_connect.setEnabled(enabled)

    def _refresh_list(self) -> None:
        self.site_list.blockSignals(True)
        self.site_list.clear()
        for p in self._profiles:
            self.site_list.addItem(f"{p.name} ({p.protocol})")
        self.site_list.blockSignals(False)

    def _save_current_form(self) -> None:
        if 0 <= self._current_index < len(self._profiles):
            p = self._profiles[self._current_index]
            p.name = self.ed_name.text().strip() or "Unnamed Site"
            p.protocol = self.cb_protocol.currentText()
            p.host = self.ed_host.text().strip()
            p.port = self.sp_port.value()
            p.username = self.ed_user.text().strip()
            p.password = self.ed_pass.text()
            p.key_path = self.ed_key.text().strip()
            new_local = self.ed_local_dir.text().strip()
            new_remote = self.ed_remote_dir.text().strip()
            if new_local != p.default_local_dir:
                p.last_local_dir = ""
            if new_remote != p.default_remote_dir:
                p.last_remote_dir = ""
            p.default_local_dir = new_local
            p.default_remote_dir = new_remote
            p.passive_mode = self.chk_passive.isChecked()
            item = self.site_list.item(self._current_index)
            if item is not None:
                item.setText(f"{p.name} ({p.protocol})")

    def _load_form(self, index: int) -> None:
        self._current_index = index
        if not (0 <= index < len(self._profiles)):
            self._set_form_enabled(False)
            return
        self._set_form_enabled(True)
        p = self._profiles[index]
        self.ed_name.setText(p.name)
        self.cb_protocol.blockSignals(True)
        self.cb_protocol.setCurrentText(p.protocol)
        self.cb_protocol.blockSignals(False)
        self.ed_host.setText(p.host)
        self.sp_port.setValue(p.port)
        self.ed_user.setText(p.username)
        self.ed_pass.setText(p.password)
        self.ed_key.setText(p.key_path)
        self.ed_local_dir.setText(p.default_local_dir)
        self.ed_remote_dir.setText(p.default_remote_dir)
        self.chk_passive.setChecked(p.passive_mode)

    def _on_row_changed(self, new_row: int) -> None:
        self._save_current_form()
        self._load_form(new_row)

    def _on_protocol_changed(self, proto: str) -> None:
        if proto == "SFTP" and self.sp_port.value() == 21:
            self.sp_port.setValue(22)
        elif proto in ("FTP", "FTPS") and self.sp_port.value() == 22:
            self.sp_port.setValue(21)

    def _on_new_site(self) -> None:
        self._save_current_form()
        new_profile = SiteProfile(name=f"New Site {len(self._profiles) + 1}")
        self._profiles.append(new_profile)
        self._refresh_list()
        self.site_list.setCurrentRow(len(self._profiles) - 1)
        self.ed_name.setFocus()
        self.ed_name.selectAll()

    def _on_delete_site(self) -> None:
        if not (0 <= self._current_index < len(self._profiles)):
            return
        del self._profiles[self._current_index]
        self._current_index = -1
        self._refresh_list()
        if self._profiles:
            self.site_list.setCurrentRow(0)
        else:
            self._set_form_enabled(False)

    def _browse_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select SSH Private Key")
        if path:
            self.ed_key.setText(path)

    def _browse_local_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select Default Local Folder")
        if path:
            self.ed_local_dir.setText(path)

    def _on_connect(self) -> None:
        self._save_current_form()
        if not (0 <= self._current_index < len(self._profiles)):
            return
        profile = self._profiles[self._current_index]
        if not profile.host:
            QMessageBox.warning(self, "Missing Host", "Please enter a host address before connecting.")
            return
        self.selected_profile = deepcopy(profile)
        self.accept()

    def _on_save_close(self) -> None:
        self._save_current_form()
        self.selected_profile = None
        self.accept()

    def get_profiles(self) -> List[SiteProfile]:
        return self._profiles


class SettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(480, 280)
        self._settings = deepcopy(settings)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        local_row = QHBoxLayout()
        self.ed_default_local = QLineEdit(self._settings.default_local_dir)
        btn_browse = QPushButton("Browse...")
        btn_browse.clicked.connect(self._browse_dir)
        local_row.addWidget(self.ed_default_local, 1)
        local_row.addWidget(btn_browse)

        self.cb_overwrite = QComboBox()
        self.cb_overwrite.addItems(["Ask", "Overwrite", "Overwrite Newer", "Skip"])
        self.cb_overwrite.setCurrentText(self._settings.overwrite_policy)

        self.cb_theme = QComboBox()
        self.cb_theme.addItems(["Light", "Dark"])
        self.cb_theme.setCurrentText(self._settings.theme)

        self.sp_timeout = QSpinBox()
        self.sp_timeout.setRange(5, 120)
        self.sp_timeout.setSuffix(" sec")
        self.sp_timeout.setValue(self._settings.timeout_seconds)

        self.sp_idle = QSpinBox()
        self.sp_idle.setRange(0, 120)
        self.sp_idle.setSpecialValueText("Disabled")
        self.sp_idle.setSuffix(" min")
        self.sp_idle.setValue(self._settings.idle_disconnect_minutes)

        self.chk_hidden = QCheckBox("Show hidden files (starting with '.')")
        self.chk_hidden.setChecked(self._settings.show_hidden_files)

        self.chk_passive = QCheckBox("Use Passive Mode by default for FTP / FTPS")
        self.chk_passive.setChecked(self._settings.passive_mode_default)

        self.chk_save_pw = QCheckBox("Save site passwords in local config")
        self.chk_save_pw.setChecked(self._settings.save_passwords)

        self.chk_sync_dirs = QCheckBox("Mirror / Sync directory navigation between local and remote panes")
        self.chk_sync_dirs.setChecked(self._settings.sync_directories)

        form.addRow("Default Local Folder:", local_row)
        form.addRow("Theme:", self.cb_theme)
        form.addRow("If File Exists:", self.cb_overwrite)
        form.addRow("Connection Timeout:", self.sp_timeout)
        form.addRow("Idle Auto-Disconnect:", self.sp_idle)
        form.addRow("", self.chk_hidden)
        form.addRow("", self.chk_passive)
        form.addRow("", self.chk_save_pw)
        form.addRow("", self.chk_sync_dirs)

        layout.addLayout(form)
        layout.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Select Default Local Folder", self.ed_default_local.text()
        )
        if path:
            self.ed_default_local.setText(path)

    def _on_accept(self) -> None:
        self._settings.default_local_dir = self.ed_default_local.text().strip()
        self._settings.theme = self.cb_theme.currentText()
        self._settings.overwrite_policy = self.cb_overwrite.currentText()
        self._settings.timeout_seconds = self.sp_timeout.value()
        self._settings.idle_disconnect_minutes = self.sp_idle.value()
        self._settings.show_hidden_files = self.chk_hidden.isChecked()
        self._settings.passive_mode_default = self.chk_passive.isChecked()
        self._settings.save_passwords = self.chk_save_pw.isChecked()
        self._settings.sync_directories = self.chk_sync_dirs.isChecked()
        self.accept()

    def get_settings(self) -> AppSettings:
        return self._settings



class OverwritePromptDialog(QDialog):
    """Prompt shown when overwrite_policy is 'Ask' and a file already exists at the destination."""

    # Return codes
    CANCEL = 0
    OVERWRITE_ONCE = 1
    OVERWRITE_NEWER = 2
    SKIP = 3

    def __init__(self, filename: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("File Exists")
        self.resize(440, 180)
        self.choice = self.CANCEL
        self.remember = False

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            f"The destination already contains a file named:\n\n"
            f"  {filename}\n\n"
            f"What would you like to do?"
        ))

        self.chk_remember = QCheckBox("Remember this setting")
        layout.addWidget(self.chk_remember)

        btn_row = QHBoxLayout()
        btn_cancel = QPushButton("Cancel Transfer")
        btn_overwrite = QPushButton("Overwrite This Time")
        btn_newer = QPushButton("Overwrite if Newer (All)")
        btn_skip = QPushButton("Skip")

        btn_cancel.clicked.connect(self._on_cancel)
        btn_overwrite.clicked.connect(self._on_overwrite)
        btn_newer.clicked.connect(self._on_newer)
        btn_skip.clicked.connect(self._on_skip)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_skip)
        btn_row.addWidget(btn_overwrite)
        btn_row.addWidget(btn_newer)
        layout.addLayout(btn_row)

    def _on_cancel(self) -> None:
        self.choice = self.CANCEL
        self.remember = self.chk_remember.isChecked()
        self.reject()

    def _on_overwrite(self) -> None:
        self.choice = self.OVERWRITE_ONCE
        self.remember = self.chk_remember.isChecked()
        self.accept()

    def _on_newer(self) -> None:
        self.choice = self.OVERWRITE_NEWER
        self.remember = self.chk_remember.isChecked()
        self.accept()

    def _on_skip(self) -> None:
        self.choice = self.SKIP
        self.remember = self.chk_remember.isChecked()
        self.accept()
