from __future__ import annotations

import os
import posixpath
import threading
from typing import Callable, List

from PySide6.QtCore import QObject, QThread, Signal

from .clients import RemoteClient, create_client
from .models import FileEntry, SiteProfile, TransferItem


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
    item_updated = Signal(object)  # TransferItem
    log_message = Signal(str)
    all_finished = Signal()

    def __init__(
        self,
        client: RemoteClient,
        items: List[TransferItem],
        overwrite_policy: str = "Overwrite",
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.client = client
        self.items = items
        self.overwrite_policy = overwrite_policy
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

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

    def _upload_dir(self, item: TransferItem) -> None:
        # Compute total size of directory
        file_pairs = []
        total_bytes = 0
        for root, dirs, files in os.walk(item.source):
            rel = os.path.relpath(root, item.source)
            remote_root = item.destination if rel == "." else posixpath.join(item.destination, rel.replace("\\", "/"))
            self._ensure_remote_dir(remote_root)
            for fname in files:
                local_f = os.path.join(root, fname)
                remote_f = posixpath.join(remote_root, fname)
                sz = os.path.getsize(local_f)
                total_bytes += sz
                file_pairs.append((local_f, remote_f, sz))

        item.total_size = total_bytes
        done_before = 0
        for local_f, remote_f, sz in file_pairs:
            if self.cancel_event.is_set():
                raise InterruptedError("Cancelled")
            if self.overwrite_policy == "Skip" and self.client.exists(remote_f):
                done_before += sz
                item.bytes_transferred = done_before
                self.item_updated.emit(item)
                continue

            def _cb(b: int, _t: int, rate: float, base=done_before) -> None:
                item.bytes_transferred = base + b
                item.rate_bps = rate
                self.item_updated.emit(item)

            self.client.upload_file(local_f, remote_f, progress_cb=_cb, cancel_event=self.cancel_event)
            done_before += sz

    def _download_dir(self, item: TransferItem) -> None:
        os.makedirs(item.destination, exist_ok=True)
        # Walk remote directory recursively
        stack = [(item.source, item.destination)]
        files_to_get = []
        total_bytes = 0
        while stack:
            if self.cancel_event.is_set():
                raise InterruptedError("Cancelled")
            r_dir, l_dir = stack.pop()
            os.makedirs(l_dir, exist_ok=True)
            for entry in self.client.list_dir(r_dir):
                l_target = os.path.join(l_dir, entry.name)
                if entry.is_dir:
                    stack.append((entry.full_path, l_target))
                else:
                    total_bytes += entry.size
                    files_to_get.append((entry.full_path, l_target, entry.size))

        item.total_size = total_bytes
        done_before = 0
        for r_file, l_file, sz in files_to_get:
            if self.cancel_event.is_set():
                raise InterruptedError("Cancelled")
            if self.overwrite_policy == "Skip" and os.path.exists(l_file):
                done_before += sz
                item.bytes_transferred = done_before
                self.item_updated.emit(item)
                continue

            def _cb(b: int, _t: int, rate: float, base=done_before) -> None:
                item.bytes_transferred = base + b
                item.rate_bps = rate
                self.item_updated.emit(item)

            self.client.download_file(r_file, l_file, total_size=sz, progress_cb=_cb, cancel_event=self.cancel_event)
            done_before += sz

    def run(self) -> None:
        for item in self.items:
            if self.cancel_event.is_set():
                item.status = "Cancelled"
                self.item_updated.emit(item)
                continue

            item.status = "Transferring"
            self.item_updated.emit(item)
            self.log_message.emit(f"{item.direction}: {item.source} -> {item.destination}")

            try:
                if item.direction == "Upload":
                    if item.is_dir:
                        if item.children_queued:
                            self._ensure_remote_dir(item.destination)
                        else:
                            self._upload_dir(item)
                    else:
                        if self.overwrite_policy == "Skip" and self.client.exists(item.destination):
                            item.status = "Skipped"
                            self.item_updated.emit(item)
                            self.log_message.emit(f"Skipped (exists): {item.destination}")
                            continue

                        def _cb(b: int, t: int, rate: float) -> None:
                            item.bytes_transferred = b
                            item.total_size = t
                            item.rate_bps = rate
                            self.item_updated.emit(item)

                        self.client.upload_file(
                            item.source,
                            item.destination,
                            progress_cb=_cb,
                            cancel_event=self.cancel_event,
                        )
                else:
                    if item.is_dir:
                        self._download_dir(item)
                    else:
                        if self.overwrite_policy == "Skip" and os.path.exists(item.destination):
                            item.status = "Skipped"
                            self.item_updated.emit(item)
                            self.log_message.emit(f"Skipped (exists): {item.destination}")
                            continue

                        def _cb(b: int, t: int, rate: float) -> None:
                            item.bytes_transferred = b
                            item.total_size = t
                            item.rate_bps = rate
                            self.item_updated.emit(item)

                        self.client.download_file(
                            item.source,
                            item.destination,
                            total_size=item.total_size,
                            progress_cb=_cb,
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
