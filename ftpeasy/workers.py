from __future__ import annotations

import ctypes
import os
import posixpath
import shutil
import sys
import threading
from typing import Callable, List

from PySide6.QtCore import QObject, QThread, Signal

from .clients import RemoteClient, create_client
from .models import FileEntry, SiteProfile, TransferItem


def move_to_recycle_bin(path: str) -> None:
    """Move a local file or folder to the Windows Recycle Bin."""
    abs_path = os.path.abspath(path)
    if sys.platform == "win32":
        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", ctypes.c_void_p),
                ("wFunc", ctypes.c_uint),
                ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", ctypes.c_bool),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", ctypes.c_wchar_p),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400

        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = abs_path + "\0\0"
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res != 0:
            raise OSError(f"Recycle Bin operation failed (code {res}) for {abs_path}")
    else:
        if os.path.isdir(abs_path):
            shutil.rmtree(abs_path)
        else:
            os.remove(abs_path)


class DeleteWorker(QThread):
    progress = Signal(int, int, str)  # (done, total, current_name)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        entries: List[FileEntry],
        client: RemoteClient | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.entries = entries
        self.client = client

    def run(self) -> None:
        total = len(self.entries)
        try:
            for idx, entry in enumerate(self.entries, start=1):
                self.progress.emit(idx - 1, total, entry.name)
                if self.client is not None:
                    self.client.delete(entry.full_path, entry.is_dir)
                else:
                    move_to_recycle_bin(entry.full_path)
                self.progress.emit(idx, total, entry.name)
            noun = "remote" if self.client is not None else "local (Recycle Bin)"
            self.succeeded.emit(f"Deleted {total} {noun} item(s).")
        except Exception as exc:
            self.failed.emit(str(exc))


class ConnectWorker(QThread):
    succeeded = Signal(object, str)  # (RemoteClient, initial_dir)
    failed = Signal(str)

    def __init__(self, profile: SiteProfile, timeout: int = 15, parent: QObject | None = None):
        super().__init__(parent)
        self.profile = profile
        self.timeout = timeout

    def run(self) -> None:
        try:
            client = create_client(self.profile, timeout=self.timeout)
            initial_dir = client.connect()
            self.succeeded.emit(client, initial_dir)
        except Exception as exc:
            self.failed.emit(str(exc))


class ListDirWorker(QThread):
    succeeded = Signal(str, list)  # (actual_path, List[FileEntry])
    failed = Signal(str)

    def __init__(self, client: RemoteClient, path: str, parent: QObject | None = None):
        super().__init__(parent)
        self.client = client
        self.path = path

    def run(self) -> None:
        try:
            entries = self.client.list_dir(self.path)
            actual = self.client.pwd()
            self.succeeded.emit(actual, entries)
        except Exception as exc:
            self.failed.emit(str(exc))


class RemoteActionWorker(QThread):
    succeeded = Signal(str)  # message
    failed = Signal(str)

    def __init__(self, fn: Callable[[], str], parent: QObject | None = None):
        super().__init__(parent)
        self.fn = fn

    def run(self) -> None:
        try:
            msg = self.fn()
            self.succeeded.emit(msg)
        except Exception as exc:
            self.failed.emit(str(exc))


