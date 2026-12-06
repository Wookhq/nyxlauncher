# the tkinter gui which is big
# probably will split this
from __future__ import annotations

import json
import os

import re
import shlex
import subprocess
import sys
import threading
import time
import tkinter as tk
import uuid
from tkinter import filedialog, ttk

import requests

import minecraft_launcher_lib as mclib

from . import __version__, core, settings, theme

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
MAX_LOG_LINES = 3000
LAUNCHER_LOG_MAX_BYTES = 1_000_000

ICON_DIR = os.path.join(os.path.dirname(__file__), "installation-icons")
ICON_NAMES = [str(number) for number in range(1, 13)]
DEFAULT_ICON = "9"
LATEST_ICONS = {"release": "1", "snapshot": "4"}
ROW_ICON_SIZE = 26
FORM_ICON_SIZE = 60
PICK_ICON_SIZE = 56
TILE_ICON = 96
TILE_WIDTH = 150
TILE_HEIGHT = 184
SIDEBAR_WIDTH = 276
SB_TILE_ICON = 76
SB_TILE_WIDTH = 140
SB_TILE_HEIGHT = 150
SIDEBAR_SASH_WIDTH = 6
SIDEBAR_MIN_WIDTH = 132
SIDEBAR_MIN_CONTENT = 320
LOGO_STACK_WIDTH = 270
LOGO_TEXT_SCALE_MAX = 205
_icon_cache: dict[tuple[str, int], object] = {}


LOG_LEVELS = ("info", "debug", "warning", "error")
TABS = (("console", "console"), ("mods", "modrinth"))
TAB_LABELS = tuple(key for key, _ in TABS)
TAB_TEXT = dict(TABS)
TAB_PADY = 6
MOD_ICON_SIZE = 40
PICKER_LABELS = (("mod", "mods"), ("resourcepack", "resource packs"),
                 ("shader", "shaders"))
PICKER_KINDS = tuple(kind for kind, _ in PICKER_LABELS)
RESOURCE_ONLY_KINDS = ("resourcepack",)


def log_stamp(level: str) -> str:
    return f"[{time.strftime('%H:%M:%S')} {level}]"


_ICON_LOCK = threading.Lock()


def log_level_of(stamped: str) -> str:
    if stamped.startswith("["):
        head = stamped[1:].split("]", 1)[0].split()
        if len(head) == 2 and head[1] in LOG_LEVELS:
            return head[1]
    return "info"


def load_icon(name: str, size: int):
    key = (str(name), int(size))
    cached = _icon_cache.get(key)
    if cached is not None:
        return cached
    path = os.path.join(ICON_DIR, f"{os.path.basename(str(name))}.png")
    if not os.path.exists(path):
        return None
    try:
        from PIL import Image, ImageTk
        with Image.open(path) as source:
            image = source.convert("RGBA")
        image.thumbnail((size, size), Image.LANCZOS)
        photo = ImageTk.PhotoImage(image)
    except Exception:
        try:
            photo = tk.PhotoImage(file=path)
        except tk.TclError:
            return None
    _icon_cache[key] = photo
    return photo


def make_button(parent, text, command=None, bg=None, fg=theme.BUTTON_FG,
                font=theme.BODY_FONT, padx=20, pady=10):
    if bg is None:
        bg = theme.ACCENT
    pressed_bg = theme.darken(bg)
    btn = tk.Label(parent, text=text, bg=bg, fg=fg, font=font,
                   padx=padx, pady=pady, cursor="hand2")

    def on_press(_event):
        btn.configure(bg=pressed_bg)

    def on_release(_event):
        btn.configure(bg=bg)
        if command:
            command()

    btn.bind("<ButtonPress-1>", on_press)
    btn.bind("<ButtonRelease-1>", on_release)
    return btn

def _plain_image(path: str):
    try:
        return tk.PhotoImage(file=path)
    except tk.TclError:
        return None

def _tinted_image(path: str, color: str):
    try:
        from PIL import Image, ImageTk
    except ImportError:
        try:
            return tk.PhotoImage(file=path)
        except tk.TclError:
            return None
    try:
        with Image.open(path) as source:
            img = source.convert("RGBA")
        tint = (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16))
        pixels = list(img.getdata())
        levels = [(0.299 * r + 0.587 * g + 0.114 * b)
                  for r, g, b, a in pixels if a > 0]
        base = sum(levels) / len(levels) if levels else 1.0
        out = []
        for r, g, b, a in pixels:
            if a <= 0:
                out.append((0, 0, 0, 0))
                continue
            level = (0.299 * r + 0.587 * g + 0.114 * b) / (base or 1.0)
            out.append((min(255, int(tint[0] * level)),
                        min(255, int(tint[1] * level)),
                        min(255, int(tint[2] * level)), a))
        img.putdata(out)
        return ImageTk.PhotoImage(img)
    except Exception:
        try:
            return tk.PhotoImage(file=path)
        except tk.TclError:
            return None

