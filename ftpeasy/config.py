from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import List

from .models import AppSettings, SiteProfile


def get_config_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "FTPeasy"
        legacy = Path(appdata) / "WebUploader"
    else:
        base = Path.home() / ".ftpeasy"
        legacy = Path.home() / ".webuploader"

    if not base.exists() and legacy.exists():
        try:
            shutil.copytree(legacy, base)
        except Exception:
            base.mkdir(parents=True, exist_ok=True)
    else:
        base.mkdir(parents=True, exist_ok=True)
    return base


def _profiles_path() -> Path:
    return get_config_dir() / "profiles.json"


def _settings_path() -> Path:
    return get_config_dir() / "settings.json"


def load_profiles() -> List[SiteProfile]:
    path = _profiles_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [SiteProfile.from_dict(item) for item in data if isinstance(item, dict)]
    except Exception:
        return []


def save_profiles(profiles: List[SiteProfile], save_passwords: bool = True) -> None:
    path = _profiles_path()
    payload = []
    for p in profiles:
        d = p.to_dict()
        if not save_passwords:
            d["password"] = ""
        payload.append(d)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_settings() -> AppSettings:
    path = _settings_path()
    if not path.exists():
        return AppSettings(default_local_dir=str(Path.home()))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        settings = AppSettings.from_dict(data)
        if not settings.default_local_dir:
            settings.default_local_dir = str(Path.home())
        return settings
    except Exception:
        return AppSettings(default_local_dir=str(Path.home()))


def save_settings(settings: AppSettings) -> None:
    path = _settings_path()
    path.write_text(json.dumps(settings.to_dict(), indent=2), encoding="utf-8")