class TransferWorker(QThread):
    item_updated = Signal(object)      # TransferItem
    item_added = Signal(object)        # TransferItem (new child file row from dir expansion)
    log_message = Signal(str)
    all_finished = Signal()
    # Ask the main thread to show the overwrite prompt; payload: (item_id, filename)
    overwrite_prompt_requested = Signal(int, str)

    def __init__(
        self,
        client: RemoteClient,
        items: List[TransferItem],
        overwrite_policy: str = "Ask",
        counter_start: int = 0,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.client = client
        self.items = items
        self.overwrite_policy = overwrite_policy
        self.cancel_event = threading.Event()
        self._counter = counter_start
        # Overwrite prompt response (set by the main thread)
        self._prompt_response: int | None = None
        self._prompt_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()
        self._prompt_event.set()  # unblock if waiting for a prompt answer

    def supply_overwrite_answer(self, choice: int) -> None:
        """Called from the main thread after the user picks an option in the prompt dialog."""
        self._prompt_response = choice
        self._prompt_event.set()

    def _next_id(self) -> int:
        self._counter += 1
        return self._counter

    def _ensure_remote_dir(self, remote_dir: str) -> None:
        parts = remote_dir.strip("/").split("/")
        cur = "/" if remote_dir.startswith("/") else ""
        for part in parts:
            if not part:
                continue
            cur = posixpath.join(cur, part) if cur else part
            if not self.client.exists(cur):
                try:
                    self.client.mkdir(cur)
                except Exception:
                    pass

    def _should_transfer(self, item: TransferItem) -> bool:
        """Check overwrite policy and return True if the file should be transferred.

        May block when policy is 'Ask' and emit overwrite_prompt_requested.
        Returns False if the item should be skipped / cancelled.
        """
        # Determine if the destination already exists
        if item.direction == "Upload":
            exists = self.client.exists(item.destination)
        else:
            exists = os.path.exists(item.destination)

        if not exists:
            return True

        policy = self.overwrite_policy

        if policy == "Overwrite":
            return True

        if policy == "Skip":
            item.status = "Skipped"
            self.item_updated.emit(item)
            self.log_message.emit(f"Skipped (exists): {item.destination}")
            return False

        if policy == "Overwrite Newer":
            return self._is_source_newer(item)

        # policy == "Ask"
        self._prompt_response = None
        self._prompt_event.clear()
        filename = posixpath.basename(item.destination) if item.direction == "Upload" else os.path.basename(item.destination)
        self.overwrite_prompt_requested.emit(item.id, filename)
        self._prompt_event.wait()

        if self.cancel_event.is_set():
            return False

        from .dialogs import OverwritePromptDialog
        resp = self._prompt_response

        if resp == OverwritePromptDialog.CANCEL:
            item.status = "Cancelled"
            self.item_updated.emit(item)
            return False

        if resp == OverwritePromptDialog.SKIP:
            item.status = "Skipped"
            self.item_updated.emit(item)
            self.log_message.emit(f"Skipped (user): {item.destination}")
            return False

        if resp == OverwritePromptDialog.OVERWRITE_NEWER:
            # Switch policy for the rest of this batch
            self.overwrite_policy = "Overwrite Newer"
            return self._is_source_newer(item)

        # OVERWRITE_ONCE
        return True

    def _is_source_newer(self, item: TransferItem) -> bool:
        """Return True if the source file has a different size or newer mtime than the destination."""
        try:
            if item.direction == "Upload":
                local_size = os.path.getsize(item.source)
                remote_size = self.client.get_size(item.destination)
                if remote_size is not None and local_size != remote_size:
                    return True
                local_mtime = os.path.getmtime(item.source)
                remote_mtime = self.client.get_mtime(item.destination)
                if remote_mtime is None or local_mtime > remote_mtime:
                    return True
            else:
                remote_size = self.client.get_size(item.source)
                local_size = os.path.getsize(item.destination) if os.path.exists(item.destination) else None
                if remote_size is not None and local_size is not None and remote_size != local_size:
                    return True
                remote_mtime = self.client.get_mtime(item.source)
                local_mtime = os.path.getmtime(item.destination) if os.path.exists(item.destination) else 0.0
                if remote_mtime is None or remote_mtime > local_mtime:
                    return True
        except Exception:
            return True  # on error, default to transferring
        item.status = "Skipped"
        self.item_updated.emit(item)
        self.log_message.emit(f"Skipped (not newer): {item.destination}")
        return False

    def _expand_upload_dir(self, dir_item: TransferItem) -> List[TransferItem]:
        """Walk a local directory and return individual file TransferItems, ensuring remote dirs exist."""
        file_items: List[TransferItem] = []
        for root, dirs, files in os.walk(dir_item.source):
            rel = os.path.relpath(root, dir_item.source)
            remote_root = dir_item.destination if rel == "." else posixpath.join(dir_item.destination, rel.replace("\\", "/"))
            self._ensure_remote_dir(remote_root)
            for fname in files:
                local_f = os.path.join(root, fname)
                remote_f = posixpath.join(remote_root, fname)
                sz = os.path.getsize(local_f)
                child = TransferItem(
                    id=self._next_id(),
                    direction="Upload",
                    host=dir_item.host,
                    source=local_f,
                    destination=remote_f,
                    is_dir=False,
                    total_size=sz,
                )
                file_items.append(child)
        return file_items

    def _expand_download_dir(self, dir_item: TransferItem) -> List[TransferItem]:
        """Walk a remote directory and return individual file TransferItems, ensuring local dirs exist."""
        file_items: List[TransferItem] = []
        stack = [(dir_item.source, dir_item.destination)]
        while stack:
            if self.cancel_event.is_set():
                break
            r_dir, l_dir = stack.pop()
            os.makedirs(l_dir, exist_ok=True)
            try:
                entries = self.client.list_dir(r_dir)
            except Exception:
                continue
            for entry in entries:
                l_target = os.path.join(l_dir, entry.name)
                if entry.is_dir:
                    stack.append((entry.full_path, l_target))
                else:
                    child = TransferItem(
                        id=self._next_id(),
                        direction="Download",
                        host=dir_item.host,
                        source=entry.full_path,
                        destination=l_target,
                        is_dir=False,
                        total_size=entry.size,
                    )
                    file_items.append(child)
        return file_items

    def run(self) -> None:
        # First pass: expand directory items into individual file items
        expanded_items: List[TransferItem] = []
        for item in self.items:
            if self.cancel_event.is_set():
                item.status = "Cancelled"
                self.item_updated.emit(item)
                continue

            if item.is_dir:
                if item.children_queued:
                    if item.direction == "Upload":
                        self._ensure_remote_dir(item.destination)
                    else:
                        os.makedirs(item.destination, exist_ok=True)
                    item.status = "Completed"
                    self.item_updated.emit(item)
                    continue

                item.status = "Expanding"
                self.item_updated.emit(item)
                self.log_message.emit(f"Scanning directory: {item.source}")
                if item.direction == "Upload":
                    children = self._expand_upload_dir(item)
                else:
                    children = self._expand_download_dir(item)

                # Mark original directory item as completed (it was just a container)
                item.status = "Completed"
                item.total_size = sum(c.total_size for c in children)
                item.bytes_transferred = 0
                self.item_updated.emit(item)

                for child in children:
                    self.item_added.emit(child)
                expanded_items.extend(children)
            else:
                expanded_items.append(item)

        # Second pass: transfer each individual file
        for item in expanded_items:
            if self.cancel_event.is_set():
                item.status = "Cancelled"
                self.item_updated.emit(item)
                continue

            if not self._should_transfer(item):
                continue

            item.status = "Transferring"
            self.item_updated.emit(item)
            self.log_message.emit(f"{item.direction}: {item.source} -> {item.destination}")

            try:
                def _make_cb(it: TransferItem):
                    def _cb(b: int, t: int, rate: float) -> None:
                        it.bytes_transferred = b
                        it.total_size = t
                        it.rate_bps = rate
                        self.item_updated.emit(it)
                    return _cb

                if item.direction == "Upload":
                    self.client.upload_file(
                        item.source,
                        item.destination,
                        progress_cb=_make_cb(item),
                        cancel_event=self.cancel_event,
                    )
                else:
                    self.client.download_file(
                        item.source,
                        item.destination,
                        total_size=item.total_size,
                        progress_cb=_make_cb(item),
                        cancel_event=self.cancel_event,
                    )

                item.status = "Completed"
                item.rate_bps = 0.0
                self.item_updated.emit(item)
                self.log_message.emit(f"Completed {item.direction.lower()}: {item.destination}")
            except InterruptedError:
                item.status = "Cancelled"
                item.rate_bps = 0.0
                self.item_updated.emit(item)
                self.log_message.emit(f"Cancelled: {item.source}")
            except Exception as exc:
                item.status = "Failed"
                item.error = str(exc)
                item.rate_bps = 0.0
                self.item_updated.emit(item)
                self.log_message.emit(f"Failed ({item.source}): {exc}")

        self.all_finished.emit()
