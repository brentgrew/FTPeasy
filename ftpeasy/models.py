from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional


@dataclass
class SiteProfile:
    name: str
    protocol: str = "SFTP"  # "FTP", "FTPS", "SFTP"
    host: str = ""
    port: int = 22
    username: str = ""
    password: str = ""
    key_path: str = ""
    default_local_dir: str = ""
    default_remote_dir: str = ""
    last_local_dir: str = ""
    last_remote_dir: str = ""
    passive_mode: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SiteProfile":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class AppSettings:
    default_local_dir: str = ""
    last_local_dir: str = ""
    overwrite_policy: str = "Overwrite"  # "Overwrite", "Skip"
    show_hidden_files: bool = False
    passive_mode_default: bool = True
    save_passwords: bool = True
    sync_directories: bool = False
    timeout_seconds: int = 15
    idle_disconnect_minutes: int = 3
    last_site_name: str = ""
    theme: str = "Light"  # "Light" or "Dark"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "AppSettings":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class FileEntry:
    name: str
    full_path: str
    is_dir: bool
    size: int = 0
    modified: Optional[datetime] = None
    permissions: str = ""


@dataclass
class TransferItem:
    id: int
    direction: str  # "Upload" or "Download"
    host: str
    source: str
    destination: str
    is_dir: bool = False
    children_queued: bool = False
    bytes_transferred: int = 0
    total_size: int = 0
    rate_bps: float = 0.0
    status: str = "Queued"  # "Queued", "Transferring", "Completed", "Skipped", "Failed", "Cancelled"
    error: str = ""


def format_size(num_bytes: int, is_dir: bool = False) -> str:
    if is_dir:
        return ""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024
    if kb < 1024:
        return f"{kb:.1f} KB" if kb < 10 else f"{int(round(kb))} KB"
    mb = kb / 1024
    if mb < 1024:
        return f"{mb:.1f} MB"
    gb = mb / 1024
    return f"{gb:.2f} GB"


def format_rate(rate_bps: float) -> str:
    if rate_bps <= 0:
        return ""
    if rate_bps < 1024:
        return f"{int(rate_bps)} B/s"
    kb = rate_bps / 1024
    if kb < 1024:
        return f"{kb:.1f} KB/s"
    mb = kb / 1024
    return f"{mb:.2f} MB/s"


def format_date(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return dt.strftime("%m/%d/%y %H:%M")
