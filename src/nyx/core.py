# this is the core function of nyxlauncher
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from typing import Callable, Iterator

import minecraft_launcher_lib as mclib
import requests

from . import __version__

FALLBACK_JAVA_RUNTIME = "jre-legacy"
NEOFORGE_VERSIONS_URL = ("https://maven.neoforged.net/api/maven/versions/"
                         "releases/net/neoforged/neoforge")
FETCH_ATTEMPTS = 3


def _human_size(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _log_msg(log, message: str, level: str = "info") -> None:
    if log is None:
        return
    try:
        log(message, level)
    except TypeError:
        try:
            log(message)
        except Exception:
            pass
    except Exception:
        pass


def _download_to_file(url: str, dest: str, log=None, label: str = "",
                      expected: str | None = None, algorithm: str | None = None,
                      timeout=(15, 120)) -> int:
    tag = label or os.path.basename(dest)
    started = time.monotonic()
    _log_msg(log, f"downloading {tag}: {url}")
    resp = requests.get(url, timeout=timeout, stream=True)
    resp.raise_for_status()
    try:
        total = int(resp.headers.get("content-length") or 0)
    except ValueError:
        total = 0
    if total:
        _log_msg(log, f"{tag}: {_human_size(total)} to download")
    else:
        _log_msg(log, f"{tag}: size unknown, downloading...")
    hasher = hashlib.new(algorithm) if (algorithm and expected) else None
    tmp = dest + ".part"
    done = 0
    next_report = 2 * 1024 * 1024
    try:
        with open(tmp, "wb") as f:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                if hasher is not None:
                    hasher.update(chunk)
                if total and log is not None and done >= next_report:
                    pct = min(100, int(done * 100 / total))
                    _log_msg(log, f"{tag}: {pct}% "
                             f"({_human_size(done)}/{_human_size(total)})")
                    next_report += 2 * 1024 * 1024
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    if hasher is not None:
        digest = hasher.hexdigest()
        if digest != expected:
            with contextlib.suppress(OSError):
                os.remove(tmp)
            raise RuntimeError(
                f"checksum mismatch for {os.path.basename(dest)}: "
                f"expected {expected}, got {digest}")
    os.replace(tmp, dest)
    elapsed = max(time.monotonic() - started, 0.001)
    speed = done / elapsed
    _log_msg(log, f"{tag}: saved {os.path.basename(dest)} "
             f"({_human_size(done)} in {elapsed:.1f}s, {_human_size(speed)}/s)")
    return done



def _memory() -> tuple[int | None, int | None]:
    try:
        if sys.platform == "win32":
            import ctypes

            class MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatusEx()
            status.dwLength = ctypes.sizeof(MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys), int(status.ullAvailPhys)
            return None, None

        try:
            total = free = None
            with open("/proc/meminfo", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        total = int(line.split()[1]) * 1024
                    elif line.startswith("MemAvailable:"):
                        free = int(line.split()[1]) * 1024
            if total:
                return total, free
        except (OSError, ValueError):
            pass

        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            total = os.sysconf("SC_PHYS_PAGES") * page_size
            try:
                free = os.sysconf("SC_AVPHYS_PAGES") * page_size
            except (OSError, ValueError):
                free = None
            return int(total), int(free) if free is not None else None
        except (OSError, ValueError, AttributeError):
            pass

        return None, None
    except Exception:
        return None, None


def _format_bytes(value: int | None) -> str:
    if value is None:
        return "unknown"
    gib = value / (1024 ** 3)
    if gib >= 1:
        return f"{gib:.1f} GB"
    return f"{value / (1024 ** 2):.0f} MB"


def system_debug_lines() -> list[str]:
    total, free = _memory()
    lines = [
        f"nyxlauncher {__version__}",
        f"os: {platform.platform()}",
        f"python: {platform.python_version()} ({platform.machine()})",
        f"cpu: {os.cpu_count() or 'unknown'} threads",
        f"ram: {_format_bytes(free)} free of {_format_bytes(total)}",
    ]
    return lines


def offline_uuid(username: str) -> str:
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{username}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def make_options(username: str) -> dict:
    return {
        "username": username,
        "uuid": offline_uuid(username),
        "token": "nyxlauncher",
        "launcherName": "nyxlauncher",
        "launcherVersion": __version__,
        "enableLoggingConfig": True,
    }


def _read_version_json(version: str, minecraft_directory: str) -> dict:
    path = os.path.join(minecraft_directory, "versions", version, f"{version}.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    parent_id = data.get("inheritsFrom")
    if parent_id:
        try:
            parent = _read_version_json(parent_id, minecraft_directory)
        except (OSError, ValueError):
            parent = {}
        merged = dict(parent)
        merged.update(data)
        merged.pop("inheritsFrom", None)
        return merged
    return data


def ensure_java(version: str, minecraft_directory: str, callback: dict | None = None) -> str | None:
    try:
        data = _read_version_json(version, minecraft_directory)
    except (OSError, ValueError):
        return None
    if data.get("javaVersion"):
        return None

    exe = mclib.runtime.get_executable_path(FALLBACK_JAVA_RUNTIME, minecraft_directory)
    if exe:
        return exe

    if callback is not None:
        callback.get("setStatus", lambda _msg: None)("install java runtime")
    try:
        mclib.runtime.install_jvm_runtime(FALLBACK_JAVA_RUNTIME, minecraft_directory, callback=callback)
    except Exception:
        pass
    return mclib.runtime.get_executable_path(FALLBACK_JAVA_RUNTIME, minecraft_directory) or mclib.utils.get_java_executable()


def get_java_version(java_path: str) -> str | None:
    java_path = os.path.expanduser(str(java_path or "").strip())
    if not java_path or not os.path.isfile(java_path):
        return None
    try:
        proc = subprocess.run([java_path, "-version"], capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    output = (proc.stderr or "") + "\n" + (proc.stdout or "")
    match = re.search(r'version "([^"]+)"', output)
    if match:
        return match.group(1)
    match = re.search(r"openjdk\s+(\S+)", output, re.IGNORECASE)
    return match.group(1) if match else None


def java_major(version_str: str | None) -> int | None:
    if not version_str:
        return None
    m = re.match(r"(\d+)(?:\.(\d+))?", str(version_str).strip())
    if not m:
        return None
    major = int(m.group(1))
    if major == 1 and m.group(2):
        return int(m.group(2))
    return major


def detect_java_paths() -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def add(path: str | None) -> None:
        if not path:
            return
        path = os.path.abspath(os.path.expanduser(str(path).strip()))
        key = os.path.normcase(path)
        if key in seen or not os.path.isfile(path):
            return
        seen.add(key)
        candidates.append(path)

    for env_name in ("JAVA_HOME", "JDK_HOME"):
        base = os.environ.get(env_name)
        if base:
            add(os.path.join(base, "bin", "java.exe" if sys.platform == "win32" else "java"))
    add(shutil.which("java"))
    try:
        add(mclib.utils.get_java_executable())
    except Exception:
        pass
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if not base:
                continue
            java_root = os.path.join(base, "Java")
            try:
                names = sorted(os.listdir(java_root), reverse=True)
            except OSError:
                names = []
            for name in names:
                add(os.path.join(java_root, name, "bin", "java.exe"))
    else:
        jvm_root = "/usr/lib/jvm"
        try:
            names = sorted(os.listdir(jvm_root), reverse=True)
        except OSError:
            names = []
        for name in names:
            add(os.path.join(jvm_root, name, "bin", "java"))
    return candidates


def required_java_major(version: str, minecraft_directory: str) -> int | None:
    try:
        data = _read_version_json(version, minecraft_directory)
    except Exception:
        return None
    java = data.get("javaVersion")
    if isinstance(java, dict):
        major = java.get("majorVersion")
        try:
            return int(major)
        except (TypeError, ValueError):
            return None
    return None


def version_installed(version: str, minecraft_directory: str) -> bool:
    return os.path.isfile(os.path.join(minecraft_directory, "versions", version,
                                       f"{version}.json"))


def find_installed_loader_id(version: str, minecraft_directory: str,
                             loader_id: str,
                             loader_version: str | None = None) -> str | None:
    def exists(candidate: str) -> bool:
        return os.path.isfile(os.path.join(minecraft_directory, "versions",
                                           candidate, f"{candidate}.json"))

    if loader_version:
        try:
            candidate = mclib.mod_loader.get_mod_loader(loader_id).get_installed_version(
                version, loader_version)
        except Exception:
            candidate = None
        return candidate if candidate and exists(candidate) else None

    versions_dir = os.path.join(minecraft_directory, "versions")
    try:
        names = os.listdir(versions_dir)
    except OSError:
        return None
    wanted = (version, version.removeprefix("1."))
    candidates: list[str] = []
    for name in names:
        if loader_id in ("fabric", "quilt"):
            if name.startswith(f"{loader_id}-loader-") and name.endswith(f"-{version}"):
                candidates.append(name)
        elif loader_id == "forge":
            if name.startswith(f"{version}-forge-"):
                candidates.append(name)
        elif loader_id == "neoforge":
            if name.startswith("neoforge-") and \
                    _neoforge_mc_version(name[len("neoforge-"):]) in wanted:
                candidates.append(name)
    candidates.sort(reverse=True)
    return candidates[0] if candidates else None


def install(version: str, minecraft_directory: str, callback: dict | None = None,
            verify: bool = True, log=None) -> None:
    if not verify and version_installed(version, minecraft_directory):
        if log is not None:
            _forward_installer_line(log, f"{version} is already installed")
        return
    mclib.install.install_minecraft_version(version, minecraft_directory, callback=callback)
    ensure_java(version, minecraft_directory, callback)


def default_sklauncher_agent_path() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, ".minecraft", "sklauncher-fx.jar")
    return os.path.join(os.path.expanduser("~"), ".minecraft", "sklauncher-fx.jar")


def _sklauncher_agent_version_path(agent_path: str) -> str:
    return agent_path + ".version.json"


def _read_sklauncher_agent_version(agent_path: str) -> dict:
    try:
        with open(_sklauncher_agent_version_path(agent_path), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _write_sklauncher_agent_version(agent_path: str, info: dict) -> None:
    path = _sklauncher_agent_version_path(agent_path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)

def _download_and_extract_sklauncher_fx(log=None) -> bool:
    import lzma
    urls = [
        "https://files.skmedix.pl/launcher.jar.pack",
        "https://s1.skmedix.pl/launcher.jar.pack",
        "https://s2.skmedix.pl/launcher.jar.pack",
        "https://s3.skmedix.pl/launcher.jar.pack",
    ]
    agent_path = default_sklauncher_agent_path()
    for url in urls:
        try:
            if log is not None:
                log(f"Downloading sklauncher-fx.jar from {url}...")
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            data = resp.content
            jar_data = lzma.decompress(data)
            os.makedirs(os.path.dirname(agent_path) or ".", exist_ok=True)
            tmp = agent_path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(jar_data)
            os.replace(tmp, agent_path)
            if log is not None:
                log("sklauncher-fx.jar downloaded and extracted successfully.")
            return True
        except Exception as exc:
            if log is not None:
                log(f"Failed to download sklauncher-fx.jar from {url}: {exc}", "warning")
            continue
    if not os.path.isfile(agent_path):
        if log is not None:
            log("Could not download sklauncher-fx.jar; using existing jar if present.", "warning")
    return os.path.isfile(agent_path)


def _update_sklauncher_agent(agent_path: str, version_url: str, log=None) -> bool:
    version_url = str(version_url or "").strip()
    if not version_url:
        return os.path.isfile(agent_path)
    try:
        resp = requests.get(version_url, timeout=15)
        resp.raise_for_status()
        meta = resp.json()
        if not isinstance(meta, dict):
            raise ValueError("version file must be a JSON object")
        remote_version = str(meta.get("version") or "").strip()
        jar_url = str(meta.get("url") or "").strip()
        sha256 = str(meta.get("sha256") or "").strip().lower()
        if not remote_version or not jar_url or not sha256:
            raise ValueError("version file must include version, url, sha256")

        local = _read_sklauncher_agent_version(agent_path)
        local_version = str(local.get("version") or "").strip()
        local_sha = str(local.get("sha256") or "").strip().lower()
        if (os.path.isfile(agent_path)
                and local_version == remote_version
                and local_sha == sha256):
            return True

        if log is not None:
            log(f"updating sklauncher-fx.jar to {remote_version}...")
        jar_resp = requests.get(jar_url, timeout=60)
        jar_resp.raise_for_status()
        data = jar_resp.content
        digest = hashlib.sha256(data).hexdigest()
        if digest != sha256:
            raise ValueError(f"sha256 mismatch for sklauncher-fx.jar: {digest}")
        os.makedirs(os.path.dirname(agent_path) or ".", exist_ok=True)
        tmp = agent_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, agent_path)
        _write_sklauncher_agent_version(agent_path, {
            "version": remote_version,
            "sha256": sha256,
            "url": jar_url,
        })
        if log is not None:
            log(f"sklauncher-fx.jar updated to {remote_version}")
        return True
    except Exception as exc:
        if log is not None:
            log(f"could not update sklauncher-fx.jar: {exc}", "warning")
        return os.path.isfile(agent_path)


def _split_jvm_args(value: str) -> list[str]:
    value = str(value or "").strip()
    if not value:
        return []
    try:
        return shlex.split(value, posix=os.name != "nt")
    except ValueError:
        return [part for part in value.split() if part]


def build_command(version: str, minecraft_directory: str, username: str,
                  game_directory: str | None = None,
                  memory_mb: int = 0, java_path: str = "",
                  skin_server=None, loader: str = "none",
                  jvm_args: str = "") -> list[str]:
    options = make_options(username)
    if game_directory:
        options["gameDirectory"] = game_directory
    requested_java = str(java_path or "").strip()
    if requested_java:
        options["executablePath"] = requested_java
    else:
        java = ensure_java(version, minecraft_directory)
        if java:
            options["executablePath"] = java
    jvm_arguments: list[str] = []
    if memory_mb and int(memory_mb) > 0:
        jvm_arguments.append(f"-Xmx{int(memory_mb)}M")
    jvm_arguments.extend(_split_jvm_args(jvm_args))
    if skin_server:
        if isinstance(skin_server, dict) and skin_server.get("provider") == "sklauncher":


            agent_path = str(skin_server.get("path") or default_sklauncher_agent_path())
            agent_path = os.path.expanduser(agent_path)
            if os.path.isfile(agent_path):
                gametype = "vanilla" if loader == "none" else str(loader or "vanilla")
                jvm_arguments.extend([
                    f"-javaagent:{agent_path}",
                    "-Dsklauncher.dns=true",
                    f"-Dsklauncher.gametype={gametype}",
                    f"-Dsklauncher.minecraft={version}",
                    "-Dsklauncher.discordrpc=false",
                ])
        else:
            agent = skin_server.get("javaagent") if isinstance(skin_server, dict) else None
            if agent:
                jvm_arguments.append(agent)
    if jvm_arguments:
        options["jvmArguments"] = jvm_arguments
    return mclib.command.get_minecraft_command(version, minecraft_directory, options)


AUTHLIB_INJECTOR_REPO = "yushijinhun/authlib-injector"
SKIN_PROVIDERS = ("sklauncher", "elyby", "none")


def ely_lookup(username: str) -> dict | None:
    try:
        resp = requests.get(
            f"https://authserver.ely.by/api/users/profiles/minecraft/{username}",
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        return None
    return None


def _authlib_injector_path(minecraft_directory: str) -> str | None:
    cache_dir = os.path.join(minecraft_directory, "authlib-injector")
    os.makedirs(cache_dir, exist_ok=True)
    try:
        release = _github_latest_stable(AUTHLIB_INJECTOR_REPO)
    except Exception:
        release = None
    if release and release.get("url") and release.get("filename"):
        filename = str(release["filename"])
        dest = os.path.join(cache_dir, filename)
        digest = str(release.get("digest") or "")
        expected = digest.removeprefix("sha256:") if digest.startswith("sha256:") else None
        algorithm = "sha256" if expected else None
        if os.path.isfile(dest) and (not expected or _file_digest(dest, algorithm) == expected):
            for stale in drop_stale_mods(cache_dir, "authlib-injector", filename):
                pass
            return dest
        try:
            resp = requests.get(release["url"], timeout=60)
            resp.raise_for_status()
            data = resp.content
            if expected and hashlib.new("sha256", data).hexdigest() != expected:
                return None
            with open(dest, "wb") as f:
                f.write(data)
            for stale in drop_stale_mods(cache_dir, "authlib-injector", filename):
                pass
            return dest
        except Exception:
            return None

    try:
        jars = sorted(name for name in os.listdir(cache_dir)
                      if name.lower().endswith(".jar"))
    except OSError:
        jars = []
    if jars:
        return os.path.join(cache_dir, jars[-1])
    return None


def start_skin_server(username: str, lookup=None, minecraft_directory: str | None = None,
                      provider: str = "sklauncher", settings: dict | None = None,
                      log=None) -> dict | None:

    if isinstance(lookup, str):
        provider = lookup
        lookup = None

    if provider not in SKIN_PROVIDERS:
        provider = "sklauncher"

    if provider == "none":
        return None

    if provider == "sklauncher":


        settings = settings or {}
        agent_path = str(settings.get("sklauncher_agent_path") or "").strip()
        if not agent_path:
            agent_path = default_sklauncher_agent_path()
        agent_path = os.path.expanduser(agent_path)
        version_url = str(settings.get("sklauncher_agent_version_url") or "").strip()
        if version_url:
            _update_sklauncher_agent(agent_path, version_url, log=log)
        if not os.path.isfile(agent_path):
            _prune_stale_instances(minecraft_directory)
            if not os.path.isfile(agent_path):
                if not _download_and_extract_sklauncher_fx(log):
                    return None
        return {"provider": "sklauncher", "path": agent_path}


    if lookup is None:
        lookup = ely_lookup
    try:
        profile = lookup(username)
    except Exception:
        profile = None
    if not profile:
        return None

    if minecraft_directory:
        mc_dir = minecraft_directory
    elif sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        mc_dir = os.path.join(base, ".minecraft")
    else:
        mc_dir = os.path.join(os.path.expanduser("~"), ".minecraft")
    jar = _authlib_injector_path(mc_dir)
    if not jar:
        return None
    return {"javaagent": f"-javaagent:{jar}=ely.by", "jar": jar}


def runtime_java(version: str, minecraft_directory: str, callback: dict | None = None) -> str:
    try:
        data = _read_version_json(version, minecraft_directory)
    except (OSError, ValueError):
        return mclib.utils.get_java_executable()
    component = (data.get("javaVersion") or {}).get("component")
    if component:
        exe = mclib.runtime.get_executable_path(component, minecraft_directory)
        if exe:
            return exe
    return ensure_java(version, minecraft_directory, callback) or mclib.utils.get_java_executable()


def instance_dir(minecraft_directory: str, version_id: str) -> str:
    return os.path.join(minecraft_directory, "instances", version_id)


def _prune_stale_instances(minecraft_directory: str) -> None:
    installed = {info["id"] for info in mclib.utils.get_installed_versions(minecraft_directory)}
    inst_dir = os.path.join(minecraft_directory, "instances")
    if not os.path.isdir(inst_dir):
        return
    for name in os.listdir(inst_dir):
        path = os.path.join(inst_dir, name)
        if os.path.isdir(path) and name not in installed:
            shutil.rmtree(path)


def _forward_installer_line(log, line: str) -> None:
    level = "debug" if line.startswith("Downloading library") else "info"
    try:
        log(line, level)
    except TypeError:
        log(line)


@contextlib.contextmanager
def stream_installer_output(log: Callable[[str], None] | None = None) -> Iterator[None]:
    if log is None:
        yield
        return
    original_run = subprocess.run

    def run(command, *args, **kwargs):
        if "input" in kwargs or "timeout" in kwargs:
            return original_run(command, *args, **kwargs)
        kwargs.pop("capture_output", None)
        stdout = kwargs.pop("stdout", None)
        kwargs.pop("stderr", None)
        kwargs.pop("text", None)
        kwargs.pop("encoding", None)
        kwargs.pop("errors", None)
        if stdout is subprocess.DEVNULL:
            kwargs["stdout"] = subprocess.DEVNULL
            return original_run(command, *args, **kwargs)
        check = kwargs.pop("check", False)
        process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True,
                                   encoding="utf-8", errors="replace", **kwargs)
        lines: list[str] = []
        assert process.stdout is not None
        for line in iter(process.stdout.readline, ""):
            line = line.rstrip("\n")
            if line:
                lines.append(line)
                _forward_installer_line(log, line)
        process.stdout.close()
        returncode = process.wait()
        output = "\n".join(lines)
        if check and returncode != 0:
            raise subprocess.CalledProcessError(returncode, command, output=output)
        return subprocess.CompletedProcess(command, returncode, stdout=output,
                                           stderr=None)

    subprocess.run = run
    try:
        yield
    finally:
        subprocess.run = original_run


def install_with_loader(version: str, minecraft_directory: str, loader_id: str,
                        callback: dict | None = None,
                        loader_version: str | None = None,
                        log=None, verify: bool = True) -> str:
    if not verify:
        installed = find_installed_loader_id(version, minecraft_directory, loader_id,
                                             loader_version or None)
        if installed and version_installed(version, minecraft_directory):
            if log is not None:
                _forward_installer_line(log, f"{installed} is already installed")
            return installed
    mclib.install.install_minecraft_version(version, minecraft_directory, callback=callback)
    java = runtime_java(version, minecraft_directory, callback)
    if loader_id == "neoforge":
        return _install_neoforge(version, minecraft_directory, java, callback,
                                 loader_version, log=log)
    loader = mclib.mod_loader.get_mod_loader(loader_id)
    with stream_installer_output(log):
        return loader.install(version, minecraft_directory, callback=callback, java=java,
                              loader_version=loader_version or None)


def _install_neoforge(version: str, minecraft_directory: str, java: str,
                      callback: dict | None, loader_version: str | None,
                      log=None) -> str:
    if not loader_version:
        found = loader_versions("neoforge", version)
        if not found:
            raise RuntimeError(f"no neoforge build for {version}")
        loader_version = found[0]
    base = mclib.mod_loader.Neoforge()
    with stream_installer_output(log):
        base.install(version, minecraft_directory, callback or {}, java, loader_version)
    installed = base.get_installed_version(version, loader_version)
    mclib.install.install_minecraft_version(installed, minecraft_directory,
                                            callback=callback)
    return installed


def _seed_lib_cache(url: str, data) -> None:
    try:
        import datetime
        from minecraft_launcher_lib import _helper
        response = requests.Response()
        response.status_code = 200
        response.url = url
        response.headers["content-type"] = "application/json"
        response._content = json.dumps(data).encode("utf-8")
        _helper._requests_response_cache[url] = {
            "response": response,
            "datetime": datetime.datetime.now(),
        }
    except Exception:
        pass


def _http_json(url: str, attempts: int = FETCH_ATTEMPTS,
               params: dict | None = None) -> dict | list:
    last = ""
    for attempt in range(attempts):
        try:
            resp = requests.get(url, params=params, timeout=30,
                                headers={"User-Agent": f"nyxlauncher/{__version__}"})
            if resp.status_code != 200:
                raise RuntimeError(f"http {resp.status_code}")
            data = resp.json()
        except Exception as exc:
            last = str(exc)
            if attempt + 1 >= attempts:
                raise RuntimeError(last or "fetch failed") from None
            time.sleep(0.6 * (attempt + 1))
        else:
            _seed_lib_cache(url, data)
            return data
    raise RuntimeError(last or "fetch failed")


def neoforge_maven_versions() -> list[str]:
    data = _http_json(NEOFORGE_VERSIONS_URL)
    if not isinstance(data, dict):
        raise RuntimeError("unexpected neoforge payload")
    return [v for v in data.get("versions", []) if isinstance(v, str)]


def _neoforge_mc_version(neoforge_version: str) -> str:
    parts = neoforge_version.split("-", 1)[0].split(".")
    return f"{parts[0]}.{parts[1]}" if len(parts) >= 2 else ""


def supported_mc_versions(loader_id: str) -> list[str]:
    if loader_id == "neoforge":
        found: list[str] = []
        for current in neoforge_maven_versions():
            minecraft_version = _neoforge_mc_version(current)
            if minecraft_version and minecraft_version not in found:
                found.append(minecraft_version)
        return found
    last = ""
    for attempt in range(FETCH_ATTEMPTS):
        try:
            return list(mclib.mod_loader.get_mod_loader(loader_id)
                        .get_minecraft_versions(False))
        except Exception as exc:
            last = str(exc)
            if attempt + 1 >= FETCH_ATTEMPTS:
                raise RuntimeError(last or "fetch failed") from None
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(last or "fetch failed")


def loader_versions(loader_id: str, minecraft_version: str) -> list[str]:
    if loader_id == "neoforge":
        wanted = (minecraft_version, minecraft_version.removeprefix("1."))
        matched = [v for v in neoforge_maven_versions()
                   if _neoforge_mc_version(v) in wanted]
        matched.reverse()
        return matched
    last = ""
    for attempt in range(FETCH_ATTEMPTS):
        try:
            loader = mclib.mod_loader.get_mod_loader(loader_id)
            found = list(loader.get_loader_versions(minecraft_version, False))
            if found or minecraft_version.startswith("1."):
                return found
            return list(loader.get_loader_versions(f"1.{minecraft_version}", False))
        except Exception as exc:
            last = str(exc)
            if attempt + 1 >= FETCH_ATTEMPTS:
                raise RuntimeError(last or "fetch failed") from None
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(last or "fetch failed")


def _modrinth_versions(slug: str, game_versions: list[str] | None,
                       loaders: list[str] | None) -> list:
    params: dict = {}
    if game_versions:
        params["game_versions"] = json.dumps(game_versions)
    if loaders:
        params["loaders"] = json.dumps(loaders)
    url = f"https://api.modrinth.com/v2/project/{slug}/version"
    data = _http_json(url, params=params)
    return data if isinstance(data, list) else []


def _supports_minecraft(version: dict, minecraft_version: str) -> bool:
    game_versions = version.get("game_versions")
    if not isinstance(game_versions, list) or not game_versions:
        return True
    return minecraft_version in game_versions


def _mentions_loader(number: str, tag: str) -> bool:
    if tag == "forge":
        return "forge" in number and "neoforge" not in number
    return tag in number


def _choose_loader_build(versions: list, loader: str) -> dict:
    tags = [loader] + (["fabric"] if loader == "quilt" else [])

    def number(version: dict) -> str:
        return str(version.get("version_number", "")).lower()

    for version in versions:
        if any(_mentions_loader(number(version), tag) for tag in tags):
            return version
    for version in versions:
        if "universal" not in number(version):
            return version
    return versions[0]


def _file_digest(path: str, algorithm: str) -> str | None:
    try:
        digest = hashlib.new(algorithm)
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
        return digest.hexdigest()
    except (OSError, ValueError):
        return None


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value))


def _scan_mod_deps(dest_dir: str) -> set[str]:
    names: set[str] = set()
    try:
        for name in os.listdir(dest_dir):
            if name.lower().endswith((".jar", ".zip")):
                names.add(name.lower())
    except OSError:
        pass
    return names


def check_modrinth_dependencies(version: dict, dest_dir: str,
                                 log: Callable[[str], None] | None = None) -> list[str]:
    deps = version.get("dependencies") if isinstance(version, dict) else None
    if not deps or not isinstance(deps, list):
        return []
    installed = _scan_mod_deps(dest_dir)
    warnings: list[str] = []
    for dep in deps:
        if not isinstance(dep, dict):
            continue
        if str(dep.get("dependency_type") or "") != "required":
            continue
        project_id = str(dep.get("project_id") or "").strip()
        if not project_id:
            continue
        slug = project_id.lower()
        if not any(slug in name for name in installed):
            warnings.append(
                f"warning: this mod requires '{project_id}' but it was not found in the mods folder")
    if warnings and log is not None:
        for message in warnings:
            try:
                log(message, "warning")
            except TypeError:
                log(message)
    return warnings


GITHUB_FIRST_PROJECTS = {}


def _github_latest_stable(repo: str) -> dict | None:
    try:
        data = _http_json(f"https://api.github.com/repos/{repo}/releases")
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    for release in data:
        if release.get("draft") or release.get("prerelease"):
            continue
        for asset in release.get("assets") or []:
            name = str(asset.get("name") or "")
            url = asset.get("browser_download_url")
            if name.endswith(".jar") and url:
                return {
                    "version": str(release.get("tag_name") or ""),
                    "filename": name,
                    "url": url,
                    "digest": str(asset.get("digest") or ""),
                }
    return None


def _modrinth_search(query: str, game_versions: list[str] | None,
                    loaders: list[str] | None, limit: int = 40,
                    project_type: str = "") -> list:
    facets: list[list[str]] = []
    if project_type:
        facets.append([f"project_type:{project_type}"])
    params: dict = {"limit": limit, "sort": "relevance"}
    if query:
        params["query"] = query
    if facets:
        params["facets"] = json.dumps(facets)
    if game_versions:
        params["game_versions"] = json.dumps(game_versions)
    if loaders:
        params["loaders"] = json.dumps(loaders)
    data = _http_json("https://api.modrinth.com/v2/search", params=params)
    hits = data.get("hits") if isinstance(data, dict) else None
    return hits if isinstance(hits, list) else []


def _modrinth_project(project_id: str) -> dict | None:
    try:
        data = _http_json(f"https://api.modrinth.com/v2/project/{project_id}")
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _modrinth_project_files(project_id: str, game_versions: list[str],
                            loaders: list[str]) -> list:
    versions = _modrinth_versions(project_id, game_versions, loaders)
    files: list = []
    for version in versions:
        for file in version.get("files") or []:
            if file.get("primary"):
                files.append(file)
    return files


ICON_CACHE_NAME = "icons"
ICON_CACHE_LIMIT = 128 * 1024 * 1024
_ICON_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


def icon_cache_dir() -> str:
    from . import settings

    return os.path.join(settings.data_dir(), ICON_CACHE_NAME)


def _icon_cache_path(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    ext = os.path.splitext(url.split("?", 1)[0])[1].lower()
    if ext not in _ICON_EXTENSIONS:
        ext = ".png"
    return os.path.join(icon_cache_dir(), digest + ext)


def _prune_icon_cache(limit: int = ICON_CACHE_LIMIT) -> None:
    cache_dir = icon_cache_dir()
    try:
        entries = os.listdir(cache_dir)
    except OSError:
        return
    sized: list[tuple[float, str, int]] = []
    total = 0
    for name in entries:
        path = os.path.join(cache_dir, name)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        sized.append((stat.st_mtime, path, stat.st_size))
        total += stat.st_size
    if total <= limit:
        return
    sized.sort()
    for _mtime, path, size in sized:
        if total <= limit:
            break
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass


def cached_icon_bytes(url: str) -> bytes | None:
    try:
        with open(_icon_cache_path(url), "rb") as handle:
            return handle.read()
    except OSError:
        return None


def store_icon_bytes(url: str, data: bytes) -> None:
    path = _icon_cache_path(url)
    try:
        os.makedirs(icon_cache_dir(), exist_ok=True)
        temp = f"{path}.{uuid.uuid4().hex[:8]}.part"
        with open(temp, "wb") as handle:
            handle.write(data)
        os.replace(temp, path)
    except OSError:
        return
    _prune_icon_cache()


VERSION_CACHE_NAME = "versions"
VERSION_CACHE_TTL = 6 * 3600
VERSION_LISTS = ("minecraft", "latest", "forge", "fabric", "quilt", "neoforge")
LOADER_LISTS = ("forge", "fabric", "quilt", "neoforge")


def version_cache_dir() -> str:
    from . import settings

    return os.path.join(settings.data_dir(), VERSION_CACHE_NAME)


def version_cache_path(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))
    return os.path.join(version_cache_dir(), f"{safe}.json")


def load_version_cache(name: str) -> tuple | None:

    try:
        with open(version_cache_path(name), encoding="utf-8") as handle:
            entry = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict):
        return None
    data = entry.get("data")
    saved_at = entry.get("saved_at")
    if data is None or not isinstance(saved_at, (int, float)):
        return None
    return data, float(saved_at)


