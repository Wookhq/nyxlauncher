# theme colors
from __future__ import annotations

import json
from pathlib import Path

from .settings import data_dir

ACCENT = "#FFB26B"
DEFAULT_ACCENT = "#FFB26B"

DEFAULTS = {
    "bg": "#1e1e1e",
    "bg_sidebar": "#161616",
    "fg": "#e0e0e0",
}
THEME_FILE = Path(data_dir()) / "theme.json"


def _load() -> dict:
    try:
        data = json.loads(THEME_FILE.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    return {key: data.get(key, DEFAULTS[key]) for key in DEFAULTS}


_colors = _load()

BG = _colors["bg"]
BG_SIDEBAR = _colors["bg_sidebar"]
FG = _colors["fg"]

BG_ACTIVE = "#2a2a2a"
FG_DIM = "#888888"
ERROR = "#e06c75"
BUTTON_FG = "#0a0a0a"
BODY_FONT = ("TkDefaultFont", 13)


def darken(hex_color: str, amount: float = 0.18) -> str:
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (0, 2, 4))
    r = max(0, int(r * (1 - amount)))
    g = max(0, int(g * (1 - amount)))
    b = max(0, int(b * (1 - amount)))
    return f"#{r:02x}{g:02x}{b:02x}"


def is_hex_color(value: str) -> bool:
    value = value.strip()
    if not value.startswith("#"):
        return False
    digits = value[1:]
    return len(digits) in (3, 6) and all(
        character in "0123456789abcdefABCDEF" for character in digits)


def set_accent(color: str) -> bool:
    global ACCENT
    color = color.strip()
    if not is_hex_color(color):
        return False
    if len(color) == 4:
        color = "#" + "".join(character * 2 for character in color[1:])
    ACCENT = color
    return True


def reset_accent() -> str:
    global ACCENT
    ACCENT = DEFAULT_ACCENT
    return ACCENT
