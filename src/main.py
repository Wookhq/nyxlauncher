# Nyxlauncher (minecraft launcher) developed by Wookhq 

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import threading
import time

from nyx import core, settings

try:
    import minecraft_launcher_lib as mclib
except ImportError:
    sys.exit("minecraft-launcher-lib is missing, run: pip install -r requirements.txt")


def _log(level: str, message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')} {level}] {message}", flush=True)


def _console_callback() -> dict:
    def set_status(message: str) -> None:
        _log("info", message)

    return {
        "setStatus": set_status,
        "setProgress": lambda _value: None,
        "setMax": lambda _value: None,
    }


def _resolve_version(version: str | None, minecraft_directory: str, stored: dict) -> str:
    if version:
        return version
    if stored.get("version"):
        return str(stored["version"])
    return mclib.utils.get_latest_version()["release"]


def _run_install(version: str, minecraft_directory: str, verify: bool = True) -> None:
    _log("info", f"installing {version} to {minecraft_directory}")
    core.install(version, minecraft_directory, _console_callback(), verify=verify)
    _log("info", "installation complete")


def main() -> None:
    parser = argparse.ArgumentParser(prog="nyxlauncher", description="offline-only minecraft launcher")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--username", help="offline username (default: from settings)")
    common.add_argument("--dir", dest="minecraft_directory", help="minecraft directory (default: from settings)")

    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("install", parents=[common], help="download/repair a version without launching")
    subparsers.add_parser("play", parents=[common], help="install and launch, streaming the game output")
    subparsers.add_parser("cmd", parents=[common], help="install and print the launch command")
    for item in subparsers.choices.values():
        item.add_argument("version", nargs="?", help="minecraft version (default: from settings/latest release)")
    subparsers.add_parser("gui", parents=[common], help="open the graphical launcher (default)")

    args = parser.parse_args()
    stored = settings.load()
    detected = None
    if not str(stored.get("minecraft_directory") or "").strip():
        detected = settings.detect_minecraft_directory()
        if detected:
            stored["minecraft_directory"] = detected
            settings.save(stored)
    minecraft_directory = getattr(args, "minecraft_directory", None) or settings.minecraft_directory(stored)
    username = getattr(args, "username", None) or str(stored.get("username") or "Steve")

    if args.command in ("install", "play", "cmd"):
        for line in core.system_debug_lines():
            _log("debug", line)
        _log("debug", f"minecraft directory: {minecraft_directory}")
        _log("debug", f"username: {username}")
        if detected:
            _log("info", f"using detected minecraft directory {detected}")
        version = _resolve_version(getattr(args, "version", None), minecraft_directory, stored)
        _run_install(version, minecraft_directory, verify=args.command == "install")

        if args.command == "install":
            return

        skin_server = None
        provider = str(stored.get("skin_provider", "elyby"))
        try:
            skin_server = core.start_skin_server(
                username, minecraft_directory=minecraft_directory,
                provider=provider, settings=stored,
                log=lambda msg, level="info": _log(level, msg))
        except Exception as exc:
            _log("warning", f"could not start skin server: {exc}")
        if not skin_server and provider != "none":
            if provider == "sklauncher":
                _log("warning", "sklauncher-fx.jar not found, install sklauncher once to get it, launching without skins")
            else:
                _log("warning", f"launching without skins ({provider})")

        memory_mb = int(stored.get("memory_mb") or 0)
        java_path = str(stored.get("java_path") or "")
        jvm_args = str(stored.get("jvm_args") or "")
        loader = str(stored.get("loader") or "none")

        mods_dir = os.path.join(minecraft_directory, "mods")
        try:
            compat_issues = core.check_mod_compat(mods_dir, version)
        except Exception:
            compat_issues = []
        for issue in compat_issues:
            _log("warning", issue)
        if compat_issues:
            _log("warning",
                 f"{len(compat_issues)} mod compatibility issue(s) found - "
                 "the game may fail to start")

        if args.command == "cmd":
            command = core.build_command(version, minecraft_directory, username,
                                         memory_mb=memory_mb, java_path=java_path,
                                         jvm_args=jvm_args, skin_server=skin_server,
                                         loader=loader)
            if sys.platform == "win32":
                print(subprocess.list2cmdline(command))
            else:
                print(shlex.join(command))
            return

        done = threading.Event()
        launch_log_path = os.path.join(minecraft_directory, "logs", "nyxlauncher-launch.log")
        launch_log = None
        try:
            os.makedirs(os.path.dirname(launch_log_path), exist_ok=True)
            launch_log = open(launch_log_path, "w", encoding="utf-8", errors="replace")
            _log("info", f"launch log: {launch_log_path}")
        except OSError as exc:
            _log("warning", f"could not open launch log: {exc}")

        def on_line(line: str) -> None:
            _log("debug", line)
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
            _log("info" if code == 0 else "error", f"minecraft exited with code {code}")
            done.set()

        _log("info", f"starting {version} as {username}")
        core.spawn(
            core.build_command(version, minecraft_directory, username,
                               memory_mb=memory_mb, java_path=java_path,
                               jvm_args=jvm_args, skin_server=skin_server,
                               loader=loader),
            cwd=minecraft_directory,
            on_line=on_line,
            on_exit=on_exit,
        )
        done.wait()
        return

    from nyx import gui

    gui.main({
        "username": getattr(args, "username", None),
        "minecraft_directory": getattr(args, "minecraft_directory", None),
    })


if __name__ == "__main__":
    main()
