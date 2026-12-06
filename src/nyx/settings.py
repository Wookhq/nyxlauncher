# settings manager
from __future__ import annotations

import json
import os
import sys
import time

APP_NAME = "nyxlauncher"
SCHEMA_VERSION = 1

DEFAULTS = {
    "schema_version": SCHEMA_VERSION,
    "logged_in": False,
    "username": "",
    "version": "",
    "minecraft_directory": "",
    "loader": "none",
    "loader_version": "",
    "memory_mb": 0,
    "java_path": "",
    "jvm_args": "",
    "modmenu": True,
    "skin_provider": "sklauncher",
    "sklauncher_agent_path": "",
    "sklauncher_agent_version_url": "",
    "managed_mods": [],
    "managed_resourcepacks": [],
    "managed_shaders": [],
    "installations": [],
    "grid_mode": False,
    "sidebar_width": 0,
    "grid_sidebar_width": 0,
    "accent": "",
}

MARKERS = ("versions", "saves", "assets", "options.txt", "resourcepacks")


_REMOVED_KEYS = (
    "skinloader", "csl_config", "csl", "sklauncher_skin_url",
    "sklauncher_cape_url", "sklauncher_slim",
)


def _migrate(data: dict) -> dict:

    version = data.get("schema_version")
    try:
        version = int(version)
    except (TypeError, ValueError):
        version = 0

    for key in _REMOVED_KEYS:
        data.pop(key, None)
    data["schema_version"] = SCHEMA_VERSION
    return data


def candidate_minecraft_directories() -> list[str]:
    candidates: list[str] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(os.path.join(appdata, ".minecraft"))
    else:
        candidates.append(os.path.expanduser("~/.minecraft"))
        candidates.append(os.path.expanduser(
            os.path.join("~", "Library", "Application Support", "minecraft")))
    return candidates


def detect_minecraft_directory(candidates: list[str] | None = None) -> str | None:
    if candidates is None:
        candidates = candidate_minecraft_directories()
    for candidate in candidates:
        try:
            if not os.path.isdir(candidate):
                continue
            if any(os.path.exists(os.path.join(candidate, marker))
                   for marker in MARKERS):
                return candidate
        except OSError:
            continue
    return None


def data_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP_NAME)
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser(os.path.join("~", ".local", "share"))
    return os.path.join(base, APP_NAME)


def _settings_path() -> str:
    return os.path.join(data_dir(), "settings.json")


def log_path() -> str:
    return os.path.join(data_dir(), "launcher.log")


def _load_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        return None
    return None


_last_load_recovered = False


def load() -> dict:
    global _last_load_recovered
    _last_load_recovered = False
    path = _settings_path()
    data = _load_json(path)
    if data is None:
        bak = _load_json(path + ".bak")
        if bak is not None:
            data = bak
            _last_load_recovered = True
        else:
            data = {}
    data = _migrate(data)
    settings = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in data:
            settings[key] = data[key]
    return settings


def last_load_recovered() -> bool:
    return _last_load_recovered


def save(settings: dict) -> None:
    os.makedirs(data_dir(), exist_ok=True)
    settings["schema_version"] = SCHEMA_VERSION
    path = _settings_path()
    tmp = path + ".tmp"
    bak = path + ".bak"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    if os.path.isfile(path):
        try:
            os.replace(path, bak)
        except OSError:
            pass
    os.replace(tmp, path)


def export_settings(dest_path: str) -> None:

    settings = load()
    with open(dest_path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)


def import_settings(src_path: str) -> dict:

    data = _load_json(src_path)
    if data is None:
        raise ValueError("not a valid settings file")
    data = _migrate(data)
    settings = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in data:
            settings[key] = data[key]
    save(settings)
    return settings


def reset_settings() -> dict:

    path = _settings_path()
    if os.path.isfile(path):
        try:
            os.replace(path, path + ".reset.bak")
        except OSError:
            pass
    settings = dict(DEFAULTS)
    save(settings)
    return settings


def minecraft_directory(settings: dict) -> str:
    custom = (settings.get("minecraft_directory") or "").strip()
    if custom:
        path = os.path.expanduser(custom)
    else:
        path = os.path.join(data_dir(), "game")
    os.makedirs(path, exist_ok=True)
    return path
