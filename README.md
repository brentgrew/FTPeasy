<p align="center">
  <img src="assets/icon.png" alt="FTPeasy Logo" width="128" />
</p>

<h1 align="center">FTPeasy</h1>

<p align="center">
  A fast, lightweight dual-pane Windows desktop client for uploading and managing website files over <strong>SFTP</strong>, <strong>FTP</strong>, and <strong>FTPS</strong>.
</p>

---

## Overview

**FTPeasy** is designed for effortless web publishing. It pairs a classic side-by-side local/remote file browser with center transfer controls, drag-and-drop support, persistent per-site folder memory, dark mode (including a native Windows dark title bar), and a standalone Windows executable.

---

## Features

- **Dual-Pane File Browser**
  - **Left Pane (Local Files)**: Path history dropdown, folder browse picker, live filename filter, parent (`..`), new folder, rename, delete, Open in Explorer, and OS file icons.
  - **Right Pane (Remote Server)**: Path history dropdown, live filename filter, parent (`..`), new folder, rename, delete, refresh, and **CHMOD** octal permission editor (`755`, `644`, etc.).
  - **Middle Transfer Controls**: Dedicated **`Upload →`** and **`← Download`** buttons between the panes supporting multi-selection and recursive directory transfers.
- **Drag-and-Drop Transfers**
  - Drag files or folders from the **Local** pane to the **Remote** pane to upload.
  - Drag files or folders from the **Remote** pane to the **Local** pane to download.
  - Drag files or folders directly from **Windows Explorer** into the **Remote** pane to upload immediately.
- **Multi-Protocol Support**
  - **SFTP** (SSH via `paramiko`) — password and private key (`.pem` / `id_rsa`) authentication, custom ports (e.g., port `21098` for shared/cPanel hosts).
  - **FTP** & **FTPS** (FTP over explicit TLS) — includes TLS session reuse on data channels (`_ReusingFTP_TLS`) for Pure-FTPd / cPanel servers and configurable passive/active mode.
- **Quick Connect & Site Manager**
  - Top **Quick Connect** bar pre-populated with your last used site for one-click connections.
  - **Site Manager** to save, edit, and organize multiple server profiles with custom ports, keys, and default local/remote directories.
- **Per-Site Directory Memory & Session Safety**
  - Automatically remembers the **last local folder** and **last remote folder** viewed for each saved site and restores them on reconnect.
  - **Idle Auto-Disconnect**: Automatically disconnects from the server after **10 minutes** of inactivity (configurable in Settings, or set to `0` to disable) while staying active during file transfers.
- **Transfer Queue & Activity Log**
  - Live transfer table tracking `Host`, `Destination`, `Bytes`, `Size`, `Rate`, `Type`, `Status`, and `Source`, with **Cancel Active** and **Clear Finished** actions.
  - Timestamped **Activity Log** tab for connection diagnostics and transfer history.
- **Light & Dark Themes**
  - One-click **Dark Mode / Light Mode** toggle in the toolbar (also available in Settings).
  - Native Windows 10/11 dark title bar integration across the main window and all dialogs via `DwmSetWindowAttribute`.

---

## Getting Started

### Prerequisites

- **Windows 10 / 11** (64-bit)
- **Python 3.10+** (tested on Python 3.13) if running from source

### Run from Source

1. Clone the repository:
   ```powershell
   git clone https://github.com/brentgrew/FTPeasy.git
   cd FTPeasy
   ```
2. Create a virtual environment and install dependencies:
   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
3. Launch the application:
   ```powershell
   .venv\Scripts\python.exe main.py
   ```
   Or double-click `run.bat`.

---

## Building the Standalone `.exe`

FTPeasy includes a PyInstaller spec (`FTPeasy.spec`) and custom multi-resolution Windows icon (`assets/icon.ico`):

```powershell
.venv\Scripts\pip install pyinstaller
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name FTPeasy --icon="assets/icon.ico" --add-data "assets/icon.ico;assets" main.py
```

The compiled executable will be generated at `dist\FTPeasy.exe`.

---

## Configuration & Storage

Site profiles and application preferences are stored locally per user (not inside the repository):

- **Windows**: `%APPDATA%\FTPeasy\`
  - `profiles.json` — saved server profiles and per-site remembered folders
  - `settings.json` — theme, overwrite policy (`Overwrite` / `Skip`), hidden files toggle, passive mode default, connection timeout, and idle auto-disconnect minutes

> **Note:** On first launch, FTPeasy automatically migrates any existing configuration from `%APPDATA%\WebUploader\`.

---

## Project Structure

```text
FTPeasy/
├── main.py                  # Application entry point & Windows AppUserModelID setup
├── run.bat                  # Windows launcher script
├── requirements.txt         # Python dependencies (PySide6, paramiko)
├── FTPeasy.spec             # PyInstaller one-file Windows build configuration
├── assets/
│   ├── icon.png             # 512x512 app logo
│   └── icon.ico             # Multi-resolution Win32 icon (16x16–256x256)
└── ftpeasy/
    ├── __init__.py          # Package metadata
    ├── models.py            # SiteProfile, AppSettings, FileEntry, TransferItem, formatters
    ├── config.py            # JSON profile & settings persistence + legacy migration
    ├── clients.py           # SFTPClient, FTPClient, and TLS-reusing FTPS client
    ├── workers.py           # QThread workers for connect, list, remote actions, transfers
    ├── dialogs.py           # SiteManagerDialog and SettingsDialog
    ├── win_theme.py         # Icon loader & Windows DWM dark title bar integration
    └── main_window.py       # Dual-pane MainWindow, drag-and-drop, queue, idle timer
```

---

## Dependencies

- [PySide6](https://pypi.org/project/PySide6/) (`>=6.7.0`) — Qt6 desktop UI framework
- [Paramiko](https://pypi.org/project/paramiko/) (`>=3.4.0`) — Pure-Python SSHv2 / SFTP protocol implementation
- Standard library `ftplib` — FTP and explicit FTPS (`FTP_TLS`) support