def _cover_image(path: str, width: int, height: int):
    try:
        from PIL import Image, ImageTk
    except ImportError:
        try:
            return tk.PhotoImage(file=path)
        except tk.TclError:
            return None
    with Image.open(path) as source:
        img = source.convert("RGB")
    scale = max(width / img.width, height / img.height)
    img = img.resize((max(int(img.width * scale), 1),
                      max(int(img.height * scale), 1)), Image.LANCZOS)
    left = max((img.width - width) // 2, 0)
    top = max((img.height - height) // 2, 0)
    img = img.crop((left, top, left + width, top + height))
    return ImageTk.PhotoImage(img)


def fetch_loader_versions(loader: str, version: str) -> tuple[list[str], str]:
    try:
        return core.loader_versions(loader, version), ""
    except Exception as exc:
        return [], str(exc)


def normalize_loader_support(support: dict, known: set) -> dict:
    fixed: dict = {}
    for loader, versions in support.items():
        if not versions:
            fixed[loader] = versions
            continue
        if not known:
            fixed[loader] = versions
            continue
        corrected = []
        for version in versions:
            if version in known:
                pass
            elif version.startswith("1.") and version[2:] in known:
                version = version[2:]
            elif f"1.{version}" in known:
                version = f"1.{version}"
            else:
                continue
            corrected.append(version)
        fixed[loader] = corrected
    return fixed


class App:
    def __init__(self, root: tk.Tk, overrides: dict | None = None) -> None:
        self.root = root
        self.settings = settings.load()
        self._settings_recovered = settings.last_load_recovered()
        for key, value in (overrides or {}).items():
            if value:
                self.settings[key] = value
        self.mc_dir = settings.minecraft_directory(self.settings)
        self.busy = False
        self.log_lines = 0
        self.log_history: list[str] = []
        self._launcher_log_path = settings.log_path()
        self._last_launch_log_path = ""
        try:
            os.makedirs(os.path.dirname(self._launcher_log_path), exist_ok=True)
            if os.path.isfile(self._launcher_log_path) and os.path.getsize(self._launcher_log_path) > LAUNCHER_LOG_MAX_BYTES:
                with open(self._launcher_log_path, "rb") as f:
                    f.seek(-LAUNCHER_LOG_MAX_BYTES, os.SEEK_END)
                    tail = f.read()
                with open(self._launcher_log_path, "wb") as f:
                    f.write(tail)
        except OSError:
            pass
        self._sidebar_key: tuple[str, str] | None = None
        self._selected_install_id = str(self.settings.get("selected_install_id") or "") or None
        self.current_version = str(self.settings.get("version") or "") or None
        self.sidebar_entries: list[dict] = []
        self.all_versions: list[str] = []
        self.version_infos: list[dict] = []
        self.latest: dict = {}
        self.installed: list[str] = []
        self.loader_support: dict[str, list[str] | None] = {}
        self.loader_version_cache: dict[tuple[str, str], list[str]] = {}
        self._loading_loader_versions: set = set()
        self._form_loaderver_wanted: dict[str, str] = {}
        self._form_loaderver_owner = ""
        self._form_version_box = None
        self._form_edit_index: int | None = None
        self._form_previous: dict = {}
        self._view = ""
        self.manager_win: tk.Toplevel | None = None
        self.settings_win: tk.Toplevel | None = None
        self.icon_win: tk.Toplevel | None = None
        self.mods_tab: tk.Frame | None = None
        self.mods_context: dict | None = None
        self._active_tab = TAB_LABELS[0]
        self.tab_buttons: dict[str, tuple] = {}
        self._tab_panels: dict[str, tk.Frame] = {}
        self._mod_manager_results: list[dict] = []
        self._mod_manager_query = ""
        self._mods_auto_loading = False
        self.mods_entry = None
        self.mods_error = None
        self.mods_results_frame = None
        self.mods_results_canvas = None
        self.mods_installed_frame = None
        self.mods_installed_canvas = None
        self.mods_picker: tk.StringVar | None = None
        self.mods_picker_buttons: dict[str, tk.Label] = {}
        self.mods_kinds: set[str] = set(PICKER_KINDS[:1])
        self._mods_search_token = 0
        self._image_cache: dict[tuple[str, int], object] = {}
        self._icon_photos: dict[tuple[str, int], object] = {}
        self._image_jobs: list[tuple] = []
        self._image_loading = False
        self._scroll_canvases: set = set()
        self._manager_view = ""
        self._form_icon = DEFAULT_ICON
        self.grid_mode = bool(self.settings.get("grid_mode"))
        self.sidebar: tk.Frame | None = None
        self.sidebar_sash: tk.Frame | None = None
        self.logo_text_labels: list[tk.Label] = []
        self.logo_image_label: tk.Label | None = None
        self.logo_text_frame: tk.Frame | None = None
        self._logo_text_size = 24
        self._logo_horizontal: bool | None = None
        self._resizing_sidebar = False
        self._sidebar_resize_start_x = 0
        self._sidebar_resize_start_width = 0
        self._grid_widgets: list = []
        self._grid_hover = False
        self._grid_press = False
        self._sidebar_tiles: list[tk.Frame] = []
        self._tile_menu_widget: tk.Menu | None = None
        root.bind_all("<Button-1>", self._unpost_tile_menu)
        root.bind_all("<Control-a>", self._select_all)
        root.bind_all("<Control-A>", self._select_all)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            root.bind_all(sequence, self._mods_wheel)
        self._loading_versions = False
        self._versions_loaded = False
        self._versions_published = False
        self.logo_img = None
        self.logo_small = None
        self.login_bg_label = None
        self.login_bg_img = None
        self._login_bg_size: tuple[int, int] | None = None
        self._login_bg_job = None


        saved_accent = str(self.settings.get("accent") or "")
        if saved_accent:
            theme.set_accent(saved_accent)
        self._retint_logo()
        self._setup_style()
        self._auto_use_detected_minecraft_directory()
        if self.settings.get("logged_in"):
            self._build_main()
        else:
            self._build_login()
        for line in core.system_debug_lines():
            self._ui(self._dispatch, "log", ("debug", line))
        self._ui(self._dispatch, "log", ("debug", f"minecraft directory: {self.mc_dir}"))
        self._ui(self._dispatch, "log", ("debug", f"data directory: {settings.data_dir()}"))
        self._ui(self._dispatch, "log", ("debug",
                                f"installations: {len(self.settings.get('installations') or [])}"))

        if self.settings.get("logged_in"):
            self._load_versions()

    def _auto_use_detected_minecraft_directory(self) -> None:
        if str(self.settings.get("minecraft_directory") or "").strip():
            return
        detected = settings.detect_minecraft_directory()
        if not detected:
            return
        self.settings["minecraft_directory"] = detected
        settings.save(self.settings)
        self.mc_dir = settings.minecraft_directory(self.settings)
        self._append_log(f"using detected minecraft directory {self.mc_dir}", "info")

    def _window_size(self) -> None:
        width, height = 1440, 900
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = max((sw - width) // 2, 0)
        y = max((sh - height) // 2, 0)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(960, 600)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TCombobox",
                        fieldbackground=theme.BG_ACTIVE, background=theme.BG_ACTIVE,
                        foreground=theme.FG, arrowcolor=theme.FG,
                        bordercolor=theme.BG_SIDEBAR)
        style.map("TCombobox", fieldbackground=[("readonly", theme.BG_ACTIVE)])
        style.configure("TProgressbar", troughcolor=theme.BG,
                        background=theme.ACCENT, thickness=8, bordercolor=theme.BG)

    @staticmethod
    def _grab_when_ready(win: tk.Toplevel) -> None:
        def grab() -> None:
            try:
                if win.winfo_exists() and win.winfo_ismapped():
                    win.grab_set()
            except tk.TclError:
                pass
        win.after_idle(grab)

    def _retint_logo(self) -> None:
        base = os.path.dirname(__file__)
        default = theme.ACCENT.lower() == theme.DEFAULT_ACCENT.lower()
        logo_path = os.path.join(base, "logo.png")
        small_path = os.path.join(base, "logo_small.png")
        if default:
            self.logo_img = _plain_image(logo_path)
            self.logo_small = _plain_image(small_path)
        else:
            self.logo_img = _tinted_image(logo_path, theme.ACCENT)
            self.logo_small = _tinted_image(small_path, theme.ACCENT)
        if self.logo_img is not None:
            try:
                self.root.iconphoto(True, self.logo_img)
            except tk.TclError:
                pass
        label = getattr(self, "logo_image_label", None)
        if label is not None:
            try:
                if self.logo_small is not None:
                    label.configure(image=self.logo_small)
            except tk.TclError:
                pass

    def _select_tab(self, name: str) -> None:
        if name not in TAB_LABELS:
            name = TAB_LABELS[0]
        self._active_tab = name
        self._paint_tab_buttons()
        if name == "mods":
            self._build_mods_tab(getattr(self, "mods_tab", None))
        for tab_name, panel in getattr(self, "_tab_panels", {}).items():
            try:
                if tab_name == name:
                    panel.tkraise()
            except tk.TclError:
                pass

    def _paint_tab_buttons(self) -> None:
        chosen = getattr(self, "_active_tab", TAB_LABELS[0])
        for tab_name, pair in getattr(self, "tab_buttons", {}).items():
            try:
                cell, label = pair
            except (TypeError, ValueError):
                continue
            try:
                if tab_name == chosen:
                    cell.configure(bg=theme.BG, highlightbackground=theme.ACCENT)
                    label.configure(bg=theme.BG, fg=theme.FG)
                else:
                    cell.configure(bg=theme.BG_ACTIVE,
                                   highlightbackground=theme.BG_SIDEBAR)
                    label.configure(bg=theme.BG_ACTIVE, fg=theme.FG_DIM)
            except tk.TclError:
                pass

    def _reset_view(self) -> None:
        self.login_bg_label = None
        self._login_bg_size = None
        for child in self.root.winfo_children():
            if isinstance(child, tk.Toplevel):
                continue
            child.destroy()

    def _set_login_background(self) -> None:
        label = self.login_bg_label
        if label is None:
            return
        try:
            if not label.winfo_exists():
                self.login_bg_label = None
                return
        except tk.TclError:
            self.login_bg_label = None
            return
        width, height = self.root.winfo_width(), self.root.winfo_height()
        if width <= 1 or height <= 1:
            width, height = 1440, 900
        if self._login_bg_size == (width, height):
            return
        path = os.path.join(os.path.dirname(__file__), "loginbg.jpg")
        image = None
        if os.path.exists(path):
            try:
                image = _cover_image(path, width, height)
            except Exception:
                image = None
        if image is None:
            self.login_bg_img = None
            label.configure(image="", text="")
            return
        self.login_bg_img = image
        self._login_bg_size = (width, height)
        label.configure(image=image)

    def _on_login_configure(self, event) -> None:
        if self._view != "login" or event.widget is not self.root:
            return
        if self._login_bg_job is not None:
            try:
                self.root.after_cancel(self._login_bg_job)
            except tk.TclError:
                pass
        self._login_bg_job = self.root.after(120, self._set_login_background)

    def _show_login(self) -> None:
        self._reset_view()
        self._build_login()

    def _show_main(self) -> None:
        self._reset_view()
        self._build_main()
        if not self._versions_loaded:
            self._load_versions()

    def _manager_window(self) -> tk.Toplevel:
        win = self.manager_win
        if win is not None:
            try:
                if win.winfo_exists():
                    return win
            except tk.TclError:
                pass
        win = tk.Toplevel(self.root)
        win.configure(bg=theme.BG)
        win.title("nyxlauncher - installations")
        if self.logo_img is not None:
            try:
                win.iconphoto(False, self.logo_img)
            except tk.TclError:
                pass
        win.minsize(560, 460)
        win.protocol("WM_DELETE_WINDOW", self._close_manager)
        width, height = 780, 640
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        if rw < width or rh < height:
            x, y = max((sw - width) // 2, 0), max((sh - height) // 2, 0)
        else:
            x = self.root.winfo_rootx() + max((rw - width) // 2, 0)
            y = self.root.winfo_rooty() + max((rh - height) // 2, 0)
        win.geometry(f"{width}x{height}+{x}+{y}")
        self.manager_win = win
        return win

    def _close_manager(self) -> None:
        self._close_icon_selector()
        win = self.manager_win
        self.manager_win = None
        self._manager_view = ""
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _close_icon_selector(self) -> None:
        win = self.icon_win
        self.icon_win = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _open_icon_selector(self, on_pick, current: str | None = None) -> None:
        self._close_icon_selector()
        win = tk.Toplevel(self.root)
        win.title("choose an icon")
        win.configure(bg=theme.BG)
        win.resizable(False, False)
        owner = self.manager_win
        try:
            if owner is not None and owner.winfo_exists():
                win.transient(owner)
        except tk.TclError:
            pass
        win.protocol("WM_DELETE_WINDOW", self._close_icon_selector)

        tk.Label(win, text="choose an icon", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=4, padx=16, pady=(16, 8), sticky="w")

        cells: list[tk.Label] = []
        for position, name in enumerate(ICON_NAMES):
            image = load_icon(name, PICK_ICON_SIZE)
            cell = tk.Label(win, image=image, bg=theme.BG,
                            highlightthickness=1,
                            highlightbackground=theme.BG_SIDEBAR,
                            cursor="hand2" if image is not None else "",
                            width=PICK_ICON_SIZE, height=PICK_ICON_SIZE)
            cell.grid(row=1 + position // 4, column=position % 4,
                      padx=8, pady=8)
            if name == (current or ""):
                cell.configure(highlightbackground=theme.ACCENT)
            if image is None:
                cell.configure(text=name, fg=theme.FG_DIM)

            def pick(_event, chosen=name):
                self._close_icon_selector()
                on_pick(chosen)

            cell.bind("<Button-1>", pick)
            cell.bind("<Enter>", lambda _e, c=cell: c.configure(bg=theme.BG_ACTIVE))
            cell.bind("<Leave>", lambda _e, c=cell: c.configure(bg=theme.BG))
            cells.append(cell)

        win.update_idletasks()
        owner_width = 780
        owner_height = 640
        try:
            if owner is not None and owner.winfo_exists():
                owner_width, owner_height = owner.winfo_width(), owner.winfo_height()
                x = owner.winfo_rootx() + max((owner_width - win.winfo_reqwidth()) // 2, 0)
                y = owner.winfo_rooty() + max((owner_height - win.winfo_reqheight()) // 2, 0)
            else:
                x = max((win.winfo_screenwidth() - win.winfo_reqwidth()) // 2, 0)
                y = max((win.winfo_screenheight() - win.winfo_reqheight()) // 2, 0)
        except tk.TclError:
            x = y = 0
        win.geometry(f"+{x}+{y}")
        self.icon_win = win
        try:
            win.lift()
            win.focus_set()
        except tk.TclError:
            pass

    def _render_manager(self, build) -> None:
        win = self._manager_window()
        for child in win.winfo_children():
            child.destroy()
        build(win)
        try:
            win.lift()
            win.focus_set()
        except tk.TclError:
            pass
        if not self._versions_loaded and not self._loading_versions:
            self._load_versions()

    def _selected_sidebar_entry(self) -> dict | None:

        key = getattr(self, "_sidebar_key", None)
        entries = getattr(self, "sidebar_entries", None) or []
        if key:
            for entry in entries:
                if self._entry_key(entry) == key:
                    return entry
        return self._highlighted_sidebar_entry()

    def _highlighted_sidebar_entry(self) -> dict | None:
        entries = getattr(self, "sidebar_entries", None) or []
        if not entries:
            return None
        index = self._sidebar_select_index()
        if index is None or not (0 <= index < len(entries)):
            return None
        return entries[index]

    def _current_installation(self) -> dict | None:
        install_id = str(self._selected_install_id or
                         self.settings.get("selected_install_id") or "")
        if install_id:
            for inst in self.settings.get("installations", []):
                if str(inst.get("id") or "") == install_id:
                    return inst
            return None


        entry = self._selected_sidebar_entry()
        if entry is None or entry.get("install"):
            return None
        return {
            "id": "",
            "name": str(entry.get("label") or ""),
            "version": str(entry.get("version") or ""),
            "loader": str(entry.get("loader") or "none"),
            "shortcut": True,
        }

    def _game_dirs(self, install: dict) -> tuple[str, str, str, str]:
        install_id = str(install.get("id") or "")
        game_dir = (self.mc_dir if not install_id
                    else core.instance_dir(self.mc_dir, install_id))
        return (game_dir,
                os.path.join(game_dir, "mods"),
                os.path.join(game_dir, "resourcepacks"),
                os.path.join(game_dir, "shaderpacks"))

    def _mods_wheel(self, event) -> str | None:
        canvas = self._canvas_for(getattr(event, "widget", None))
        if canvas is None:
            try:
                pointer = self.root.winfo_containing(event.x_root, event.y_root)
            except (tk.TclError, AttributeError, ValueError):
                pointer = None
            canvas = self._canvas_for(pointer)
        if canvas is None:
            return None
        try:
            if getattr(event, "delta", 0):
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            else:
                canvas.yview_scroll(-1 if event.num == 4 else 1, "units")
        except tk.TclError:
            pass
        return "break"

    def _canvas_for(self, widget) -> tk.Canvas | None:
        canvases = getattr(self, "_scroll_canvases", set())
        for _ in range(80):
            if widget is None or isinstance(widget, str):
                return None
            try:
                if widget in canvases:
                    return widget
                widget = widget.master
            except (tk.TclError, AttributeError):
                return None
        return None

    def _prune_scroll_canvases(self) -> None:

        alive = set()
        for canvas in getattr(self, "_scroll_canvases", set()):
            try:
                if canvas.winfo_exists():
                    alive.add(canvas)
            except tk.TclError:
                continue
        self._scroll_canvases = alive

    def _scrollable(self, parent):
        self._prune_scroll_canvases()
        outer = tk.Frame(parent, bg=theme.BG)
        outer.pack(fill="both", expand=True)
        vscroll = ttk.Scrollbar(outer, orient="vertical")
        canvas = tk.Canvas(outer, bg=theme.BG, highlightthickness=0,
                           yscrollcommand=vscroll.set)
        vscroll.configure(command=canvas.yview)
        vscroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=theme.BG)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>",
                    lambda e, c=canvas, w=window: c.itemconfigure(w, width=e.width))
        inner.bind("<Configure>",
                   lambda _e, c=canvas: c.configure(scrollregion=c.bbox("all")))
        self._scroll_canvases.add(canvas)
        return canvas, inner

    def _queue_icon(self, url: str, label: tk.Label) -> None:
        url = str(url or "")
        if not url or label is None:
            return
        key = (url, MOD_ICON_SIZE)
        if key in self._image_cache:
            cached = self._image_cache[key]
            if cached:
                self._ui(self._dispatch, "mod_image", {"label": label, "data": cached,
                                              "url": url})
            return
        self._image_jobs.append((url, label))
        with _ICON_LOCK:
            start = not self._image_loading
            if start:
                self._image_loading = True
        if start:
            threading.Thread(target=self._icon_worker, daemon=True).start()

    def _load_icon_bytes(self, url: str) -> bytes | None:
        stored = core.cached_icon_bytes(url)
        if stored is not None:
            return stored
        try:
            resp = requests.get(url, timeout=15)
            resp.raise_for_status()
            data = resp.content
        except Exception:
            return None
        core.store_icon_bytes(url, data)
        return data

    def _icon_worker(self) -> None:
        while True:
            with _ICON_LOCK:
                if not self._image_jobs:
                    self._image_loading = False
                    return
                url, label = self._image_jobs.pop(0)
            key = (url, MOD_ICON_SIZE)
            if key not in self._image_cache:
                data = self._load_icon_bytes(url)
                self._image_cache[key] = data
            data = self._image_cache[key]
            self._ui(self._dispatch, "mod_image", {"label": label, "data": data,
                                          "url": url})

    def _build_icon(self, url: str, data: bytes):
        key = (url, MOD_ICON_SIZE)
        if key in self._icon_photos:
            return self._icon_photos[key]
        photo = None
        try:
            import io

            from PIL import Image, ImageTk

            with Image.open(io.BytesIO(data)) as source:
                image = source.convert("RGBA")
            image.thumbnail((MOD_ICON_SIZE, MOD_ICON_SIZE), Image.LANCZOS)
            photo = ImageTk.PhotoImage(image)
        except Exception:
            photo = None
        self._icon_photos[key] = photo
        return photo

    def _apply_mod_image(self, payload: dict) -> None:
        label = payload.get("label")
        data = payload.get("data")
        if label is None or not data:
            return
        try:
            if not label.winfo_exists():
                return
        except tk.TclError:
            return
        photo = self._build_icon(str(payload.get("url") or ""), data)
        if photo is None:
            return
        try:
            label.configure(image=photo, text="")
            label.image = photo
        except tk.TclError:
            pass

    def _allowed_mod_kinds(self, install: dict | None,
                           version: str = "") -> list[str]:
\
\
\
\
\
\

        loader = str((install or {}).get("loader") or "none")
        if loader != "none":
            return list(PICKER_KINDS)
        return list(RESOURCE_ONLY_KINDS)

    def _build_mods_tab(self, parent) -> None:
        if parent is None:
            return
        for child in parent.winfo_children():
            child.destroy()
        install = self._current_installation()
        if install is None:
            tk.Label(parent, text="select an installation to manage its mods",
                     bg=theme.BG, fg=theme.FG_DIM,
                     font=theme.BODY_FONT).pack(anchor="w", padx=16, pady=16)
            return

        version = str(install.get("version") or "")
        loader = str(install.get("loader") or "none")
        loaders = [loader, "fabric"] if loader == "quilt" else [loader]
        game_dir, mods_dir, rp_dir, shader_dir = self._game_dirs(install)
        allowed = self._allowed_mod_kinds(install, version)
        context_key = (str(install.get("id") or ""), version, loader, tuple(allowed))
        if getattr(self, "_mods_context_key", None) != context_key:
            self._mods_context_key = context_key
            self._mod_manager_results = []
            self._mod_manager_query = ""
            self._mods_search_token = getattr(self, "_mods_search_token", 0) + 1
            self._mods_auto_loading = False
        self.mods_context = {
            "install": install,
            "version": version,
            "loader": loader,
            "loaders": loaders,
            "mods_dir": mods_dir,
            "rp_dir": rp_dir,
            "shader_dir": shader_dir,
        }

        header = tk.Frame(parent, bg=theme.BG)
        header.pack(fill="x", padx=16, pady=(16, 10))
        title = f"{install.get('name') or version} - {version}"
        tk.Label(header, text=title, bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold"), anchor="w").pack(
            side="left", fill="x", expand=True)
        refresh = tk.Label(header, text="rescan", bg=theme.BG_ACTIVE, fg=theme.FG,
                           font=theme.BODY_FONT, padx=10, pady=4, cursor="hand2")
        refresh.pack(side="right")
        refresh.bind("<Button-1>", lambda _e: self._build_mods_tab(parent))
        updates = tk.Label(header, text="updates", bg=theme.BG_ACTIVE, fg=theme.FG,
                           font=theme.BODY_FONT, padx=10, pady=4, cursor="hand2")
        updates.pack(side="right", padx=(0, 8))
        updates.bind("<Button-1>", lambda _e: self._check_mod_updates(install, version, loader))
        pack_row = tk.Frame(parent, bg=theme.BG)
        pack_row.pack(fill="x", padx=16, pady=(0, 8))
        export_pack = tk.Label(pack_row, text="export modpack", bg=theme.BG_ACTIVE,
                               fg=theme.FG, font=theme.BODY_FONT,
                               padx=10, pady=4, cursor="hand2")
        export_pack.pack(side="left")
        export_pack.bind("<Button-1>", lambda _e: self._export_modpack(install))
        import_pack = tk.Label(pack_row, text="import modpack", bg=theme.BG_ACTIVE,
                               fg=theme.FG, font=theme.BODY_FONT,
                               padx=10, pady=4, cursor="hand2")
        import_pack.pack(side="left", padx=(8, 0))
        import_pack.bind("<Button-1>", lambda _e: self._import_modpack(install))

        body = tk.Frame(parent, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(1, weight=1)

        allowed = self._allowed_mod_kinds(install, version)
        self.mods_kinds &= set(allowed)
        if not self.mods_kinds:
            self.mods_kinds = {allowed[0]}
        self.mods_picker = tk.StringVar(value=next(iter(self.mods_kinds),
                                                   allowed[0]))
        picker_row = tk.Frame(body, bg=theme.BG)
        picker_row.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.mods_picker_buttons = {}
        for index, (kind, label) in enumerate(PICKER_LABELS):
            if kind not in allowed:
                continue
            tab = tk.Label(picker_row, text=label, bg=theme.BG_ACTIVE,
                           fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                           padx=12, pady=4, cursor="hand2",
                           highlightthickness=1,
                           highlightbackground=theme.BG_SIDEBAR)
            tab.grid(row=0, column=index, padx=(0, 5))

            def pick(_event, chosen=kind):
                self._toggle_mods_kind(chosen)

            tab.bind("<Button-1>", pick)
            self.mods_picker_buttons[kind] = tab
        self._paint_mods_picker()

        installed = tk.Frame(body, bg=theme.BG)
        installed.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self._build_mods_installed(installed, allowed)

        browse = tk.Frame(body, bg=theme.BG)
        browse.grid(row=1, column=1, sticky="nsew", padx=(8, 0))
        self._build_mods_browse(browse)

    def _toggle_mods_kind(self, kind: str) -> None:
        if kind not in PICKER_KINDS:
            return
        self.mods_kinds = {kind}
        self.mods_picker.set(kind)
        self._paint_mods_picker()
        self._clear_mod_results()
        self._auto_browse()

    def _paint_mods_picker(self) -> None:
        selected = getattr(self, "mods_kinds", {"mod"})
        for kind, button in getattr(self, "mods_picker_buttons", {}).items():
            try:
                if kind in selected:
                    button.configure(bg=theme.BG, fg=theme.FG,
                                     highlightbackground=theme.ACCENT)
                else:
                    button.configure(bg=theme.BG_ACTIVE, fg=theme.FG_DIM,
                                     highlightbackground=theme.BG_SIDEBAR)
            except tk.TclError:
                pass

    def _build_mods_installed(self, parent, allowed_kinds=None) -> None:
        context = getattr(self, "mods_context", None)
        if context is None:
            return
        if allowed_kinds is None:
            allowed_kinds = self._allowed_mod_kinds(context.get("install"),
                                                    context.get("version"))
        installed, inner = self._scrollable(parent)
        self.mods_installed_canvas = installed
        self.mods_installed_frame = inner
        groups = [
            ("mod", core.list_installed_mods(context["mods_dir"]),
             context["mods_dir"], "managed_mods", "mods"),
            ("resourcepack", core.list_installed_resourcepacks(context["rp_dir"]),
             context["rp_dir"], "managed_resourcepacks", "resource packs"),
            ("shader", core.list_installed_shaders(context["shader_dir"]),
             context["shader_dir"], "managed_shaders", "shaders"),
        ]
        for kind, entries, dest_dir, key, label in groups:
            if kind not in allowed_kinds:
                continue
            self._section(inner, f"{label} ({len(entries)})")
            area = tk.Frame(inner, bg=theme.BG)
            area.pack(fill="x", pady=(0, 16))
            if not entries:
                tk.Label(area, text=f"no {label} installed", bg=theme.BG,
                         fg=theme.FG_DIM, font=theme.BODY_FONT).pack(anchor="w")
                continue
            for entry in entries:
                self._mod_row(area, entry, key, dest_dir, context, kind)

    def _section(self, parent, title: str) -> None:
        tk.Label(parent, text=title, bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 11, "bold"), anchor="w").pack(
            anchor="w", pady=(0, 8))

    def _mod_row(self, parent, entry: dict, key: str, dest_dir: str,
                 context: dict, kind: str) -> None:
        row = tk.Frame(parent, bg=theme.BG_ACTIVE, highlightthickness=1,
                       highlightbackground=theme.BG_SIDEBAR)
        row.pack(fill="x", pady=(0, 6))
        row.columnconfigure(0, weight=1)
        row.columnconfigure(1, weight=0)
        name = str(entry.get("filename") or "")
        enabled = bool(entry.get("enabled", True))
        if name.lower().endswith(".jar.disabled"):
            base = name[: -len(".disabled")]
        else:
            base = name.rsplit(".", 1)[0] if "." in name else name
        fg = theme.FG if enabled else theme.FG_DIM
        name_label = tk.Label(row, text=base, bg=theme.BG_ACTIVE, fg=fg,
                              font=("TkDefaultFont", 10), anchor="w",
                              wraplength=200)
        name_label.grid(row=0, column=0, sticky="w", padx=12, pady=8)

        actions = tk.Frame(row, bg=theme.BG_ACTIVE)
        actions.grid(row=0, column=1, sticky="e", padx=(0, 6), pady=6)

        def fit_name(_event=None) -> None:
            try:
                available = row.winfo_width() - actions.winfo_reqwidth() - 30
                if available < 60:
                    return
                if available != getattr(name_label, "_fit_wrap", 200):
                    name_label._fit_wrap = available
                    name_label.configure(wraplength=available)
            except tk.TclError:
                pass

        row.bind("<Configure>", fit_name)
        self.root.after_idle(fit_name)
        if kind == "mod":
            install = context.get("install") or {}
            slug = self._find_managed_slug(name, install.get("managed_mods") or [])
            if slug:
                pins = install.get("mod_pins") or {}
                pinned = str(pins.get(slug) or "")
                pin_label = f"unpin {pinned}" if pinned else "pin"
                pin_btn = make_button(
                    actions, pin_label,
                    command=lambda s=slug, ctx=context: self._open_pin_dialog(s, ctx),
                    bg=theme.BG, fg=theme.ACCENT if pinned else theme.FG,
                    padx=10, pady=4)
                pin_btn.pack(side="left", padx=(0, 6))
            toggle_label = "disable" if enabled else "enable"
            toggle = make_button(
                actions, toggle_label,
                command=lambda d=dest_dir, n=name, ctx=context,
                    k=key, e=enabled: self._mod_tab_toggle(ctx, d, n, k, e),
                bg=theme.BG, fg=theme.FG, padx=10, pady=4)
            toggle.pack(side="left", padx=(0, 6))
        remove = make_button(actions, "remove",
                             command=lambda d=dest_dir, n=name, ctx=context,
                                 k=key: self._mod_tab_remove(ctx, d, n, k),
                             bg=theme.BG, fg=theme.ERROR, padx=10, pady=4)
        remove.pack(side="left")

    def _find_managed_slug(self, filename: str, slugs: list) -> str | None:
        low = filename.lower()
        if low.endswith(".disabled"):
            low = low[: -len(".disabled")]
        if low.endswith(".jar"):
            low = low[: -len(".jar")]
        for slug in slugs:
            s = str(slug).lower()
            if low == s or low.startswith(s + "-") or low.startswith(s + "_"):
                return str(slug)
        return None

    def _open_pin_dialog(self, slug: str, context: dict) -> None:
        install = context.get("install") or {}
        version = str(context.get("version") or "")
        loader = str(context.get("loader") or "none")
        pins = dict(install.get("mod_pins") or {})
        current = str(pins.get(slug) or "")

        win = tk.Toplevel(self.root)
        win.title(f"pin {slug}")
        win.configure(bg=theme.BG)
        win.transient(self.root)
        self._grab_when_ready(win)
        win.geometry("560x420")
        tk.Label(win, text=f"pin a version of {slug}", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold")).pack(anchor="w", padx=16,
                                                          pady=(14, 4))
        tk.Label(win, text="pinned mods are kept on that version by updates.",
                 bg=theme.BG, fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                 anchor="w").pack(anchor="w", padx=16, pady=(0, 8))
        status = tk.Label(win, text="loading versions...", bg=theme.BG,
                          fg=theme.FG_DIM, font=("TkDefaultFont", 11), anchor="w")
        status.pack(anchor="w", padx=16, pady=(0, 6))
        listbox = tk.Listbox(win, bg=theme.BG_ACTIVE, fg=theme.FG,
                             selectbackground=theme.ACCENT,
                             selectforeground=theme.BUTTON_FG, activestyle="none",
                             highlightthickness=0, relief="flat",
                             font=("TkDefaultFont", 11))
        listbox.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        versions: list[str] = []

        def work() -> None:
            found: list[str] = []
            try:
                loaders = [loader, "fabric"] if loader == "quilt" else [loader]
                data = core._modrinth_versions(slug, [version], loaders) or []
                found = [str(v.get("version_number") or "") for v in data
                         if v.get("version_number")]
            except Exception as exc:
                self._log(f"could not load versions for {slug}: "
                          f"{exc.__class__.__name__.lower()}: {exc}", "warning")
                found = []
            self._ui(self._dispatch, "pin_versions", {"versions": found, "slug": slug})

        def fill(items: list[str]) -> None:
            try:
                versions[:] = items
                listbox.delete(0, "end")
                for item in items:
                    listbox.insert("end", item)
                if current and current in items:
                    listbox.selection_set(items.index(current))
                elif items:
                    listbox.selection_set(0)
                status.configure(
                    text=f"{len(items)} version(s) available" if items
                    else "could not load versions from modrinth")
            except tk.TclError:
                pass

        self._pin_dialog_fill = fill
        threading.Thread(target=work, daemon=True).start()

        def apply_pin() -> None:
            sel = listbox.curselection()
            if not sel:
                return
            pinned = versions[int(sel[0])]
            pins[slug] = pinned
            install["mod_pins"] = pins
            settings.save(self.settings)
            self._append_log(f"pinned {slug} to {pinned}", "info")
            try:
                win.destroy()
            except tk.TclError:
                pass
            self._reinstall_pinned(slug, pinned, context)

        def unpin() -> None:
            pins.pop(slug, None)
            install["mod_pins"] = pins
            settings.save(self.settings)
            self._append_log(f"unpinned {slug} (will track latest again)", "info")
            try:
                win.destroy()
            except tk.TclError:
                pass
            self._build_mods_tab(getattr(self, "mods_tab", None))

        btns = tk.Frame(win, bg=theme.BG)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        if current:
            make_button(btns, "unpin", command=unpin,
                        bg=theme.BG, fg=theme.ERROR).pack(side="right")
        make_button(btns, "pin selected", command=apply_pin).pack(
            side="right", padx=(0, 8))
        make_button(btns, "cancel", command=win.destroy,
                    bg=theme.BG_ACTIVE, fg=theme.FG).pack(side="right",
                                                          padx=(0, 8))
        listbox.bind("<Double-Button-1>", lambda _e: apply_pin())

    def _handle_pin_versions(self, payload: dict) -> None:
        fill = getattr(self, "_pin_dialog_fill", None)
        if fill is not None and payload.get("slug"):
            fill(list(payload.get("versions") or []))

    def _reinstall_pinned(self, slug: str, pinned: str, context: dict) -> None:
        version = str(context.get("version") or "")
        loader = str(context.get("loader") or "none")
        mods_dir = str(context.get("mods_dir") or "")

        def work() -> None:
            error = ""
            try:
                core.install_extra_mod(slug, version, loader, mods_dir,
                                       log=self._log, pinned_version=pinned)
            except Exception as exc:
                error = f"{exc.__class__.__name__.lower()}: {exc}"
            self._ui(self._dispatch, "mod_added", {"slug": slug, "error": error,
                                          "install_id": str((context.get("install") or {}).get("id") or "")})

        threading.Thread(target=work, daemon=True).start()

    def _mod_tab_toggle(self, context: dict, dest_dir: str, filename: str,
                        key: str, was_enabled: bool) -> None:
        path = os.path.join(dest_dir, filename)
        try:
            now_enabled = core.toggle_mod_enabled(path)
        except OSError as exc:
            self._append_log(f"could not toggle {filename}: {exc}", "error")
            return
        state = "enabled" if now_enabled else "disabled"
        self._append_log(f"{state} {filename}", "info")
        self._build_mods_tab(getattr(self, "mods_tab", None))

    def _mod_tab_remove(self, context: dict, dest_dir: str, filename: str,
                        key: str) -> None:
        install = context.get("install") or {}
        try:
            os.remove(os.path.join(dest_dir, filename))
        except OSError as exc:
            self._append_log(f"could not remove {filename}: {exc}", "error")
            return
        install[key] = [s for s in (install.get(key) or [])
                        if s.lower() not in filename.lower()]
        settings.save(self.settings)
        self._append_log(f"removed {filename}", "info")
        self._build_mods_tab(getattr(self, "mods_tab", None))

    def _clear_mod_results(self) -> None:
        frame = getattr(self, "mods_results_frame", None)
        self._mod_manager_results = []
        if getattr(self, "mods_error", None) is not None:
            self.mods_error.configure(text="", fg=theme.FG_DIM)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        tk.Label(frame, text="search for a mod, resource pack or shader above",
                 bg=theme.BG, fg=theme.FG_DIM,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w")

    def _auto_browse(self) -> None:
        if self._mod_manager_results or getattr(self, "_mods_auto_loading", False):
            return
        frame = getattr(self, "mods_results_frame", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        if getattr(self, "mods_error", None) is not None:
            self.mods_error.configure(text="loading most relevant...",
                                      fg=theme.FG_DIM)
        self._mods_auto_loading = True
        self.root.after(120, self._mods_tab_search)

    def _build_mods_browse(self, parent) -> None:
        context = getattr(self, "mods_context", None)
        if context is None:
            return
        search_row = tk.Frame(parent, bg=theme.BG)
        search_row.pack(fill="x", pady=(0, 8))
        self.mods_entry = tk.Entry(
            search_row, bg=theme.BG_ACTIVE, fg=theme.FG, insertbackground=theme.FG,
            font=theme.BODY_FONT, relief="flat", highlightthickness=1,
            highlightbackground=theme.BG_SIDEBAR, highlightcolor=theme.ACCENT)
        self.mods_entry.pack(side="left", fill="x", expand=True, ipady=8,
                             padx=(0, 10))
        self.mods_entry.bind("<Return>", lambda _e: self._mods_tab_search())
        make_button(search_row, "search", command=self._mods_tab_search,
                    padx=14, pady=8).pack(side="right")

        self.mods_error = tk.Label(parent, text="", bg=theme.BG, fg=theme.FG_DIM,
                                   font=("TkDefaultFont", 11), anchor="w")
        self.mods_error.pack(fill="x", pady=(0, 8))

        canvas, inner = self._scrollable(parent)
        self.mods_results_canvas = canvas
        self.mods_results_frame = inner
        if self._mod_manager_results:
            kind = str(self.mods_picker.get() or "mod")
            for hit in self._mod_manager_results:
                self._mod_card(inner, hit, kind)
            try:
                canvas.configure(scrollregion=canvas.bbox("all"))
                canvas.yview_moveto(0)
            except tk.TclError:
                pass
        elif not getattr(self, "_mods_auto_loading", False):
            self._auto_browse()

    def _mods_tab_search(self) -> None:
        context = getattr(self, "mods_context", None)
        if context is None:
            return
        query = str(self.mods_entry.get() or "").strip()
        self._mod_manager_query = query
        version = context["version"]
        install = context["install"]
        install_id = str(install.get("id") or "")
        kinds = [k for k in self._allowed_mod_kinds(install, version)
                 if k in self.mods_kinds]
        if not kinds:
            kinds = self._allowed_mod_kinds(install, version)
        self.mods_picker.set(kinds[0])
        self._mods_search_token = getattr(self, "_mods_search_token", 0) + 1
        token = self._mods_search_token
        self.mods_error.configure(
            text="searching..." if query else "loading most relevant...",
            fg=theme.FG_DIM)

        def work() -> None:
            results: list[dict] = []
            error = ""
            wanted = set(kinds)
            started = time.monotonic()
            self._log(f"searching modrinth: query='{query or 'default'}' "
                      f"kinds={', '.join(kinds)} mc={version}")
            try:
                for kind in kinds:
                    if kind == "mod":
                        for loader_tag in context["loaders"]:
                            t0 = time.monotonic()
                            found = core.search_mods(query, version, loader_tag)
                            self._log(
                                f"search: kind=mod loader={loader_tag} -> "
                                f"{len(found)} result(s) in "
                                f"{time.monotonic() - t0:.1f}s")
                            results.extend(found)
                    else:
                        t0 = time.monotonic()
                        found = core.search_mods(query, version, "",
                                                 project_type=kind)
                        self._log(
                            f"search: kind={kind} -> {len(found)} result(s) in "
                            f"{time.monotonic() - t0:.1f}s")
                        results.extend(found)

                results = [hit for hit in results
                           if str(hit.get("project_type") or "mod") in wanted]
            except Exception as exc:
                error = f"{exc.__class__.__name__.lower()}: {exc}"
                self._log(f"modrinth search failed: {error}", "error")
            if not error:
                self._log(f"search finished: {len(results)} result(s) in "
                          f"{time.monotonic() - started:.1f}s")
            self._ui(self._dispatch, "mod_search", {"results": results, "error": error,
                                          "install_id": install_id,
                                          "kind": None, "token": token})

        threading.Thread(target=work, daemon=True).start()

    def _set_mod_results(self, payload: dict) -> None:
        install_id = str(payload.get("install_id") or "")
        self._mods_auto_loading = False
        current = self._current_installation()
        if current is None or str(current.get("id") or "") != install_id:
            return
        token = payload.get("token")
        if token is not None:
            try:
                if int(token) != int(getattr(self, "_mods_search_token", 0)):
                    return
            except (TypeError, ValueError):
                return
        error = str(payload.get("error") or "")
        if error:
            self.mods_error.configure(text=f"search failed: {error}",
                                      fg=theme.ERROR)
            return
        self.mods_error.configure(text="")
        seen: set = set()
        results: list[dict] = []
        for hit in payload.get("results") or []:
            project_id = str(hit.get("project_id") or hit.get("slug") or "")
            if not project_id or project_id in seen:
                continue
            seen.add(project_id)
            results.append(hit)
        self._mod_manager_results = results
        frame = getattr(self, "mods_results_frame", None)
        canvas = getattr(self, "mods_results_canvas", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        if not results:
            tk.Label(frame, text="no results", bg=theme.BG, fg=theme.FG_DIM,
                     font=theme.BODY_FONT, anchor="w").pack(anchor="w")
            return
        for hit in results:
            hit_kind = str(hit.get("project_type") or "mod")
            self._mod_card(frame, hit, hit_kind)
        if canvas is not None:
            try:
                canvas.configure(scrollregion=canvas.bbox("all"))
                canvas.yview_moveto(0)
            except tk.TclError:
                pass

    def _mod_card(self, parent, hit: dict, kind: str) -> None:
        card = tk.Frame(parent, bg=theme.BG_ACTIVE, highlightthickness=1,
                        highlightbackground=theme.BG_SIDEBAR)
        card.pack(fill="x", pady=(0, 8))
        card.columnconfigure(0, weight=0)
        card.columnconfigure(1, weight=1)

        icon_box = tk.Frame(card, bg=theme.BG_ACTIVE,
                            width=MOD_ICON_SIZE, height=MOD_ICON_SIZE)
        icon_box.grid(row=0, column=0, rowspan=2, padx=10, pady=10, sticky="n")
        icon_box.grid_propagate(False)
        icon_box.columnconfigure(0, weight=1)
        icon_box.rowconfigure(0, weight=1)
        icon = tk.Label(icon_box, text=kind[:1].upper(), bg=theme.BG_ACTIVE,
                        fg=theme.FG_DIM,
                        font=("TkDefaultFont", 12, "bold"))
        icon.grid(row=0, column=0)
        icon.image = None
        self._queue_icon(str(hit.get("icon_url") or ""), icon)

        text_frame = tk.Frame(card, bg=theme.BG_ACTIVE)
        text_frame.grid(row=0, column=1, sticky="nsew", pady=(8, 4), padx=(0, 8))
        text_frame.columnconfigure(0, weight=1)
        text_frame.columnconfigure(1, weight=0)

        title = str(hit.get("title") or hit.get("slug") or "")
        tk.Label(text_frame, text=title, bg=theme.BG_ACTIVE, fg=theme.FG,
                 font=("TkDefaultFont", 11, "bold"), anchor="w",
                 wraplength=240).grid(row=0, column=0, sticky="w")

        add = make_button(text_frame, "add",
                           command=lambda s=str(hit.get("project_id") or
                                                hit.get("slug") or ""),
                               k=kind: self._mods_tab_add(s, k),
                           padx=12, pady=4)
        add.grid(row=0, column=1, sticky="e")

        author = str(hit.get("author") or "").strip()
        meta = f"by {author}" if author else "author unknown"
        tk.Label(text_frame, text=meta, bg=theme.BG_ACTIVE, fg=theme.FG_DIM,
                 font=("TkDefaultFont", 9), anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(2, 0))

        description = str(hit.get("description") or "").strip()
        tk.Label(text_frame, text=description, bg=theme.BG_ACTIVE,
                 fg=theme.FG_DIM, font=("TkDefaultFont", 9), anchor="w",
                 justify="left", wraplength=260).grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(4, 6))

        slug = str(hit.get("project_id") or hit.get("slug") or "")
        kind_label = self._mod_kind_label(kind)
        tk.Label(card, text=f"{kind_label} - {slug}", bg=theme.BG_ACTIVE,
                 fg=theme.FG_DIM, font=("TkDefaultFont", 8), anchor="w").grid(
            row=2, column=1, sticky="sw", padx=(0, 8), pady=(0, 6))

    def _mod_kind_label(self, kind: str) -> str:
        return {"mod": "mod", "resourcepack": "resource pack",
                "shader": "shader"}.get(kind, kind)

    def _mods_tab_add(self, slug: str, kind: str) -> None:
        context = getattr(self, "mods_context", None)
        if context is None:
            return
        version = context["version"]
        loader = context["loader"]
        install_id = str(context["install"].get("id") or "")
        label = self._mod_kind_label(kind)
        self.mods_error.configure(text=f"downloading {label} {slug}...",
                                  fg=theme.FG_DIM)
        self._log(f"installing {label} {slug} for minecraft {version}...")

        def work() -> None:
            error = ""
            try:
                if kind == "shader":
                    core.install_shader(slug, version, loader,
                                        context["shader_dir"], log=self._log)
                    self._track_mod(install_id, slug, "managed_shaders")
                elif kind == "resourcepack":
                    core.install_resourcepack(slug, version, loader,
                                             context["rp_dir"], log=self._log)
                    self._track_mod(install_id, slug, "managed_resourcepacks")
                else:
                    pins = dict((context.get("install") or {}).get("mod_pins") or {})
                    core.install_extra_mod(slug, version, context["loaders"][0],
                                           context["mods_dir"], log=self._log,
                                           pinned_version=str(pins.get(slug) or "") or None)
                    self._track_mod(install_id, slug, "managed_mods")
                    for issue in core.check_mod_compat(context["mods_dir"],
                                                       context.get("version")):
                        self._log(issue, "warning")
            except Exception as exc:
                error = f"{exc.__class__.__name__.lower()}: {exc}"
            self._ui(self._dispatch, "mod_added", {"slug": slug, "error": error,
                                          "install_id": install_id})

        threading.Thread(target=work, daemon=True).start()

    def _check_mod_updates(self, install: dict, version: str, loader: str) -> None:
        mods_dir, _, _, _ = self._game_dirs(install)
        slugs = list(install.get("managed_mods") or [])
        pins = dict(install.get("mod_pins") or {})
        pinned_count = sum(1 for s in slugs if str(pins.get(s) or "").strip())

        win = tk.Toplevel(self.root)
        win.title("mod updates")
        win.configure(bg=theme.BG)
        win.transient(self.root)
        self._grab_when_ready(win)
        win.geometry("560x420")
        tk.Label(win, text="checking for updates...", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold"), anchor="w").pack(
            anchor="w", padx=16, pady=(14, 4))
        status = tk.Label(win, text="", bg=theme.BG, fg=theme.FG_DIM,
                          font=("TkDefaultFont", 11), anchor="w", justify="left",
                          wraplength=520)
        status.pack(anchor="w", padx=16, pady=(0, 8))
        listbox = tk.Listbox(win, bg=theme.BG_ACTIVE, fg=theme.FG,
                             selectbackground=theme.ACCENT,
                             selectforeground=theme.BUTTON_FG, activestyle="none",
                             highlightthickness=0, relief="flat",
                             font=("TkDefaultFont", 11))
        listbox.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        make_button(win, "close", command=win.destroy, bg=theme.BG,
                    fg=theme.FG).pack(padx=16, pady=(0, 14))
        self._update_dialog = {"win": win, "status": status, "listbox": listbox}

        if not slugs:
            status.configure(text="no managed mods in this installation")
            return

        def work() -> None:
            try:
                updates = core.check_mod_updates(mods_dir, slugs, version, loader,
                                                 pins=pins)
            except Exception as exc:
                self._ui(self._dispatch, "update_check_result",
                                {"error": str(exc), "pinned": pinned_count,
                                 "total": len(slugs)})
                return
            self._ui(self._dispatch, "update_check_result",
                            {"updates": updates, "pinned": pinned_count,
                             "total": len(slugs)})

        threading.Thread(target=work, daemon=True).start()

    def _handle_update_check_result(self, payload: dict) -> None:
        dlg = getattr(self, "_update_dialog", None)
        if dlg is None:
            return
        try:
            win = dlg["win"]
            if not win.winfo_exists():
                self._update_dialog = None
                return
            status = dlg["status"]
            listbox = dlg["listbox"]
            listbox.delete(0, "end")
            pinned = int(payload.get("pinned") or 0)
            total = int(payload.get("total") or 0)
            error = str(payload.get("error") or "")
            updates = list(payload.get("updates") or [])
            if error:
                status.configure(text=f"update check failed: {error}")
                return
            if not updates:
                text = f"all {total} managed mod(s) are up to date"
                if pinned:
                    text += f" ({pinned} pinned, skipped)"
                status.configure(text=text, fg=theme.FG)
                return
            status.configure(
                text=f"{len(updates)} of {total} managed mod(s) have updates"
                     + (f", {pinned} pinned skipped" if pinned else ""),
                fg=theme.ACCENT)
            for u in updates:
                listbox.insert(
                    "end",
                    f"{u['slug']}:  {u['current_version']}  ->  {u['latest_version']}")
        except tk.TclError:
            self._update_dialog = None

        threading.Thread(target=work, daemon=True).start()

    def _export_modpack(self, install: dict) -> None:
        path = filedialog.asksaveasfilename(
            title="export modpack",
            defaultextension=".json",
            initialfile=f"{install.get('name') or install.get('version') or 'modpack'}.modpack.json",
            filetypes=[("json files", "*.json"), ("all files", "*.*")])
        if not path:
            return
        try:
            core.export_modpack(path, install)
            self._append_log(f"exported modpack to {path}", "info")
        except (OSError, ValueError) as exc:
            self._append_log(f"could not export modpack: {exc}", "error")

    def _import_modpack(self, install: dict) -> None:
        path = filedialog.askopenfilename(
            title="import modpack",
            filetypes=[("json files", "*.json"), ("all files", "*.*")])
        if not path:
            return
        try:
            pack = core.import_modpack(path)
        except ValueError as exc:
            self._append_log(str(exc), "error")
            return

        install_id = str(install.get("id") or "")
        for key in ("managed_mods", "managed_resourcepacks", "managed_shaders"):
            existing = list(install.get(key) or [])
            for slug in pack.get(key) or []:
                if slug not in existing:
                    existing.append(slug)
            install[key] = existing
        merged_pins = dict(install.get("mod_pins") or {})
        for slug, pin in (pack.get("mod_pins") or {}).items():
            merged_pins.setdefault(slug, str(pin or ""))
        install["mod_pins"] = merged_pins
        settings.save(self.settings)
        version = str(install.get("version") or "")
        loader = str(install.get("loader") or "none")
        self._append_log(
            f"imported modpack '{pack.get('name', '')}'; installing managed mods...", "info")

        def work() -> None:
            managed = {
                "mod": list(install.get("managed_mods") or []),
                "resourcepack": list(install.get("managed_resourcepacks") or []),
                "shader": list(install.get("managed_shaders") or []),
            }
            self._refresh_managed_mods_work(install_id, version, loader, managed)

        threading.Thread(target=work, daemon=True).start()
        self._build_mods_tab(getattr(self, "mods_tab", None))

    def _track_mod(self, install_id: str, slug: str, key: str) -> None:
        for inst in self.settings.get("installations", []):
            if str(inst.get("id") or "") != install_id:
                continue
            managed = list(inst.get(key) or [])
            if slug not in managed:
                managed.append(slug)
            inst[key] = managed
            settings.save(self.settings)
            return

    def _finish_mod_add(self, payload: dict) -> None:
        error = str(payload.get("error") or "")
        slug = str(payload.get("slug") or "")
        if error:
            self._append_log(f"could not add {slug}: {error}", "error")
            self.mods_error.configure(
                text=f"could not add {slug}: {error}",
                fg=theme.ERROR)
            return
        self._append_log(f"installed {slug}", "info")
        self._build_mods_tab(getattr(self, "mods_tab", None))
        self._refresh_main()

    def _rebuild_sidebar(self) -> None:
        entries: list[dict] = []
        for label, key in (("latest snapshot", "snapshot"), ("latest release", "release")):
            version = self.latest.get(key)
            if version:
                entries.append({"label": label, "version": version,
                                "loader": "none", "install": False,
                                "icon": LATEST_ICONS[key]})
        for inst in self.settings.get("installations", []):
            version = str(inst.get("version", ""))
            if not version:
                continue
            if not inst.get("id"):
                inst["id"] = uuid.uuid4().hex[:16]
            entries.append({
                "label": str(inst.get("name") or version),
                "version": version,
                "loader": str(inst.get("loader", "none")),
                "loader_version": str(inst.get("loader_version", "")),
                "memory_mb": int(inst.get("memory_mb") or 0),
                "java_path": str(inst.get("java_path") or ""),
                "install": True,
                "id": str(inst.get("id")),
                "icon": str(inst.get("icon") or DEFAULT_ICON),
                "modmenu": bool(inst.get("modmenu", True)),
            })
        settings.save(self.settings)
        self.sidebar_entries = entries

    def _refresh_main(self) -> None:
        if self._view != "main":
            return
        try:
            self._rebuild_sidebar()
            self._draw_sidebar_rows()
            self._update_play_subtitle()
        except (tk.TclError, AttributeError):
            pass

    def _show_installations(self) -> None:
        self._render_manager(self._build_installations)

    def _manager_rows(self) -> list[dict]:
        rows: list[dict] = []
        for label, key in (("latest snapshot", "snapshot"), ("latest release", "release")):
            version = self.latest.get(key)
            if version:
                rows.append({"kind": "version", "name": label,
                             "subtitle": version, "version": version,
                             "icon": LATEST_ICONS[key]})
        for index, inst in enumerate(self.settings.get("installations", [])):
            name = str(inst.get("name", ""))
            loader = str(inst.get("loader", "none"))
            version = str(inst.get("version", ""))
            subtitle = version if loader == "none" else f"{loader} {version}"
            rows.append({"kind": "install", "name": name, "subtitle": subtitle,
                         "version": version, "loader": loader,
"icon": str(inst.get("icon") or DEFAULT_ICON),
                          "modmenu": bool(inst.get("modmenu", True)),
                          "index": index})
        return rows

    def _install_tile(self, parent, row: dict) -> tk.Frame:
        interactive = row["kind"] == "install"

        tile = tk.Frame(parent, width=TILE_WIDTH, height=TILE_HEIGHT,
                        bg=theme.BG, cursor="hand2" if interactive else "")
        tile.pack_propagate(False)

        photo = load_icon(str(row.get("icon") or DEFAULT_ICON), TILE_ICON)
        icon_label = tk.Label(tile, image=photo, bg=theme.BG,
                              text="" if photo is not None else "no icon",
                              fg=theme.FG_DIM, font=("TkDefaultFont", 10))
        icon_label.pack(pady=(16, 8))

        name_lbl = tk.Label(tile, text=row["name"], bg=theme.BG, fg=theme.FG,
                            font=("TkDefaultFont", 12, "bold"), anchor="center",
                            justify="center", wraplength=TILE_WIDTH - 16)
        name_lbl.pack(fill="x", padx=8)
        sub_lbl = None
        if row["subtitle"] and row["subtitle"] != row["name"]:
            sub_lbl = tk.Label(tile, text=row["subtitle"], bg=theme.BG,
                               fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                               anchor="center", justify="center",
                               wraplength=TILE_WIDTH - 16)
            sub_lbl.pack(fill="x", padx=8, pady=(2, 0))

        widgets = [tile, icon_label, name_lbl]
        if sub_lbl is not None:
            widgets.append(sub_lbl)
        paint_targets = list(widgets)

        state = {"hover": False, "press": False}

        def paint():
            if state["press"]:
                base = theme.darken(theme.BG_ACTIVE)
            elif state["hover"]:
                base = theme.BG_ACTIVE
            else:
                base = theme.BG
            for widget in paint_targets:
                widget.configure(bg=base)
            name_lbl.configure(fg=theme.FG)
            if sub_lbl is not None:
                sub_lbl.configure(fg=theme.FG_DIM)

        if interactive:

            def enter(_event):
                state["hover"] = True
                paint()

            def leave(_event):
                state["hover"] = False
                state["press"] = False
                paint()

            def press(_event):
                state["press"] = True
                paint()

            def release(_event):
                state["press"] = False
                paint()
                self._edit_installation(row["index"])

            for widget in widgets:
                widget.bind("<Enter>", enter)
                widget.bind("<Leave>", leave)
                widget.bind("<ButtonPress-1>", press)
                widget.bind("<ButtonRelease-1>", release)

            for widget in widgets:
                widget.bind("<Button-3>",
                            lambda event, i=row["index"]: self._tile_menu(event, i))
        paint()
        return tile

    def _flow_tiles(self, container, tiles: list) -> None:
        if not tiles:
            return
        try:
            width = container.winfo_width()
        except tk.TclError:
            return
        if width <= 1:
            return
        columns = max(1, width // (TILE_WIDTH + 16))
        previous = getattr(container, "_flow_columns", 0)
        for index in range(max(previous, columns)):
            container.grid_columnconfigure(
                index, weight=1 if index < columns else 0)
        container._flow_columns = columns
        for index, tile in enumerate(tiles):
            try:
                tile.grid(row=index // columns, column=index % columns,
                          padx=8, pady=8, sticky="n")
            except tk.TclError:
                return

    def _edit_installation(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if 0 <= index < len(installations):
            self._show_install_form(edit_index=index)

    def _delete_installation(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if 0 <= index < len(installations):
            installations.pop(index)
            settings.save(self.settings)
        self._show_installations()
        self._refresh_main()

    def _confirm_delete_installation(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if not (0 <= index < len(installations)):
            return
        name = str(installations[index].get("name") or
                   installations[index].get("version") or "this installation")
        win = tk.Toplevel(self.root)
        win.title("delete installation")
        win.configure(bg=theme.BG)
        if self.logo_img is not None:
            try:
                win.iconphoto(False, self.logo_img)
            except tk.TclError:
                pass
        win.minsize(380, 200)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        width, height = 420, 240
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        if rw <= 1 or rh <= 1:
            x, y = max((sw - width) // 2, 0), max((sh - height) // 2, 0)
        else:
            x = self.root.winfo_rootx() + max((rw - width) // 2, 0)
            y = self.root.winfo_rooty() + max((rh - height) // 2, 0)
        win.geometry(f"{width}x{height}+{x}+{y}")

        outer = tk.Frame(win, bg=theme.BG)
        outer.pack(fill="both", expand=True, padx=28, pady=28)

        tk.Label(outer, text=f"delete {name}?",
                 bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 15, "bold")).pack(anchor="w", pady=(0, 10))
        tk.Label(outer, text="this cannot be undone.",
                 bg=theme.BG, fg=theme.FG_DIM,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", fill="x",
                                                          pady=(0, 20))

        footer = tk.Frame(outer, bg=theme.BG)
        footer.pack(fill="x", anchor="e")
        cancel = make_button(footer, "cancel", command=win.destroy,
                             bg=theme.BG, fg=theme.FG, padx=16, pady=10)
        cancel.pack(side="left", padx=(0, 10))
        confirm = make_button(footer, "delete", command=lambda: (win.destroy(),
                                self._delete_installation(index)),
                              padx=16, pady=10)
        confirm.pack(side="left")
        try:
            win.lift()
            win.focus_set()
        except tk.TclError:
            pass

    def _build_installations(self, win: tk.Toplevel) -> None:
        self._manager_view = "list"
        win.grid_rowconfigure(0, weight=1)
        win.grid_columnconfigure(0, weight=1)
        win.grid_columnconfigure(1, weight=0)

        outer = tk.Frame(win, bg=theme.BG)
        outer.grid(row=0, column=0, sticky="nsew")

        header = tk.Frame(outer, bg=theme.BG)
        header.pack(fill="x", padx=24, pady=(18, 0))
        header.columnconfigure(0, weight=1)
        header.columnconfigure(2, weight=1)
        tk.Label(header, text="installations", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 16, "bold")).grid(row=0, column=1)

        actions = tk.Frame(outer, bg=theme.BG)
        actions.pack(fill="x", padx=24, pady=(18, 8))
        new_btn = tk.Label(actions, text="+  new installation", bg=theme.BG,
                           fg=theme.ACCENT, font=theme.BODY_FONT, cursor="hand2")
        new_btn.pack(side="left")
        new_btn.bind("<Button-1>", lambda _e: self._show_install_form())
        import_btn = tk.Label(actions, text="+  import", bg=theme.BG,
                              fg=theme.ACCENT, font=theme.BODY_FONT,
                              cursor="hand2")
        import_btn.pack(side="left", padx=(28, 0))
        import_btn.bind("<Button-1>", lambda _e: self._import_installation())

        area = tk.Frame(outer, bg=theme.BG)
        area.pack(fill="both", expand=True, padx=24, pady=(4, 16))
        vscroll = ttk.Scrollbar(area, orient="vertical")
        canvas = tk.Canvas(area, bg=theme.BG, highlightthickness=0,
                           yscrollcommand=vscroll.set)
        vscroll.configure(command=canvas.yview)
        vscroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        self._prune_scroll_canvases()
        self._scroll_canvases.add(canvas)
        inner = tk.Frame(canvas, bg=theme.BG)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))

        rows = self._manager_rows()
        tiles: list[tk.Frame] = []
        if not rows:
            tk.Label(inner, text="loading versions...", bg=theme.BG,
                     fg=theme.FG_DIM, font=theme.BODY_FONT).pack(anchor="w", pady=8)
        for row in rows:
            tiles.append(self._install_tile(inner, row))

        def on_inner_configure(_event):
            try:
                canvas.configure(scrollregion=canvas.bbox("all"))
            except tk.TclError:
                return
            self._flow_tiles(inner, tiles)

        inner.bind("<Configure>", on_inner_configure)
        self._flow_tiles(inner, tiles)

    def _show_install_form(self, edit_index: int | None = None) -> None:
        self._form_edit_index = edit_index
        self._render_manager(self._build_install_form)

    def _build_install_form(self, win: tk.Toplevel) -> None:
        self._manager_view = "form"
        win.grid_rowconfigure(0, weight=0)
        win.grid_rowconfigure(1, weight=1)
        win.grid_rowconfigure(2, weight=0)
        win.grid_columnconfigure(0, weight=1)
        win.grid_columnconfigure(1, weight=0)

        edit = None
        installations = self.settings.get("installations", [])
        if self._form_edit_index is not None and 0 <= self._form_edit_index < len(installations):
            edit = installations[self._form_edit_index]
        self._form_previous = {"version": str(edit.get("version") or ""),
                               "loader": str(edit.get("loader") or "none")} if edit else {}
        self._form_loader = str(edit.get("loader", "none")) if edit else "none"
        self._form_icon = str(edit.get("icon") or DEFAULT_ICON) if edit else DEFAULT_ICON

        header = tk.Frame(win, bg=theme.BG)
        header.grid(row=0, column=0, sticky="new")
        header.columnconfigure(0, weight=1)
        header.columnconfigure(2, weight=1)
        tk.Label(header, text="edit installation" if edit else "new installation",
                 bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 15, "bold")).grid(row=0, column=1, pady=(18, 0))
        back = tk.Label(header, text="×", bg=theme.BG, fg=theme.ACCENT,
                        font=("TkDefaultFont", 16), cursor="hand2")
        back.grid(row=0, column=2, sticky="e", pady=(18, 0))
        back.bind("<Button-1>", lambda _e: self._show_installations())

        body_wrap = tk.Frame(win, bg=theme.BG)
        body_wrap.grid(row=1, column=0, sticky="nsew")
        body_scroll = ttk.Scrollbar(body_wrap, orient="vertical")
        body_canvas = tk.Canvas(body_wrap, bg=theme.BG, highlightthickness=0,
                                yscrollcommand=body_scroll.set)
        body_scroll.configure(command=body_canvas.yview)
        body_scroll.pack(side="right", fill="y")
        body_canvas.pack(side="left", fill="both", expand=True)
        self._prune_scroll_canvases()
        self._scroll_canvases.add(body_canvas)
        body = tk.Frame(body_canvas, bg=theme.BG)
        body_window = body_canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>",
                  lambda e: body_canvas.configure(scrollregion=body_canvas.bbox("all")))
        body_canvas.bind("<Configure>",
                         lambda e: body_canvas.itemconfigure(body_window, width=e.width))
        self._form_canvas = body_canvas

        content = tk.Frame(body, bg=theme.BG)
        content.pack(fill="x", padx=28, pady=(20, 28))

        def section(text, top=0):
            tk.Label(content, text=text, bg=theme.BG, fg=theme.FG_DIM,
                     font=("TkDefaultFont", 10, "bold"), anchor="w").pack(
                anchor="w", pady=(top, 8))

        def divider(top=16, bottom=16):
            tk.Frame(content, height=1, bg=theme.BG_ACTIVE).pack(
                fill="x", pady=(top, bottom))

        def field_label(parent, text):
            return tk.Label(parent, text=text, bg=theme.BG, fg=theme.FG,
                            font=theme.BODY_FONT, anchor="w")

        def text_entry(parent, **kwargs):
            return tk.Entry(
                parent, bg=theme.BG_ACTIVE, fg=theme.FG,
                insertbackground=theme.FG, font=theme.BODY_FONT,
                relief="flat", highlightthickness=1,
                highlightbackground=theme.BG_SIDEBAR,
                highlightcolor=theme.ACCENT, selectbackground=theme.ACCENT,
                selectforeground=theme.BUTTON_FG, **kwargs)

        section("installation")
        identity = tk.Frame(content, bg=theme.BG)
        identity.pack(fill="x", pady=(0, 16))
        identity.columnconfigure(1, weight=1)

        self._form_icon_box = tk.Frame(
            identity, width=FORM_ICON_SIZE + 16, height=FORM_ICON_SIZE + 16,
            bg=theme.BG_ACTIVE, highlightthickness=1,
            highlightbackground=theme.BG_SIDEBAR, cursor="hand2")
        self._form_icon_box.grid(row=0, column=0, sticky="n", padx=(0, 18))
        self._form_icon_box.pack_propagate(False)
        self._form_icon_img = None
        self._form_icon_box.bind("<Button-1>", self._form_open_icon_selector)
        self._form_refresh_icon()

        name_cell = tk.Frame(identity, bg=theme.BG)
        name_cell.grid(row=0, column=1, sticky="ew")
        field_label(name_cell, "name").pack(anchor="w", pady=(0, 4))
        name_wrap = tk.Frame(name_cell, bg=theme.BG)
        name_wrap.pack(fill="x")
        self._form_name = text_entry(name_wrap)
        self._form_name.pack(fill="x", ipady=8)
        ghost = tk.Label(name_wrap, text="unnamed installation",
                         bg=theme.BG_ACTIVE, fg=theme.FG_DIM,
                         font=theme.BODY_FONT)
        ghost.place(relx=0, rely=0.5, relheight=1, x=10, anchor="w")
        tk.Label(identity, text="click the icon to change it", bg=theme.BG,
                 fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                 anchor="w").grid(row=1, column=1, sticky="w", pady=(4, 0))

        def name_changed(_event=None):
            if self._form_name.get():
                ghost.place_forget()
            else:
                ghost.place(relx=0, rely=0.5, relheight=1, x=10, anchor="w")

        self._form_name.bind("<KeyRelease>", name_changed)
        self._form_name.bind("<FocusIn>", lambda _e: ghost.place_forget())
        self._form_name.bind("<FocusOut>", lambda _e: name_changed())
        ghost.bind("<Button-1>", lambda _e: (ghost.place_forget(),
                                             self._form_name.focus_set()))
        ghost.configure(cursor="xterm")

        divider()

        section("game version")
        tabs = tk.Frame(content, bg=theme.BG)
        tabs.pack(fill="x", pady=(0, 10))
        self._form_loader_tabs: dict[str, tk.Label] = {}
        for key, text in (("none", "vanilla"), ("forge", "forge"),
                          ("fabric", "fabric"), ("quilt", "quilt"),
                          ("neoforge", "neoforge")):
            tab = tk.Label(tabs, text=text, bg=theme.BG_ACTIVE, fg=theme.FG_DIM,
                           font=("TkDefaultFont", 12), padx=14, pady=6,
                           cursor="hand2", highlightthickness=1,
                           highlightbackground=theme.BG_SIDEBAR)
            tab.pack(side="left", padx=(0, 6))
            if edit is None:
                tab.bind("<Button-1>", lambda _e, k=key: self._form_set_loader(k))
            else:
                tab.configure(cursor="")
            self._form_loader_tabs[key] = tab

        self._form_version_label = tk.Label(content, text="version",
                                            bg=theme.BG, fg=theme.FG,
                                            font=theme.BODY_FONT, anchor="w")
        self._form_version_label.pack(anchor="w", pady=(0, 6))
        combo_row = tk.Frame(content, bg=theme.BG)
        combo_row.pack(fill="x", pady=(0, 10))
        self._form_type_box = ttk.Combobox(
            combo_row, state="readonly", font=theme.BODY_FONT, width=12,
            values=["release", "snapshot", "old_beta", "old_alpha", "all"])
        self._form_type_box.set("release")
        self._form_type_box.bind("<<ComboboxSelected>>",
                                 lambda _e: self._form_refresh_versions())
        self._form_version_box = ttk.Combobox(combo_row, state="readonly",
                                              font=theme.BODY_FONT)
        self._form_version_box.bind("<<ComboboxSelected>>",
                                    lambda _e: self._form_loader_changed_version())

        self._form_loaderver_row = tk.Frame(content, bg=theme.BG)
        self._form_loaderver_label = tk.Label(
            self._form_loaderver_row, text="modloader version", bg=theme.BG,
            fg=theme.FG, font=theme.BODY_FONT, anchor="w")
        self._form_loaderver_box = ttk.Combobox(
            self._form_loaderver_row, state="readonly", font=theme.BODY_FONT)
        self._form_loaderver_box.bind(
            "<<ComboboxSelected>>",
            lambda _e: self._form_pick_loader_version(self._form_loaderver_box.get()))

        self._form_error = tk.Label(content, text="", bg=theme.BG,
                                    fg=theme.ERROR, font=("TkDefaultFont", 11),
                                    anchor="w")
        self._form_error.pack(anchor="w", fill="x", pady=(0, 8))

        self._form_modmenu = tk.BooleanVar(value=False)
        self._form_modmenu_check = tk.Checkbutton(
            content, text="install mod menu", variable=self._form_modmenu,
            bg=theme.BG, fg=theme.FG, selectcolor=theme.BG_ACTIVE,
            activebackground=theme.BG, activeforeground=theme.FG,
            font=theme.BODY_FONT, highlightthickness=0, relief="flat",
            cursor="hand2", anchor="w")
        self._form_modmenu_check.pack(anchor="w", pady=(0, 8))

        divider()

        section("performance")
        ram_cell = tk.Frame(content, bg=theme.BG)
        ram_cell.pack(fill="x", pady=(0, 14))
        field_label(ram_cell, "ram (mb)").pack(anchor="w", pady=(0, 4))
        self._form_ram = text_entry(ram_cell)
        self._form_ram.pack(fill="x", ipady=8)

        java_cell = tk.Frame(content, bg=theme.BG)
        java_cell.pack(fill="x", pady=(0, 14))
        field_label(java_cell, "java path").pack(anchor="w", pady=(0, 4))
        java_row = tk.Frame(java_cell, bg=theme.BG)
        java_row.pack(fill="x")
        self._form_java = text_entry(java_row)
        self._form_java.pack(side="left", fill="x", expand=True, ipady=8)
        self._form_java_browse = tk.Label(
            java_row, text="\u2026", bg=theme.BG_ACTIVE, fg=theme.FG,
            font=theme.BODY_FONT, padx=10, pady=7, cursor="hand2")
        self._form_java_browse.pack(side="left", padx=(6, 0))
        self._form_java_browse.bind("<Button-1>", lambda _e: self._form_browse_java())
        self._form_java_detect = tk.Label(
            java_row, text="detect", bg=theme.BG_ACTIVE, fg=theme.FG,
            font=theme.BODY_FONT, padx=10, pady=7, cursor="hand2")
        self._form_java_detect.pack(side="left", padx=(6, 0))
        self._form_java_detect.bind("<Button-1>", lambda _e: self._form_detect_java())
        tk.Label(java_cell, text="leave empty to use the launcher defaults",
                 bg=theme.BG, fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                 anchor="w").pack(anchor="w", pady=(4, 0))

        jvm_cell = tk.Frame(content, bg=theme.BG)
        jvm_cell.pack(fill="x")
        field_label(jvm_cell, "jvm arguments").pack(anchor="w", pady=(0, 4))
        jvm_row = tk.Frame(jvm_cell, bg=theme.BG)
        jvm_row.pack(fill="x")
        self._form_jvm_args = text_entry(jvm_row)
        self._form_jvm_args.pack(fill="x", expand=True, ipady=8)
        tk.Label(jvm_cell, text="extra JVM args, e.g. -XX:+UseG1GC -Dfoo=bar",
                 bg=theme.BG, fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                 anchor="w").pack(anchor="w", pady=(4, 0))

        footer = tk.Frame(win, bg=theme.BG_ACTIVE, highlightthickness=1,
                          highlightbackground=theme.BG_SIDEBAR)
        footer.grid(row=2, column=0, sticky="ew")
        make_button(footer, "export", command=self._export_installation,
                    bg=theme.BG, fg=theme.FG, padx=16, pady=10).pack(
            side="left", padx=16, pady=12)
        save = make_button(footer, "save", command=self._form_save)
        save.pack(side="right", padx=16, pady=12)

        if edit is not None:
            self._form_name.insert(0, str(edit.get("name", "")))
            name_changed()
            self._form_modmenu.set(bool(edit.get("modmenu", True)))
            memory = int(edit.get("memory_mb") or 0)
            if memory > 0:
                self._form_ram.insert(0, str(memory))
            java_path = str(edit.get("java_path") or "")
            if java_path:
                self._form_java.insert(0, java_path)
            jvm_args = str(edit.get("jvm_args") or "")
            if jvm_args:
                self._form_jvm_args.insert(0, jvm_args)
            self._form_loaderver_wanted = (
                {self._form_loader: str(edit.get("loader_version", ""))}
                if self._form_loader != "none" else {})
        else:
            stored_memory = int(self.settings.get("memory_mb") or 0)
            if stored_memory > 0:
                self._form_ram.insert(0, str(stored_memory))
            stored_java = str(self.settings.get("java_path") or "")
            if stored_java:
                self._form_java.insert(0, stored_java)
            stored_jvm_args = str(self.settings.get("jvm_args") or "")
            if stored_jvm_args:
                self._form_jvm_args.insert(0, stored_jvm_args)
            stored_loader = str(self.settings.get("loader") or "none")
            stored_version = str(self.settings.get("loader_version") or "")
            self._form_loaderver_wanted = (
                {stored_loader: stored_version}
                if stored_version and stored_loader != "none" else {})
        self._form_loaderver_owner = ""
        self._form_set_loader(self._form_loader, defaults=edit is None)
        self._form_refresh_versions()
        if edit is not None:
            wanted = str(edit.get("version", ""))
            if wanted not in list(self._form_version_box.cget("values") or []):
                self._form_type_box.set("all")
                self._form_refresh_versions()
            if wanted in list(self._form_version_box.cget("values") or []):
                self._form_version_box.set(wanted)

    def _form_layout_version_row(self) -> None:
        for widget in (self._form_type_box, self._form_version_box):
            widget.pack_forget()
        self._form_loaderver_row.pack_forget()
        for widget in (self._form_loaderver_label, self._form_loaderver_box):
            widget.pack_forget()
        if getattr(self, "_form_loader", "none") == "none":
            self._form_version_label.configure(text="version")
            self._form_type_box.pack(side="left", fill="x", expand=True,
                                     padx=(0, 6), ipady=4)
            self._form_version_box.pack(side="left", fill="x", expand=True, ipady=4)
        else:
            self._form_version_label.configure(text="minecraft version")
            self._form_version_box.pack(side="left", fill="x", expand=True, ipady=4)
            self._form_loaderver_row.pack(fill="x", pady=(0, 16),
                                          before=self._form_error)
            self._form_loaderver_label.pack(anchor="w", pady=(0, 6))
            self._form_loaderver_box.pack(fill="x", ipady=4)

    def _form_set_loader(self, key: str, defaults: bool = True) -> None:
        self._form_loader = key
        for name, tab in self._form_loader_tabs.items():
            active = name == key
            tab.configure(fg=theme.FG if active else theme.FG_DIM,
                          highlightbackground=theme.ACCENT if active else theme.BG_SIDEBAR)
        self._form_layout_version_row()
        if key == "none":
            self._form_modmenu.set(False)
            self._form_modmenu_check.configure(state="disabled")
        else:
            if key in ("forge", "neoforge"):
                self._form_modmenu.set(False)
                self._form_modmenu_check.configure(state="disabled")
            else:
                if defaults:
                    self._form_modmenu.set(True)
                self._form_modmenu_check.configure(state="normal")
            self._form_refresh_loader_versions()

    def _form_refresh_versions(self) -> None:
        if self._form_version_box is None:
            return
        loader = getattr(self, "_form_loader", "none")
        if loader == "none":
            wanted_type = self._form_type_box.get() or "release"
            if wanted_type == "all":
                ids = list(self.all_versions)
            else:
                ids = [info["id"] for info in self.version_infos
                       if info.get("type") == wanted_type]
                if not ids:
                    ids = list(self.all_versions)
        else:
            wanted_type = "minecraft"
            ids = list(self.all_versions)
        support = None if loader == "none" else self.loader_support.get(loader)
        if support is not None:
            allowed = set(support)
            ids = [version for version in ids if version in allowed]
        self._form_version_box.configure(values=ids)
        current = self._form_version_box.get()
        if current not in ids:
            stored = str(self.settings.get("version") or "")
            self._form_version_box.set(stored if stored in ids else (ids[0] if ids else ""))
        message = str(self._form_error.cget("text") or "")
        if not ids and loader != "none":
            self._form_error.configure(text=f"no {loader} builds for {wanted_type}")
        elif message.startswith("no "):
            self._form_error.configure(text="")
        if loader != "none":
            self._form_refresh_loader_versions()

    def _form_loader_changed_version(self) -> None:
        self._form_refresh_loader_versions()

    def _form_pick_loader_version(self, value: str) -> None:
        self._form_loaderver_wanted[self._form_loader] = value

    def _form_refresh_loader_versions(self) -> None:
        box = getattr(self, "_form_loaderver_box", None)
        if box is None:
            return
        loader = getattr(self, "_form_loader", "none")
        if loader == "none":
            return
        version = self._form_version_box.get() if self._form_version_box else ""
        if not version:
            box.configure(values=[])
            box.set("")
            return
        if self._form_loaderver_owner != loader:
            box.configure(values=[])
            box.set("")
        key = (loader, version)
        cached = self.loader_version_cache.get(key)
        if cached is not None:
            self._apply_loader_versions(cached)
            return
        if key in self._loading_loader_versions:
            return
        self._loading_loader_versions.add(key)

        def work() -> None:
            self._ui(self._dispatch, "log", ("info", f"fetching the {loader} version list "
                                            f"for {version}..."))
            found, error = fetch_loader_versions(loader, version)
            if error:
                self._ui(self._dispatch, "log", ("warning",
                                        f"could not fetch the {loader} version list: {error}"))
            elif not found:
                self._ui(self._dispatch, "log", ("warning",
                                        f"no {loader} loader versions for {version}"))
            else:
                self._ui(self._dispatch, "log", ("info",
                                        f"got {len(found)} {loader} versions for {version}"))
            self._loading_loader_versions.discard(key)
            self._ui(self._dispatch, "loader_versions", {"loader": loader, "version": version,
                                                "versions": found})

        threading.Thread(target=work, daemon=True).start()

    def _set_loader_versions(self, payload: dict) -> None:
        loader = str(payload.get("loader", ""))
        version = str(payload.get("version", ""))
        versions = list(payload.get("versions") or [])
        self.loader_version_cache[(loader, version)] = versions
        if self._manager_view != "form" or self._form_loader != loader:
            return
        if self._form_version_box is None or self._form_version_box.get() != version:
            return
        self._apply_loader_versions(versions)

    def _apply_loader_versions(self, versions: list) -> None:
        box = getattr(self, "_form_loaderver_box", None)
        if box is None:
            return
        loader = getattr(self, "_form_loader", "none")
        box.configure(values=versions)
        current = box.get()
        if current and current in versions and self._form_loaderver_owner == loader:
            return
        wanted = self._form_loaderver_wanted.get(loader, "")
        if wanted and wanted in versions:
            box.set(wanted)
        else:
            box.set(versions[0] if versions else "")
        self._form_loaderver_owner = loader

    def _form_browse_java(self) -> None:
        options = {
            "title": "choose the java executable",
            "filetypes": [("java executable", "java*"),
                          ("all files", "*.*")],
        }
        current = str(self._form_java.get() or "").strip()
        if current:
            directory = os.path.dirname(current)
            if directory:
                options["initialdir"] = directory
        path = filedialog.askopenfilename(**options)
        if not path:
            return
        self._form_java.delete(0, "end")
        self._form_java.insert(0, path)

    def _form_detect_java(self) -> None:
        paths = core.detect_java_paths()
        if not paths:
            self._append_log("no java installations detected", "warning")
            return
        if len(paths) == 1:
            self._form_java.delete(0, "end")
            self._form_java.insert(0, paths[0])
            ver = core.get_java_version(paths[0])
            self._append_log(f"detected java: {paths[0]}" + (f" ({ver})" if ver else ""), "info")
            return

        win = tk.Toplevel(self.root)
        win.title("select java")
        win.configure(bg=theme.BG)
        win.transient(self.root)
        self._grab_when_ready(win)
        win.geometry("720x320")
        tk.Label(win, text="detected java installations", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold")).pack(anchor="w", padx=16, pady=(14, 8))
        listbox = tk.Listbox(win, bg=theme.BG_ACTIVE, fg=theme.FG,
                             selectbackground=theme.ACCENT, selectforeground=theme.BUTTON_FG,
                             activestyle="none", highlightthickness=0, relief="flat",
                             font=("TkDefaultFont", 11))
        listbox.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        for path in paths:
            ver = core.get_java_version(path)
            label = f"{path}" + (f"  [{ver}]" if ver else "")
            listbox.insert("end", label)
        listbox.selection_set(0)

        def pick(_event=None):
            sel = listbox.curselection()
            if not sel:
                return
            path = paths[int(sel[0])]
            self._form_java.delete(0, "end")
            self._form_java.insert(0, path)
            ver = core.get_java_version(path)
            self._append_log(f"selected java: {path}" + (f" ({ver})" if ver else ""), "info")
            try:
                win.destroy()
            except tk.TclError:
                pass

        btns = tk.Frame(win, bg=theme.BG)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        make_button(btns, "select", command=pick).pack(side="right")
        make_button(btns, "cancel", command=win.destroy,
                    bg=theme.BG_ACTIVE, fg=theme.FG).pack(side="right", padx=(0, 8))
        listbox.bind("<Double-Button-1>", pick)

    def _form_refresh_icon(self) -> None:
        box = getattr(self, "_form_icon_box", None)
        if box is None:
            return
        for child in box.winfo_children():
            child.destroy()
        image = load_icon(getattr(self, "_form_icon", DEFAULT_ICON), FORM_ICON_SIZE)
        self._form_icon_img = image
        label = tk.Label(box, image=image, text="" if image is not None else "no icon",
                         bg=theme.BG_ACTIVE, fg=theme.FG_DIM, cursor="hand2")
        label.place(relx=0.5, rely=0.5, anchor="center")
        label.bind("<Button-1>", self._form_open_icon_selector)

    def _form_open_icon_selector(self, _event=None) -> None:
        self._open_icon_selector(self._form_pick_icon,
                                 current=getattr(self, "_form_icon", DEFAULT_ICON))

    def _form_pick_icon(self, name: str) -> None:
        self._form_icon = name
        self._form_refresh_icon()

    def _form_values(self) -> dict | None:
        version = self._form_version_box.get() if self._form_version_box else ""
        if not version:
            self._form_error.configure(text="pick a version")
            return None
        loader = getattr(self, "_form_loader", "none")
        memory = str(self._form_ram.get() or "").strip()
        if memory and not memory.isdigit():
            self._form_error.configure(text="ram must be a number of megabytes")
            return None
        java_path = str(self._form_java.get() or "").strip()
        jvm_args = str(getattr(self, "_form_jvm_args", None).get() if getattr(self, "_form_jvm_args", None) is not None else "").strip()
        if jvm_args:
            try:
                shlex.split(jvm_args, posix=os.name != "nt")
            except ValueError:
                self._form_error.configure(text="jvm arguments have invalid quoting")
                return None
        loader_version = ""
        if loader != "none" and getattr(self, "_form_loaderver_box", None) is not None:
            loader_version = str(self._form_loaderver_box.get() or "")
        name = self._form_name.get().strip()
        if not name:
            name = version if loader == "none" else f"{loader} {version}"
        self._form_error.configure(text="")
        edit = None
        installations = self.settings.get("installations", [])
        if self._form_edit_index is not None and 0 <= self._form_edit_index < len(installations):
            edit = installations[self._form_edit_index]
        installation_id = str(edit.get("id") or uuid.uuid4().hex[:16]) if edit else uuid.uuid4().hex[:16]
        return {
            "id": installation_id,
            "name": name,
            "version": version,
            "loader": loader,
            "loader_version": loader_version,
            "icon": str(getattr(self, "_form_icon", DEFAULT_ICON)),
            "memory_mb": int(memory) if memory else 0,
            "java_path": java_path,
            "jvm_args": jvm_args,
            "modmenu": bool(self._form_modmenu.get()),
            "managed_mods": list(getattr(self, "_form_managed_mods", None) or
                                  (edit or {}).get("managed_mods") or []),
            "managed_resourcepacks": list(
                getattr(self, "_form_managed_resourcepacks", None) or
                (edit or {}).get("managed_resourcepacks") or []),
            "managed_shaders": list(
                getattr(self, "_form_managed_shaders", None) or
                (edit or {}).get("managed_shaders") or []),
            "mod_pins": dict((edit or {}).get("mod_pins") or {}),
        }

    def _form_save(self) -> None:
        installation = self._form_values()
        if installation is None:
            return
        version = installation["version"]
        loader = installation["loader"]
        loader_version = installation["loader_version"]
        name = installation["name"]
        modmenu = installation["modmenu"]
        installations = self.settings.setdefault("installations", [])
        if self._form_edit_index is not None and 0 <= self._form_edit_index < len(installations):
            installations[self._form_edit_index] = installation
        else:
            installations.append(installation)
        self._form_edit_index = None
        install_id = str(installation.get("id") or "")
        previous = self._form_previous or {}
        mods_changed = (previous.get("version") != version or
                        previous.get("loader") != loader)
        self.settings.update({
            "version": version,
            "loader": loader,
            "loader_version": loader_version,
            "memory_mb": installation["memory_mb"],
            "java_path": installation["java_path"],
            "jvm_args": installation.get("jvm_args", ""),
            "modmenu": modmenu,
        })
        if install_id:
            self.settings["selected_install_id"] = install_id
            self._selected_install_id = install_id
        self.current_version = version
        self._sidebar_key = (name, version)
        settings.save(self.settings)
        managed = {
            "mod": installation["managed_mods"],
            "resourcepack": installation["managed_resourcepacks"],
            "shader": installation["managed_shaders"],
        }
        if mods_changed and any(managed.values()):
            threading.Thread(
                target=self._refresh_managed_mods_work,
                args=(install_id, version, loader, managed),
                daemon=True).start()
        self._show_installations()
        self._refresh_main()

    def _refresh_managed_mods_work(self, install_id: str, version: str,
                                    loader: str, managed: dict) -> None:
        log = lambda msg, level="info": self._ui(self._dispatch, "log", (level, msg))
        if not install_id or not any(managed.values()):
            return
        game_dir, mods_dir, rp_dir, shader_dir = self._game_dirs({"id": install_id})
        targets = (("mod", mods_dir, core.refresh_managed_mods, "mod(s)"),
                   ("resourcepack", rp_dir, core.refresh_managed_resourcepacks,
                    "resource pack(s)"),
                   ("shader", shader_dir, core.refresh_managed_shaders,
                    "shader(s)"))
        try:
            pins = None
            for inst in self.settings.get("installations", []):
                if str(inst.get("id")) == install_id:
                    pins = dict(inst.get("mod_pins") or {})
                    break
            for kind, dest_dir, refresher, label in targets:
                slugs = list(managed.get(kind) or [])
                if not slugs:
                    continue
                log(f"updating {len(slugs)} {label} for {version}...")
                if kind == "mod":
                    refresher(dest_dir, slugs, version, loader, log=log,
                              pins=pins)
                else:
                    refresher(dest_dir, slugs, version, loader, log=log)
            log("mods updated")
        except Exception as exc:
            log(f"could not update mods: {exc}", "error")

    def _coerce_installation(self, data) -> dict | None:
        if not isinstance(data, dict):
            return None
        version = str(data.get("version") or "")
        loader = str(data.get("loader") or "none")
        if not version or loader not in ("none", "forge", "fabric", "quilt",
                                         "neoforge"):
            return None
        name = str(data.get("name") or "").strip()
        if not name:
            name = version if loader == "none" else f"{loader} {version}"
        icon = str(data.get("icon") or DEFAULT_ICON)
        if icon not in ICON_NAMES:
            icon = DEFAULT_ICON
        try:
            memory_mb = int(data.get("memory_mb") or 0)
        except (TypeError, ValueError):
            memory_mb = 0
        if memory_mb < 0:
            memory_mb = 0
        return {
            "id": uuid.uuid4().hex[:16],
            "name": name,
            "version": version,
            "loader": loader,
            "loader_version": str(data.get("loader_version") or ""),
            "icon": icon,
            "memory_mb": memory_mb,
            "java_path": str(data.get("java_path") or ""),
            "jvm_args": str(data.get("jvm_args") or ""),
            "modmenu": bool(data.get("modmenu", True)),
            "managed_mods": list(data.get("managed_mods") or []),
            "managed_resourcepacks": list(data.get("managed_resourcepacks") or []),
            "managed_shaders": list(data.get("managed_shaders") or []),
            "mod_pins": dict(data.get("mod_pins") or {}),
        }

    def _import_installation(self) -> None:
        path = filedialog.askopenfilename(
            title="import installation",
            filetypes=[("json files", "*.json"), ("all files", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            self._append_log(f"could not import installation: {exc}", "error")
            return
        installation = self._coerce_installation(data)
        if installation is None:
            self._append_log("could not import installation: not an installation file",
                             "error")
            return
        self.settings.setdefault("installations", []).append(installation)
        settings.save(self.settings)
        self._append_log(f"imported installation {installation['name']}", "info")
        if self._manager_view == "list" and self.manager_win is not None:
            self._show_installations()
        self._refresh_main()

    def _tile_menu(self, event, index: int) -> None:
        installations = self.settings.get("installations", [])
        if not (0 <= index < len(installations)):
            return
        self._unpost_tile_menu()
        menu = tk.Menu(tearoff=0, bg=theme.BG_ACTIVE, fg=theme.FG,
                       activebackground=theme.ACCENT,
                       activeforeground=theme.BUTTON_FG,
                       font=theme.BODY_FONT, relief="flat", borderwidth=1)
        menu.add_command(label="edit",
                         command=lambda: self._menu_action(
                             self._edit_installation, index))
        menu.add_command(label="duplicate",
                         command=lambda: self._menu_action(
                             self._duplicate_installation, index))
        menu.add_command(label="open folder",
                         command=lambda: self._menu_action(
                             self._open_installation_folder, index))
        menu.add_command(label="export",
                         command=lambda: self._menu_action(
                             self._export_installation_index, index))
        menu.add_command(label="repair",
                         command=lambda: self._menu_action(
                             self._repair_installation, index))
        menu.add_separator()
        menu.add_command(label="delete",
                          command=lambda: self._menu_action(
                              self._confirm_delete_installation, index))
        self._tile_menu_widget = menu
        try:
            menu.post(event.x_root, event.y_root)
        except tk.TclError:
            self._tile_menu_widget = None

    def _select_all(self, event=None) -> str | None:
        widget = getattr(event, "widget", None)
        if widget is None:
            return None
        if not isinstance(widget, (tk.Entry, tk.Text)):
            try:
                if widget.winfo_class() not in ("Entry", "Text", "TEntry"):
                    return None
            except tk.TclError:
                return None
        try:
            widget.select_range(0, "end")
            widget.icursor(0)
            return "break"
        except tk.TclError:
            return None

    def _menu_action(self, action, index: int) -> None:
        self._unpost_tile_menu(destroy=False)
        action(index)

    def _unpost_tile_menu(self, event=None, destroy: bool = True) -> None:
        menu = self._tile_menu_widget
        if menu is None:
            return
        if event is not None and isinstance(getattr(event, "widget", None), tk.Menu):
            return
        self._tile_menu_widget = None
        try:
            menu.unpost()
        except tk.TclError:
            pass
        if destroy:
            try:
                menu.destroy()
            except tk.TclError:
                pass

    def _installation_game_dir(self, installation: dict) -> str:
        loader = str(installation.get("loader") or "none")
        install_id = str(installation.get("id") or "").strip()
        version = str(installation.get("version") or "").strip()
        if loader == "none":
            return self.mc_dir
        return core.instance_dir(self.mc_dir, install_id or version)

    def _open_installation_folder(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if not (0 <= index < len(installations)):
            return
        self._open_path(self._installation_game_dir(installations[index]), create_dir=True)

    def _export_installation_index(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if 0 <= index < len(installations):
            self._write_installation_json(dict(installations[index]))

    def _write_installation_json(self, installation: dict) -> None:
        path = filedialog.asksaveasfilename(
            title="export installation",
            defaultextension=".json",
            initialfile=f"{installation.get('name', 'installation')}.json",
            filetypes=[("json files", "*.json"), ("all files", "*.*")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(installation, handle, indent=2)
        except OSError as exc:
            self._form_error.configure(text=f"could not export: {exc}")
            return
        self._append_log(f"exported installation "
                         f"{installation.get('name', '')} to {path}", "info")

    def _export_installation(self) -> None:
        installation = self._form_values()
        if installation is None:
            return
        self._write_installation_json(installation)

    def _duplicate_installation(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if not (0 <= index < len(installations)):
            return
        copy = dict(installations[index])
        for key in ("managed_mods", "managed_resourcepacks", "managed_shaders"):
            copy[key] = list(copy.get(key) or [])
        copy["mod_pins"] = dict(copy.get("mod_pins") or {})
        copy["name"] = f"{copy.get('name') or copy.get('version')} copy"
        copy["id"] = uuid.uuid4().hex[:16]
        installations.insert(index + 1, copy)
        settings.save(self.settings)
        self._append_log(f"duplicated installation {copy['name']}", "info")
        if self._manager_view == "list" and self.manager_win is not None:
            self._show_installations()
        self._refresh_main()

    def _build_login(self) -> None:
        self._view = "login"
        root = self.root
        root.title("nyxlauncher")
        self._window_size()
        root.configure(bg=theme.BG)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.grid_rowconfigure(0, weight=1)
        root.grid_columnconfigure(0, weight=1)
        root.grid_columnconfigure(1, weight=0)
        root.bind("<Configure>", self._on_login_configure)

        bg_label = tk.Label(root, bg=theme.BG)
        bg_label.grid(row=0, column=0, sticky="nsew")
        self.login_bg_label = bg_label
        self._login_bg_size = None
        self._set_login_background()

        card = tk.Frame(root, bg=theme.BG_ACTIVE, highlightthickness=1,
                        highlightbackground=theme.BG_SIDEBAR)
        card.grid(row=0, column=0)

        inner = tk.Frame(card, bg=theme.BG_ACTIVE)
        inner.pack(padx=32, pady=32)

        logo_row = tk.Frame(inner, bg=theme.BG_ACTIVE)
        logo_row.pack(anchor="center", pady=(0, 24))
        if self.logo_img is not None:
            tk.Label(logo_row, image=self.logo_img, bg=theme.BG_ACTIVE).pack(
                side="left", padx=(0, 14))
        else:
            tk.Label(logo_row, text="logo goes here", bg=theme.BG_ACTIVE,
                     fg=theme.FG_DIM, font=("TkDefaultFont", 11)).pack(
                side="left", padx=(0, 14))
        tk.Label(logo_row, text="nyx", bg=theme.BG_ACTIVE, fg=theme.ACCENT,
                 font=("TkDefaultFont", 22, "bold")).pack(side="left")
        tk.Label(logo_row, text="launcher", bg=theme.BG_ACTIVE, fg=theme.FG,
                 font=("TkDefaultFont", 22, "bold")).pack(side="left")

        tk.Label(inner, text="username", bg=theme.BG_ACTIVE, fg=theme.FG,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", pady=(6, 2))
        self.login_entry = tk.Entry(inner, width=36, bg=theme.BG, fg=theme.FG,
                                    insertbackground=theme.FG, font=theme.BODY_FONT,
                                    relief="flat", highlightthickness=1,
                                    highlightbackground=theme.BG_SIDEBAR,
                                    highlightcolor=theme.ACCENT)
        self.login_entry.pack(anchor="w", ipady=8, pady=(0, 6))

        self.login_error = tk.Label(inner, text="", bg=theme.BG_ACTIVE,
                                    fg=theme.ERROR, font=("TkDefaultFont", 11),
                                    anchor="w")
        self.login_error.pack(anchor="w", fill="x")

        tk.Label(inner, text="skins", bg=theme.BG_ACTIVE, fg=theme.FG,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", pady=(8, 2))
        self._login_skin_provider = tk.StringVar(
            value=str(self.settings.get("skin_provider", "sklauncher")))
        for value, label in (("sklauncher", "sklauncher"), ("elyby", "ely.by"), ("none", "none")):
            tk.Radiobutton(
                inner, text=label, variable=self._login_skin_provider, value=value,
                bg=theme.BG_ACTIVE, fg=theme.FG, selectcolor=theme.BG,
                activebackground=theme.BG_ACTIVE, activeforeground=theme.FG,
                font=theme.BODY_FONT, highlightthickness=0, relief="flat",
                cursor="hand2", anchor="w").pack(anchor="w")

        make_button(inner, "login", command=self._do_login).pack(
            anchor="w", fill="x", pady=(12, 14))

        self.login_entry.bind("<Return>", lambda _e: self._do_login())
        self.login_entry.focus_set()

    def _do_login(self) -> None:
        name = self.login_entry.get().strip()
        if not USERNAME_RE.match(name):
            self.login_error.configure(text="1-16 letters, digits or underscores")
            return
        provider = str(getattr(self, "_login_skin_provider", tk.StringVar(value="sklauncher")).get())
        if provider not in ("sklauncher", "elyby", "none"):
            provider = "sklauncher"
        self.settings["username"] = name
        self.settings["skin_provider"] = provider
        self.settings["logged_in"] = True
        settings.save(self.settings)
        self._show_main()

    def _make_play_button(self, parent) -> tk.Frame:
        frame = tk.Frame(parent, bg=theme.ACCENT, cursor="hand2")
        main = tk.Label(frame, text="play", bg=theme.ACCENT, fg=theme.BUTTON_FG,
                        font=("TkDefaultFont", 16, "bold"))
        sub = tk.Label(frame, text="", bg=theme.ACCENT, fg=theme.BUTTON_FG,
                       font=("TkDefaultFont", 10))
        main.pack(pady=(12, 0))
        sub.pack(pady=(2, 12))
        self._play_widgets = [frame, main, sub]
        self.play_subtitle = sub

        def press(_event):
            dark = theme.darken(theme.ACCENT)
            for widget in self._play_widgets:
                widget.configure(bg=dark)

        def release(_event):
            bg = theme.darken(theme.ACCENT) if self.busy else theme.ACCENT
            for widget in self._play_widgets:
                widget.configure(bg=bg)
            self._on_play()

        for widget in self._play_widgets:
            widget.bind("<ButtonPress-1>", press)
            widget.bind("<ButtonRelease-1>", release)
        return frame

    def _update_play_subtitle(self) -> None:
        if not hasattr(self, "play_subtitle"):
            return
        version = self.current_version
        loader = str(self.settings.get("loader", "none"))
        if not version:
            text = "pick a version"
        elif loader and loader != "none":
            text = f"{loader} {version}"
        else:
            text = version
        self.play_subtitle.configure(text=text)

    def _set_play_status(self, text: str) -> None:
        if hasattr(self, "play_subtitle"):
            try:
                self.play_subtitle.configure(text=text)
            except tk.TclError:
                pass
        label = getattr(self, "status_label", None)
        if label is not None:
            try:
                label.configure(text=text)
            except tk.TclError:
                pass

    def _build_main(self) -> None:
        self._view = "main"
        root = self.root
        root.title("nyxlauncher")
        self._window_size()
        root.configure(bg=theme.BG)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind("<Configure>", self._on_main_configure)

        root.rowconfigure(0, weight=1)

        sidebar = tk.Frame(root, bg=theme.BG_SIDEBAR)
        sidebar.grid(row=0, column=0, sticky="ns")
        self.sidebar = sidebar

        sash = tk.Frame(root, bg=theme.BG_SIDEBAR, width=SIDEBAR_SASH_WIDTH)
        sash.grid(row=0, column=1, sticky="ns")
        try:
            sash.configure(cursor="sb_h_double_arrow")
        except tk.TclError:
            sash.configure(cursor="hand2")
        sash.bind("<Enter>", lambda _e: self._paint_sidebar_sash(True))
        sash.bind("<Leave>", lambda _e: self._paint_sidebar_sash(False))
        sash.bind("<ButtonPress-1>", self._start_sidebar_resize)
        sash.bind("<B1-Motion>", self._drag_sidebar_resize)
        sash.bind("<ButtonRelease-1>", self._end_sidebar_resize)
        self.sidebar_sash = sash
        self._apply_layout()

        logo_row = tk.Frame(sidebar, bg=theme.BG_SIDEBAR)
        logo_row.pack(fill="x", padx=18, pady=(24, 16))
        logo_row.columnconfigure(0, weight=0)
        logo_row.columnconfigure(1, weight=1)
        self.logo_image_label = None
        if self.logo_small is not None:
            self.logo_image_label = tk.Label(logo_row, image=self.logo_small,
                                             bg=theme.BG_SIDEBAR)
            self.logo_image_label.grid(row=0, column=0, sticky="w")
        self.logo_text_frame = tk.Frame(logo_row, bg=theme.BG_SIDEBAR)
        self.logo_text_frame.grid(row=0, column=1, sticky="w")
        self.logo_text_labels = [
            tk.Label(self.logo_text_frame, text="nyx", bg=theme.BG_SIDEBAR,
                     fg=theme.ACCENT, font=("TkDefaultFont", -24, "bold")),
            tk.Label(self.logo_text_frame, text="launcher", bg=theme.BG_SIDEBAR,
                     fg=theme.FG, font=("TkDefaultFont", -24, "bold")),
        ]
        for label in self.logo_text_labels:
            label.pack(side="left")
        self._logo_text_size = 24
        self._logo_horizontal = None
        logo_row.bind("<Configure>", self._on_logo_configure)
        self._on_logo_configure(width=self._sidebar_width())

        account = tk.Frame(sidebar, bg=theme.BG_SIDEBAR, cursor="hand2")
        account.pack(fill="x", padx=14, pady=(0, 14))
        account.bind("<Button-1>", lambda _e: self._show_login())

        login_lbl = tk.Label(account, text="logged in as", bg=theme.BG_SIDEBAR,
                             fg=theme.FG_DIM, font=("TkDefaultFont", 10),
                             anchor="w")
        name_lbl = tk.Label(account, text=str(self.settings.get("username", "")),
                            bg=theme.BG_SIDEBAR, fg=theme.FG,
                            font=("TkDefaultFont", 13, "bold"), anchor="w")
        login_lbl.pack(anchor="w")
        name_lbl.pack(anchor="w")
        self.account_widgets = [account, login_lbl, name_lbl]

        def account_paint(hover: bool):
            bg = theme.BG_ACTIVE if hover else theme.BG_SIDEBAR
            for widget in self.account_widgets:
                widget.configure(bg=bg)

        def account_press(_event):
            for widget in self.account_widgets:
                widget.configure(bg=theme.darken(theme.BG_ACTIVE))

        def account_release(_event):
            account_paint(False)
            self._show_login()

        for widget in self.account_widgets:
            widget.bind("<Enter>", lambda _e: account_paint(True))
            widget.bind("<Leave>", lambda _e: account_paint(False))
            widget.bind("<ButtonPress-1>", account_press)
            widget.bind("<ButtonRelease-1>", account_release)

        line = tk.Frame(sidebar, height=1, bg=theme.BG_ACTIVE)
        line.pack(fill="x", padx=18)

        nav = tk.Label(sidebar, text="installations",
                       bg=theme.BG_SIDEBAR, fg=theme.FG_DIM,
                       font=("TkDefaultFont", 13), anchor="w",
                       padx=18, pady=10, cursor="hand2")
        nav.pack(fill="x")
        nav.bind("<Button-1>", lambda _e: self._show_installations())
        nav.bind("<Enter>", lambda _e: nav.configure(bg=theme.BG_ACTIVE, fg=theme.FG))
        nav.bind("<Leave>", lambda _e: nav.configure(bg=theme.BG_SIDEBAR, fg=theme.FG_DIM))

        settings_nav = tk.Label(sidebar, text="settings",
                                bg=theme.BG_SIDEBAR, fg=theme.FG_DIM,
                                font=("TkDefaultFont", 13), anchor="w",
                                padx=18, pady=10, cursor="hand2")
        settings_nav.pack(fill="x")
        settings_nav.bind("<Button-1>", lambda _e: self._show_settings())
        settings_nav.bind("<Enter>",
                          lambda _e: settings_nav.configure(bg=theme.BG_ACTIVE, fg=theme.FG))
        settings_nav.bind("<Leave>",
                          lambda _e: settings_nav.configure(bg=theme.BG_SIDEBAR,
                                                            fg=theme.FG_DIM))

        line2 = tk.Frame(sidebar, height=1, bg=theme.BG_ACTIVE)
        line2.pack(fill="x", padx=18, pady=(0, 6))

        self.sidebar_rows = tk.Frame(sidebar, bg=theme.BG_SIDEBAR)
        self.sidebar_rows.pack(fill="both", expand=True)
        self.sidebar_rows.bind("<Configure>", self._on_sidebar_rows_configure)
        self._sidebar_tiles: list[tk.Frame] = []

        play_button = self._make_play_button(sidebar)
        play_button.pack(side="bottom", fill="x", padx=8, pady=(10, 12))

        content = tk.Frame(root, bg=theme.BG)
        content.grid(row=0, column=2, sticky="nsew", padx=24, pady=20)
        content.grid_rowconfigure(0, weight=0)
        content.grid_rowconfigure(1, weight=0)
        content.grid_rowconfigure(2, weight=1)
        content.grid_rowconfigure(3, weight=0)
        content.grid_columnconfigure(0, weight=1)

        progress_row = tk.Frame(content, bg=theme.BG)
        progress_row.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        progress_row.grid_columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(progress_row, maximum=1)
        self.progress.grid(row=0, column=0, sticky="ew")
        self.status_label = tk.Label(progress_row, text="", bg=theme.BG,
                                     fg=theme.FG_DIM,
                                     font=("TkDefaultFont", 10), anchor="w")
        self.status_label.grid(row=1, column=0, sticky="ew", pady=(2, 0))

        tab_bar = tk.Frame(content, bg=theme.BG)
        tab_bar.grid(row=1, column=0, sticky="ew")
        self.tab_buttons = {}
        spacer = 1 if len(TAB_LABELS) > 1 else None
        if spacer is not None:
            tab_bar.columnconfigure(spacer, weight=0, minsize=6)
        for index, name in enumerate(TAB_LABELS):
            column = index * 2
            tab_bar.columnconfigure(column, weight=1, uniform="mods_tabs")
            cell = tk.Frame(tab_bar, bg=theme.BG_ACTIVE, cursor="hand2",
                            highlightthickness=1,
                            highlightbackground=theme.BG_SIDEBAR)
            cell.grid(row=0, column=column, sticky="ew")
            label = tk.Label(cell, text=TAB_TEXT[name], bg=theme.BG_ACTIVE,
                             fg=theme.FG_DIM, font=theme.BODY_FONT, pady=8,
                             anchor="center")
            label.pack(fill="x")
            cell.bind("<Button-1>", lambda _e, n=name: self._select_tab(n))
            label.bind("<Button-1>", lambda _e, n=name: self._select_tab(n))
            self.tab_buttons[name] = (cell, label)
        self._paint_tab_buttons()

        stack = tk.Frame(content, bg=theme.BG)
        stack.grid(row=2, column=0, sticky="nsew", pady=(6, 0))
        stack.grid_rowconfigure(0, weight=1)
        stack.grid_columnconfigure(0, weight=1)
        self._tab_panels = {}

        console_tab = tk.Frame(stack, bg=theme.BG_ACTIVE)
        console_tab.grid(row=0, column=0, sticky="nsew")
        self._tab_panels["console"] = console_tab
        log_box = tk.Frame(console_tab, bg=theme.BG_ACTIVE, highlightthickness=1,
                           highlightbackground=theme.BG_SIDEBAR)
        log_box.pack(fill="both", expand=True, pady=(0, 14))
        log_inner = tk.Frame(log_box, bg=theme.BG_ACTIVE)
        log_inner.pack(fill="both", expand=True, padx=8, pady=8)
        self.log_text = tk.Text(log_inner, wrap="word", state="disabled",
                                bg=theme.BG, fg=theme.FG, insertbackground=theme.FG,
                                font=("TkFixedFont", 10), relief="flat",
                                highlightthickness=1,
                                highlightbackground=theme.BG_SIDEBAR,
                                highlightcolor=theme.ACCENT)
        log_scroll = tk.Scrollbar(log_inner, orient="vertical",
                                  command=self.log_text.yview,
                                  bg=theme.BG_SIDEBAR, troughcolor=theme.BG_SIDEBAR,
                                  activebackground=theme.FG_DIM, width=10)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        for level, color in (("info", theme.FG), ("debug", theme.FG_DIM),
                             ("warning", theme.ACCENT), ("error", theme.ERROR)):
            self.log_text.tag_configure(level, foreground=color)
        if self.log_history:
            self.log_text.configure(state="normal")
            for line in self.log_history:
                self.log_text.insert("end", line + "\n", log_level_of(line))
            self.log_lines = len(self.log_history)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        self.mods_tab = tk.Frame(stack, bg=theme.BG)
        self.mods_tab.grid(row=0, column=0, sticky="nsew")
        self._tab_panels["mods"] = self.mods_tab

        self._select_tab("console")

        self._rebuild_sidebar()
        if self.sidebar_entries:
            self._draw_sidebar_rows()

        self._update_play_subtitle()

    def _sidebar_width_key(self) -> str:
        return "grid_sidebar_width" if self.grid_mode else "sidebar_width"

    def _clamp_sidebar_width(self, width) -> int:
        try:
            width = int(width)
        except (TypeError, ValueError):
            width = SIDEBAR_MIN_WIDTH
        root_width = self.root.winfo_width()
        if root_width <= 1:
            root_width = 1440
        maximum = max(SIDEBAR_MIN_WIDTH, root_width - SIDEBAR_MIN_CONTENT)
        return max(SIDEBAR_MIN_WIDTH, min(width, maximum))

    def _saved_sidebar_width(self) -> int:
        try:
            return int(self.settings.get(self._sidebar_width_key()) or 0)
        except (TypeError, ValueError):
            return 0

    def _sidebar_width(self) -> int:
        saved = self._saved_sidebar_width()
        if saved:
            return self._clamp_sidebar_width(saved)
        if not self.grid_mode:
            return SIDEBAR_WIDTH
        root_width = self.root.winfo_width()
        if root_width <= 1:
            return 480
        return self._clamp_sidebar_width(root_width // 2)

    def _apply_layout(self) -> None:
        root = self.root
        sidebar = self.sidebar
        if sidebar is None:
            return
        width = self._sidebar_width()
        sash = getattr(self, "sidebar_sash", None)
        root.columnconfigure(0, weight=0, minsize=width)
        root.columnconfigure(1, weight=0, minsize=SIDEBAR_SASH_WIDTH)
        root.columnconfigure(2, weight=1)
        sidebar.grid(row=0, column=0, sticky="ns")
        if sash is not None:
            sash.grid(row=0, column=1, sticky="ns")
            sash.configure(width=SIDEBAR_SASH_WIDTH)
        sidebar.grid_propagate(False)
        sidebar.pack_propagate(False)
        sidebar.configure(width=width)
        self._on_logo_configure(width=width)

    def _on_main_configure(self, event) -> None:
        if self._view != "main" or event.widget is not self.root:
            return
        if not self.grid_mode or self.sidebar is None:
            return
        if self._saved_sidebar_width():
            return
        try:
            wanted = self._sidebar_width()
            if self.sidebar.winfo_width() != wanted:
                self._apply_layout()
        except tk.TclError:
            pass

    def _on_logo_configure(self, event=None, width: int | None = None) -> None:
        labels = getattr(self, "logo_text_labels", None) or []
        if not labels:
            return
        if width is None:
            sidebar = getattr(self, "sidebar", None)
            try:
                if sidebar is not None and sidebar.winfo_width() > 1:
                    width = sidebar.winfo_width()
                elif event is not None:
                    width = event.width
                else:
                    return
            except tk.TclError:
                return
        if width <= 1:
            return
        horizontal = width > LOGO_STACK_WIDTH
        if horizontal != self._logo_horizontal:
            self._logo_horizontal = horizontal
            image_label = getattr(self, "logo_image_label", None)
            text_frame = getattr(self, "logo_text_frame", None)
            try:
                if horizontal:
                    if image_label is not None:
                        image_label.grid(row=0, column=0, sticky="w")
                    if text_frame is not None:
                        text_frame.grid(row=0, column=1, sticky="w",
                                        padx=(10, 0))
                else:
                    if image_label is not None:
                        image_label.grid(row=0, column=0)
                    if text_frame is not None:
                        text_frame.grid(row=1, column=0, pady=(4, 0))
            except tk.TclError:
                pass
        if width > LOGO_TEXT_SCALE_MAX:
            size = 24
        else:
            size = max(10, min(24, int(round(
                13 + (width - SIDEBAR_MIN_WIDTH) * 11 /
                (LOGO_TEXT_SCALE_MAX - SIDEBAR_MIN_WIDTH)))))
        if size == getattr(self, "_logo_text_size", None):
            return
        self._logo_text_size = size
        font = ("TkDefaultFont", -size, "bold")
        for label in labels:
            try:
                label.configure(font=font)
            except tk.TclError:
                pass

    def _paint_sidebar_sash(self, hover: bool) -> None:
        sash = getattr(self, "sidebar_sash", None)
        if sash is None:
            return
        try:
            bg = theme.ACCENT if (self._resizing_sidebar or hover) else theme.BG_SIDEBAR
            sash.configure(bg=bg)
        except tk.TclError:
            pass

    def _start_sidebar_resize(self, event) -> None:
        if self.sidebar is None:
            return
        self._resizing_sidebar = True
        self._sidebar_resize_start_x = event.x_root
        self._sidebar_resize_start_width = self.sidebar.winfo_width()
        self._paint_sidebar_sash(True)
        sash = getattr(self, "sidebar_sash", None)
        if sash is not None:
            try:
                sash.grab_set()
            except tk.TclError:
                pass

    def _drag_sidebar_resize(self, event) -> None:
        if not self._resizing_sidebar or self.sidebar is None:
            return
        width = self._sidebar_resize_start_width + (
            event.x_root - self._sidebar_resize_start_x)
        self._set_sidebar_width(width)

    def _end_sidebar_resize(self, _event=None) -> None:
        if not self._resizing_sidebar:
            return
        self._resizing_sidebar = False
        sash = getattr(self, "sidebar_sash", None)
        if sash is not None:
            try:
                sash.grab_release()
            except tk.TclError:
                pass
        self._paint_sidebar_sash(False)
        self.settings[self._sidebar_width_key()] = self._sidebar_width()
        settings.save(self.settings)

    def _set_sidebar_width(self, width: int) -> None:
        if self.sidebar is None:
            return
        self.settings[self._sidebar_width_key()] = self._clamp_sidebar_width(width)
        self._apply_layout()

    def _paint_grid_toggle(self) -> None:
        if len(self._grid_widgets) < 3:
            return
        base = getattr(self, "_grid_bg", theme.BG_SIDEBAR)
        if self._grid_press:
            bg = theme.darken(theme.BG_ACTIVE)
        elif self._grid_hover:
            bg = theme.BG_ACTIVE
        else:
            bg = base
        row, label, state = self._grid_widgets[:3]
        try:
            for widget in self._grid_widgets:
                widget.configure(bg=bg)
            label.configure(fg=theme.FG if (self._grid_hover or self.grid_mode)
                            else theme.FG_DIM)
            state.configure(text="on" if self.grid_mode else "off",
                            fg=theme.ACCENT if self.grid_mode else theme.FG_DIM)
        except tk.TclError:
            self._grid_widgets = []

    def _toggle_grid_mode(self) -> None:
        self.grid_mode = not self.grid_mode
        self.settings["grid_mode"] = self.grid_mode
        settings.save(self.settings)
        self._apply_layout()
        self._draw_sidebar_rows()
        self._paint_grid_toggle()
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def _settings_window(self) -> tk.Toplevel:
        win = self.settings_win
        if win is not None:
            try:
                if win.winfo_exists():
                    return win
            except tk.TclError:
                pass
        win = tk.Toplevel(self.root)
        win.configure(bg=theme.BG)
        win.title("nyxlauncher - settings")
        if self.logo_img is not None:
            try:
                win.iconphoto(False, self.logo_img)
            except tk.TclError:
                pass
        win.minsize(560, 520)
        win.protocol("WM_DELETE_WINDOW", self._close_settings)
        width, height = 640, 620
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        if rw <= 1 or rh <= 1:
            x, y = max((sw - width) // 2, 0), max((sh - height) // 2, 0)
        else:
            x = self.root.winfo_rootx() + max((rw - width) // 2, 0)
            y = self.root.winfo_rooty() + max((rh - height) // 2, 0)
        win.geometry(f"{width}x{height}+{x}+{y}")
        self.settings_win = win
        return win

    def _close_settings(self) -> None:
        win = self.settings_win
        self.settings_win = None
        self._grid_widgets = []
        self._grid_hover = False
        self._grid_press = False
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _show_settings(self) -> None:
        win = self._settings_window()
        for child in win.winfo_children():
            child.destroy()
        self._build_settings(win)
        try:
            win.lift()
            win.focus_set()
        except tk.TclError:
            pass

    def _build_settings(self, win: tk.Toplevel) -> None:
        win.grid_rowconfigure(0, weight=1)
        win.grid_columnconfigure(0, weight=1)

        outer = tk.Frame(win, bg=theme.BG)
        outer.grid(row=0, column=0, sticky="nsew")

        header = tk.Frame(outer, bg=theme.BG)
        header.pack(fill="x", padx=24, pady=(18, 0))
        header.columnconfigure(0, weight=1)
        header.columnconfigure(2, weight=1)
        title_col = tk.Frame(header, bg=theme.BG)
        title_col.grid(row=0, column=1)
        tk.Label(title_col, text="launcher settings", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 16, "bold")).pack()
        tk.Label(title_col, text=f"nyxlauncher v{__version__}", bg=theme.BG,
                 fg=theme.FG_DIM, font=("TkDefaultFont", 10)).pack()

        body = tk.Frame(outer, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=24, pady=(22, 16))

        tk.Label(body, text="layout", bg=theme.BG, fg=theme.FG,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", pady=(0, 6))
        grid_row = tk.Frame(body, bg=theme.BG, cursor="hand2")
        grid_row.pack(fill="x", pady=(0, 22))
        grid_label = tk.Label(grid_row, text="grid mode", bg=theme.BG, fg=theme.FG,
                              font=theme.BODY_FONT, anchor="w", pady=6, padx=8)
        grid_label.pack(side="left", fill="x", expand=True)
        grid_state = tk.Label(grid_row, text="", bg=theme.BG, fg=theme.FG_DIM,
                              font=theme.BODY_FONT, padx=8, pady=6)
        grid_state.pack(side="right")
        self._grid_widgets = [grid_row, grid_label, grid_state]
        self._grid_bg = theme.BG
        self._grid_hover = False
        self._grid_press = False

        def grid_enter(_event):
            self._grid_hover = True
            self._paint_grid_toggle()

        def grid_leave(_event):
            self._grid_hover = False
            self._grid_press = False
            self._paint_grid_toggle()

        def grid_press(_event):
            self._grid_press = True
            self._paint_grid_toggle()

        def grid_release(_event):
            self._grid_press = False
            self._toggle_grid_mode()

        for widget in self._grid_widgets:
            widget.bind("<Enter>", grid_enter)
            widget.bind("<Leave>", grid_leave)
            widget.bind("<ButtonPress-1>", grid_press)
            widget.bind("<ButtonRelease-1>", grid_release)
        self._paint_grid_toggle()

        tk.Label(body, text="accent color", bg=theme.BG, fg=theme.FG,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", pady=(0, 6))
        entry_row = tk.Frame(body, bg=theme.BG)
        entry_row.pack(fill="x", pady=(0, 6))
        self._accent_entry = tk.Entry(
            entry_row, bg=theme.BG_ACTIVE, fg=theme.FG, insertbackground=theme.FG,
            font=theme.BODY_FONT, relief="flat", highlightthickness=1,
            highlightbackground=theme.BG_SIDEBAR, highlightcolor=theme.ACCENT)
        self._accent_entry.pack(side="left", fill="x", expand=True,
                                ipady=6, padx=(0, 10))
        self._accent_entry.insert(0, theme.ACCENT)
        self._accent_entry.bind("<Return>", lambda _e: self._apply_accent())
        self._accent_button = make_button(entry_row, "apply",
                                          command=self._apply_accent,
                                          padx=16, pady=8)
        self._accent_button.pack(side="right")
        self._accent_reset = make_button(
            entry_row, "reset", command=self._reset_accent,
            bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8)
        self._accent_reset.pack(side="right", padx=(0, 8))
        self._accent_status = tk.Label(body, text="", bg=theme.BG,
                                       fg=theme.FG_DIM, font=("TkDefaultFont", 11),
                                       anchor="w")
        self._accent_status.pack(anchor="w", fill="x", pady=(0, 18))

        tk.Label(body, text="shortcuts", bg=theme.BG, fg=theme.FG,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", pady=(0, 6))
        shortcuts = tk.Frame(body, bg=theme.BG)
        shortcuts.pack(anchor="w", fill="x")
        make_button(shortcuts, "open game folder",
                    command=lambda: self._open_path(self.mc_dir),
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(shortcuts, "open instance folder",
                    command=lambda: self._open_path(self._game_dir_for_selected(), create_dir=True),
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(shortcuts, "open crash reports",
                    command=lambda: self._open_path(
                        os.path.join(self.mc_dir, "crash-reports"), create_dir=True),
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left")
        shortcuts2 = tk.Frame(body, bg=theme.BG)
        shortcuts2.pack(anchor="w", fill="x", pady=(8, 0))
        make_button(shortcuts2, "open logs folder",
                    command=lambda: self._open_path(
                        os.path.join(self._game_dir_for_selected(), "logs"), create_dir=True),
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(shortcuts2, "open latest log",
                    command=self._open_latest_log,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(shortcuts2, "open launcher log",
                    command=self._open_launcher_log,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left")
        shortcuts3 = tk.Frame(body, bg=theme.BG)
        shortcuts3.pack(anchor="w", fill="x", pady=(8, 0))
        make_button(shortcuts3, "open launch log",
                    command=self._open_launch_log,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(shortcuts3, "copy latest crash report",
                    command=self._copy_latest_crash_report,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(shortcuts3, "crash reports...",
                    command=self._open_crash_report_picker,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left")

        tk.Label(body, text="settings", bg=theme.BG, fg=theme.FG,
                 font=theme.BODY_FONT, anchor="w").pack(anchor="w", pady=(18, 6))
        settings_row = tk.Frame(body, bg=theme.BG)
        settings_row.pack(anchor="w", fill="x")
        make_button(settings_row, "export settings",
                    command=self._export_settings,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(settings_row, "import settings",
                    command=self._import_settings,
                    bg=theme.BG_ACTIVE, fg=theme.FG, padx=16, pady=8).pack(
                        side="left", padx=(0, 8))
        make_button(settings_row, "reset settings",
                    command=self._confirm_reset_settings,
                    bg=theme.BG_ACTIVE, fg=theme.ERROR, padx=16, pady=8).pack(
                        side="left")
        self._settings_status = tk.Label(body, text="", bg=theme.BG,
                                         fg=theme.FG_DIM, font=("TkDefaultFont", 11),
                                         anchor="w")
        self._settings_status.pack(anchor="w", fill="x", pady=(6, 0))
        if getattr(self, "_settings_recovered", False):
            self._settings_status.configure(
                text="settings were corrupt and have been recovered from backup",
                fg=theme.ERROR)

    def _set_settings_status(self, text: str, error: bool = False) -> None:
        label = getattr(self, "_settings_status", None)
        if label is None:
            return
        label.configure(text=text, fg=theme.ERROR if error else theme.FG_DIM)

    def _export_settings(self) -> None:
        path = filedialog.asksaveasfilename(
            title="export settings",
            defaultextension=".json",
            initialfile="nyxlauncher-settings.json",
            filetypes=[("json files", "*.json"), ("all files", "*.*")])
        if not path:
            return
        try:
            settings.export_settings(path)
            self._set_settings_status(f"exported to {path}")
        except (OSError, ValueError) as exc:
            self._set_settings_status(f"export failed: {exc}", error=True)

    def _import_settings(self) -> None:
        path = filedialog.askopenfilename(
            title="import settings",
            filetypes=[("json files", "*.json"), ("all files", "*.*")])
        if not path:
            return
        try:
            settings.import_settings(path)
            self.settings = settings.load()
            self._set_settings_status(f"imported from {path}; restart to apply")
        except (OSError, ValueError) as exc:
            self._set_settings_status(f"import failed: {exc}", error=True)

    def _confirm_reset_settings(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("reset settings")
        win.configure(bg=theme.BG)
        win.transient(self.root)
        self._grab_when_ready(win)
        win.geometry("420x160")
        tk.Label(win, text="reset all settings to defaults?", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold")).pack(anchor="w", padx=16, pady=(16, 8))
        tk.Label(win, text="a backup of the current settings will be kept.",
                 bg=theme.BG, fg=theme.FG_DIM, font=("TkDefaultFont", 11),
                 anchor="w", wraplength=380).pack(anchor="w", padx=16, pady=(0, 12))
        btns = tk.Frame(win, bg=theme.BG)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        make_button(btns, "reset", command=lambda: self._do_reset_settings(win),
                    bg=theme.BG, fg=theme.ERROR).pack(side="right")
        make_button(btns, "cancel", command=win.destroy,
                    bg=theme.BG_ACTIVE, fg=theme.FG).pack(side="right", padx=(0, 8))

    def _do_reset_settings(self, win: tk.Toplevel) -> None:
        try:
            settings.reset_settings()
            self.settings = settings.load()
            self._set_settings_status("settings reset to defaults; restart to apply")
        except (OSError, ValueError) as exc:
            self._set_settings_status(f"reset failed: {exc}", error=True)
        try:
            win.destroy()
        except tk.TclError:
            pass

    def _reset_accent(self) -> None:
        color = theme.reset_accent()
        self.settings["accent"] = color
        settings.save(self.settings)
        self._retint_logo()
        if getattr(self, "_accent_entry", None) is not None:
            try:
                self._accent_entry.delete(0, "end")
                self._accent_entry.insert(0, color)
            except tk.TclError:
                pass
        self._append_log(f"accent reset to {color}", "info")
        if self._view == "main":
            self._show_main()
        self._show_settings()
        if getattr(self, "_accent_status", None) is not None:
            self._accent_status.configure(text=f"accent reset to {color}",
                                          fg=theme.ACCENT)

    def _apply_accent(self) -> None:
        value = self._accent_entry.get().strip()
        if not theme.is_hex_color(value):
            self._accent_status.configure(text="use a hex color like #ff8800",
                                          fg=theme.ERROR)
            return
        if not theme.set_accent(value):
            self._accent_status.configure(text="invalid color", fg=theme.ERROR)
            return
        self.settings["accent"] = theme.ACCENT
        settings.save(self.settings)
        self._retint_logo()
        self._append_log(f"accent set to {theme.ACCENT}", "info")
        if self._view == "main":
            self._show_main()
        self._show_settings()
        if getattr(self, "_accent_status", None) is not None:
            self._accent_status.configure(text=f"accent set to {theme.ACCENT}",
                                          fg=theme.ACCENT)

    @staticmethod
    def _entry_key(entry: dict) -> tuple[str, str]:
        return str(entry.get("label", "")), str(entry.get("version", ""))

    def _sidebar_select_index(self):
        if self._sidebar_key is not None:
            for index, entry in enumerate(self.sidebar_entries):
                if self._entry_key(entry) == self._sidebar_key:
                    return index
            self._sidebar_key = None
        install_id = str(self._selected_install_id or
                         self.settings.get("selected_install_id") or "")
        if install_id:
            for index, entry in enumerate(self.sidebar_entries):
                if entry.get("install") and \
                        str(entry.get("id") or "") == install_id:
                    return index
        wanted_loader = str(self.settings.get("loader", "none"))

        def best_for(version: str):
            match = None
            fallback = None
            for index, entry in enumerate(self.sidebar_entries):
                if entry["version"] != version:
                    continue
                fallback = index if fallback is None else fallback
                if entry.get("install") and entry.get("loader") == wanted_loader:
                    match = index
                    break
            return match if match is not None else fallback

        if self.current_version:
            found = best_for(self.current_version)
            if found is not None:
                return found
        if not self.all_versions:
            return None
        if self.current_version not in self.all_versions:
            self.current_version = self.all_versions[0]
        return best_for(self.current_version)

    def _nav_row(self, parent, text, selected, on_click, icon: str | None = None):
        frame = tk.Frame(parent, bg=theme.BG_SIDEBAR, cursor="hand2")
        widgets = [frame]
        image = load_icon(icon, ROW_ICON_SIZE) if icon else None
        if image is not None:
            icon_label = tk.Label(frame, image=image, bg=theme.BG_SIDEBAR)
            icon_label.pack(side="left", padx=(14, 10))
            widgets.append(icon_label)
            text_pad = 0
        else:
            text_pad = 18
        label = tk.Label(frame, text=text, bg=theme.BG_SIDEBAR, fg=theme.FG_DIM,
                         font=("TkDefaultFont", 13), anchor="w",
                         padx=text_pad, pady=8, cursor="hand2")
        label.pack(side="left", fill="x", expand=True)
        widgets.append(label)
        state = {"selected": selected, "hover": False, "press": False}

        def paint():
            if state["press"]:
                base = (theme.darken(theme.ACCENT) if state["selected"]
                        else theme.darken(theme.BG_ACTIVE))
            elif state["selected"]:
                base = theme.ACCENT
            elif state["hover"]:
                base = theme.BG_ACTIVE
            else:
                base = theme.BG_SIDEBAR
            for widget in widgets:
                widget.configure(bg=base)
            if state["selected"]:
                label.configure(fg=theme.BUTTON_FG)
            elif state["hover"]:
                label.configure(fg=theme.FG)
            else:
                label.configure(fg=theme.FG_DIM)

        def enter(_event):
            state["hover"] = True
            paint()

        def leave(_event):
            state["hover"] = False
            state["press"] = False
            paint()

        def press(_event):
            state["press"] = True
            paint()

        def release(_event):
            state["press"] = False
            paint()
            on_click()

        for widget in widgets:
            widget.bind("<Enter>", enter)
            widget.bind("<Leave>", leave)
            widget.bind("<ButtonPress-1>", press)
            widget.bind("<ButtonRelease-1>", release)
        paint()
        return frame

    def _sidebar_tile(self, parent, entry: dict, selected: bool, on_click) -> tk.Frame:
        tile = tk.Frame(parent, width=SB_TILE_WIDTH, height=SB_TILE_HEIGHT,
                        bg=theme.BG_SIDEBAR, cursor="hand2")
        tile.pack_propagate(False)

        photo = load_icon(str(entry.get("icon") or DEFAULT_ICON), SB_TILE_ICON)
        icon_lbl = tk.Label(tile, image=photo, bg=theme.BG_SIDEBAR,
                            text="" if photo is not None else "no icon",
                            fg=theme.FG_DIM, font=("TkDefaultFont", 9))
        icon_lbl.pack(pady=(14, 8))
        text_lbl = tk.Label(tile, text=entry["label"], bg=theme.BG_SIDEBAR,
                            fg=theme.FG_DIM, font=("TkDefaultFont", 11),
                            anchor="center", justify="center",
                            wraplength=SB_TILE_WIDTH - 12)
        text_lbl.pack(fill="x", padx=6)

        widgets = [tile, icon_lbl, text_lbl]
        state = {"selected": selected, "hover": False, "press": False}

        def paint():
            if state["press"]:
                base = (theme.darken(theme.ACCENT) if state["selected"]
                        else theme.darken(theme.BG_ACTIVE))
            elif state["selected"]:
                base = theme.ACCENT
            elif state["hover"]:
                base = theme.BG_ACTIVE
            else:
                base = theme.BG_SIDEBAR
            for widget in widgets:
                widget.configure(bg=base)
            if state["selected"]:
                text_lbl.configure(fg=theme.BUTTON_FG)
            elif state["hover"]:
                text_lbl.configure(fg=theme.FG)
            else:
                text_lbl.configure(fg=theme.FG_DIM)

        def enter(_event):
            state["hover"] = True
            paint()

        def leave(_event):
            state["hover"] = False
            state["press"] = False
            paint()

        def press(_event):
            state["press"] = True
            paint()

        def release(_event):
            state["press"] = False
            paint()
            on_click()

        for widget in widgets:
            widget.bind("<Enter>", enter)
            widget.bind("<Leave>", leave)
            widget.bind("<ButtonPress-1>", press)
            widget.bind("<ButtonRelease-1>", release)
        paint()
        return tile

    def _flow_sidebar_tiles(self, container, tiles: list) -> None:
        if not tiles:
            return
        try:
            width = container.winfo_width()
        except tk.TclError:
            return
        if width <= 1:
            return
        columns = max(1, width // (SB_TILE_WIDTH + 12))
        previous = getattr(container, "_flow_columns", 0)
        if previous == columns:
            return
        for index in range(max(previous, columns)):
            container.grid_columnconfigure(
                index, weight=1 if index < columns else 0)
        container._flow_columns = columns
        for index, tile in enumerate(tiles):
            try:
                tile.grid(row=index // columns, column=index % columns,
                          padx=6, pady=6, sticky="n")
            except tk.TclError:
                return

    def _on_sidebar_rows_configure(self, event) -> None:
        if event.widget is not self.sidebar_rows or not self.grid_mode:
            return
        self._flow_sidebar_tiles(self.sidebar_rows,
                                 getattr(self, "_sidebar_tiles", []))

    def _draw_sidebar_rows(self) -> None:
        rows = getattr(self, "sidebar_rows", None)
        if rows is None:
            return
        try:
            for child in rows.winfo_children():
                child.destroy()
        except tk.TclError:
            return
        selected = self._sidebar_select_index()
        self._sidebar_row_widgets = []
        self._sidebar_tiles = []
        if self.grid_mode:
            try:
                rows._flow_columns = 0
            except AttributeError:
                pass
            for index, entry in enumerate(self.sidebar_entries):
                tile = self._sidebar_tile(
                    rows, entry, index == selected,
                    lambda i=index: self._pick_sidebar_entry(i))
                self._sidebar_tiles.append(tile)
            self._flow_sidebar_tiles(rows, self._sidebar_tiles)
            return
        for index, entry in enumerate(self.sidebar_entries):
            row = self._nav_row(rows, entry["label"], index == selected,
                                lambda i=index: self._pick_sidebar_entry(i),
                                icon=entry.get("icon"))
            row.pack(fill="x")
            self._sidebar_row_widgets.append(row)

    def _activate_sidebar_entry(self, entry: dict) -> None:
        self._sidebar_key = self._entry_key(entry)
        self.current_version = entry["version"]
        self.settings["version"] = entry["version"]
        self.settings["loader"] = entry.get("loader", "none")
        self.settings["loader_version"] = entry.get("loader_version", "")
        if entry.get("install"):
            self._selected_install_id = str(entry.get("id") or "")
            self.settings["selected_install_id"] = self._selected_install_id
            self.settings["modmenu"] = bool(entry.get("modmenu", True))
            self.settings["memory_mb"] = int(entry.get("memory_mb") or 0)
            self.settings["java_path"] = str(entry.get("java_path") or "")
            inst = next((i for i in self.settings.get("installations", [])
                          if str(i.get("id")) == self._selected_install_id), None)
            self.settings["jvm_args"] = str((inst or {}).get("jvm_args") or "")
        else:
            self._selected_install_id = None
            self.settings.pop("selected_install_id", None)
            self.settings["modmenu"] = False
            self.settings["memory_mb"] = 0
            self.settings["java_path"] = ""
            self.settings["jvm_args"] = ""

    def _pick_sidebar_entry(self, index: int) -> None:
        if index < 0 or index >= len(self.sidebar_entries):
            return
        self._activate_sidebar_entry(self.sidebar_entries[index])
        self._update_play_subtitle()
        self._draw_sidebar_rows()
        if self.mods_tab is not None and self._view == "main":
            self._build_mods_tab(self.mods_tab)

    def _log(self, message, level: str = "info") -> None:
        self._append_log(str(message), str(level))

    def _append_log(self, text: str, level: str = "info") -> None:
        if level not in LOG_LEVELS:
            level = "info"
        stamped = f"{log_stamp(level)} {text}"
        print(stamped, flush=True)
        try:
            with open(self._launcher_log_path, "a", encoding="utf-8") as f:
                f.write(stamped + "\n")
        except OSError:
            pass
        self.log_history.append(stamped)
        if len(self.log_history) > MAX_LOG_LINES:
            del self.log_history[:len(self.log_history) - MAX_LOG_LINES]
        log_text = getattr(self, "log_text", None)
        if log_text is None:
            return
        try:
            log_text.configure(state="normal")
            log_text.insert("end", stamped + "\n", level)
            self.log_lines += text.count("\n") + 1
            if self.log_lines > MAX_LOG_LINES:
                excess = self.log_lines - MAX_LOG_LINES
                log_text.delete("1.0", f"{excess + 1}.0")
                self.log_lines = MAX_LOG_LINES
            log_text.see("end")
            log_text.configure(state="disabled")
        except tk.TclError:
            pass

    def _open_path(self, path: str, create_dir: bool = False) -> None:
        path = os.path.expanduser(str(path or ""))
        if not path:
            return
        if create_dir and not os.path.exists(path):
            try:
                os.makedirs(path, exist_ok=True)
            except OSError:
                pass
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            self._append_log(f"could not open {path}: {exc}", "error")

    def _open_launcher_log(self) -> None:
        log_path = getattr(self, "_launcher_log_path", settings.log_path())
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            if not os.path.exists(log_path):
                with open(log_path, "a", encoding="utf-8"):
                    pass
        except OSError:
            pass
        self._open_path(log_path)

    def _game_dir_for_selected(self) -> str:
        install_id = str(getattr(self, "_selected_install_id", "") or "").strip()
        if install_id:
            return core.instance_dir(self.mc_dir, install_id)
        version = str(getattr(self, "current_version", "") or "").strip()
        if version:
            return core.instance_dir(self.mc_dir, version)
        return self.mc_dir

    def _open_latest_log(self) -> None:
        game_dir = self._game_dir_for_selected()
        latest = os.path.join(game_dir, "logs", "latest.log")
        if os.path.isfile(latest):
            self._open_path(latest)
        else:
            self._open_path(os.path.join(game_dir, "logs"), create_dir=True)

    def _open_launch_log(self) -> None:
        path = str(getattr(self, "_last_launch_log_path", "") or "").strip()
        if not path:
            path = os.path.join(self._game_dir_for_selected(), "logs", "nyxlauncher-launch.log")
        if os.path.isfile(path):
            self._open_path(path)
        else:
            self._open_path(os.path.join(self._game_dir_for_selected(), "logs"), create_dir=True)

    def _copy_latest_crash_report(self) -> None:
        crash_dir = os.path.join(self._game_dir_for_selected(), "crash-reports")
        try:
            reports = [os.path.join(crash_dir, name) for name in os.listdir(crash_dir)
                       if name.lower().endswith((".txt", ".log"))]
        except OSError:
            reports = []
        reports = [p for p in reports if os.path.isfile(p)]
        if not reports:
            self._append_log("no crash reports found", "warning")
            return
        latest = max(reports, key=os.path.getmtime)
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(latest)
            self.root.update_idletasks()
        except tk.TclError as exc:
            self._append_log(f"could not copy crash report path: {exc}", "error")
            return
        self._append_log(f"copied crash report path: {latest}", "info")

    def _open_crash_report_picker(self) -> None:
        crash_dir = os.path.join(self._game_dir_for_selected(), "crash-reports")
        try:
            reports = [os.path.join(crash_dir, n) for n in os.listdir(crash_dir)
                       if n.lower().endswith((".txt", ".log")) and os.path.isfile(os.path.join(crash_dir, n))]
        except OSError:
            reports = []
        reports.sort(key=os.path.getmtime, reverse=True)
        if not reports:
            self._append_log("no crash reports found", "warning")
            return
        win = tk.Toplevel(self.root)
        win.title("crash reports")
        win.configure(bg=theme.BG)
        win.transient(self.root)
        win.geometry("760x340")
        tk.Label(win, text="crash reports", bg=theme.BG, fg=theme.FG,
                 font=("TkDefaultFont", 13, "bold")).pack(anchor="w", padx=16, pady=(14, 8))
        listbox = tk.Listbox(win, bg=theme.BG_ACTIVE, fg=theme.FG,
                             selectbackground=theme.ACCENT, selectforeground=theme.BUTTON_FG,
                             activestyle="none", highlightthickness=0, relief="flat",
                             font=("TkDefaultFont", 11))
        listbox.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        for path in reports:
            listbox.insert("end", os.path.basename(path))
        listbox.selection_set(0)

        def selected() -> str | None:
            sel = listbox.curselection()
            if not sel:
                return None
            return reports[int(sel[0])]

        def open_selected(_event=None):
            path = selected()
            if path:
                self._open_path(path)

        def copy_selected():
            path = selected()
            if not path:
                return
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(path)
                self.root.update_idletasks()
                self._append_log(f"copied crash report path: {path}", "info")
            except tk.TclError as exc:
                self._append_log(f"could not copy crash report path: {exc}", "error")

        btns = tk.Frame(win, bg=theme.BG)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        make_button(btns, "open", command=open_selected).pack(side="right")
        make_button(btns, "copy path", command=copy_selected,
                    bg=theme.BG_ACTIVE, fg=theme.FG).pack(side="right", padx=(0, 8))
        make_button(btns, "close", command=win.destroy,
                    bg=theme.BG_ACTIVE, fg=theme.FG).pack(side="right", padx=(0, 8))
        listbox.bind("<Double-Button-1>", open_selected)

    def _launch_failure_hints(self, launch_log_path: str, code: int) -> list[str]:
        hints: list[str] = []
        tail = ""
        try:
            with open(launch_log_path, encoding="utf-8", errors="replace") as f:
                tail = f.read()[-16000:]
        except OSError:
            tail = ""
        low = tail.lower()
        if "outofmemoryerror" in low or "could not reserve enough space" in low:
            hints.append("hint: java ran out of memory - increase RAM (MB) in installation settings")
        if "unsupportedclassversion" in low or "has been compiled by a more recent version of the java runtime" in low:
            hints.append("hint: java version is too old for this Minecraft/mod - set a newer Java path")
        if "classnotfound" in low or "noclassdeffound" in low:
            hints.append("hint: missing class/mod dependency - check mods and loader version")
        if "glfw error" in low or "lwjgl" in low and "failed" in low:
            hints.append("hint: graphics/GLFW issue - check GPU drivers and native libraries")
        if not hints and code != 0:
            hints.append(f"hint: check launch log for details: {launch_log_path}")
        return hints

    def _ui(self, func, *args) -> None:
        try:
            self.root.after(0, func, *args)
        except tk.TclError:
            pass

    def _dispatch(self, kind: str, payload) -> None:
        try:
            self._handle_event(kind, payload)
        except tk.TclError:
            pass

    def _handle_event(self, kind: str, payload) -> None:
        if kind == "log":
            if isinstance(payload, tuple):
                level, message = payload
            else:
                level, message = "info", payload
            self._append_log(str(message), str(level))
        elif kind == "status":
            self._append_log(str(payload), "info")
            if self.busy:
                self._set_play_status(str(payload))
        elif kind == "progress":
            self.progress.configure(value=payload)
        elif kind == "max":
            self.progress.configure(maximum=max(int(payload), 1))
        elif kind == "busy":
            self._set_busy(bool(payload))
        elif kind == "versions":
            self._set_versions(dict(payload))
        elif kind == "loader_versions":
            self._set_loader_versions(dict(payload))
        elif kind == "mod_search":
            self._set_mod_results(dict(payload))
        elif kind == "mod_added":
            self._finish_mod_add(dict(payload))
        elif kind == "mod_image":
            self._apply_mod_image(dict(payload))
        elif kind == "pin_versions":
            self._handle_pin_versions(dict(payload))
        elif kind == "update_check_result":
            self._handle_update_check_result(dict(payload))

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        bg = theme.darken(theme.ACCENT) if busy else theme.ACCENT
        for widget in getattr(self, "_play_widgets", []):
            widget.configure(bg=bg)
        if not busy:
            label = getattr(self, "status_label", None)
            if label is not None:
                try:
                    label.configure(text="")
                except tk.TclError:
                    pass
            self._update_play_subtitle()

    def _set_versions(self, payload: dict) -> None:
        self._versions_loaded = True
        self.all_versions = payload.get("all", [])
        self.version_infos = payload.get("infos", [])
        self.latest = payload.get("latest") or {}
        self.installed = payload.get("installed", [])
        self.loader_support = payload.get("loader_support") or {}

        self._rebuild_sidebar()

        if not self.current_version or self.current_version not in self.all_versions:
            self.current_version = self.all_versions[0] if self.all_versions else None

        entry = self._highlighted_sidebar_entry()
        if entry is not None:
            self._activate_sidebar_entry(entry)

        try:
            self._draw_sidebar_rows()
            self._set_busy(False)
            self._update_play_subtitle()
        except (tk.TclError, AttributeError):
            pass

        self._refresh_form()

        if self._manager_view == "list" and self.manager_win is not None:
            self._show_installations()

    def _refresh_form(self) -> None:
        if self._form_version_box is None:
            return
        try:
            self._form_refresh_versions()
        except tk.TclError:
            pass

    def _load_versions(self) -> None:
        if self._loading_versions:
            return
        self._loading_versions = True
        self._append_log("loading version list...", "info")

        def work() -> None:
            log = lambda message, level="info": self._ui(self._dispatch, "log", (level, message))
            ttl = core.VERSION_CACHE_TTL


            snapshot = core.cached_version_snapshot()
            if snapshot is not None:
                self._publish_versions(log, snapshot["infos"], snapshot["latest"],
                                       None, snapshot["support"])
                ages = [f"{name} {core.version_cache_age(name) or 0:.0f}s"
                        for name in core.VERSION_LISTS]
                log("loaded the version list from cache (" + ", ".join(ages) + ")")
                if all(core.version_cache_fresh(name, ttl)
                       for name in core.VERSION_LISTS):
                    return

            infos: list[dict] = []
            latest: dict = {}
            support: dict[str, list | None] = {}
            updated = False

            if not core.version_cache_fresh("minecraft", ttl):
                log("checking the minecraft version list...")
                try:
                    infos = list(mclib.utils.get_available_versions(self.mc_dir))
                except Exception as exc:
                    try:
                        infos = list(mclib.utils.get_installed_versions(self.mc_dir))
                    except Exception:
                        infos = []
                    log(f"could not fetch the mojang version list: {exc}", "warning")
                if infos:
                    if core.version_lists_changed("minecraft", infos):
                        updated = True
                        previous = core.load_version_cache("minecraft")
                        had = [i["id"] for i in (previous or (None, []))[0] or []]
                        log(f"minecraft version list changed: "
                            f"{len(had)} -> {len(infos)} versions")
                    core.store_version_cache("minecraft", infos)
            else:
                entry = core.load_version_cache("minecraft")
                infos = list(entry[0]) if entry else []

            if not core.version_cache_fresh("latest", ttl):
                try:
                    latest = dict(mclib.utils.get_latest_version())
                except Exception:
                    latest = {}
                if latest:
                    if core.version_lists_changed("latest", latest):
                        updated = True
                        log("latest release/snapshot changed")
                    core.store_version_cache("latest", latest)
            else:
                entry = core.load_version_cache("latest")
                latest = dict(entry[0]) if entry and isinstance(entry[0], dict) else {}

            if not core.version_cache_fresh("minecraft", ttl) or updated:
                for loader in core.LOADER_LISTS:
                    if core.version_cache_fresh(loader, ttl) and not updated:
                        cached = core.load_version_cache(loader)
                        support[loader] = cached[0] if cached else None
                        continue
                    try:
                        found = core.supported_mc_versions(loader)
                    except Exception as exc:
                        support[loader] = None
                        log(f"could not fetch the {loader} version list: {exc}",
                            "warning")
                        continue
                    if core.version_lists_changed(loader, found):
                        updated = True
                        previous = core.load_version_cache(loader)
                        had = len((previous or (None, []))[0] or [])
                        log(f"{loader} version list changed: {had} -> {len(found or [])} "
                            f"versions")
                    core.store_version_cache(loader, found)
                    support[loader] = found
            else:
                for loader in core.LOADER_LISTS:
                    entry = core.load_version_cache(loader)
                    support[loader] = entry[0] if entry else None

            if not updated:
                log("version lists are unchanged")

            self._publish_versions(log, infos, latest, None, support, force=updated)

        def run() -> None:
            try:
                work()
            finally:
                self._loading_versions = False

        threading.Thread(target=run, daemon=True).start()

    def _publish_versions(self, log, infos: list, latest: dict,
                          installed: list | None,
                          support: dict | None, force: bool = True) -> None:

        if installed is None:
            installed = core.installed_version_ids(self.mc_dir)
        all_versions = [info["id"] for info in infos]
        if support is None:
            support = {}
        known = set(all_versions) or set(self.all_versions)
        support = normalize_loader_support(support, known)
        payload = {
            "all": all_versions,
            "infos": infos,
            "latest": latest,
            "installed": installed,
            "loader_support": support,
        }
        if force or not getattr(self, "_versions_published", False):
            self._ui(self._dispatch, "versions", payload)
            self._versions_published = True
        if all_versions:
            log(f"got {len(all_versions)} minecraft versions "
                f"({len(installed)} installed locally)")
        if latest.get("release") or latest.get("snapshot"):
            log(f"latest release: {latest.get('release', '?')}, "
                f"latest snapshot: {latest.get('snapshot', '?')}")

    def _on_play(self) -> None:
        if self.busy:
            return
        username = str(self.settings.get("username") or "")
        if not USERNAME_RE.match(username):
            self._show_login()
            return
        entry = self._highlighted_sidebar_entry()
        if entry is not None:
            self._activate_sidebar_entry(entry)
            self._update_play_subtitle()
        version = self.current_version
        if not version:
            self._append_log("pick a version first", "warning")
            return

        loader = str(self.settings.get("loader", "none"))
        loader_version = str(self.settings.get("loader_version") or "")
        memory_mb = int(self.settings.get("memory_mb") or 0)
        java_path = str(self.settings.get("java_path") or "")
        jvm_args = str(self.settings.get("jvm_args") or "")
        modmenu = bool(self.settings.get("modmenu", True))
        install_id = str(self._selected_install_id or self.settings.get("selected_install_id") or "")
        self.settings.update({
            "version": version,
            "loader": loader,
            "loader_version": loader_version,
            "memory_mb": memory_mb,
            "java_path": java_path,
            "jvm_args": jvm_args,
            "modmenu": modmenu,
        })
        if install_id:
            self.settings["selected_install_id"] = install_id
            self._selected_install_id = install_id
            for inst in self.settings.get("installations", []):
                if str(inst.get("id")) == install_id:
                    inst["version"] = version
                    inst["loader"] = loader
                    inst["loader_version"] = loader_version
                    inst["memory_mb"] = memory_mb
                    inst["java_path"] = java_path
                    inst["jvm_args"] = jvm_args
                    inst["modmenu"] = modmenu
                    break
        settings.save(self.settings)

        self.progress.configure(value=0, maximum=1)
        self._set_busy(True)
        self._set_play_status("preparing...")
        threading.Thread(
            target=self._work,
            args=(version, username, loader, modmenu, loader_version,
                  memory_mb, java_path, jvm_args, install_id),
            daemon=True).start()

    def _prepare_game(self, version: str, loader: str, loader_version: str,
                       modmenu: bool, log, status,
                       callback: dict, verb: str = "installing",
                       install_id: str = "") -> tuple[str, str]:
        game_dir = self.mc_dir
        target = version
        verify = verb != "installing"
        if loader == "none":
            log(f"{verb} {version}...")
            core.install(version, self.mc_dir, callback, verify=verify, log=log)
        else:
            want = f" {loader_version}" if loader_version else ""
            log(f"{verb} {loader}{want} for {version}...")
            target = core.install_with_loader(version, self.mc_dir, loader, callback,
                                              loader_version=loader_version,
                                              log=log, verify=verify)
            if install_id:
                game_dir = core.instance_dir(self.mc_dir, install_id)
            else:
                game_dir = core.instance_dir(self.mc_dir, target)
            os.makedirs(game_dir, exist_ok=True)
            mods_dir = os.path.join(game_dir, "mods")
            if modmenu and loader in ("fabric", "quilt"):
                if core.has_extra_mod(mods_dir, "modmenu"):
                    log("mod menu is already installed")
                else:
                    log("grabbing mod menu...")
                try:
                    path = core.install_extra_mod("modmenu", version, loader,
                                                  mods_dir, log=log)
                    log(f"got {os.path.basename(path)}")
                except Exception as exc:
                    log(f"could not install mod menu: {exc}", "warning")
            else:
                for stale in core.drop_stale_mods(mods_dir, "modmenu"):
                    log(f"removed old {stale}")
        return target, game_dir

    def _repair_installation(self, index: int) -> None:
        installations = self.settings.get("installations", [])
        if not (0 <= index < len(installations)):
            return
        if self.busy:
            self._append_log("something is already running", "warning")
            return
        installation = installations[index]
        version = str(installation.get("version") or "")
        if not version:
            return
        progress = getattr(self, "progress", None)
        if progress is not None:
            try:
                progress.configure(value=0, maximum=1)
            except tk.TclError:
                pass
        self._set_busy(True)
        self._set_play_status("repairing...")
        install_id = str(installation.get("id") or "")
        threading.Thread(
            target=self._repair_work,
            args=(version,
                  str(installation.get("loader") or "none"),
                  str(installation.get("loader_version") or ""),
                  bool(installation.get("modmenu", True)),
                  install_id),
            daemon=True).start()

    def _repair_work(self, version: str, loader: str, loader_version: str,
                     modmenu: bool,
                     install_id: str = "") -> None:
        log = lambda msg, level="info": self._ui(self._dispatch, "log", (level, msg))
        status = lambda msg: self._ui(self._dispatch, "status", msg)
        callback = {
            "setStatus": status,
            "setProgress": lambda value: self._ui(self._dispatch, "progress", value),
            "setMax": lambda value: self._ui(self._dispatch, "max", value),
        }
        try:
            self._prepare_game(version, loader, loader_version,
                               modmenu, log, status, callback, verb="repairing",
                               install_id=install_id)
            log(f"{version} is ready")
            status("ready")
        except Exception as exc:
            log(f"error: {exc.__class__.__name__.lower()}: {exc}", "error")
            status("error")
        finally:
            self._ui(self._dispatch, "busy", False)

    def _work(self, version: str, username: str, loader: str,
               modmenu: bool,
               loader_version: str = "", memory_mb: int = 0, java_path: str = "",
               jvm_args: str = "", install_id: str = "") -> None:
        log = lambda msg, level="info": self._ui(self._dispatch, "log", (level, msg))
        status = lambda msg: self._ui(self._dispatch, "status", msg)
        callback = {
            "setStatus": status,
            "setProgress": lambda value: self._ui(self._dispatch, "progress", value),
            "setMax": lambda value: self._ui(self._dispatch, "max", value),
        }
        try:
            target, game_dir = self._prepare_game(
                version, loader, loader_version, modmenu,
                log, status, callback, verb="installing",
                install_id=install_id)

            mods_dir = os.path.join(game_dir, "mods")
            try:
                compat_issues = core.check_mod_compat(mods_dir, version)
            except Exception:
                compat_issues = []
            for issue in compat_issues:
                log(issue, "warning")
            if compat_issues:
                log(f"{len(compat_issues)} mod compatibility issue(s) found - "
                    "the game may fail to start", "warning")

            skin_server = None
            provider = str(self.settings.get("skin_provider", "elyby"))
            try:
                skin_server = core.start_skin_server(username, minecraft_directory=self.mc_dir,
                                                     provider=provider, settings=self.settings, log=log)
            except Exception as exc:
                log(f"could not start skin server: {exc}", "warning")
            if not skin_server and provider != "none":
                if provider == "sklauncher":
                    log("sklauncher-fx.jar not found, install sklauncher once to get it, launching without skins", "warning")
                else:
                    log(f"launching without skins ({provider})", "warning")

            requested_java = str(java_path or "").strip()
            if requested_java:
                java_ver = core.get_java_version(requested_java)
                java_maj = core.java_major(java_ver)
                required_maj = core.required_java_major(target, self.mc_dir)
                if required_maj and java_maj and java_maj < required_maj:
                    log(f"warning: minecraft {target} wants java {required_maj}, selected java is {java_ver}", "warning")
                elif java_ver:
                    log(f"using java {java_ver}: {requested_java}", "debug")
            command = core.build_command(target, self.mc_dir, username,
                                         game_directory=game_dir,
                                         memory_mb=memory_mb, java_path=java_path,
                                         skin_server=skin_server, loader=loader,
                                         jvm_args=jvm_args)
            log(f"starting {target} as {username}")
            status(f"minecraft {target} is running")

            launch_log_path = os.path.join(game_dir, "logs", "nyxlauncher-launch.log")
            self._last_launch_log_path = launch_log_path
            crash_dir = os.path.join(game_dir, "crash-reports")
            try:
                before_crashes = {os.path.join(crash_dir, n) for n in os.listdir(crash_dir)}
            except OSError:
                before_crashes = set()
            launch_log = None
            try:
                os.makedirs(os.path.dirname(launch_log_path), exist_ok=True)
                launch_log = open(launch_log_path, "w", encoding="utf-8", errors="replace")
            except OSError as exc:
                log(f"could not open launch log: {exc}", "warning")

            def on_line(line: str) -> None:
                self._ui(self._dispatch, "log", ("debug", line))
                if launch_log is not None:
                    try:
                        launch_log.write(line + "\n")
                        launch_log.flush()
                    except OSError:
                        pass

            def on_exit(code: int) -> None:
                if launch_log is not None:
                    try:
                        launch_log.close()
                    except OSError:
                        pass
                level = "info" if code == 0 else "error"
                self._ui(self._dispatch, "log", (level, f"minecraft exited with code {code}"))
                try:
                    after = [os.path.join(crash_dir, n) for n in os.listdir(crash_dir)]
                except OSError:
                    after = []
                new_crashes = [p for p in after if p not in before_crashes and os.path.isfile(p)]
                if new_crashes:
                    newest = max(new_crashes, key=os.path.getmtime)
                    self._ui(self._dispatch, "log", ("error", f"new crash report: {newest}"))
                if code != 0:
                    hints = self._launch_failure_hints(launch_log_path, code)
                    for hint in hints:
                        self._ui(self._dispatch, "log", ("warning", hint))
                self._ui(self._dispatch, "status", "ready")
                self._ui(self._dispatch, "busy", False)
                self._ui(self.root.deiconify)

            self._ui(self.root.withdraw)
            core.spawn(
                command,
                cwd=game_dir,
                on_line=on_line,
                on_exit=on_exit,
            )
        except Exception as exc:
            self._ui(self.root.deiconify)
            log(f"error: {exc.__class__.__name__.lower()}: {exc}", "error")
            status("error")
            self._ui(self._dispatch, "busy", False)

    def _on_close(self) -> None:
        settings.save(self.settings)
        self.root.destroy()


def main(overrides: dict | None = None) -> None:
    root = tk.Tk()
    App(root, overrides)
    root.mainloop()