def store_version_cache(name: str, data) -> None:
    path = version_cache_path(name)
    temp = f"{path}.{uuid.uuid4().hex[:8]}.part"
    try:
        os.makedirs(version_cache_dir(), exist_ok=True)
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump({"saved_at": time.time(), "data": data}, handle,
                      default=str)
        os.replace(temp, path)
    except (OSError, ValueError, TypeError):
        try:
            os.remove(temp)
        except OSError:
            pass


def version_cache_age(name: str) -> float | None:

    entry = load_version_cache(name)
    if entry is None:
        return None
    return max(time.time() - entry[1], 0.0)


def version_cache_fresh(name: str, ttl: float = VERSION_CACHE_TTL) -> bool:
    age = version_cache_age(name)
    return age is not None and age < ttl


def cached_version_snapshot() -> dict | None:

    entry = load_version_cache("minecraft")
    if entry is None:
        return None
    infos = entry[0]
    if not isinstance(infos, list):
        return None
    latest: dict = {}
    latest_entry = load_version_cache("latest")
    if latest_entry and isinstance(latest_entry[0], dict):
        latest = latest_entry[0]
    support: dict[str, list | None] = {}
    for loader in LOADER_LISTS:
        loader_entry = load_version_cache(loader)
        if loader_entry is None:
            continue
        support[loader] = loader_entry[0]
    return {
        "infos": infos,
        "latest": latest,
        "support": support,
    }


