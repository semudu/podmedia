import os
import json
import shutil
import subprocess
import configparser
import threading
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")

_runtime_cache = {"ts": 0, "info": None}
_running_cache_lock = threading.Lock()
_last_running_cache = {"ts": 0.0, "full_ts": 0.0, "media_ts": 0.0, "names": set(), "valid": False}


def clear_running_cache():
    with _running_cache_lock:
        _last_running_cache["ts"] = 0.0
        _last_running_cache["full_ts"] = 0.0
        _last_running_cache["media_ts"] = 0.0
        _last_running_cache["names"] = set()
        _last_running_cache["valid"] = False


def subproc_kwargs():
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def _read_preferred_runtime():
    try:
        cfg = configparser.ConfigParser()
        if os.path.exists(CONFIG_FILE):
            cfg.read(CONFIG_FILE, encoding="utf-8")
            val = cfg.get("container", "runtime", fallback="auto").strip().lower()
            if val in ("auto", "podman", "docker"):
                return val
    except Exception:
        pass
    return "auto"


def _detect_compose_for(engine):
    """Detects the best available compose command for podman or docker."""
    if engine == "podman":
        if shutil.which("podman-compose"):
            return ["podman-compose"], "podman-compose"
        return ["podman", "compose"], "podman compose"
    if engine == "docker":
        try:
            r = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, timeout=3, **subproc_kwargs())
            if r.returncode == 0:
                return ["docker", "compose"], "docker compose"
        except Exception:
            pass
        if shutil.which("docker-compose"):
            return ["docker-compose"], "docker-compose"
        return ["docker", "compose"], "docker compose"
    return [], ""


def get_runtime_info(force=False):
    """Auto-detects Podman or Docker container runtime with 30s caching."""
    now = time.time()
    if not force and _runtime_cache["info"] is not None and (now - _runtime_cache["ts"] < 30):
        return dict(_runtime_cache["info"])

    pref = _read_preferred_runtime()
    has_podman = shutil.which("podman") is not None
    has_docker = shutil.which("docker") is not None

    engine = None
    if pref == "podman" and has_podman:
        engine = "podman"
    elif pref == "docker" and has_docker:
        engine = "docker"
    elif has_podman:
        engine = "podman"
    elif has_docker:
        engine = "docker"
    else:
        engine = "podman" if pref != "docker" else "docker"

    compose_cmd, compose_str = _detect_compose_for(engine)
    info = {
        "preferred": pref,
        "engine": engine,
        "cli": engine,
        "installed": has_podman if engine == "podman" else has_docker,
        "has_podman": has_podman,
        "has_docker": has_docker,
        "compose_cmd": compose_cmd,
        "compose_str": compose_str,
        "is_podman": engine == "podman",
        "is_docker": engine == "docker",
    }
    _runtime_cache["ts"] = now
    _runtime_cache["info"] = info
    return dict(info)


def clear_runtime_cache():
    _runtime_cache["ts"] = 0
    _runtime_cache["info"] = None


def cli():
    return get_runtime_info()["cli"]


def compose_str():
    return get_runtime_info()["compose_str"]


COMPOSE_FILE_CANDIDATES = ("compose.yaml", "compose.yml", "docker-compose.yml", "podman-compose.yml")


def resolve_compose_file(cwd=None, default="compose.yaml"):
    """Finds the best matching compose manifest inside cwd, preferring standard compose.yaml."""
    if cwd:
        for fname in COMPOSE_FILE_CANDIDATES:
            if os.path.exists(os.path.join(cwd, fname)):
                return fname
    return default


def compose_up_cmd(services, force_recreate=False, extra_files=None, compose_file=None, cwd=None):
    """Builds a compose up -d command string compatible with Podman Compose and Docker Compose v2."""
    c_str = compose_str() or "podman-compose"
    resolved_file = resolve_compose_file(cwd) if compose_file is None else compose_file
    files = []
    if resolved_file:
        files.append(resolved_file)
    if extra_files:
        files.extend(extra_files)
    file_flags = (" ".join(f'-f "{f}"' for f in files) + " ") if files else ""
    recreate = "--force-recreate " if force_recreate else ""
    svc_str = " ".join(services) if isinstance(services, (list, tuple, set)) else str(services or "")
    return f"{c_str} {file_flags}up -d {recreate}{svc_str}".strip()


