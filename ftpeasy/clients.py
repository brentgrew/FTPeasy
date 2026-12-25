from __future__ import annotations

import ftplib
import os
import posixpath
import re
import stat
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Callable, List, Optional

import paramiko

from .models import FileEntry, SiteProfile

ProgressCallback = Callable[[int, int, float], None]  # (bytes_done, total_bytes, rate_bps)


def _format_mode_permissions(mode: int) -> str:
    return stat.filemode(mode)


def _parse_ftp_list_line(line: str, parent_dir: str) -> Optional[FileEntry]:
    """Parse standard Unix-style FTP LIST output."""
    parts = line.split(None, 8)
    if len(parts) < 9:
        return None
    perms = parts[0]
    if len(perms) < 10 or perms[0] not in ("-", "d", "l"):
        return None
    name = parts[8].strip()
    if perms[0] == "l" and " -> " in name:
        name = name.split(" -> ", 1)[0]
    if name in (".", ".."):
        return None
    is_dir = perms[0] == "d"
    try:
        size = int(parts[4])
    except ValueError:
        size = 0

    date_str = f"{parts[5]} {parts[6]} {parts[7]}"
    modified: Optional[datetime] = None
    now = datetime.now()
    for fmt in ("%b %d %H:%M", "%b %d %Y"):
        try:
            dt = datetime.strptime(date_str, fmt)
            if fmt == "%b %d %H:%M":
                dt = dt.replace(year=now.year)
                if dt > now:
                    dt = dt.replace(year=now.year - 1)
            modified = dt
            break
        except ValueError:
            continue

    full_path = posixpath.join(parent_dir, name)
    return FileEntry(
        name=name,
        full_path=full_path,
        is_dir=is_dir,
        size=size,
        modified=modified,
        permissions=perms,
    )