def installed_version_ids(minecraft_directory: str) -> list[str]:

    ids: list[str] = [info["id"] for info in installed_version_info(minecraft_directory)]
    return ids


def installed_version_info(minecraft_directory: str) -> list[dict]:
    try:
        return list(mclib.utils.get_installed_versions(minecraft_directory))
    except Exception:
        return []


def _json_roundtrip(data: object) -> dict | list | str | int | float | bool | None:

    try:
        return json.loads(json.dumps(data, default=str))
    except (TypeError, ValueError):
        return data


def version_lists_changed(name: str, data) -> bool:

    entry = load_version_cache(name)
    if entry is None:
        return True
    return _json_roundtrip(data) != entry[0]


def search_mods(query: str, minecraft_version: str = "", loader: str = "",
                limit: int = 40, project_type: str = "") -> list[dict]:
    game_versions = [minecraft_version] if minecraft_version else None
    loaders = [loader] if loader else None
    return _modrinth_search(query, game_versions, loaders, limit, project_type)


def modrinth_project(project_id: str) -> dict | None:
    return _modrinth_project(project_id)


def drop_stale_mods(dest_dir: str, prefix: str, keep: str = "") -> list[str]:
    removed: list[str] = []
    if prefix.isdigit():
        return removed
    low = prefix.lower()
    keep_low = keep.lower()
    try:
        names = os.listdir(dest_dir)
    except OSError:
        return removed
    for name in names:
        lower = name.lower()
        if lower == keep_low or not lower.endswith(".jar"):
            continue
        if lower.startswith(low + "-") or lower.startswith(low + "_"):
            try:
                os.remove(os.path.join(dest_dir, name))
                removed.append(name)
            except OSError:
                pass
    return removed