def is_machine_running():
    """Returns True if the container engine (Podman machine or Docker daemon) is active."""
    info = get_runtime_info()
    if info["is_podman"]:
        try:
            list_res = subprocess.run(
                ["podman", "machine", "list", "--format", "json"],
                capture_output=True, text=True, timeout=5, **subproc_kwargs()
            )
            if list_res.returncode == 0 and list_res.stdout.strip():
                machines = json.loads(list_res.stdout)
                return any(m.get("Running") for m in machines)
        except Exception:
            pass
        # Native Linux Podman (no machine VM needed)
        try:
            chk = subprocess.run(["podman", "info"], capture_output=True, text=True, timeout=4, **subproc_kwargs())
            return chk.returncode == 0
        except Exception:
            return False

    # Docker engine
    try:
        chk = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=4, **subproc_kwargs())
        return chk.returncode == 0
    except Exception:
        return False


def list_running_containers(prefix="media_center_", max_age=0.0):
    """Returns set of running container names matching prefix, with optional short TTL cache and timeout fallback."""
    names = set()
    pref = prefix or ""
    if max_age and max_age > 0:
        now_chk = time.time()
        with _running_cache_lock:
            if _last_running_cache["valid"]:
                if not pref and _last_running_cache["full_ts"] > 0 and (now_chk - _last_running_cache["full_ts"] < max_age):
                    return set(_last_running_cache["names"])
                if pref == "media_center_" and _last_running_cache["media_ts"] > 0 and (now_chk - _last_running_cache["media_ts"] < max_age):
                    return {n for n in _last_running_cache["names"] if n.startswith("media_center_")}

    try:
        cmd = [cli(), "ps", "--format", "{{.Names}}"]
        if pref:
            cmd = [cli(), "ps", "--filter", f"name={pref}", "--format", "{{.Names}}"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, **subproc_kwargs())
        if res.returncode == 0:
            for line in res.stdout.strip().splitlines():
                if line.strip():
                    names.add(line.strip())
            now_ts = time.time()
            with _running_cache_lock:
                if not pref:
                    _last_running_cache["names"] = set(names)
                    _last_running_cache["full_ts"] = now_ts
                    _last_running_cache["media_ts"] = now_ts
                else:
                    kept = {n for n in _last_running_cache["names"] if not n.startswith(pref)}
                    _last_running_cache["names"] = kept | set(names)
                    if pref == "media_center_":
                        _last_running_cache["media_ts"] = now_ts
                _last_running_cache["ts"] = now_ts
                _last_running_cache["valid"] = True
            return names
    except Exception:
        pass
    with _running_cache_lock:
        if _last_running_cache["valid"] and (time.time() - _last_running_cache["ts"] < 30.0):
            return {n for n in _last_running_cache["names"] if (not pref) or n.startswith(pref)}
    return names


def list_container_states_and_images(prefix="media_center_"):
    """Returns dict[name, {'image': str, 'running': bool}] for all existing containers in one CLI call."""
    info = {}
    try:
        cmd = [cli(), "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.State}}"]
        if prefix:
            cmd = [cli(), "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}|{{.Image}}|{{.State}}"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=8, **subproc_kwargs())
        if res.returncode == 0:
            for line in res.stdout.strip().splitlines():
                parts = line.strip().split("|", 2)
                if len(parts) >= 2 and parts[0].strip():
                    cname = parts[0].strip()
                    img = parts[1].strip()
                    st = parts[2].strip().lower() if len(parts) > 2 else ""
                    info[cname] = {"image": img, "running": (st == "running")}
    except Exception:
        pass
    return info


def inspect_format(cname, fmt, timeout=12):
    try:
        res = subprocess.run(
            [cli(), "inspect", "--format", fmt, cname],
            capture_output=True, text=True, timeout=timeout, **subproc_kwargs()
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def is_container_path_healthy(cname, container_path, timeout=8):
    """Returns True if container_path inside a running container is readable (catches stale WSL/DrvFs mounts)."""
    if not cname or not container_path:
        return False
    try:
        res = subprocess.run(
            [cli(), "exec", cname, "ls", container_path],
            capture_output=True, text=True, timeout=timeout, **subproc_kwargs()
        )
        return res.returncode == 0
    except Exception:
        return False


def stop_containers(names, timeout_sec=None):
    if not names:
        return False
    cmd = [cli(), "stop"]
    if timeout_sec is not None:
        cmd += ["-t", str(int(timeout_sec))]
    cmd += list(names)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, **subproc_kwargs())
        return res.returncode == 0
    except Exception:
        return False


def remove_container(cname, force=True):
    cmd = [cli(), "rm"] + (["-f"] if force else []) + [cname]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, **subproc_kwargs())
        return res.returncode == 0
    except Exception:
        return False