class RemoteClient(ABC):
    def __init__(self, profile: SiteProfile, timeout: int = 15):
        self.profile = profile
        self.timeout = timeout
        self._lock = threading.RLock()
        self.connected = False

    @abstractmethod
    def connect(self) -> str:
        """Connect and return the initial working directory."""

    @abstractmethod
    def disconnect(self) -> None:
        pass

    @abstractmethod
    def pwd(self) -> str:
        pass

    @abstractmethod
    def list_dir(self, path: str) -> List[FileEntry]:
        pass

    @abstractmethod
    def exists(self, remote_path: str) -> bool:
        pass

    def get_mtime(self, remote_path: str) -> Optional[float]:
        return None

    def get_size(self, remote_path: str) -> Optional[int]:
        return None

    def keepalive(self) -> None:
        pass

    @abstractmethod
    def mkdir(self, remote_path: str) -> None:
        pass

    @abstractmethod
    def delete(self, remote_path: str, is_dir: bool) -> None:
        pass

    @abstractmethod
    def rename(self, old_path: str, new_path: str) -> None:
        pass

    @abstractmethod
    def chmod(self, remote_path: str, mode_octal: int) -> None:
        pass

    @abstractmethod
    def upload_file(
        self,
        local_path: str,
        remote_path: str,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        pass

    @abstractmethod
    def download_file(
        self,
        remote_path: str,
        local_path: str,
        total_size: int = 0,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        pass


class _ReusingFTP_TLS(ftplib.FTP_TLS):
    """FTP_TLS subclass that reuses the control channel SSL session on data transfers."""

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=self.sock.session,
            )
        return conn, size


class FTPClient(RemoteClient):
    def __init__(self, profile: SiteProfile, timeout: int = 15):
        super().__init__(profile, timeout)
        self._ftp: Optional[ftplib.FTP] = None

    def connect(self) -> str:
        with self._lock:
            use_tls = self.profile.protocol.upper() == "FTPS"
            ftp: ftplib.FTP = _ReusingFTP_TLS(timeout=self.timeout) if use_tls else ftplib.FTP(timeout=self.timeout)
            ftp.connect(self.profile.host, self.profile.port or 21, timeout=self.timeout)
            ftp.login(self.profile.username or "anonymous", self.profile.password or "")
            if use_tls and isinstance(ftp, ftplib.FTP_TLS):
                ftp.prot_p()
            ftp.set_pasv(self.profile.passive_mode)
            self._ftp = ftp
            self.connected = True
            for candidate in (self.profile.last_remote_dir, self.profile.default_remote_dir):
                target = (candidate or "").strip()
                if target:
                    try:
                        ftp.cwd(target)
                        break
                    except Exception:
                        continue
            return ftp.pwd()

    def disconnect(self) -> None:
        with self._lock:
            self.connected = False
            if self._ftp is not None:
                try:
                    self._ftp.quit()
                except Exception:
                    try:
                        self._ftp.close()
                    except Exception:
                        pass
                self._ftp = None

    def _require(self) -> ftplib.FTP:
        if not self.connected or self._ftp is None:
            raise ConnectionError("Not connected to FTP server.")
        return self._ftp

    def pwd(self) -> str:
        with self._lock:
            return self._require().pwd()

    def list_dir(self, path: str) -> List[FileEntry]:
        with self._lock:
            ftp = self._require()
            target = path or "/"
            ftp.cwd(target)
            actual_dir = ftp.pwd()
            entries: List[FileEntry] = []

            # Prefer MLSD if server supports it
            try:
                for name, facts in ftp.mlsd():
                    if name in (".", ".."):
                        continue
                    ftype = facts.get("type", "").lower()
                    if ftype in ("cdir", "pdir"):
                        continue
                    is_dir = ftype == "dir"
                    size = int(facts.get("size", 0)) if not is_dir and facts.get("size") else 0
                    modified: Optional[datetime] = None
                    modify_str = facts.get("modify", "")
                    if modify_str and len(modify_str) >= 14:
                        try:
                            modified = datetime.strptime(modify_str[:14], "%Y%m%d%H%M%S")
                        except ValueError:
                            modified = None
                    perms = facts.get("unix.mode", facts.get("perm", ""))
                    entries.append(
                        FileEntry(
                            name=name,
                            full_path=posixpath.join(actual_dir, name),
                            is_dir=is_dir,
                            size=size,
                            modified=modified,
                            permissions=perms,
                        )
                    )
                return entries
            except Exception:
                pass

            # Fallback to LIST
            lines: List[str] = []
            ftp.retrlines("LIST", lines.append)
            for line in lines:
                parsed = _parse_ftp_list_line(line, actual_dir)
                if parsed is not None:
                    entries.append(parsed)
            return entries

    def exists(self, remote_path: str) -> bool:
        with self._lock:
            ftp = self._require()
            parent = posixpath.dirname(remote_path) or "/"
            name = posixpath.basename(remote_path)
            try:
                entries = self.list_dir(parent)
                return any(e.name == name for e in entries)
            except Exception:
                return False

    def get_mtime(self, remote_path: str) -> Optional[float]:
        with self._lock:
            parent = posixpath.dirname(remote_path) or "/"
            name = posixpath.basename(remote_path)
            try:
                entries = self.list_dir(parent)
                for e in entries:
                    if e.name == name and e.modified is not None:
                        return e.modified.timestamp()
            except Exception:
                pass
            return None

    def get_size(self, remote_path: str) -> Optional[int]:
        with self._lock:
            try:
                sz = self._require().size(remote_path)
                return int(sz) if sz is not None else None
            except Exception:
                return None

    def keepalive(self) -> None:
        with self._lock:
            if self.connected and self._ftp is not None:
                self._ftp.voidcmd("NOOP")

    def get_size(self, remote_path: str) -> Optional[int]:
        with self._lock:
            try:
                st = self._require().stat(remote_path)
                return int(st.st_size) if st.st_size is not None else None
            except Exception:
                return None

    def keepalive(self) -> None:
        with self._lock:
            if self.connected and self._sftp is not None:
                self._sftp.stat(".")

    def mkdir(self, remote_path: str) -> None:
        with self._lock:
            ftp = self._require()
            ftp.mkd(remote_path)

    def delete(self, remote_path: str, is_dir: bool) -> None:
        with self._lock:
            ftp = self._require()
            if not is_dir:
                ftp.delete(remote_path)
                return
            # Recursively delete directory contents
            for entry in self.list_dir(remote_path):
                self.delete(entry.full_path, entry.is_dir)
            ftp.rmd(remote_path)

    def rename(self, old_path: str, new_path: str) -> None:
        with self._lock:
            self._require().rename(old_path, new_path)

    def chmod(self, remote_path: str, mode_octal: int) -> None:
        with self._lock:
            ftp = self._require()
            mode_str = f"{mode_octal:o}"
            ftp.sendcmd(f"SITE CHMOD {mode_str} {remote_path}")

    def upload_file(
        self,
        local_path: str,
        remote_path: str,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        with self._lock:
            ftp = self._require()
            total_size = os.path.getsize(local_path)
            bytes_sent = 0
            start_time = time.monotonic()

            def _on_chunk(chunk: bytes) -> None:
                nonlocal bytes_sent
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("Transfer cancelled by user.")
                bytes_sent += len(chunk)
                if progress_cb:
                    elapsed = max(time.monotonic() - start_time, 0.001)
                    progress_cb(bytes_sent, total_size, bytes_sent / elapsed)

            with open(local_path, "rb") as f:
                ftp.storbinary(f"STOR {remote_path}", f, blocksize=32768, callback=_on_chunk)

            if progress_cb:
                elapsed = max(time.monotonic() - start_time, 0.001)
                progress_cb(total_size, total_size, total_size / elapsed)

    def download_file(
        self,
        remote_path: str,
        local_path: str,
        total_size: int = 0,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        with self._lock:
            ftp = self._require()
            if total_size <= 0:
                try:
                    sz = ftp.size(remote_path)
                    if sz is not None:
                        total_size = sz
                except Exception:
                    total_size = 0

            os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
            bytes_recv = 0
            start_time = time.monotonic()

            with open(local_path, "wb") as f:
                def _write_chunk(chunk: bytes) -> None:
                    nonlocal bytes_recv
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Transfer cancelled by user.")
                    f.write(chunk)
                    bytes_recv += len(chunk)
                    if progress_cb:
                        elapsed = max(time.monotonic() - start_time, 0.001)
                        progress_cb(bytes_recv, max(total_size, bytes_recv), bytes_recv / elapsed)

                ftp.retrbinary(f"RETR {remote_path}", _write_chunk, blocksize=32768)

            if progress_cb:
                elapsed = max(time.monotonic() - start_time, 0.001)
                progress_cb(bytes_recv, max(total_size, bytes_recv), bytes_recv / elapsed)


class SFTPClient(RemoteClient):
    def __init__(self, profile: SiteProfile, timeout: int = 15):
        super().__init__(profile, timeout)
        self._ssh: Optional[paramiko.SSHClient] = None
        self._sftp: Optional[paramiko.SFTPClient] = None

    def connect(self) -> str:
        with self._lock:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            connect_kwargs: dict = {
                "hostname": self.profile.host,
                "port": self.profile.port or 22,
                "username": self.profile.username or None,
                "timeout": self.timeout,
                "banner_timeout": self.timeout,
                "auth_timeout": self.timeout,
            }
            if self.profile.key_path:
                connect_kwargs["key_filename"] = self.profile.key_path
            if self.profile.password:
                connect_kwargs["password"] = self.profile.password

            try:
                ssh.connect(**connect_kwargs)
            except TimeoutError as exc:
                if (self.profile.port or 22) == 22:
                    raise TimeoutError(
                        "Connection timed out on port 22.\n"
                        "Tip: Many shared web hosts (e.g. Namecheap / cPanel) use port 21098 for SFTP, "
                        "or FTPS/FTP on port 21."
                    ) from exc
                raise
            sftp = ssh.open_sftp()
            transport = ssh.get_transport()
            if transport is not None:
                transport.set_keepalive(30)
            self._ssh = ssh
            self._sftp = sftp
            self.connected = True

            # Resolve initial login home directory (e.g. /home/username)
            try:
                sftp.chdir(".")
            except Exception:
                pass
            home_dir = sftp.getcwd() or "/"

            for candidate in (self.profile.last_remote_dir, self.profile.default_remote_dir):
                remote_target = (candidate or "").strip()
                if remote_target and remote_target != ".":
                    try:
                        sftp.chdir(remote_target)
                        break
                    except Exception:
                        try:
                            sftp.chdir(home_dir)
                        except Exception:
                            pass
            return sftp.getcwd() or home_dir

    def disconnect(self) -> None:
        with self._lock:
            self.connected = False
            if self._sftp is not None:
                try:
                    self._sftp.close()
                except Exception:
                    pass
                self._sftp = None
            if self._ssh is not None:
                try:
                    self._ssh.close()
                except Exception:
                    pass
                self._ssh = None

    def _require(self) -> paramiko.SFTPClient:
        if not self.connected or self._sftp is None:
            raise ConnectionError("Not connected to SFTP server.")
        return self._sftp

    def pwd(self) -> str:
        with self._lock:
            return self._require().getcwd() or "/"

    def list_dir(self, path: str) -> List[FileEntry]:
        with self._lock:
            sftp = self._require()
            target = path or "/"
            sftp.chdir(target)
            actual_dir = sftp.getcwd() or target
            entries: List[FileEntry] = []
            for attr in sftp.listdir_attr(actual_dir):
                name = attr.filename
                if name in (".", ".."):
                    continue
                mode = attr.st_mode or 0
                is_dir = stat.S_ISDIR(mode)
                modified = datetime.fromtimestamp(attr.st_mtime) if attr.st_mtime else None
                perms = _format_mode_permissions(mode) if mode else ""
                entries.append(
                    FileEntry(
                        name=name,
                        full_path=posixpath.join(actual_dir, name),
                        is_dir=is_dir,
                        size=attr.st_size or 0,
                        modified=modified,
                        permissions=perms,
                    )
                )
            return entries

    def exists(self, remote_path: str) -> bool:
        with self._lock:
            try:
                self._require().stat(remote_path)
                return True
            except FileNotFoundError:
                return False
            except Exception:
                return False

    def get_mtime(self, remote_path: str) -> Optional[float]:
        with self._lock:
            try:
                st = self._require().stat(remote_path)
                return float(st.st_mtime) if st.st_mtime is not None else None
            except Exception:
                return None

    def get_size(self, remote_path: str) -> Optional[int]:
        with self._lock:
            try:
                st = self._require().stat(remote_path)
                return int(st.st_size) if st.st_size is not None else None
            except Exception:
                return None

    def keepalive(self) -> None:
        with self._lock:
            if self.connected and self._sftp is not None:
                self._sftp.stat(".")

    def mkdir(self, remote_path: str) -> None:
        with self._lock:
            self._require().mkdir(remote_path)

    def delete(self, remote_path: str, is_dir: bool) -> None:
        with self._lock:
            sftp = self._require()
            if not is_dir:
                sftp.remove(remote_path)
                return
            for entry in self.list_dir(remote_path):
                self.delete(entry.full_path, entry.is_dir)
            sftp.rmdir(remote_path)

    def rename(self, old_path: str, new_path: str) -> None:
        with self._lock:
            self._require().rename(old_path, new_path)

    def chmod(self, remote_path: str, mode_octal: int) -> None:
        with self._lock:
            self._require().chmod(remote_path, mode_octal)

    def upload_file(
        self,
        local_path: str,
        remote_path: str,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        with self._lock:
            sftp = self._require()
            total_size = os.path.getsize(local_path)
            start_time = time.monotonic()

            def _cb(bytes_sent: int, total: int) -> None:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("Transfer cancelled by user.")
                if progress_cb:
                    elapsed = max(time.monotonic() - start_time, 0.001)
                    progress_cb(bytes_sent, total, bytes_sent / elapsed)

            sftp.put(local_path, remote_path, callback=_cb)
            if progress_cb:
                elapsed = max(time.monotonic() - start_time, 0.001)
                progress_cb(total_size, total_size, total_size / elapsed)

    def download_file(
        self,
        remote_path: str,
        local_path: str,
        total_size: int = 0,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        with self._lock:
            sftp = self._require()
            os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
            start_time = time.monotonic()

            def _cb(bytes_recv: int, total: int) -> None:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("Transfer cancelled by user.")
                if progress_cb:
                    elapsed = max(time.monotonic() - start_time, 0.001)
                    progress_cb(bytes_recv, total or total_size, bytes_recv / elapsed)

            sftp.get(remote_path, local_path, callback=_cb)
            if progress_cb:
                final_size = os.path.getsize(local_path) if os.path.exists(local_path) else total_size
                elapsed = max(time.monotonic() - start_time, 0.001)
                progress_cb(final_size, final_size, final_size / elapsed)


def create_client(profile: SiteProfile, timeout: int = 15) -> RemoteClient:
    proto = profile.protocol.upper()
    if proto == "SFTP":
        return SFTPClient(profile, timeout=timeout)
    elif proto in ("FTP", "FTPS"):
        return FTPClient(profile, timeout=timeout)
    raise ValueError(f"Unsupported protocol: {profile.protocol}")