def _choose_pinned_version(versions: list, pinned: str) -> dict | None:

    pinned = str(pinned or "").strip().lower()
    if not pinned or not versions:
        return None
    for version in versions:
        if str(version.get("version_number") or "").strip().lower() == pinned:
            return version
    for version in versions:
        number = str(version.get("version_number") or "").strip().lower()
        if number.startswith(pinned):
            return version
    return None


def install_extra_mod(slug: str, minecraft_version: str, loader: str, dest_dir: str,
                      _seen: set | None = None, log: Callable[[str], None] | None = None,
                      pinned_version: str | None = None) -> str:
    _seen = set() if _seen is None else _seen
    if slug in _seen:
        return ""
    _seen.add(slug)

    loaders = [loader, "fabric"] if loader == "quilt" else [loader]
    attempts = [([minecraft_version], loaders), (None, loaders)]
    versions: list = []
    for game_versions, loader_list in attempts:
        scope = (f"minecraft {minecraft_version}" if game_versions
                 else "any minecraft version")
        _log_msg(log, f"looking up {slug} on modrinth ({scope}, {loader})")
        try:
            versions = _modrinth_versions(slug, game_versions, loader_list)
        except Exception as exc:
            _log_msg(log, f"modrinth lookup for {slug} failed: "
                     f"{exc.__class__.__name__.lower()}: {exc}", "warning")
            versions = []
        if versions:
            break
        if game_versions:
            _log_msg(log, f"{slug}: no builds for {scope}, "
                     "retrying with a wider search", "debug")
        else:
            _log_msg(log, f"{slug}: no builds found", "debug")
    if not versions:
        raise RuntimeError(f"no modrinth build for {slug} ({loader}, {minecraft_version})")
    _log_msg(log, f"{slug}: {len(versions)} build(s) found, picking one...")

    github_release: dict | None = None
    pinned = _choose_pinned_version(versions, pinned_version)
    if pinned is not None:
        chosen = pinned
        if log is not None:
            message = (f"using pinned {slug} "
                       f"{chosen.get('version_number', pinned_version)}")
            try:
                log(message, "info")
            except TypeError:
                log(message)
    else:
        if pinned_version and log is not None:
            message = (f"pinned version {pinned_version} for {slug} not found, "
                       "using latest")
            try:
                log(message, "warning")
            except TypeError:
                log(message)
        compatible = [version for version in versions
                      if _supports_minecraft(version, minecraft_version)]
        if compatible:
            chosen = _choose_loader_build(compatible, loader)
        else:

            repo = GITHUB_FIRST_PROJECTS.get(slug)
            if repo:
                github_release = _github_latest_stable(repo)
            if github_release and _version_tuple(github_release["version"]) > \
                    _version_tuple(str(versions[0].get("version_number", ""))):
                chosen = None
                if log is not None:
                    message = (f"no {slug} build lists minecraft {minecraft_version}, "
                               f"using github {github_release['version']}")
                    try:
                        log(message, "warning")
                    except TypeError:
                        log(message)
            else:
                github_release = None
                chosen = versions[0]
                if log is not None:
                    message = (f"no {slug} build lists minecraft {minecraft_version}, "
                               f"using {chosen.get('version_number', 'latest')} anyway")
                    try:
                        log(message, "warning")
                    except TypeError:
                        log(message)

    if github_release is not None:
        filename = github_release["filename"]
        url = github_release["url"]
        expected = github_release["digest"].removeprefix("sha256:") or None
        algorithm = "sha256" if github_release["digest"].startswith("sha256:") else None
    else:
        file = next((f for f in chosen["files"] if f.get("primary")), chosen["files"][0])
        filename = file["filename"]
        url = file["url"]
        expected = file.get("hashes", {}).get("sha1")
        algorithm = "sha1"
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, filename)
    version_number = str((chosen or {}).get("version_number") or "") or str(pinned_version or "")
    label = f"{slug} {version_number}".strip()

    if os.path.isfile(dest) and expected and _file_digest(dest, algorithm) == expected:
        if log is not None:
            _forward_installer_line(log, f"{filename} is already downloaded")
    else:
        _log_msg(log, f"installing {label} -> {filename}")
        _download_to_file(url, dest, log=log, label=label,
                          expected=expected, algorithm=algorithm)

    for stale in drop_stale_mods(dest_dir, slug, filename):
        if log is not None:
            log(f"removed old {stale}")

    for dep in (chosen or {}).get("dependencies") or []:
        if dep.get("dependency_type") != "required":
            continue
        dep_id = dep.get("project_id")
        if dep_id:
            _log_msg(log, f"{slug} requires {dep_id}, installing it too")
            install_extra_mod(dep_id, minecraft_version, loader, dest_dir, _seen, log)
    return dest


