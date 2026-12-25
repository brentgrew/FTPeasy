from __future__ import annotations

import os
import posixpath
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QEvent, QFileInfo, QMimeData, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QDrag, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFileIconProvider,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .clients import RemoteClient
from .config import load_profiles, load_settings, save_profiles, save_settings
from .dialogs import OverwritePromptDialog, SettingsDialog, SiteManagerDialog
from .models import (
    AppSettings,
    FileEntry,
    SiteProfile,
    TransferItem,
    format_date,
    format_rate,
    format_size,
)
from .workers import ConnectWorker, DeleteWorker, ListDirWorker, RemoteActionWorker, TransferWorker
from .win_theme import WindowsDarkTitleBarFilter, apply_windows_titlebar_theme, load_app_icon
from .file_icons import get_file_type_icon
from .viewers import FileViewerDialog


MIME_LOCAL_DRAG = "application/x-ftpeasy-local"
MIME_REMOTE_DRAG = "application/x-ftpeasy-remote"


class FileTableWidget(QTableWidget):
    """QTableWidget with drag-and-drop between local and remote panes (plus OS drops)."""

    pane_drop_requested = Signal(str)  # source pane role: "local" or "remote"
    external_files_dropped = Signal(list)  # list of local file/dir paths from Windows Explorer

    def __init__(self, pane_role: str, rows: int, cols: int, parent: QWidget | None = None):
        super().__init__(rows, cols, parent)
        self.pane_role = pane_role  # "local" or "remote"
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def startDrag(self, supportedActions) -> None:
        selected = self.selectionModel().selectedRows()
        if not selected:
            return
        mime = QMimeData()
        mime_type = MIME_LOCAL_DRAG if self.pane_role == "local" else MIME_REMOTE_DRAG
        mime.setData(mime_type, b"1")
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def _can_accept(self, mime: QMimeData) -> bool:
        if self.pane_role == "remote":
            return mime.hasFormat(MIME_LOCAL_DRAG) or mime.hasUrls()
        return mime.hasFormat(MIME_REMOTE_DRAG)

    def dragEnterEvent(self, event) -> None:
        if self._can_accept(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self._can_accept(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        mime = event.mimeData()
        if self.pane_role == "remote":
            if mime.hasFormat(MIME_LOCAL_DRAG):
                event.acceptProposedAction()
                self.pane_drop_requested.emit("local")
                return
            if mime.hasUrls():
                paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]
                if paths:
                    event.acceptProposedAction()
                    self.external_files_dropped.emit(paths)
                    return
        elif self.pane_role == "local" and mime.hasFormat(MIME_REMOTE_DRAG):
            event.acceptProposedAction()
            self.pane_drop_requested.emit("remote")
            return
        event.ignore()


class SortableTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts using a custom sort key and pins '..' at the top."""

    def __init__(self, text: str, sort_key=None, is_parent: bool = False):
        super().__init__(text)
        self._sort_key = sort_key if sort_key is not None else text.lower()
        self._is_parent = is_parent

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, SortableTableItem):
            if self._is_parent != other._is_parent:
                table = self.tableWidget()
                order = (
                    table.horizontalHeader().sortIndicatorOrder()
                    if table is not None
                    else Qt.SortOrder.AscendingOrder
                )
                if order == Qt.SortOrder.AscendingOrder:
                    return self._is_parent
                return not self._is_parent
            try:
                return self._sort_key < other._sort_key
            except TypeError:
                return str(self._sort_key) < str(other._sort_key)
        return super().__lt__(other)


class _UserActivityFilter(QObject):
    """Tracks user mouse/keyboard/drop interaction in the app to reset the idle timer."""

    _ACTIVE_EVENTS = {
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonDblClick,
        QEvent.Type.KeyPress,
        QEvent.Type.Wheel,
        QEvent.Type.Drop,
    }

    def __init__(self, on_activity, parent: QObject | None = None):
        super().__init__(parent)
        self._on_activity = on_activity

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() in self._ACTIVE_EVENTS:
            self._on_activity()
        return super().eventFilter(obj, event)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FTPeasy")
        self.resize(1280, 780)

        self.settings: AppSettings = load_settings()
        self.profiles: List[SiteProfile] = load_profiles()
        self.client: Optional[RemoteClient] = None
        self.active_profile: Optional[SiteProfile] = None

        self.local_dir: str = self._initial_local_dir()
        self.remote_dir: str = "/"
        self.local_entries: List[FileEntry] = []
        self.remote_entries: List[FileEntry] = []

        self._transfer_counter = 0
        self._transfer_rows: Dict[int, int] = {}
        self._transfer_items: Dict[int, TransferItem] = {}
        self._pending_transfers: List[TransferItem] = []
        self._scheduled_removals: set[int] = set()
        self._syncing_nav: bool = False

        self._connect_worker: Optional[ConnectWorker] = None
        self._list_worker: Optional[ListDirWorker] = None
        self._action_worker: Optional[RemoteActionWorker] = None
        self._transfer_worker: Optional[TransferWorker] = None

        self._icon_provider = QFileIconProvider()
        self._folder_icon = self._icon_provider.icon(QFileIconProvider.IconType.Folder)
        self._file_icon = self._icon_provider.icon(QFileIconProvider.IconType.File)

        self._titlebar_filter = WindowsDarkTitleBarFilter(self)
        self._last_activity_ts: float = time.monotonic()
        self._activity_filter = _UserActivityFilter(self._touch_activity, self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._titlebar_filter)
            app.installEventFilter(self._activity_filter)

        self._idle_timer = QTimer(self)
        self._idle_timer.setInterval(5000)
        self._idle_timer.timeout.connect(self._check_idle_timeout)
        self._idle_timer.start()

        self._keepalive_timer = QTimer(self)
        self._keepalive_timer.setInterval(60000)
        self._keepalive_timer.timeout.connect(self._send_keepalive)
        self._keepalive_timer.start()
        self._keepalive_worker: Optional[RemoteActionWorker] = None

        self._build_ui()
        self._apply_styles()
        self._populate_last_site_quick_connect()
        self._update_connection_ui(False)
        self.refresh_local()

    def _initial_local_dir(self) -> str:
        if self.settings.last_site_name:
            for p in self.profiles:
                if p.name == self.settings.last_site_name:
                    for candidate in (p.last_local_dir, p.default_local_dir):
                        if candidate and os.path.isdir(candidate):
                            return os.path.abspath(candidate)
        for candidate in (self.settings.last_local_dir, self.settings.default_local_dir):
            if candidate and os.path.isdir(candidate):
                return os.path.abspath(candidate)
        return str(Path.home())

    def _populate_last_site_quick_connect(self) -> None:
        target: Optional[SiteProfile] = None
        if self.settings.last_site_name:
            for p in self.profiles:
                if p.name == self.settings.last_site_name:
                    target = p
                    break
        if target is None and self.profiles:
            target = self.profiles[0]
        if target is not None:
            self.qc_protocol.setCurrentText(target.protocol)
            self.qc_host.setText(target.host)
            self.qc_port.setValue(target.port)
            self.qc_user.setText(target.username)
            self.qc_pass.setText(target.password)

    def _find_matching_profile_index(self, profile: SiteProfile) -> int:
        for i, p in enumerate(self.profiles):
            if p.name == profile.name and p.host == profile.host and p.protocol == profile.protocol:
                return i
        for i, p in enumerate(self.profiles):
            if (
                p.protocol.upper() == profile.protocol.upper()
                and p.host.lower() == profile.host.lower()
                and p.port == profile.port
                and p.username == profile.username
            ):
                return i
        return -1

    def _persist_active_dirs(self) -> None:
        if self.local_dir and os.path.isdir(self.local_dir):
            if self.settings.last_local_dir != self.local_dir:
                self.settings.last_local_dir = self.local_dir
                save_settings(self.settings)

        if self.active_profile is None:
            return

        changed = False
        if self.local_dir and os.path.isdir(self.local_dir):
            if self.active_profile.last_local_dir != self.local_dir:
                self.active_profile.last_local_dir = self.local_dir
                changed = True

        if self.client and self.client.connected and self.remote_dir:
            if self.active_profile.last_remote_dir != self.remote_dir:
                self.active_profile.last_remote_dir = self.remote_dir
                changed = True

        idx = self._find_matching_profile_index(self.active_profile)
        if idx >= 0:
            saved = self.profiles[idx]
            if self.active_profile.last_local_dir and saved.last_local_dir != self.active_profile.last_local_dir:
                saved.last_local_dir = self.active_profile.last_local_dir
                changed = True
            if self.active_profile.last_remote_dir and saved.last_remote_dir != self.active_profile.last_remote_dir:
                saved.last_remote_dir = self.active_profile.last_remote_dir
                changed = True
            if changed:
                save_profiles(self.profiles, save_passwords=self.settings.save_passwords)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        style = self.style()

        # Top Toolbar
        toolbar = QToolBar("Main Toolbar")
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(18, 18))
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)

        # In-app Brand Logo + Title
        brand_widget = QWidget()
        brand_layout = QHBoxLayout(brand_widget)
        brand_layout.setContentsMargins(6, 2, 10, 2)
        brand_layout.setSpacing(6)
        app_ic = load_app_icon()
        if not app_ic.isNull():
            logo_lbl = QLabel()
            logo_lbl.setPixmap(app_ic.pixmap(22, 22))
            brand_layout.addWidget(logo_lbl)
        brand_txt = QLabel("<span style='font-weight:700; font-size:14px;'>FTP</span><span style='font-weight:700; font-size:14px; color:#10b981;'>easy</span>")
        brand_layout.addWidget(brand_txt)
        toolbar.addWidget(brand_widget)
        toolbar.addSeparator()

        self.act_sites = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DriveNetIcon), "Site Manager", self
        )
        self.act_sites.triggered.connect(self.open_site_manager)
        toolbar.addAction(self.act_sites)

        self.act_disconnect = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DialogCloseButton), "Disconnect", self
        )
        self.act_disconnect.triggered.connect(self._on_toolbar_connect_disconnect)
        toolbar.addAction(self.act_disconnect)

        toolbar.addSeparator()

        self.act_refresh_all = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_BrowserReload), "Refresh Both", self
        )
        self.act_refresh_all.triggered.connect(self.refresh_both)
        toolbar.addAction(self.act_refresh_all)

        self.act_settings = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView), "Settings", self
        )
        self.act_settings.triggered.connect(self.open_settings)
        toolbar.addAction(self.act_settings)

        self.act_theme = QAction("Dark Mode", self)
        self.act_theme.triggered.connect(self.toggle_theme)
        toolbar.addAction(self.act_theme)

        # Spacer + Connection Badge on right of toolbar
        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding, spacer.sizePolicy().verticalPolicy())
        toolbar.addWidget(spacer)
        self.lbl_conn_badge = QLabel("Disconnected")
        self.lbl_conn_badge.setObjectName("connBadgeDisconnected")
        toolbar.addWidget(self.lbl_conn_badge)

        # Central Widget
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(6, 6, 6, 4)
        main_layout.setSpacing(6)

        # Quick Connect Bar
        qc_frame = QFrame()
        qc_frame.setObjectName("quickConnectBar")
        qc_layout = QHBoxLayout(qc_frame)
        qc_layout.setContentsMargins(8, 5, 8, 5)
        qc_layout.setSpacing(6)

        qc_layout.addWidget(QLabel("Protocol:"))
        self.qc_protocol = QComboBox()
        self.qc_protocol.addItems(["SFTP", "FTP", "FTPS"])
        self.qc_protocol.currentTextChanged.connect(self._on_qc_protocol_changed)
        qc_layout.addWidget(self.qc_protocol)

        qc_layout.addWidget(QLabel("Host:"))
        self.qc_host = QLineEdit()
        self.qc_host.setPlaceholderText("ftp.example.com")
        self.qc_host.returnPressed.connect(self.quick_connect)
        qc_layout.addWidget(self.qc_host, 2)

        qc_layout.addWidget(QLabel("Port:"))
        self.qc_port = QSpinBox()
        self.qc_port.setRange(1, 65535)
        self.qc_port.setValue(22)
        self.qc_port.setFixedWidth(70)
        qc_layout.addWidget(self.qc_port)

        qc_layout.addWidget(QLabel("User:"))
        self.qc_user = QLineEdit()
        self.qc_user.setPlaceholderText("username")
        self.qc_user.returnPressed.connect(self.quick_connect)
        qc_layout.addWidget(self.qc_user, 1)

        qc_layout.addWidget(QLabel("Password:"))
        self.qc_pass = QLineEdit()
        self.qc_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.qc_pass.setPlaceholderText("password")
        self.qc_pass.returnPressed.connect(self.quick_connect)
        qc_layout.addWidget(self.qc_pass, 1)

        self.btn_quick_connect = QPushButton("Connect")
        self.btn_quick_connect.setObjectName("primaryButton")
        self.btn_quick_connect.clicked.connect(self.quick_connect)
        qc_layout.addWidget(self.btn_quick_connect)

        main_layout.addWidget(qc_frame)

        # Vertical Splitter: Top = Dual Panes + Middle Transfer Buttons, Bottom = Queue & Log
        v_splitter = QSplitter(Qt.Orientation.Vertical)
        main_layout.addWidget(v_splitter, 1)

        # Dual Pane Container
        dual_widget = QWidget()
        dual_layout = QHBoxLayout(dual_widget)
        dual_layout.setContentsMargins(0, 0, 0, 0)
        dual_layout.setSpacing(6)

        # Left Pane (Local)
        local_pane = self._build_local_pane()
        dual_layout.addWidget(local_pane, 1)

        # Middle Transfer Buttons Column
        mid_col = QVBoxLayout()
        mid_col.addStretch(1)

        self.btn_sync_dirs = QPushButton("Sync Dirs\nON" if self.settings.sync_directories else "Sync Dirs\nOFF")
        self.btn_sync_dirs.setObjectName("syncToggleButton")
        self.btn_sync_dirs.setCheckable(True)
        self.btn_sync_dirs.setChecked(self.settings.sync_directories)
        self.btn_sync_dirs.setToolTip("Mirror folder navigation between Local and Remote panes")
        self.btn_sync_dirs.setFixedSize(76, 46)
        self.btn_sync_dirs.toggled.connect(self._on_sync_dirs_toggled)

        self.btn_upload = QPushButton("Upload\n→")
        self.btn_upload.setObjectName("transferButton")
        self.btn_upload.setToolTip("Upload selected local files/folders to server")
        self.btn_upload.setFixedSize(76, 56)
        self.btn_upload.clicked.connect(self.upload_selected)

        self.btn_download = QPushButton("←\nDownload")
        self.btn_download.setObjectName("transferButton")
        self.btn_download.setToolTip("Download selected server files/folders to local folder")
        self.btn_download.setFixedSize(76, 56)
        self.btn_download.clicked.connect(self.download_selected)

        mid_col.addWidget(self.btn_sync_dirs)
        mid_col.addSpacing(14)
        mid_col.addWidget(self.btn_upload)
        mid_col.addSpacing(10)
        mid_col.addWidget(self.btn_download)
        mid_col.addStretch(1)
        dual_layout.addLayout(mid_col)

        # Right Pane (Remote)
        remote_pane = self._build_remote_pane()
        dual_layout.addWidget(remote_pane, 1)

        v_splitter.addWidget(dual_widget)

        # Bottom Panel: Transfer Queue & Activity Log
        bottom_tabs = QTabWidget()
        bottom_tabs.addTab(self._build_transfer_queue_tab(), "Transfers")
        bottom_tabs.addTab(self._build_log_tab(), "Activity Log")
        v_splitter.addWidget(bottom_tabs)

        v_splitter.setStretchFactor(0, 3)
        v_splitter.setStretchFactor(1, 1)
        v_splitter.setSizes([520, 200])

        # Status Bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.delete_progress = QProgressBar()
        self.delete_progress.setFixedWidth(200)
        self.delete_progress.setFixedHeight(16)
        self.delete_progress.setTextVisible(True)
        self.delete_progress.setVisible(False)
        self.status_bar.addPermanentWidget(self.delete_progress)
        self.status_bar.showMessage("Ready")

    def _make_mini_btn(self, icon_pm: QStyle.StandardPixmap, tooltip: str, slot) -> QToolButton:
        btn = QToolButton()
        btn.setIcon(self.style().standardIcon(icon_pm))
        btn.setToolTip(tooltip)
        btn.setAutoRaise(True)
        btn.clicked.connect(slot)
        return btn

    def _build_local_pane(self) -> QWidget:
        pane = QFrame()
        pane.setObjectName("paneFrame")
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        # Header + mini toolbar
        top_row = QHBoxLayout()
        lbl = QLabel("Local Files")
        lbl.setObjectName("paneTitle")
        top_row.addWidget(lbl)
        top_row.addStretch(1)

        self.btn_local_up = self._make_mini_btn(
            QStyle.StandardPixmap.SP_FileDialogToParent, "Parent Folder", self.local_go_up
        )
        top_row.addWidget(self.btn_local_up)
        top_row.addWidget(
            self._make_mini_btn(QStyle.StandardPixmap.SP_FileDialogNewFolder, "New Local Folder", self.local_mkdir)
        )
        top_row.addWidget(
            self._make_mini_btn(QStyle.StandardPixmap.SP_TrashIcon, "Delete Selected", self.local_delete)
        )
        top_row.addWidget(
            self._make_mini_btn(QStyle.StandardPixmap.SP_BrowserReload, "Refresh Local", self.refresh_local)
        )

        self.local_filter = QLineEdit()
        self.local_filter.setPlaceholderText("Filter...")
        self.local_filter.setFixedWidth(110)
        self.local_filter.textChanged.connect(self._render_local_table)
        top_row.addWidget(self.local_filter)
        layout.addLayout(top_row)

        # Path bar
        path_row = QHBoxLayout()
        self.local_path_combo = QComboBox()
        self.local_path_combo.setEditable(True)
        self.local_path_combo.lineEdit().returnPressed.connect(self._on_local_path_entered)
        self.local_path_combo.activated.connect(self._on_local_path_selected)
        path_row.addWidget(self.local_path_combo, 1)

        btn_browse = QToolButton()
        btn_browse.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon))
        btn_browse.setToolTip("Browse Local Folder")
        btn_browse.clicked.connect(self._browse_local_folder)
        path_row.addWidget(btn_browse)
        layout.addLayout(path_row)

        # File Table
        self.local_table = FileTableWidget("local", 0, 3)
        self.local_table.setHorizontalHeaderLabels(["Filename", "Size", "Date"])
        self._configure_file_table(self.local_table)
        self.local_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.local_table.setColumnWidth(1, 85)
        self.local_table.setColumnWidth(2, 115)
        self.local_table.cellDoubleClicked.connect(self._on_local_double_click)
        self.local_table.pane_drop_requested.connect(lambda _: self.download_selected())
        self.local_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.local_table.customContextMenuRequested.connect(self._show_local_context_menu)
        layout.addWidget(self.local_table, 1)

        return pane

    def _build_remote_pane(self) -> QWidget:
        pane = QFrame()
        pane.setObjectName("paneFrame")
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        # Header + mini toolbar
        top_row = QHBoxLayout()
        lbl = QLabel("Remote Server")
        lbl.setObjectName("paneTitle")
        top_row.addWidget(lbl)
        top_row.addStretch(1)

        self.btn_remote_up = self._make_mini_btn(
            QStyle.StandardPixmap.SP_FileDialogToParent, "Parent Folder", self.remote_go_up
        )
        self.btn_remote_mkdir = self._make_mini_btn(
            QStyle.StandardPixmap.SP_FileDialogNewFolder, "New Remote Folder", self.remote_mkdir
        )
        self.btn_remote_del = self._make_mini_btn(
            QStyle.StandardPixmap.SP_TrashIcon, "Delete Selected", self.remote_delete
        )
        self.btn_remote_refresh = self._make_mini_btn(
            QStyle.StandardPixmap.SP_BrowserReload, "Refresh Remote", self.refresh_remote
        )
        top_row.addWidget(self.btn_remote_up)
        top_row.addWidget(self.btn_remote_mkdir)
        top_row.addWidget(self.btn_remote_del)
        top_row.addWidget(self.btn_remote_refresh)

        self.remote_filter = QLineEdit()
        self.remote_filter.setPlaceholderText("Filter...")
        self.remote_filter.setFixedWidth(110)
        self.remote_filter.textChanged.connect(self._render_remote_table)
        top_row.addWidget(self.remote_filter)
        layout.addLayout(top_row)

        # Path bar
        path_row = QHBoxLayout()
        self.remote_path_combo = QComboBox()
        self.remote_path_combo.setEditable(True)
        self.remote_path_combo.lineEdit().returnPressed.connect(self._on_remote_path_entered)
        self.remote_path_combo.activated.connect(self._on_remote_path_selected)
        path_row.addWidget(self.remote_path_combo, 1)
        layout.addLayout(path_row)

        # File Table
        self.remote_table = FileTableWidget("remote", 0, 4)
        self.remote_table.setHorizontalHeaderLabels(["Filename", "Size", "Date", "Permissions"])
        self._configure_file_table(self.remote_table)
        self.remote_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.remote_table.setColumnWidth(1, 85)
        self.remote_table.setColumnWidth(2, 115)
        self.remote_table.setColumnWidth(3, 95)
        self.remote_table.cellDoubleClicked.connect(self._on_remote_double_click)
        self.remote_table.pane_drop_requested.connect(lambda _: self.upload_selected())
        self.remote_table.external_files_dropped.connect(self.upload_external_paths)
        self.remote_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.remote_table.customContextMenuRequested.connect(self._show_remote_context_menu)
        layout.addWidget(self.remote_table, 1)

        return pane

    def _configure_file_table(self, table: QTableWidget) -> None:
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(22)
        table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)

    def _build_transfer_queue_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.transfer_table = QTableWidget(0, 8)
        self.transfer_table.setHorizontalHeaderLabels(
            ["Host", "Destination", "Bytes", "Size", "Rate", "Type", "Status", "Source"]
        )
        self.transfer_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.transfer_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.transfer_table.verticalHeader().setVisible(False)
        self.transfer_table.verticalHeader().setDefaultSectionSize(22)
        self.transfer_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.transfer_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.transfer_table, 1)

        btn_row = QHBoxLayout()
        self.lbl_no_transfers = QLabel("No transfers.")
        self.lbl_no_transfers.setStyleSheet("color: #666;")
        btn_row.addWidget(self.lbl_no_transfers)
        btn_row.addStretch(1)

        self.btn_cancel_transfers = QPushButton("Cancel Active")
        self.btn_cancel_transfers.setEnabled(False)
        self.btn_cancel_transfers.clicked.connect(self.cancel_transfers)
        btn_row.addWidget(self.btn_cancel_transfers)

        self.btn_clear_transfers = QPushButton("Clear Finished")
        self.btn_clear_transfers.clicked.connect(self.clear_finished_transfers)
        btn_row.addWidget(self.btn_clear_transfers)
        layout.addLayout(btn_row)

        return w

    def _build_log_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view, 1)
        return w

    def _apply_styles(self) -> None:
        is_dark = self.settings.theme == "Dark"
        self.act_theme.setText("Light Mode" if is_dark else "Dark Mode")

        if is_dark:
            qss = """
                QWidget {
                    background-color: #161b22;
                    color: #e6edf3;
                }
                QMainWindow, QDialog {
                    background-color: #0d1117;
                }
                QLabel, QCheckBox {
                    background-color: transparent;
                }
                QToolBar {
                    background-color: #161b22;
                    border-bottom: 1px solid #30363d;
                    spacing: 4px;
                }
                QToolButton {
                    color: #e6edf3;
                    background: transparent;
                    padding: 4px 6px;
                    border-radius: 4px;
                }
                QToolButton:hover {
                    background-color: #21262d;
                }
                #quickConnectBar, #paneFrame {
                    background-color: #161b22;
                    border: 1px solid #30363d;
                    border-radius: 4px;
                }
                #paneTitle {
                    font-weight: 600;
                    color: #f0f6fc;
                }
                QLineEdit, QSpinBox, QComboBox, QTextEdit, QListWidget {
                    background-color: #0d1117;
                    color: #e6edf3;
                    border: 1px solid #30363d;
                    border-radius: 4px;
                    padding: 3px 6px;
                    selection-background-color: #1f6feb;
                    selection-color: #ffffff;
                }
                QListWidget::item:selected {
                    background-color: #1f6feb;
                    color: #ffffff;
                }
                QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
                    border-color: #58a6ff;
                }
                QTableWidget {
                    background-color: #0d1117;
                    alternate-background-color: #131922;
                    color: #e6edf3;
                    border: 1px solid #30363d;
                    selection-background-color: #1f6feb;
                    selection-color: #ffffff;
                }
                QHeaderView::section {
                    background-color: #21262d;
                    color: #c9d1d9;
                    border: 1px solid #30363d;
                    padding: 4px 6px;
                }
                QTabWidget::pane {
                    border: 1px solid #30363d;
                    background-color: #161b22;
                }
                QTabBar::tab {
                    background-color: #21262d;
                    color: #8b949e;
                    border: 1px solid #30363d;
                    padding: 5px 12px;
                }
                QTabBar::tab:selected {
                    background-color: #0d1117;
                    color: #f0f6fc;
                }
                QPushButton {
                    background-color: #21262d;
                    color: #e6edf3;
                    border: 1px solid #30363d;
                    border-radius: 4px;
                    padding: 5px 12px;
                }
                QPushButton:hover:enabled {
                    background-color: #30363d;
                    border-color: #8b949e;
                }
                QPushButton:disabled {
                    color: #484f58;
                    background-color: #161b22;
                }
                #primaryButton {
                    background-color: #1f6feb;
                    color: #ffffff;
                    border: none;
                    border-radius: 4px;
                    padding: 5px 14px;
                    font-weight: 600;
                }
                #primaryButton:hover {
                    background-color: #388bfd;
                }
                #transferButton {
                    background-color: #21262d;
                    border: 1px solid #30363d;
                    border-radius: 6px;
                    padding: 2px 4px;
                    font-weight: 600;
                    color: #e6edf3;
                }
                #transferButton:hover:enabled {
                    background-color: #1f6feb;
                    border-color: #58a6ff;
                    color: #ffffff;
                }
                #transferButton:disabled {
                    color: #484f58;
                    background-color: #161b22;
                }
                #syncToggleButton {
                    background-color: #21262d;
                    border: 1px solid #30363d;
                    border-radius: 6px;
                    padding: 2px 4px;
                    font-weight: 600;
                    color: #8b949e;
                }
                #syncToggleButton:hover {
                    border-color: #58a6ff;
                    color: #e6edf3;
                }
                #syncToggleButton:checked {
                    background-color: #12261e;
                    border: 1px solid #238636;
                    color: #3fb950;
                }
                #connBadgeConnected {
                    background-color: #12261e;
                    color: #3fb950;
                    border: 1px solid #238636;
                    border-radius: 10px;
                    padding: 2px 10px;
                    margin-right: 8px;
                    font-weight: 600;
                }
                #connBadgeDisconnected {
                    background-color: #21262d;
                    color: #8b949e;
                    border: 1px solid #30363d;
                    border-radius: 10px;
                    padding: 2px 10px;
                    margin-right: 8px;
                }
                QMenu {
                    background-color: #161b22;
                    color: #e6edf3;
                    border: 1px solid #30363d;
                }
                QMenu::item:selected {
                    background-color: #1f6feb;
                    color: #ffffff;
                }
                QStatusBar {
                    background-color: #161b22;
                    color: #8b949e;
                    border-top: 1px solid #30363d;
                }
            """
        else:
            qss = """
                #quickConnectBar, #paneFrame {
                    background: #f8f9fa;
                    border: 1px solid #d0d7de;
                    border-radius: 4px;
                }
                #paneTitle {
                    font-weight: 600;
                    color: #24292f;
                }
                #primaryButton {
                    background: #0969da;
                    color: white;
                    border: none;
                    border-radius: 4px;
                    padding: 5px 14px;
                    font-weight: 600;
                }
                #primaryButton:hover {
                    background: #085ec2;
                }
                #transferButton {
                    background: #ffffff;
                    border: 1px solid #afb8c1;
                    border-radius: 6px;
                    font-weight: 600;
                    color: #24292f;
                }
                #transferButton:hover:enabled {
                    background: #ddf4ff;
                    border-color: #0969da;
                    color: #0969da;
                }
                #transferButton:disabled {
                    color: #8c959f;
                    background: #f3f4f6;
                }
                #syncToggleButton {
                    background: #ffffff;
                    border: 1px solid #afb8c1;
                    border-radius: 6px;
                    padding: 2px 4px;
                    font-weight: 600;
                    color: #57606a;
                }
                #syncToggleButton:hover {
                    border-color: #0969da;
                    color: #24292f;
                }
                #syncToggleButton:checked {
                    background: #dafbe1;
                    border: 1px solid #2da44e;
                    color: #1a7f37;
                }
                #connBadgeConnected {
                    background: #dafbe1;
                    color: #1a7f37;
                    border: 1px solid #4ac26b;
                    border-radius: 10px;
                    padding: 2px 10px;
                    margin-right: 8px;
                    font-weight: 600;
                }
                #connBadgeDisconnected {
                    background: #f3f4f6;
                    color: #57606a;
                    border: 1px solid #d0d7de;
                    border-radius: 10px;
                    padding: 2px 10px;
                    margin-right: 8px;
                }
            """

        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)

        self._titlebar_filter.set_dark(is_dark)
        apply_windows_titlebar_theme(self, is_dark)
        self._update_parent_arrow_icons(is_dark)

    def _update_parent_arrow_icons(self, is_dark: bool) -> None:
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QColor, QPainter, QPixmap, QPolygonF

        pm = QPixmap(16, 16)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#e6edf3" if is_dark else "#24292f"))
        p.drawPolygon(QPolygonF([QPointF(8, 2), QPointF(14, 9), QPointF(10.5, 9), QPointF(10.5, 14), QPointF(5.5, 14), QPointF(5.5, 9), QPointF(2, 9)]))
        p.end()
        icon = QIcon(pm)
        self.btn_local_up.setIcon(icon)
        self.btn_remote_up.setIcon(icon)

    def _on_sync_dirs_toggled(self, checked: bool) -> None:
        self.settings.sync_directories = checked
        self.btn_sync_dirs.setText("Sync Dirs\nON" if checked else "Sync Dirs\nOFF")
        save_settings(self.settings)
        self.log(f"Directory Sync {'enabled' if checked else 'disabled'}.")

    def _sync_remote_step(self, folder_name: str) -> None:
        if self._syncing_nav or not self.settings.sync_directories or not self.client or not self.client.connected:
            return
        self._syncing_nav = True
        try:
            if folder_name == "..":
                target = posixpath.dirname(self.remote_dir.rstrip("/")) or "/"
                if target != self.remote_dir:
                    self.remote_dir = target
                    self.refresh_remote()
            else:
                if any(e.is_dir and e.name == folder_name for e in self.remote_entries):
                    self.remote_dir = posixpath.join(self.remote_dir, folder_name)
                    self.refresh_remote()
                else:
                    self.status_bar.showMessage(f"Sync: remote folder '{folder_name}' not found")
        finally:
            self._syncing_nav = False

    def _sync_local_step(self, folder_name: str) -> None:
        if self._syncing_nav or not self.settings.sync_directories:
            return
        self._syncing_nav = True
        try:
            if folder_name == "..":
                parent = os.path.dirname(self.local_dir)
                if parent and parent != self.local_dir:
                    self.local_dir = parent
                    self.refresh_local()
            else:
                target = os.path.join(self.local_dir, folder_name)
                if os.path.isdir(target):
                    self.local_dir = target
                    self.refresh_local()
                else:
                    self.status_bar.showMessage(f"Sync: local folder '{folder_name}' not found")
        finally:
            self._syncing_nav = False

    def toggle_theme(self) -> None:
        self.settings.theme = "Light" if self.settings.theme == "Dark" else "Dark"
        save_settings(self.settings)
        self._apply_styles()

    # ------------------------------------------------------------------
    # Logging & Connection State
    # ------------------------------------------------------------------
    def log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_view.append(f"[{ts}] {message}")

    def _update_connection_ui(self, connected: bool) -> None:
        self.act_disconnect.setEnabled(True)
        if connected:
            self.act_disconnect.setText("Disconnect")
            self.act_disconnect.setIcon(
                self.style().standardIcon(QStyle.StandardPixmap.SP_DialogCloseButton)
            )
            self.act_disconnect.setToolTip("Disconnect from server")
        else:
            self.act_disconnect.setText("Connect")
            self.act_disconnect.setIcon(
                self.style().standardIcon(QStyle.StandardPixmap.SP_DriveNetIcon)
            )
            self.act_disconnect.setToolTip("Connect using Quick Connect settings")
        self.btn_upload.setEnabled(connected)
        self.btn_download.setEnabled(connected)
        self.btn_remote_up.setEnabled(connected)
        self.btn_remote_mkdir.setEnabled(connected)
        self.btn_remote_del.setEnabled(connected)
        self.btn_remote_refresh.setEnabled(connected)
        self.remote_path_combo.setEnabled(connected)

        if connected and self.active_profile:
            self.lbl_conn_badge.setText(
                f"Connected: {self.active_profile.protocol}://{self.active_profile.host}"
            )
            self.lbl_conn_badge.setObjectName("connBadgeConnected")
        else:
            self.lbl_conn_badge.setText("Disconnected")
            self.lbl_conn_badge.setObjectName("connBadgeDisconnected")
        self.lbl_conn_badge.style().unpolish(self.lbl_conn_badge)
        self.lbl_conn_badge.style().polish(self.lbl_conn_badge)

    # ------------------------------------------------------------------
    # Dialogs & Connection Actions
    # ------------------------------------------------------------------
    def open_site_manager(self) -> None:
        current_name = (
            self.active_profile.name if self.active_profile else self.settings.last_site_name
        )
        dlg = SiteManagerDialog(self.profiles, initial_site_name=current_name, parent=self)
        if dlg.exec():
            self.profiles = dlg.get_profiles()
            save_profiles(self.profiles, save_passwords=self.settings.save_passwords)
            if dlg.selected_profile is not None:
                self.connect_profile(dlg.selected_profile)

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec():
            self.settings = dlg.get_settings()
            save_settings(self.settings)
            save_profiles(self.profiles, save_passwords=self.settings.save_passwords)
            self._apply_styles()
            self.refresh_local()
            if self.client and self.client.connected:
                self._render_remote_table()

    def _on_qc_protocol_changed(self, proto: str) -> None:
        if proto == "SFTP" and self.qc_port.value() == 21:
            self.qc_port.setValue(22)
        elif proto in ("FTP", "FTPS") and self.qc_port.value() == 22:
            self.qc_port.setValue(21)

    def quick_connect(self) -> None:
        host = self.qc_host.text().strip()
        if not host:
            QMessageBox.warning(self, "Quick Connect", "Please enter a host address.")
            return
        proto = self.qc_protocol.currentText()
        port = self.qc_port.value()
        user = self.qc_user.text().strip()
        pw = self.qc_pass.text()

        # Reuse matching saved profile so per-site remembered folders apply on Quick Connect too
        probe = SiteProfile(
            name=host,
            protocol=proto,
            host=host,
            port=port,
            username=user,
            password=pw,
            passive_mode=self.settings.passive_mode_default,
        )
        idx = self._find_matching_profile_index(probe)
        if idx >= 0:
            from copy import deepcopy

            profile = deepcopy(self.profiles[idx])
            if pw:
                profile.password = pw
        else:
            profile = probe
            self.profiles.append(profile)
            save_profiles(self.profiles, save_passwords=self.settings.save_passwords)

        self.connect_profile(profile)

    def connect_profile(self, profile: SiteProfile) -> None:
        if self.client is not None:
            self.disconnect_remote()

        # Populate quick connect bar for visibility
        self.qc_protocol.setCurrentText(profile.protocol)
        self.qc_host.setText(profile.host)
        self.qc_port.setValue(profile.port)
        self.qc_user.setText(profile.username)
        self.qc_pass.setText(profile.password)

        self.active_profile = profile
        self.settings.last_site_name = profile.name
        save_settings(self.settings)

        for local_candidate in (profile.last_local_dir, profile.default_local_dir):
            if local_candidate and os.path.isdir(local_candidate):
                self.local_dir = os.path.abspath(local_candidate)
                self.refresh_local()
                break
        self.btn_quick_connect.setEnabled(False)
        self.status_bar.showMessage(f"Connecting to {profile.host}...")
        self.log(f"Connecting to {profile.protocol}://{profile.host}:{profile.port} as {profile.username or 'anonymous'}...")

        self._connect_worker = ConnectWorker(profile, timeout=self.settings.timeout_seconds, parent=self)
        self._connect_worker.succeeded.connect(self._on_connected)
        self._connect_worker.failed.connect(self._on_connect_failed)
        self._connect_worker.start()

    def _on_connected(self, client: RemoteClient, initial_dir: str) -> None:
        self.client = client
        self.remote_dir = initial_dir or "/"
        self._touch_activity()
        self.btn_quick_connect.setEnabled(True)
        self._update_connection_ui(True)
        self.log(f"Connected. Remote directory: {self.remote_dir}")
        self.status_bar.showMessage(f"Connected to {self.active_profile.host}")
        self.refresh_remote()

    def _on_connect_failed(self, error: str) -> None:
        self.btn_quick_connect.setEnabled(True)
        self._update_connection_ui(False)
        self.log(f"Connection failed: {error}")
        self.status_bar.showMessage("Connection failed")
        QMessageBox.critical(self, "Connection Failed", f"Could not connect to server:\n\n{error}")

    def _touch_activity(self) -> None:
        self._last_activity_ts = time.monotonic()

    def _has_running_remote_worker(self) -> bool:
        for worker in (self._connect_worker, self._list_worker, self._action_worker, self._transfer_worker):
            if worker is not None and worker.isRunning():
                return True
        return False

    def _check_idle_timeout(self) -> None:
        if not self.client or not self.client.connected:
            return
        mins = self.settings.idle_disconnect_minutes
        if mins <= 0:
            return
        if self._has_running_remote_worker():
            self._touch_activity()
            return
        if (time.monotonic() - self._last_activity_ts) >= mins * 60:
            self.disconnect_remote(idle_timeout=True)

    def _send_keepalive(self) -> None:
        if not self.client or not self.client.connected or self._has_running_remote_worker():
            return
        if self._keepalive_worker is not None and self._keepalive_worker.isRunning():
            return
        client = self.client
        self._keepalive_worker = RemoteActionWorker(lambda: (client.keepalive(), "ok")[1], parent=self)
        self._keepalive_worker.start()

    def _on_toolbar_connect_disconnect(self, _checked: bool = False) -> None:
        if self.client and self.client.connected:
            self.disconnect_remote(False)
        else:
            self.quick_connect()

    def disconnect_remote(self, idle_timeout: bool = False) -> None:
        self._persist_active_dirs()
        if self._transfer_worker and self._transfer_worker.isRunning():
            self._transfer_worker.cancel()
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
            self.client = None
        self.active_profile = None
        self.remote_entries = []
        self.remote_table.setRowCount(0)
        self.remote_path_combo.setCurrentText("")
        self._update_connection_ui(False)
        if idle_timeout:
            mins = self.settings.idle_disconnect_minutes
            self.log(f"Auto-disconnected from server after {mins} minute(s) of inactivity.")
            self.status_bar.showMessage(f"Disconnected (idle for {mins}+ min)")
            QMessageBox.information(
                self,
                "Disconnected",
                f"The connection was closed due to inactivity ({mins} minutes).",
            )
        else:
            self.log("Disconnected from server.")
            self.status_bar.showMessage("Disconnected")

    def refresh_both(self) -> None:
        self.refresh_local()
        if self.client and self.client.connected:
            self.refresh_remote()

    # ------------------------------------------------------------------
    # Local Pane Logic
    # ------------------------------------------------------------------
    def _set_combo_path(self, combo: QComboBox, path: str) -> None:
        combo.blockSignals(True)
        idx = combo.findText(path)
        if idx == -1:
            combo.insertItem(0, path)
            combo.setCurrentIndex(0)
        else:
            combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def refresh_local(self) -> None:
        if not os.path.isdir(self.local_dir):
            self.local_dir = str(Path.home())
        self._set_combo_path(self.local_path_combo, self.local_dir)
        entries: List[FileEntry] = []
        try:
            with os.scandir(self.local_dir) as it:
                for entry in it:
                    name = entry.name
                    if not self.settings.show_hidden_files and name.startswith("."):
                        continue
                    try:
                        st = entry.stat()
                        is_dir = entry.is_dir()
                        entries.append(
                            FileEntry(
                                name=name,
                                full_path=entry.path,
                                is_dir=is_dir,
                                size=0 if is_dir else st.st_size,
                                modified=datetime.fromtimestamp(st.st_mtime),
                            )
                        )
                    except OSError:
                        continue
        except OSError as exc:
            QMessageBox.warning(self, "Local Folder Error", str(exc))
            return

        self.local_entries = entries
        self._render_local_table()
        self._persist_active_dirs()

    def _render_local_table(self) -> None:
        selected_paths = {e.full_path for e in self._selected_local_entries()}
        filt = self.local_filter.text().strip().lower()
        self.local_table.setSortingEnabled(False)
        self.local_table.setRowCount(0)

        # Parent ".." row
        parent = os.path.dirname(self.local_dir)
        if parent and parent != self.local_dir:
            self._insert_local_row(
                FileEntry(name="..", full_path=parent, is_dir=True, size=0, modified=None),
                is_parent=True,
            )

        sorted_entries = sorted(self.local_entries, key=lambda e: (not e.is_dir, e.name.lower()))
        for entry in sorted_entries:
            if filt and filt not in entry.name.lower():
                continue
            self._insert_local_row(entry)

        self.local_table.setSortingEnabled(True)
        if selected_paths:
            from PySide6.QtCore import QItemSelectionModel
            sel_model = self.local_table.selectionModel()
            for row in range(self.local_table.rowCount()):
                item = self.local_table.item(row, 0)
                if item:
                    entry: FileEntry = item.data(Qt.ItemDataRole.UserRole)
                    if entry and entry.full_path in selected_paths:
                        sel_model.select(
                            self.local_table.model().index(row, 0),
                            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                        )

    def _insert_local_row(self, entry: FileEntry, is_parent: bool = False) -> None:
        row = self.local_table.rowCount()
        self.local_table.insertRow(row)

        sort_prefix = "0_" if is_parent else ("1_" if entry.is_dir else "2_")
        name_item = SortableTableItem(entry.name, sort_prefix + entry.name.lower(), is_parent=is_parent)
        if entry.is_dir:
            icon = self._folder_icon
        else:
            fallback = self._icon_provider.icon(QFileInfo(entry.full_path))
            icon = get_file_type_icon(entry.name, fallback)
        name_item.setIcon(icon)
        name_item.setData(Qt.ItemDataRole.UserRole, entry)

        size_item = SortableTableItem(
            "" if entry.is_dir else format_size(entry.size),
            (-1 if is_parent else (0 if entry.is_dir else entry.size)),
            is_parent=is_parent,
        )
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        ts = entry.modified.timestamp() if entry.modified else 0.0
        date_item = SortableTableItem(format_date(entry.modified), ts, is_parent=is_parent)

        self.local_table.setItem(row, 0, name_item)
        self.local_table.setItem(row, 1, size_item)
        self.local_table.setItem(row, 2, date_item)

    def _on_local_path_entered(self) -> None:
        path = self.local_path_combo.currentText().strip()
        if os.path.isdir(path):
            self.local_dir = os.path.abspath(path)
            self.refresh_local()
        else:
            QMessageBox.warning(self, "Invalid Path", f"Folder does not exist:\n{path}")
            self._set_combo_path(self.local_path_combo, self.local_dir)

    def _on_local_path_selected(self, idx: int) -> None:
        path = self.local_path_combo.itemText(idx)
        if os.path.isdir(path):
            self.local_dir = os.path.abspath(path)
            self.refresh_local()

    def _browse_local_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select Local Folder", self.local_dir)
        if path:
            self.local_dir = os.path.abspath(path)
            self.refresh_local()

    def local_go_up(self) -> None:
        parent = os.path.dirname(self.local_dir)
        if parent and parent != self.local_dir:
            self.local_dir = parent
            self.refresh_local()
            self._sync_remote_step("..")

    def _on_local_double_click(self, row: int, _col: int) -> None:
        item = self.local_table.item(row, 0)
        if not item:
            return
        entry: FileEntry = item.data(Qt.ItemDataRole.UserRole)
        if entry.is_dir:
            self.local_dir = entry.full_path
            self.refresh_local()
            self._sync_remote_step(entry.name)

    def _selected_local_entries(self) -> List[FileEntry]:
        entries: List[FileEntry] = []
        seen = set()
        for idx in self.local_table.selectionModel().selectedRows():
            item = self.local_table.item(idx.row(), 0)
            if item:
                entry: FileEntry = item.data(Qt.ItemDataRole.UserRole)
                if entry.name != ".." and entry.full_path not in seen:
                    seen.add(entry.full_path)
                    entries.append(entry)
        return entries

    def local_mkdir(self) -> None:
        name, ok = QInputDialog.getText(self, "New Local Folder", "Folder name:")
        if ok and name.strip():
            target = os.path.join(self.local_dir, name.strip())
            try:
                os.makedirs(target, exist_ok=False)
                self.refresh_local()
            except OSError as exc:
                QMessageBox.critical(self, "Error", str(exc))

    def local_rename(self) -> None:
        entries = self._selected_local_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        new_name, ok = QInputDialog.getText(self, "Rename Local Item", "New name:", text=entry.name)
        if ok and new_name.strip() and new_name.strip() != entry.name:
            try:
                os.rename(entry.full_path, os.path.join(self.local_dir, new_name.strip()))
                self.refresh_local()
            except OSError as exc:
                QMessageBox.critical(self, "Rename Failed", str(exc))

    def local_delete(self) -> None:
        entries = self._selected_local_entries()
        if not entries:
            return
        reply = QMessageBox.question(
            self,
            "Delete Local Files",
            f"Move {len(entries)} selected local item(s) to the Recycle Bin?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._start_delete_worker(entries, client=None)

    def _show_local_context_menu(self, pos) -> None:
        menu = QMenu(self)
        entries = self._selected_local_entries()
        if len(entries) == 1 and not entries[0].is_dir:
            menu.addAction("View File...", self.view_local_file)
        if entries and self.client and self.client.connected:
            menu.addAction("Upload to Server →", self.upload_selected)
            menu.addSeparator()
        menu.addAction("New Folder", self.local_mkdir)
        if len(entries) == 1:
            menu.addAction("Rename", self.local_rename)
        if entries:
            menu.addAction("Delete", self.local_delete)
        menu.addSeparator()
        menu.addAction("Open in Explorer", lambda: os.startfile(self.local_dir))
        menu.addAction("Refresh", self.refresh_local)
        menu.exec(self.local_table.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------
    # Remote Pane Logic
    # ------------------------------------------------------------------
    def refresh_remote(self) -> None:
        if not self.client or not self.client.connected:
            return
        self.status_bar.showMessage(f"Listing {self.remote_dir}...")
        self._list_worker = ListDirWorker(self.client, self.remote_dir, parent=self)
        self._list_worker.succeeded.connect(self._on_remote_listed)
        self._list_worker.failed.connect(self._on_remote_list_failed)
        self._list_worker.start()

    def _on_remote_listed(self, actual_dir: str, entries: List[FileEntry]) -> None:
        self.remote_dir = actual_dir or "/"
        self._set_combo_path(self.remote_path_combo, self.remote_dir)
        self.remote_entries = entries
        self._render_remote_table()
        self._persist_active_dirs()
        self.status_bar.showMessage(f"Ready ({len(entries)} remote items)")

    def _on_remote_list_failed(self, error: str) -> None:
        self.log(f"Remote list failed: {error}")
        self.status_bar.showMessage("Failed to list remote directory")
        QMessageBox.warning(self, "Remote Error", f"Could not list directory:\n{error}")

    def _render_remote_table(self) -> None:
        filt = self.remote_filter.text().strip().lower()
        self.remote_table.setSortingEnabled(False)
        self.remote_table.setRowCount(0)

        if self.remote_dir and self.remote_dir != "/":
            parent = posixpath.dirname(self.remote_dir.rstrip("/")) or "/"
            self._insert_remote_row(
                FileEntry(name="..", full_path=parent, is_dir=True),
                is_parent=True,
            )

        sorted_entries = sorted(self.remote_entries, key=lambda e: (not e.is_dir, e.name.lower()))
        for entry in sorted_entries:
            if not self.settings.show_hidden_files and entry.name.startswith("."):
                continue
            if filt and filt not in entry.name.lower():
                continue
            self._insert_remote_row(entry)

        self.remote_table.setSortingEnabled(True)

    def _insert_remote_row(self, entry: FileEntry, is_parent: bool = False) -> None:
        row = self.remote_table.rowCount()
        self.remote_table.insertRow(row)

        sort_prefix = "0_" if is_parent else ("1_" if entry.is_dir else "2_")
        name_item = SortableTableItem(entry.name, sort_prefix + entry.name.lower(), is_parent=is_parent)
        icon = self._folder_icon if entry.is_dir else get_file_type_icon(entry.name, self._file_icon)
        name_item.setIcon(icon)
        name_item.setData(Qt.ItemDataRole.UserRole, entry)

        size_item = SortableTableItem(
            "" if entry.is_dir else format_size(entry.size),
            (-1 if is_parent else (0 if entry.is_dir else entry.size)),
            is_parent=is_parent,
        )
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        ts = entry.modified.timestamp() if entry.modified else 0.0
        date_item = SortableTableItem(format_date(entry.modified), ts, is_parent=is_parent)
        perm_item = SortableTableItem(entry.permissions, entry.permissions, is_parent=is_parent)

        self.remote_table.setItem(row, 0, name_item)
        self.remote_table.setItem(row, 1, size_item)
        self.remote_table.setItem(row, 2, date_item)
        self.remote_table.setItem(row, 3, perm_item)

    def _on_remote_path_entered(self) -> None:
        if not self.client or not self.client.connected:
            return
        path = self.remote_path_combo.currentText().strip() or "/"
        self.remote_dir = path
        self.refresh_remote()

    def _on_remote_path_selected(self, idx: int) -> None:
        if not self.client or not self.client.connected:
            return
        self.remote_dir = self.remote_path_combo.itemText(idx) or "/"
        self.refresh_remote()

    def remote_go_up(self) -> None:
        if not self.client or not self.client.connected:
            return
        parent = posixpath.dirname(self.remote_dir.rstrip("/")) or "/"
        self.remote_dir = parent
        self.refresh_remote()
        self._sync_local_step("..")

    def _on_remote_double_click(self, row: int, _col: int) -> None:
        item = self.remote_table.item(row, 0)
        if not item:
            return
        entry: FileEntry = item.data(Qt.ItemDataRole.UserRole)
        if entry.is_dir:
            self.remote_dir = entry.full_path
            self.refresh_remote()
            self._sync_local_step(entry.name)

    def _selected_remote_entries(self) -> List[FileEntry]:
        entries: List[FileEntry] = []
        seen = set()
        for idx in self.remote_table.selectionModel().selectedRows():
            item = self.remote_table.item(idx.row(), 0)
            if item:
                entry: FileEntry = item.data(Qt.ItemDataRole.UserRole)
                if entry.name != ".." and entry.full_path not in seen:
                    seen.add(entry.full_path)
                    entries.append(entry)
        return entries

    def _run_remote_action(self, fn) -> None:
        self._action_worker = RemoteActionWorker(fn, parent=self)
        self._action_worker.succeeded.connect(self._on_remote_action_done)
        self._action_worker.failed.connect(self._on_remote_action_failed)
        self._action_worker.start()

    def _on_remote_action_done(self, msg: str) -> None:
        self.log(msg)
        self.refresh_remote()

    def _on_remote_action_failed(self, error: str) -> None:
        self.log(f"Remote action failed: {error}")
        QMessageBox.critical(self, "Remote Action Failed", error)

    def remote_mkdir(self) -> None:
        if not self.client or not self.client.connected:
            return
        name, ok = QInputDialog.getText(self, "New Remote Folder", "Folder name:")
        if ok and name.strip():
            target = posixpath.join(self.remote_dir, name.strip())
            client = self.client
            self._run_remote_action(lambda: (client.mkdir(target), f"Created remote folder: {target}")[1])

    def remote_rename(self) -> None:
        if not self.client or not self.client.connected:
            return
        entries = self._selected_remote_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        new_name, ok = QInputDialog.getText(self, "Rename Remote Item", "New name:", text=entry.name)
        if ok and new_name.strip() and new_name.strip() != entry.name:
            new_path = posixpath.join(self.remote_dir, new_name.strip())
            client = self.client
            self._run_remote_action(
                lambda: (client.rename(entry.full_path, new_path), f"Renamed {entry.name} -> {new_name.strip()}")[1]
            )

    def remote_delete(self) -> None:
        if not self.client or not self.client.connected:
            return
        entries = self._selected_remote_entries()
        if not entries:
            return
        reply = QMessageBox.question(
            self,
            "Delete Remote Files",
            f"Permanently delete {len(entries)} selected remote item(s)?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._start_delete_worker(entries, client=self.client)

    def _start_delete_worker(self, entries: List[FileEntry], client: Optional[RemoteClient]) -> None:
        total = len(entries)
        self.delete_progress.setRange(0, total)
        self.delete_progress.setValue(0)
        self.delete_progress.setFormat("Deleting %v / %m")
        self.delete_progress.setVisible(True)
        self.status_bar.showMessage(f"Deleting {total} item(s)...")

        is_remote = client is not None
        self._delete_worker = DeleteWorker(entries, client=client, parent=self)
        self._delete_worker.progress.connect(self._on_delete_progress)
        self._delete_worker.succeeded.connect(lambda msg, r=is_remote: self._on_delete_finished(msg, r))
        self._delete_worker.failed.connect(lambda err, r=is_remote: self._on_delete_failed(err, r))
        self._delete_worker.start()

    def _on_delete_progress(self, done: int, total: int, name: str) -> None:
        self.delete_progress.setMaximum(max(total, 1))
        self.delete_progress.setValue(done)
        self.status_bar.showMessage(f"Deleting ({done}/{total}): {name}")

    def _on_delete_finished(self, msg: str, is_remote: bool) -> None:
        self.delete_progress.setVisible(False)
        self.log(msg)
        self.status_bar.showMessage(msg)
        if is_remote:
            self.refresh_remote()
        else:
            self.refresh_local()

    def _on_delete_failed(self, err: str, is_remote: bool) -> None:
        self.delete_progress.setVisible(False)
        self.log(f"Delete failed: {err}")
        self.status_bar.showMessage("Delete failed")
        QMessageBox.critical(self, "Delete Error", err)
        if is_remote:
            self.refresh_remote()
        else:
            self.refresh_local()

    def remote_chmod(self) -> None:
        if not self.client or not self.client.connected:
            return
        entries = self._selected_remote_entries()
        if len(entries) != 1:
            return
        entry = entries[0]
        mode_str, ok = QInputDialog.getText(
            self, "Change Permissions (CHMOD)", "Octal mode (e.g. 755 or 644):", text="644"
        )
        if ok and mode_str.strip():
            try:
                mode_val = int(mode_str.strip(), 8)
            except ValueError:
                QMessageBox.warning(self, "Invalid Mode", "Please enter a valid octal number like 755 or 644.")
                return
            client = self.client
            self._run_remote_action(
                lambda: (client.chmod(entry.full_path, mode_val), f"CHMOD {mode_str.strip()} on {entry.name}")[1]
            )

    def _show_remote_context_menu(self, pos) -> None:
        if not self.client or not self.client.connected:
            return
        menu = QMenu(self)
        entries = self._selected_remote_entries()
        if len(entries) == 1 and not entries[0].is_dir:
            menu.addAction("View File...", self.view_remote_file)
        if entries:
            menu.addAction("← Download to Local", self.download_selected)
            menu.addSeparator()
        menu.addAction("New Folder", self.remote_mkdir)
        if len(entries) == 1:
            menu.addAction("Rename", self.remote_rename)
            menu.addAction("Permissions (CHMOD)...", self.remote_chmod)
        if entries:
            menu.addAction("Delete", self.remote_delete)
        menu.addSeparator()
        menu.addAction("Refresh", self.refresh_remote)
        menu.exec(self.remote_table.viewport().mapToGlobal(pos))

    def view_local_file(self) -> None:
        entries = self._selected_local_entries()
        if len(entries) != 1 or entries[0].is_dir:
            return
        entry = entries[0]
        dlg = FileViewerDialog(entry.full_path, entry.name, self)
        dlg.exec()

    def view_remote_file(self) -> None:
        if not self.client or not self.client.connected:
            return
        entries = self._selected_remote_entries()
        if len(entries) != 1 or entries[0].is_dir:
            return
        entry = entries[0]
        tmp_dir = tempfile.mkdtemp(prefix="ftpeasy_view_")
        tmp_path = os.path.join(tmp_dir, entry.name)
        client = self.client
        self.status_bar.showMessage(f"Downloading {entry.name} for preview...")

        def _fetch() -> str:
            client.download_file(entry.full_path, tmp_path, total_size=entry.size)
            return tmp_path

        self._view_worker = RemoteActionWorker(_fetch, parent=self)
        self._view_worker.succeeded.connect(lambda p, d=tmp_dir, n=entry.name: self._open_remote_viewer(p, d, n))
        self._view_worker.failed.connect(lambda err, d=tmp_dir: (shutil.rmtree(d, ignore_errors=True), self._on_remote_action_failed(err)))
        self._view_worker.start()

    def _open_remote_viewer(self, tmp_path: str, tmp_dir: str, name: str) -> None:
        self.status_bar.showMessage("Ready")
        try:
            dlg = FileViewerDialog(tmp_path, name, self)
            dlg.exec()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Transfers (Upload / Download)
    # ------------------------------------------------------------------
    def _build_upload_items(self, local_path: str, remote_dest: str, host: str) -> List[TransferItem]:
        items: List[TransferItem] = []
        is_dir = os.path.isdir(local_path)
        self._transfer_counter += 1
        items.append(
            TransferItem(
                id=self._transfer_counter,
                direction="Upload",
                host=host,
                source=local_path,
                destination=remote_dest,
                is_dir=is_dir,
                children_queued=is_dir,
                total_size=0 if is_dir else os.path.getsize(local_path),
            )
        )
        if is_dir:
            for root, dirs, files in os.walk(local_path):
                rel = os.path.relpath(root, local_path)
                remote_root = remote_dest if rel == "." else posixpath.join(remote_dest, rel.replace("\\", "/"))
                for dname in sorted(dirs):
                    local_d = os.path.join(root, dname)
                    remote_d = posixpath.join(remote_root, dname)
                    self._transfer_counter += 1
                    items.append(
                        TransferItem(
                            id=self._transfer_counter,
                            direction="Upload",
                            host=host,
                            source=local_d,
                            destination=remote_d,
                            is_dir=True,
                            children_queued=True,
                            total_size=0,
                        )
                    )
                for fname in sorted(files):
                    local_f = os.path.join(root, fname)
                    remote_f = posixpath.join(remote_root, fname)
                    self._transfer_counter += 1
                    items.append(
                        TransferItem(
                            id=self._transfer_counter,
                            direction="Upload",
                            host=host,
                            source=local_f,
                            destination=remote_f,
                            is_dir=False,
                            total_size=os.path.getsize(local_f),
                        )
                    )
        return items

    def upload_selected(self) -> None:
        if not self.client or not self.client.connected or not self.active_profile:
            return
        entries = self._selected_local_entries()
        if not entries:
            QMessageBox.information(self, "Upload", "Select one or more local files or folders to upload.")
            return
        items: List[TransferItem] = []
        for entry in entries:
            dest = posixpath.join(self.remote_dir, entry.name)
            items.extend(self._build_upload_items(entry.full_path, dest, self.active_profile.host))
        self._start_transfers(items)

    def upload_external_paths(self, paths: List[str]) -> None:
        if not self.client or not self.client.connected or not self.active_profile:
            QMessageBox.information(self, "Not Connected", "Connect to a server before dropping files to upload.")
            return
        items: List[TransferItem] = []
        for p in paths:
            if not os.path.exists(p):
                continue
            name = os.path.basename(p.rstrip("\\/"))
            dest = posixpath.join(self.remote_dir, name)
            items.extend(self._build_upload_items(p, dest, self.active_profile.host))
        if items:
            self._start_transfers(items)

    def download_selected(self) -> None:
        if not self.client or not self.client.connected or not self.active_profile:
            return
        entries = self._selected_remote_entries()
        if not entries:
            QMessageBox.information(self, "Download", "Select one or more remote files or folders to download.")
            return
        items: List[TransferItem] = []
        for entry in entries:
            self._transfer_counter += 1
            dest = os.path.join(self.local_dir, entry.name)
            items.append(
                TransferItem(
                    id=self._transfer_counter,
                    direction="Download",
                    host=self.active_profile.host,
                    source=entry.full_path,
                    destination=dest,
                    is_dir=entry.is_dir,
                    total_size=entry.size,
                )
            )
        self._start_transfers(items)

    def _start_transfers(self, items: List[TransferItem]) -> None:
        self.lbl_no_transfers.setVisible(False)
        for item in items:
            self._add_transfer_row(item)

        if self._transfer_worker and self._transfer_worker.isRunning():
            self._pending_transfers.extend(items)
            self.status_bar.showMessage(
                f"Queued {len(items)} item(s) ({len(self._pending_transfers)} pending)..."
            )
            self.log(f"Queued {len(items)} additional item(s) for transfer.")
            return

        self._launch_transfer_worker(items)

    def _launch_transfer_worker(self, items: List[TransferItem]) -> None:
        self.btn_cancel_transfers.setEnabled(True)
        self.status_bar.showMessage(f"Transferring {len(items)} item(s)...")

        self._transfer_worker = TransferWorker(
            self.client,
            items,
            overwrite_policy=self.settings.overwrite_policy,
            parent=self,
        )
        self._transfer_worker.item_updated.connect(self._update_transfer_row)
        self._transfer_worker.item_added.connect(self._add_transfer_row)
        self._transfer_worker.overwrite_prompt_requested.connect(self._on_overwrite_prompt)
        self._transfer_worker.log_message.connect(self.log)
        self._transfer_worker.all_finished.connect(self._on_transfers_finished)
        self._transfer_worker.start()

    def _on_overwrite_prompt(self, _item_id: int, filename: str) -> None:
        dlg = OverwritePromptDialog(filename, self)
        dlg.exec()
        if dlg.remember:
            if dlg.choice == OverwritePromptDialog.OVERWRITE_ONCE:
                self.settings.overwrite_policy = "Overwrite"
            elif dlg.choice == OverwritePromptDialog.OVERWRITE_NEWER:
                self.settings.overwrite_policy = "Overwrite Newer"
            elif dlg.choice == OverwritePromptDialog.SKIP:
                self.settings.overwrite_policy = "Skip"
            save_settings(self.settings)
        if self._transfer_worker is not None:
            self._transfer_worker.supply_overwrite_answer(dlg.choice)

    def _add_transfer_row(self, item: TransferItem) -> None:
        row = self.transfer_table.rowCount()
        self.transfer_table.insertRow(row)
        self._transfer_rows[item.id] = row
        self._transfer_items[item.id] = item
        self._populate_transfer_row(row, item)

    def _update_transfer_row(self, item: TransferItem) -> None:
        self._touch_activity()
        row = self._transfer_rows.get(item.id)
        if row is not None:
            self._populate_transfer_row(row, item)
            if item.status == "Transferring":
                cell = self.transfer_table.item(row, 0)
                if cell is not None:
                    self.transfer_table.scrollToItem(cell, QAbstractItemView.ScrollHint.EnsureVisible)
        if item.status in ("Completed", "Skipped", "Failed", "Cancelled") and item.id not in self._scheduled_removals:
            self._scheduled_removals.add(item.id)
            QTimer.singleShot(5000, lambda tid=item.id: self._remove_transfer_row_by_id(tid))

    def _remove_transfer_row_by_id(self, item_id: int) -> None:
        self._scheduled_removals.discard(item_id)
        row = self._transfer_rows.pop(item_id, None)
        self._transfer_items.pop(item_id, None)
        if row is not None and 0 <= row < self.transfer_table.rowCount():
            self.transfer_table.removeRow(row)
            # Re-index remaining rows after removal
            for tid, r in list(self._transfer_rows.items()):
                if r > row:
                    self._transfer_rows[tid] = r - 1
        self.lbl_no_transfers.setVisible(self.transfer_table.rowCount() == 0)

    def _populate_transfer_row(self, row: int, item: TransferItem) -> None:
        status_text = item.status if not item.error else f"{item.status}: {item.error}"
        values = [
            item.host,
            item.destination,
            format_size(item.bytes_transferred),
            format_size(item.total_size),
            format_rate(item.rate_bps),
            item.direction,
            status_text,
            item.source,
        ]
        for col, text in enumerate(values):
            cell = self.transfer_table.item(row, col)
            if cell is None:
                cell = QTableWidgetItem(text)
                self.transfer_table.setItem(row, col, cell)
            else:
                cell.setText(text)

    def _on_transfers_finished(self) -> None:
        self._touch_activity()
        if self._pending_transfers and self.client and self.client.connected:
            next_batch = self._pending_transfers[:]
            self._pending_transfers.clear()
            self._launch_transfer_worker(next_batch)
            return

        self.btn_cancel_transfers.setEnabled(False)
        self.status_bar.showMessage("Transfers finished")
        self.refresh_local()
        if self.client and self.client.connected:
            self.refresh_remote()

    def cancel_transfers(self) -> None:
        for item in self._pending_transfers:
            item.status = "Cancelled"
            self._update_transfer_row(item)
        self._pending_transfers.clear()
        if self._transfer_worker and self._transfer_worker.isRunning():
            self._transfer_worker.cancel()
            self.log("Cancelling active transfers...")

    def clear_finished_transfers(self) -> None:
        keep_ids = [
            tid
            for tid, item in self._transfer_items.items()
            if item.status in ("Queued", "Transferring")
        ]
        kept_items = [self._transfer_items[tid] for tid in keep_ids]
        self.transfer_table.setRowCount(0)
        self._transfer_rows.clear()
        self._transfer_items.clear()
        for item in kept_items:
            self._add_transfer_row(item)
        self.lbl_no_transfers.setVisible(len(kept_items) == 0)

    def closeEvent(self, event) -> None:
        self.disconnect_remote()
        super().closeEvent(event)