def has_extra_mod(dest_dir: str, slug: str) -> bool:
    low = slug.lower()
    try:
        names = os.listdir(dest_dir)
    except OSError:
        return False
    for name in names:
        lower = name.lower()
        if not lower.endswith(".jar"):
            continue
        if lower.startswith(low + "-") or lower.startswith(low + "_"):
            return True
    return False


def _parse_fabric_manifest(path: str) -> dict | None:
    try:
        with zipfile.ZipFile(path, "r") as z:
            name = "fabric.mod.json"
            if name not in z.namelist():
                name = next((n for n in z.namelist()
                             if n.lower().endswith("fabric.mod.json")), None)
                if name is None:
                    return None
            data = json.loads(z.read(name).decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _constraint_satisfied(installed_ver: str, constraint: str) -> bool:
    constraint = str(constraint or "").strip()
    if not constraint:
        return True
    m = re.match(r"^(>=|<=|>|<|=)?\s*([\d.]+(?:[-+][\w.]+)?)$", constraint)
    if not m:
        return True
    op = m.group(1) or ">="
    target = tuple(int(p) for p in re.findall(r"\d+", m.group(2)))
    inst = tuple(int(p) for p in re.findall(r"\d+", str(installed_ver)))
    if not target:
        return True
    if len(inst) < len(target):
        inst = inst + (0,) * (len(target) - len(inst))
    else:
        target = target + (0,) * (len(inst) - len(target))
    if op in (">=", ">"):
        return inst > target if op == ">" else inst >= target
    if op in ("<=", "<"):
        return inst < target if op == "<" else inst <= target
    return inst == target


def _version_parts(value: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", str(value)))


def _cmp_ver(a: str, b: str) -> int:
    ta, tb = _version_parts(a), _version_parts(b)
    n = max(len(ta), len(tb))
    ta += (0,) * (n - len(ta))
    tb += (0,) * (n - len(tb))
    return (ta > tb) - (ta < tb)


def _range_satisfied(installed: str, constraint: str) -> bool:

    c = str(constraint or "").strip()
    if not c:
        return True
    installed = str(installed or "").strip()

    if c[0] in "[(":
        groups = re.findall(r"[\[\(][^\[\]]*[\]\)]", c)
        if not groups:
            return True
        for group in groups:
            m = re.match(r"^([\[\(])\s*([^,\]\)]*)\s*(?:,\s*([^,\]\)]*)\s*)?([\]\)])$",
                         group)
            if not m:
                continue
            lo_op, lo, hi, hi_op = m.groups()
            ok = True
            if lo:
                cmp = _cmp_ver(installed, lo)
                ok = ok and (cmp > 0 if lo_op == "(" else cmp >= 0)
            if hi and ok:
                cmp = _cmp_ver(installed, hi)
                ok = ok and (cmp < 0 if hi_op == ")" else cmp <= 0)
            if ok:
                return True
        return False

    clauses = [t for t in re.split(r"[\s,]+", c) if t]
    if len(clauses) > 1 or clauses[0][:2] in (">=", "<=") or clauses[0][:1] in ("<", ">", "="):
        for clause in clauses:
            if not _constraint_satisfied(installed, clause):
                return False
        return True

    m = re.match(r"^(\d+(?:\.\d+)*)(?:\.?[xX*])?$", c)
    if m:
        prefix = m.group(1)
        return installed == prefix or installed.startswith(prefix + ".")
    return True


_ENVIRONMENT_DEPS = ("java", "fabricloader", "quiltloader")


def check_mod_compat(dest_dir: str, minecraft_version: str | None = None) -> list[str]:
    installed: dict[str, dict] = {}
    try:
        names = [n for n in os.listdir(dest_dir) if n.lower().endswith(".jar")]
    except OSError:
        names = []
    for name in names:
        manifest = _parse_fabric_manifest(os.path.join(dest_dir, name))
        if not manifest:
            continue
        mod_id = str(manifest.get("id") or "").lower()
        if not mod_id:
            continue
        installed[mod_id] = {
            "file": name,
            "version": str(manifest.get("version") or ""),
            "depends_on": manifest.get("depends_on") if isinstance(manifest.get("depends_on"), dict) else {},
            "breaks": manifest.get("breaks") if isinstance(manifest.get("breaks"), dict) else {},
        }
    issues: list[str] = []
    for mod_id, info in installed.items():
        for dep_id, constraint in (info.get("depends_on") or {}).items():
            dep_id = str(dep_id).lower()
            constraint = constraint if isinstance(constraint, str) else ""
            if dep_id == "minecraft":
                if minecraft_version and not _range_satisfied(minecraft_version, constraint):
                    issues.append(
                        f"warning: '{mod_id}' needs minecraft {constraint}, "
                        f"but this install runs {minecraft_version}")
                continue
            if dep_id in _ENVIRONMENT_DEPS:
                continue
            dep = installed.get(dep_id)
            if dep is None:
                issues.append(f"warning: '{mod_id}' requires '{dep_id}' which is not installed")
            elif not _constraint_satisfied(dep["version"], constraint):
                issues.append(
                    f"warning: '{mod_id}' needs '{dep_id}' {constraint}, but {dep_id} is {dep['version']}")
        for other_id, constraint in (info.get("breaks") or {}).items():
            other_id = str(other_id).lower()
            if other_id in installed:
                constraint = constraint if isinstance(constraint, str) else ""
                issues.append(
                    f"warning: '{mod_id}' is known to conflict with '{other_id}'"
                    + (f" ({constraint})" if constraint else ""))
    return issues


def install_pack(slug: str, minecraft_version: str, loader: str, dest_dir: str,
                 log: Callable[[str], None] | None = None,
                 loaders: list[str] | None = None) -> str:
    if loaders is None:
        loaders = [loader, "fabric"] if loader == "quilt" else [loader]
    os.makedirs(dest_dir, exist_ok=True)
    _log_msg(log, f"looking up {slug} on modrinth (minecraft {minecraft_version})")
    versions = _modrinth_versions(slug, [minecraft_version], loaders)
    if not versions:
        _log_msg(log, f"{slug}: no builds for minecraft {minecraft_version}, "
                 "retrying without version filter", "debug")
        versions = _modrinth_versions(slug, None, loaders)
    if not versions:
        _log_msg(log, f"{slug}: no builds for {loaders}, retrying without loader filter",
                 "debug")
        versions = _modrinth_versions(slug, None, None)
    if not versions:
        raise RuntimeError(f"no modrinth build for {slug}")
    compatible = [v for v in versions if _supports_minecraft(v, minecraft_version)]
    chosen = compatible[0] if compatible else versions[0]
    file = next((f for f in chosen["files"] if f.get("primary")), chosen["files"][0])
    filename = file["filename"]
    url = file["url"]
    expected = file.get("hashes", {}).get("sha1")
    algorithm = "sha1"
    dest = os.path.join(dest_dir, filename)
    version_number = str(chosen.get("version_number") or "latest")
    label = f"{slug} {version_number}"
    if os.path.isfile(dest) and expected and _file_digest(dest, algorithm) == expected:
        if log is not None:
            _forward_installer_line(log, f"{filename} is already downloaded")
    else:
        _log_msg(log, f"installing {label} -> {filename}")
        _download_to_file(url, dest, log=log, label=label,
                          expected=expected, algorithm=algorithm)
    for stale in drop_stale_mods(dest_dir, slug, filename):
        if log is not None:
            log(f"removed old {stale}")
    return dest


def install_resourcepack(slug: str, minecraft_version: str, loader: str,
                         dest_dir: str, log: Callable[[str], None] | None = None) -> str:
    return install_pack(slug, minecraft_version, loader, dest_dir, log=log)


SHADER_LOADERS = ("optifine", "iris", "oculus", "vanilla")


def install_shader(slug: str, minecraft_version: str, loader: str,
                   dest_dir: str, log: Callable[[str], None] | None = None) -> str:
    return install_pack(slug, minecraft_version, loader, dest_dir, log=log,
                        loaders=list(SHADER_LOADERS))


def remove_mod_file(dest_dir: str, slug: str) -> bool:
    low = slug.lower()
    try:
        names = os.listdir(dest_dir)
    except OSError:
        return False
    for name in names:
        lower = name.lower()
        if not lower.endswith(".jar"):
            continue
        if lower.startswith(low + "-") or lower.startswith(low + "_"):
            try:
                os.remove(os.path.join(dest_dir, name))
                return True
            except OSError:
                pass
    return False


def list_installed_mods(mods_dir: str) -> list[dict]:
    try:
        names = os.listdir(mods_dir)
    except OSError:
        return []
    out = []
    for name in names:
        lower = name.lower()
        if lower.endswith(".jar"):
            out.append({"filename": name, "path": os.path.join(mods_dir, name),
                        "enabled": True})
        elif lower.endswith(".jar.disabled"):
            out.append({"filename": name, "path": os.path.join(mods_dir, name),
                        "enabled": False})
    return out


def toggle_mod_enabled(path: str) -> bool:

    if path.lower().endswith(".jar.disabled"):
        new_path = path[: -len(".disabled")]
    elif path.lower().endswith(".jar"):
        new_path = path + ".disabled"
    else:
        return True
    os.replace(path, new_path)
    return new_path.lower().endswith(".jar")


def _modrinth_project(slug: str) -> dict | None:
    try:
        resp = requests.get(f"https://api.modrinth.com/v2/project/{slug}", timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, dict) else None
    except Exception:
        pass
    return None


def check_mod_updates(mods_dir: str, slugs: list[str],
                      minecraft_version: str, loader: str,
                      pins: dict | None = None) -> list[dict]:
    pins = pins or {}
    loaders = [loader, "fabric"] if loader == "quilt" else [loader]
    updates: list[dict] = []
    installed_files = {f.lower(): f for f in os.listdir(mods_dir)} if os.path.isdir(mods_dir) else {}
    for slug in slugs:
        if not slug:
            continue
        if str(pins.get(slug) or "").strip():
            continue
        current_file = next(
            (f for f in installed_files if f.startswith(slug.lower() + "-")
             or f.startswith(slug.lower() + "_")),
            None)
        if current_file is None:
            continue
        try:
            versions = _modrinth_versions(slug, [minecraft_version], loaders)
        except Exception:
            versions = []
        if not versions:
            continue
        compatible = [v for v in versions if _supports_minecraft(v, minecraft_version)]
        if not compatible:
            continue
        latest = compatible[0]
        latest_num = str(latest.get("version_number") or "")

        file_version = current_file[len(slug) + 1:].rsplit(".", 1)[0]
        if file_version.lower() != latest_num.lower():
            updates.append({
                "slug": slug,
                "current_file": installed_files[current_file],
                "current_version": file_version,
                "latest_version": latest_num,
            })
    return updates


def export_modpack(dest_path: str, install: dict) -> None:

    pack = {
        "nyxlauncher_modpack": 1,
        "name": str(install.get("name") or install.get("version") or "modpack"),
        "version": str(install.get("version") or ""),
        "loader": str(install.get("loader") or "none"),
        "loader_version": str(install.get("loader_version") or ""),
        "managed_mods": list(install.get("managed_mods") or []),
        "managed_resourcepacks": list(install.get("managed_resourcepacks") or []),
        "managed_shaders": list(install.get("managed_shaders") or []),
        "mod_pins": dict(install.get("mod_pins") or {}),
    }
    with open(dest_path, "w", encoding="utf-8") as f:
        json.dump(pack, f, indent=2)


def import_modpack(src_path: str) -> dict:

    try:
        with open(src_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not read modpack: {exc}") from exc
    if not isinstance(data, dict) or "nyxlauncher_modpack" not in data:
        raise ValueError("not a nyxlauncher modpack file")
    return data


def list_installed_packs(pack_dir: str) -> list[dict]:
    try:
        names = os.listdir(pack_dir)
    except OSError:
        return []
    out = []
    for name in names:
        lower = name.lower()
        if not (lower.endswith(".zip") or lower.endswith(".rpack")):
            continue
        out.append({"filename": name, "path": os.path.join(pack_dir, name)})
    return out


def list_installed_resourcepacks(rp_dir: str) -> list[dict]:
    return list_installed_packs(rp_dir)


def list_installed_shaders(shader_dir: str) -> list[dict]:
    return list_installed_packs(shader_dir)


def refresh_managed_mods(mods_dir: str, slugs: list[str],
                         minecraft_version: str, loader: str,
                         log: Callable[[str], None] | None = None,
                         pins: dict | None = None) -> list[str]:
    pins = pins or {}
    installed: list[str] = []
    for slug in slugs:
        try:
            path = install_extra_mod(slug, minecraft_version, loader, mods_dir,
                                     log=log,
                                     pinned_version=str(pins.get(slug) or "") or None)
            if path:
                installed.append(os.path.basename(path))
        except Exception as exc:
            if log is not None:
                log(f"could not update {slug}: {exc.__class__.__name__.lower()}: {exc}",
                    "warning")
    return installed


def refresh_managed_packs(pack_dir: str, slugs: list[str],
                          minecraft_version: str, loader: str, kind: str = "pack",
                          log: Callable[[str], None] | None = None) -> list[str]:
    installer = install_shader if kind == "shader" else install_resourcepack
    installed: list[str] = []
    for slug in slugs:
        try:
            path = installer(slug, minecraft_version, loader, pack_dir, log=log)
            if path:
                installed.append(os.path.basename(path))
        except Exception as exc:
            if log is not None:
                log(f"could not update {slug}: {exc.__class__.__name__.lower()}: {exc}",
                    "warning")
    return installed


def refresh_managed_resourcepacks(rp_dir: str, slugs: list[str],
                                  minecraft_version: str, loader: str,
                                  log: Callable[[str], None] | None = None) -> list[str]:
    return refresh_managed_packs(rp_dir, slugs, minecraft_version, loader,
                                 "pack", log)


def refresh_managed_shaders(shader_dir: str, slugs: list[str],
                            minecraft_version: str, loader: str,
                            log: Callable[[str], None] | None = None) -> list[str]:
    return refresh_managed_packs(shader_dir, slugs, minecraft_version, loader,
                                 "shader", log)


def spawn(
    command: list[str],
    cwd: str,
    on_line: Callable[[str], None],
    on_exit: Callable[[int], None],
) -> subprocess.Popen:
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        start_new_session=True,
    )

    def reader() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            on_line(line.rstrip("\n"))
        process.wait()
        on_exit(process.returncode or 0)

    threading.Thread(target=reader, daemon=True).start()
    return process
