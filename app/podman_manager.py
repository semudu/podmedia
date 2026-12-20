import os
import shutil
import subprocess
import configparser
import json
import threading
import time

# Project Root directory (parent of app/)
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Runtime state & PID directory
RUN_DIR = os.path.join(project_root, 'run')
STATE_FILE = os.path.join(RUN_DIR, 'podmedia.running')
VIDEO_STATE_FILE = os.path.join(RUN_DIR, 'video.running')
DOWNLOADS_STATE_FILE = os.path.join(RUN_DIR, 'downloads.running')
MUSIC_STATE_FILE = os.path.join(RUN_DIR, 'music.running')

VALID_MODES = ('video', 'downloads', 'music')
MODE_STATE_FILES = {
    'video': VIDEO_STATE_FILE,
    'downloads': DOWNLOADS_STATE_FILE,
    'music': MUSIC_STATE_FILE,
}

# Load properties configuration
config = configparser.ConfigParser()
config_file = os.path.join(project_root, 'config.properties')
if os.path.exists(config_file):
    config.read(config_file)

PORT = config.getint('server', 'port', fallback=3000)
NETWORK_NAME = config.get('podman', 'network', fallback='media_center_net')
MEDIA_DIR = config.get('paths', 'media_dir', fallback='./media')
MEDIA_STUB_DIR = './media_external_stub'
DOWNLOADS_DIR = config.get('paths', 'downloads_dir', fallback='./downloads')

import container_runtime
import features

ALL_CONTAINERS = [
    'media_center_plex',
    'media_center_jellyfin',
    'media_center_plextraktsync',
    'media_center_radarr',
    'media_center_sonarr',
    'media_center_prowlarr',
    'media_center_qbittorrent',
    'media_center_flaresolverr',
    'media_center_bazarr',
    'media_center_jellyseerr',
    'media_center_gluetun',
    'media_center_aurral',
    'media_center_slskd'
]

TOOL_MAP = {
    'media_center_plextraktsync': 'plextraktsync',
    'media_center_radarr': 'radarr',
    'media_center_sonarr': 'sonarr',
    'media_center_prowlarr': 'prowlarr',
    'media_center_qbittorrent': 'qbittorrent',
    'media_center_flaresolverr': 'flaresolverr',
    'media_center_bazarr': 'bazarr',
    'media_center_jellyseerr': 'jellyseerr',
    'media_center_aurral': 'aurral',
    'media_center_slskd': 'slskd'
}

EXTERNAL_DISK_CONTAINERS = {
    'media_center_plex',
    'media_center_jellyfin',
    'media_center_radarr',
    'media_center_sonarr',
    'media_center_bazarr',
}

MEDIA_SERVER_EXTERNAL_CONTAINERS = {
    'media_center_plex',
    'media_center_jellyfin',
}

VIDEO_EXTERNAL_CONTAINERS = set(EXTERNAL_DISK_CONTAINERS)

_disk_info_cache_lock = threading.Lock()
_disk_pending_cache = {"ts": 0.0, "movies_gb": 0.0, "series_gb": 0.0, "total_gb": 0.0}
_mount_mode_cache_lock = threading.Lock()
_mount_mode_cache = {}


def clear_mount_mode_cache(cname=None):
    """Clears cached container mount mode ('stub' / 'external') for one or all containers."""
    with _mount_mode_cache_lock:
        if cname is None:
            _mount_mode_cache.clear()
        else:
            _mount_mode_cache.pop(cname, None)

EXTERNAL_DISK_PROBE_PATHS = {
    'media_center_plex': '/media_external',
    'media_center_jellyfin': '/media_external',
    'media_center_radarr': '/movies_external',
    'media_center_sonarr': '/series_external',
    'media_center_bazarr': '/movies_external',
}


def get_active_media_server_container():
    return 'media_center_jellyfin' if features.get_features().get('media_server') == 'jellyfin' else 'media_center_plex'


def normalize_mode(mode):
    """Normalizes mode names, mapping legacy 'plex' alias to 'video'."""
    m = str(mode or '').strip().lower()
    if m == 'plex':
        return 'video'
    return m


def get_disk_wake_policy():
    """Returns 'media_only' (default), 'manual', or 'always' from config.properties."""
    try:
        cfg = configparser.ConfigParser()
        if os.path.exists(config_file):
            cfg.read(config_file, encoding='utf-8')
            val = cfg.get('automation', 'disk_wake_policy', fallback='media_only').strip().lower()
            if val in ('media_only', 'manual', 'always'):
                return val
    except Exception:
        pass
    return 'media_only'


def get_music_start_slskd():
    """Returns True if Music Mode should also auto-start Slskd (default True)."""
    try:
        cfg = configparser.ConfigParser()
        if os.path.exists(config_file):
            cfg.read(config_file, encoding='utf-8')
            return cfg.getboolean('automation', 'music_start_slskd', fallback=True)
    except Exception:
        pass
    return True


def is_plextraktsync_configured():
    """Returns True if PlexTraktSync has completed initial Plex & Trakt login."""
    cfg_dir = os.path.join(project_root, 'services', 'tools', 'plextraktsync', 'config')
    return (
        os.path.exists(os.path.join(cfg_dir, '.pytrakt.json'))
        and os.path.exists(os.path.join(cfg_dir, 'servers.yml'))
    )


def subproc_kwargs():
    """Returns platform-specific subprocess arguments to prevent terminal window flashing on Windows."""
    kwargs = {}
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    return kwargs


from disk_manager import disk_manager


def ensure_run_dir():
    try:
        os.makedirs(RUN_DIR, exist_ok=True)
    except Exception:
        pass


def write_state_file():
    """Creates run/podmedia.running state file."""
    try:
        ensure_run_dir()
        with open(STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump({"status": "running", "pid": os.getpid(), "port": PORT}, f)
    except Exception:
        pass


def remove_state_file():
    """Removes run/podmedia.running state file."""
    try:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
    except Exception:
        pass


def write_mode_state_file(mode):
    """Creates run/<mode>.running state file representing user mode intent."""
    m = normalize_mode(mode)
    fpath = MODE_STATE_FILES.get(m)
    if not fpath:
        return
    try:
        ensure_run_dir()
        with open(fpath, 'w', encoding='utf-8') as f:
            json.dump({"status": "running", "mode": m}, f)
    except Exception:
        pass


def remove_mode_state_file(mode):
    """Removes run/<mode>.running state file."""
    m = normalize_mode(mode)
    fpath = MODE_STATE_FILES.get(m)
    if not fpath:
        return
    try:
        if os.path.exists(fpath):
            os.remove(fpath)
    except Exception:
        pass


def is_mode_state_active(mode):
    """Returns True if run/<mode>.running currently exists."""
    m = normalize_mode(mode)
    fpath = MODE_STATE_FILES.get(m)
    return bool(fpath and os.path.exists(fpath))


def any_mode_state_file_exists():
    """Returns True if any mode state file exists under run/."""
    return any(os.path.exists(p) for p in MODE_STATE_FILES.values())


def get_mode_containers(mode):
    """Returns the set of containers required by an activity mode, honoring [features] flags."""
    m = normalize_mode(mode)
    feats = features.get_features()
    ms_container = get_active_media_server_container()

    if m == 'video':
        c = {ms_container}
        if ms_container == 'media_center_plex' and is_plextraktsync_configured():
            c.add('media_center_plextraktsync')
        if feats.get('enable_jellyseerr'):
            c.add('media_center_jellyseerr')
        return c
    if m == 'downloads':
        if not feats.get('enable_downloads', True):
            return set()
        c = {
            'media_center_radarr',
            'media_center_sonarr',
            'media_center_prowlarr',
            'media_center_qbittorrent',
            'media_center_flaresolverr',
        }
        if feats.get('enable_bazarr'):
            c.add('media_center_bazarr')
        if feats.get('enable_vpn'):
            c.add('media_center_gluetun')
        if feats.get('enable_jellyseerr'):
            c.add('media_center_jellyseerr')
        return c
    if m == 'music':
        if not feats.get('enable_music', True):
            return set()
        c = {'media_center_aurral', ms_container}
        if get_music_start_slskd():
            c.add('media_center_slskd')
        return c
    return set()


def mode_needs_external_disk(mode):
    """Returns True if the given activity mode requires the external archive HDD to be awake."""
    return normalize_mode(mode) == 'video'


def compute_target_for_modes(active_modes):
    """Computes the union of required containers and whether the external HDD is needed."""
    containers = set()
    needs_disk = False
    for m in active_modes:
        nm = normalize_mode(m)
        if nm in VALID_MODES:
            containers |= get_mode_containers(nm)
            if mode_needs_external_disk(nm):
                needs_disk = True
    return containers, needs_disk


def get_external_media_dir():
    """Returns the dynamic media directory path of the active external disk, or local stub fallback."""
    active = disk_manager.get_active_disk()
    if active and active.get("connected") and active.get("media_path"):
        return active["media_path"]
    return MEDIA_STUB_DIR


def get_external_disk_info():
    """Returns dynamic status and metrics for the currently attached target storage drive."""
    active = disk_manager.get_active_disk()

    info = {
        "connected": bool(active and active.get("connected")),
        "drive_letter": active.get("letter", "") if active else "",
        "label": (active.get("label", "") if active else ""),
        "serial": active.get("serial", "") if active else "",
        "path": active.get("media_path", "") if active else "",
        "free_gb": active.get("free_gb", 0.0) if active else 0.0,
        "total_gb": active.get("total_gb", 0.0) if active else 0.0,
        "pending_movies_gb": 0.0,
        "pending_series_gb": 0.0,
        "total_pending_gb": 0.0
    }

    local_media = os.path.abspath(os.path.join(project_root, MEDIA_DIR)) if not os.path.isabs(MEDIA_DIR) else MEDIA_DIR
    local_movies = os.path.join(local_media, 'movies')
    local_series = os.path.join(local_media, 'series')

    def _calc_size(dir_path):
        if not os.path.exists(dir_path):
            return 0.0
        total = 0
        for root, dirs, files in os.walk(dir_path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except Exception:
                    pass
        return round(total / (1024**3), 2)

    transfer_active = False
    try:
        from transfer_manager import transfer_manager
        transfer_active = bool((transfer_manager.get_status() or {}).get("active"))
    except Exception:
        pass

    now_ts = time.time()
    with _disk_info_cache_lock:
        if (transfer_active and _disk_pending_cache["ts"] > 0) or (now_ts - _disk_pending_cache["ts"] < 3.0):
            info["pending_movies_gb"] = _disk_pending_cache["movies_gb"]
            info["pending_series_gb"] = _disk_pending_cache["series_gb"]
            info["total_pending_gb"] = _disk_pending_cache["total_gb"]
            return info

    movies_gb = _calc_size(local_movies)
    series_gb = _calc_size(local_series)
    total_gb = round(movies_gb + series_gb, 2)
    with _disk_info_cache_lock:
        _disk_pending_cache["ts"] = now_ts
        _disk_pending_cache["movies_gb"] = movies_gb
        _disk_pending_cache["series_gb"] = series_gb
        _disk_pending_cache["total_gb"] = total_gb

    info["pending_movies_gb"] = movies_gb
    info["pending_series_gb"] = series_gb
    info["total_pending_gb"] = total_gb
    return info


def resolve_compose_path(path_str, cwd):
    """Converts media/downloads path into a clean POSIX path relative to cwd for podman-compose."""
    target_dir = cwd if cwd else project_root
    abs_path = os.path.abspath(os.path.join(project_root, path_str)) if not os.path.isabs(path_str) else path_str
    try:
        rel_path = os.path.relpath(abs_path, target_dir)
        return rel_path.replace('\\', '/')
    except Exception:
        return abs_path.replace('\\', '/')


def run_command_generator(cmd, cwd=None, force_stub=False):
    """Executes a command and yields stdout/stderr line by line in real-time."""
    yield f"$ {cmd}\n"
    try:
        env = os.environ.copy()
        try:
            import image_manager
            for k, v in image_manager.get_compose_image_env().items():
                env.setdefault(k, v)
        except Exception:
            pass
        env['MEDIA_DIR'] = resolve_compose_path(MEDIA_DIR, cwd)
        env['DOWNLOADS_DIR'] = resolve_compose_path(DOWNLOADS_DIR, cwd)
        if 'TZ' not in env:
            for env_rel in (('services', 'plex', '.env'), ('services', 'jellyfin', '.env')):
                env_p = os.path.join(project_root, *env_rel)
                if os.path.exists(env_p):
                    try:
                        with open(env_p, 'r', encoding='utf-8', errors='ignore') as ef:
                            for line in ef:
                                if line.strip().startswith('TZ='):
                                    tz_val = line.strip().split('=', 1)[1].strip()
                                    if tz_val:
                                        env['TZ'] = tz_val
                                    break
                    except Exception:
                        pass
                if 'TZ' in env:
                    break

        # Dynamic external drive resolution: when force_stub=True (e.g. Music-only Plexamp mode),
        # always bind media_external_stub so the external HDD can stay asleep at 0 RPM.
        active_disk = None if force_stub else disk_manager.get_active_disk()
        if active_disk and active_disk["connected"] and os.path.exists(active_disk["media_path"]):
            env['EXTERNAL_MEDIA_DIR'] = resolve_compose_path(active_disk["media_path"], cwd)
            env['EXTERNAL_MOVIES_DIR'] = resolve_compose_path(active_disk["movies_path"], cwd)
            env['EXTERNAL_SERIES_DIR'] = resolve_compose_path(active_disk["series_path"], cwd)
        else:
            stub_abs = os.path.abspath(os.path.join(project_root, MEDIA_STUB_DIR))
            os.makedirs(os.path.join(stub_abs, 'movies'), exist_ok=True)
            os.makedirs(os.path.join(stub_abs, 'series'), exist_ok=True)
            env['EXTERNAL_MEDIA_DIR'] = resolve_compose_path(MEDIA_STUB_DIR, cwd)
            env['EXTERNAL_MOVIES_DIR'] = resolve_compose_path(os.path.join(MEDIA_STUB_DIR, 'movies'), cwd)
            env['EXTERNAL_SERIES_DIR'] = resolve_compose_path(os.path.join(MEDIA_STUB_DIR, 'series'), cwd)

        process = subprocess.Popen(
            cmd,
            shell=True,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            **subproc_kwargs()
        )
        for line in iter(process.stdout.readline, ''):
            yield line
        process.stdout.close()
        process.wait()
    except Exception as e:
        yield f"Error: {str(e)}\n"


def is_podman_machine_running():
    """Checks if the active container engine (Podman VM or Docker daemon) is currently running."""
    return container_runtime.is_machine_running()


def ensure_podman_machine():
    """Ensures that the active container runtime (Podman machine or Docker daemon) is running and responsive."""
    rt = container_runtime.get_runtime_info()
    rt_cli = rt["cli"]

    for _ in range(3):
        res = subprocess.run([rt_cli, 'info'], capture_output=True, text=True, **subproc_kwargs())
        if res.returncode == 0:
            yield f"[✓] {rt_cli.capitalize()} runtime is active.\n"
            return
        time.sleep(1)

    if rt["is_docker"]:
        yield "[!] Docker daemon is not responding. Please start Docker Desktop or Docker Engine.\n"
        return

    if is_podman_machine_running():
        for _ in range(5):
            time.sleep(1)
            check = subprocess.run(['podman', 'info'], capture_output=True, text=True, **subproc_kwargs())
            if check.returncode == 0:
                yield "[✓] Podman socket is ready.\n"
                return
        yield "[✓] Podman machine is running.\n"
        return

    if os.name == 'nt':
        subprocess.run(['wsl', '--terminate', 'podman-machine-default'], capture_output=True, **subproc_kwargs())

    yield "[!] Podman machine is offline, starting (podman machine start)...\n"
    for line in run_command_generator('podman machine start'):
        if "already running" not in line.lower():
            yield line

    for _ in range(8):
        time.sleep(1)
        check = subprocess.run(['podman', 'info'], capture_output=True, text=True, **subproc_kwargs())
        if check.returncode == 0:
            yield "[✓] Podman machine started and ready.\n"
            return


def ensure_network():
    """Ensures that the dedicated container bridge network exists."""
    rt_cli = container_runtime.cli()
    res = subprocess.run([rt_cli, 'network', 'ls', '--format', '{{.Name}}'], capture_output=True, text=True, **subproc_kwargs())
    if NETWORK_NAME not in res.stdout.splitlines():
        yield f"[+] Creating network '{NETWORK_NAME}'...\n"
        for line in run_command_generator(f'{rt_cli} network create {NETWORK_NAME}'):
            yield line


def get_container_mount_mode(cname, max_age=30.0):
    """Returns 'stub' if container binds media_external_stub, 'external' if it binds an external drive, or None."""
    now = time.time()
    if max_age > 0:
        with _mount_mode_cache_lock:
            cached = _mount_mode_cache.get(cname)
            if cached and (now - cached[0]) < max_age:
                return cached[1]
    mounts_str = container_runtime.inspect_format(cname, '{{range .Mounts}}{{.Source}} {{end}}')
    if mounts_str:
        mode = 'stub' if 'media_external_stub' in mounts_str else 'external'
        with _mount_mode_cache_lock:
            _mount_mode_cache[cname] = (now, mode)
        return mode
    clear_mount_mode_cache(cname)
    return None


def get_containers_using_external_disk(running_names=None):
    """Returns list of currently running containers that actually hold an external-disk mount (excluding stub mounts)."""
    if running_names is None:
        running_names = container_runtime.list_running_containers('media_center_', max_age=2.5)
    else:
        running_names = set(running_names)

    using_ext = []
    for cname in (running_names & EXTERNAL_DISK_CONTAINERS):
        if get_container_mount_mode(cname) != 'stub':
            using_ext.append(cname)
    return using_ext


def get_plex_disk_mode(media_server_running=None):
    """Returns 'external', 'stub', or 'off' describing how the active media server (Plex/Jellyfin) is mounted."""
    ms_container = get_active_media_server_container()
    if media_server_running is None:
        states, _ = get_container_states()
        media_server_running = states.get(ms_container, False)
    if not media_server_running:
        return 'off'
    return get_container_mount_mode(ms_container) or 'external'


def get_container_states(max_age=0.0):
    """Queries running containers and computes activity mode states (intent-aware for shared Plex/Jellyfin)."""
    running_set = (
        container_runtime.list_running_containers(prefix="", max_age=max_age)
        if max_age
        else container_runtime.list_running_containers(prefix="")
    )
    states = {c: (c in running_set) for c in ALL_CONTAINERS}
    feats = features.get_features()
    ms_container = get_active_media_server_container()

    music_on = feats.get('enable_music', True) and (states['media_center_aurral'] or states['media_center_slskd'])
    downloads_on = feats.get('enable_downloads', True) and (
        states['media_center_radarr']
        and states['media_center_sonarr']
        and states['media_center_qbittorrent']
    )

    if not states.get(ms_container, False):
        video_on = False
    elif is_mode_state_active('video'):
        video_on = True
    elif music_on or is_mode_state_active('music'):
        video_on = False
    else:
        video_on = True

    groups = {
        "video": video_on,
        "downloads": downloads_on,
        "music": music_on,
    }
    return states, groups


def _drain_stub_to_external(active_disk):
    """Rescues any files accidentally written into media_external_stub back to the external disk."""
    if not active_disk or not active_disk.get("connected"):
        return 0
    stub_abs = os.path.abspath(os.path.join(project_root, MEDIA_STUB_DIR))
    pairs = [
        (os.path.join(stub_abs, "movies"), active_disk.get("movies_path")),
        (os.path.join(stub_abs, "series"), active_disk.get("series_path")),
    ]
    moved = 0
    temp_suffixes = (".part", ".tmp", ".!qb")
    for src_root, dst_root in pairs:
        if not dst_root or not os.path.isdir(src_root) or not os.path.exists(dst_root):
            continue
        for cur_root, _, files in os.walk(src_root, topdown=False):
            rel_dir = os.path.relpath(cur_root, src_root)
            for fname in files:
                if fname.lower().endswith(temp_suffixes):
                    continue
                src_file = os.path.join(cur_root, fname)
                if not os.path.isfile(src_file):
                    continue
                target_dir = dst_root if rel_dir in (".", "") else os.path.join(dst_root, rel_dir)
                os.makedirs(target_dir, exist_ok=True)
                dst_file = os.path.join(target_dir, fname)
                try:
                    src_size = os.path.getsize(src_file)
                    if os.path.exists(dst_file) and os.path.getsize(dst_file) >= src_size:
                        os.remove(src_file)
                        continue
                    shutil.copy2(src_file, dst_file)
                    if os.path.exists(dst_file) and os.path.getsize(dst_file) == src_size:
                        os.remove(src_file)
                        moved += 1
                except Exception as ex:
                    print(f"Warning draining stub file {src_file} -> {dst_file}: {ex}")
            if cur_root != src_root:
                try:
                    if not os.listdir(cur_root):
                        os.rmdir(cur_root)
                except Exception:
                    pass
    return moved


def ensure_external_mounts(use_external_disk=True, target_containers=None):
    """Ensures external drive mounts match requested mode (real external disk vs disk-free stub).
    Removes and forces recreation of target containers whose existing mount binding differs."""
    try:
        policy = get_disk_wake_policy()
        stub_abs = os.path.abspath(os.path.join(project_root, MEDIA_STUB_DIR))
        os.makedirs(os.path.join(stub_abs, 'movies'), exist_ok=True)
        os.makedirs(os.path.join(stub_abs, 'series'), exist_ok=True)

        active = None
        vm_remounted = False
        if use_external_disk:
            if os.name == 'nt' and policy != 'manual':
                disk_manager.wake_all_external_drives()

            active = disk_manager.get_active_disk()
            if active and active.get("connected") and active.get("letter"):
                letter = active["letter"][0].lower() if os.name == 'nt' else active["letter"]
                if os.name == 'nt':
                    drive_root = f"{letter.upper()}:\\"
                    try:
                        os.listdir(drive_root)
                    except Exception:
                        pass
                    if container_runtime.get_runtime_info().get("is_podman"):
                        check_cmd = f"mountpoint -q /mnt/{letter} && ls /mnt/{letter}/media >/dev/null 2>&1"
                        chk = subprocess.run(['podman', 'machine', 'ssh', check_cmd], capture_output=True, text=True, **subproc_kwargs())
                        if chk.returncode != 0:
                            yield f"[+] Mounting external disk ({letter.upper()}:) into Podman VM...\n"
                            mount_cmd = f"sudo umount -l /mnt/{letter} 2>/dev/null; sudo mkdir -p /mnt/{letter} && sudo mount -t drvfs '{letter.upper()}:\\' /mnt/{letter}"
                            subprocess.run(['podman', 'machine', 'ssh', mount_cmd], capture_output=True, text=True, **subproc_kwargs())
                            vm_remounted = True
                if os.name == 'nt':
                    expected_mount_tokens = (
                        f"/mnt/{letter}/media",
                        f"/host_mnt/{letter}/media",
                        f"{letter}:/media",
                        f"{letter}:\\media",
                    )
                else:
                    expected_mount_tokens = (os.path.join(letter, "media"),)
            else:
                yield "[i] No external disk attached — running in local storage mode.\n"
                expected_mount_tokens = ("media_external_stub",)
        else:
            yield "[i] Using disk-free stub mount (external HDD remains asleep for Music/Plexamp).\n"
            expected_mount_tokens = ("media_external_stub",)

        running_containers = container_runtime.list_running_containers('media_center_')
        check_list = (set(target_containers) & EXTERNAL_DISK_CONTAINERS) if target_containers is not None else EXTERNAL_DISK_CONTAINERS
        for cname in check_list:
            mounts_str = container_runtime.inspect_format(cname, '{{range .Mounts}}{{.Source}} {{end}}')
            mounts_norm = mounts_str.lower() if os.name == 'nt' else mounts_str
            if mounts_str and not any(tok in mounts_norm for tok in expected_mount_tokens):
                yield f"[i] Updating storage mount binding for {cname}...\n"
                container_runtime.remove_container(cname, force=True)
                clear_mount_mode_cache(cname)
                container_runtime.clear_running_cache()
            elif mounts_str and use_external_disk and expected_mount_tokens != ("media_external_stub",) and cname in running_containers:
                probe_path = EXTERNAL_DISK_PROBE_PATHS.get(cname)
                if vm_remounted or (probe_path and not container_runtime.is_container_path_healthy(cname, probe_path)):
                    yield f"[i] Refreshing stale external storage mount for {cname}...\n"
                    container_runtime.remove_container(cname, force=True)
                    clear_mount_mode_cache(cname)
                    container_runtime.clear_running_cache()
        if use_external_disk and active and active.get("connected"):
            rescued = _drain_stub_to_external(active)
            if rescued:
                yield f"[i] Rescued {rescued} stranded file(s) from stub to external disk.\n"
    except Exception as e:
        print("Error ensuring external mounts:", e)


def reconcile_modes(active_modes):
    """Declarative union orchestrator: reconciles running containers & external disk state
    to exactly match the requested set of active activity modes (video / downloads / music)."""
    feats = features.get_features()
    enabled_set = set(feats.get("enabled_modes") or VALID_MODES)
    normalized = {normalize_mode(m) for m in (active_modes or set()) if normalize_mode(m) in enabled_set}
    target_containers, needs_disk = compute_target_for_modes(normalized)
    policy = get_disk_wake_policy()
    use_ext = needs_disk or (policy == 'always' and bool(target_containers))

    for m in VALID_MODES:
        if m in normalized:
            write_mode_state_file(m)
        else:
            remove_mode_state_file(m)

    if not target_containers:
        for log in stop_all_containers(power_down=None):
            yield log
        return

    for log in ensure_podman_machine():
        yield log

    rt_cli = container_runtime.cli()

    # Stop untargeted containers FIRST so removed disk-dependent containers release mounts immediately
    for c in sorted(container_runtime.list_running_containers('media_center_')):
        if c not in target_containers:
            yield f"[-] Stopping: {c}...\n"
            for log in run_command_generator(f'{rt_cli} stop {c}'):
                yield log

    # Media servers (Plex/Jellyfin) and disk-aware tools (Bazarr, Radarr, Sonarr) share Video mode's
    # external disk binding so downloads import to the live archive when Video is awake and return cleanly
    # to stub mode (0 RPM HDD sleep) whenever Video is off (unless wake policy is 'always').
    ext_targets = target_containers & EXTERNAL_DISK_CONTAINERS
    if ext_targets:
        for log in ensure_external_mounts(use_external_disk=use_ext, target_containers=ext_targets):
            yield log

    for log in ensure_network():
        yield log

    running_now, _ = get_container_states()
    services_dir = os.path.join(project_root, 'services')
    force_stub = not use_ext

    if 'media_center_plex' in target_containers and not running_now.get('media_center_plex', False):
        mode_note = "disk-free stub mode for Plexamp" if force_stub else "external archive mode"
        yield f"[+] Starting Plex Media Server ({mode_note})...\n"
        plex_dir = os.path.join(services_dir, 'plex')
        for log in run_command_generator(container_runtime.compose_up_cmd('plex', cwd=plex_dir), cwd=plex_dir, force_stub=force_stub):
            yield log
        if not force_stub:
            try:
                import media_watcher
                media_watcher.trigger_plex_full_scan_on_startup()
            except Exception:
                pass
        _maybe_sync_bazarr_media_server(running_now.get('media_center_bazarr'))

    if 'media_center_jellyfin' in target_containers and not running_now.get('media_center_jellyfin', False):
        mode_note = "disk-free stub mode for Music" if force_stub else "external archive mode"
        yield f"[+] Starting Jellyfin Media Server ({mode_note})...\n"
        jf_dir = os.path.join(services_dir, 'jellyfin')
        for log in run_command_generator(container_runtime.compose_up_cmd('jellyfin', cwd=jf_dir), cwd=jf_dir, force_stub=force_stub):
            yield log
        yield "[+] Auto-provisioning Jellyfin account & media libraries (zero-touch)...\n"
        try:
            import bootstrapper
            rep = bootstrapper.run_auto_bootstrap(async_mode=False, targets={'jellyfin'}, wait_seconds=45)
            jf_res = (rep or {}).get("services", {}).get("jellyfin", {})
            if jf_res.get("changes"):
                changes_str = ", ".join(jf_res["changes"])
                jf_user = jf_res.get("username", "admin")
                yield f"[✓] Jellyfin hazır! ({changes_str} · kullanıcı: {jf_user})\n"
            elif jf_res.get("online"):
                yield "[✓] Jellyfin kütüphaneleri ve hesabı hazır.\n"
        except Exception:
            pass
        _maybe_sync_bazarr_media_server(running_now.get('media_center_bazarr'))

    if 'media_center_gluetun' in target_containers and not running_now.get('media_center_gluetun', False):
        vpn_env_path = os.path.join(services_dir, 'tools', 'vpn', '.env')
        has_vpn_creds = False
        if os.path.exists(vpn_env_path):
            try:
                with open(vpn_env_path, 'r', encoding='utf-8', errors='ignore') as vf:
                    for vline in vf:
                        vs = vline.strip()
                        if vs.startswith(('WIREGUARD_PRIVATE_KEY=', 'OPENVPN_USER=')) and vs.split('=', 1)[1].strip():
                            has_vpn_creds = True
                            break
            except Exception:
                pass
        if not has_vpn_creds:
            yield "[!] VPN etkin fakat services/tools/vpn/.env içinde WireGuard/OpenVPN bilgileri henüz tanımlanmamış!\n"
        yield "[+] Starting Gluetun VPN sidecar...\n"
        vpn_dir = os.path.join(services_dir, 'tools', 'vpn')
        for log in run_command_generator(container_runtime.compose_up_cmd('gluetun', cwd=vpn_dir), cwd=vpn_dir, force_stub=force_stub):
            yield log
        time.sleep(2)

    use_vpn_for_qbit = ('media_center_gluetun' in target_containers)
    if 'media_center_qbittorrent' in target_containers:
        qbit_net_mode = container_runtime.inspect_format('media_center_qbittorrent', '{{.HostConfig.NetworkMode}}')
        if qbit_net_mode:
            is_vpn_net = ('media_center_gluetun' in qbit_net_mode or 'container:' in qbit_net_mode)
            if use_vpn_for_qbit != is_vpn_net:
                yield f"[i] Updating qBittorrent network mode ({'VPN' if use_vpn_for_qbit else 'Direct'})...\n"
                container_runtime.remove_container('media_center_qbittorrent', force=True)
                running_now['media_center_qbittorrent'] = False

    tools_to_start = [
        svc for cname, svc in TOOL_MAP.items()
        if cname in target_containers and not running_now.get(cname, False)
        and not (use_vpn_for_qbit and svc == 'qbittorrent')
    ]
    if use_vpn_for_qbit and 'media_center_qbittorrent' in target_containers and not running_now.get('media_center_qbittorrent', False):
        yield "[+] Starting qBittorrent inside Gluetun VPN network namespace...\n"
        vpn_dir = os.path.join(services_dir, 'tools', 'vpn')
        for log in run_command_generator(container_runtime.compose_up_cmd('qbittorrent', cwd=vpn_dir), cwd=vpn_dir, force_stub=force_stub):
            yield log

    started_tools = []
    if tools_to_start:
        tools_str = " ".join(tools_to_start)
        yield f"[+] Starting tools: {tools_str}...\n"
        tools_dir = os.path.join(services_dir, 'tools')
        for log in run_command_generator(container_runtime.compose_up_cmd(tools_to_start, cwd=tools_dir), cwd=tools_dir, force_stub=force_stub):
            yield log
        started_tools.extend(tools_to_start)

    if started_tools:
        container_runtime.clear_running_cache()
        clear_mount_mode_cache()
        bs_targets = set(started_tools) | ({'qbittorrent'} if use_vpn_for_qbit else set())
        if bs_targets & {'radarr', 'sonarr', 'prowlarr', 'bazarr', 'jellyseerr'}:
            try:
                import bootstrapper
                bootstrapper.run_auto_bootstrap(async_mode=True, targets=bs_targets, wait_seconds=40)
            except Exception:
                pass
        if 'radarr' in started_tools or 'sonarr' in started_tools:
            try:
                import media_watcher
                if 'radarr' in started_tools and 'sonarr' in started_tools:
                    media_watcher.trigger_import_list_sync_on_startup('both')
                elif 'radarr' in started_tools:
                    media_watcher.trigger_import_list_sync_on_startup('radarr')
                else:
                    media_watcher.trigger_import_list_sync_on_startup('sonarr')
            except Exception:
                pass

    container_runtime.clear_running_cache()
    clear_mount_mode_cache()
    for log in release_external_mounts_with_logs():
        yield log
    yield "\n[✓] ACTION COMPLETED SUCCESSFULLY!\n"


def apply_target_state(target_containers):
    """Legacy wrapper retained for Start All; activates all matching modes."""
    target_set = set(target_containers or [])
    if target_set >= set(ALL_CONTAINERS) - {'media_center_plextraktsync'}:
        for log in reconcile_modes(set(VALID_MODES)):
            yield log
        return

    active_modes = set()
    if 'media_center_plex' in target_set:
        active_modes.add('video')
    if 'media_center_radarr' in target_set and 'media_center_sonarr' in target_set and 'media_center_qbittorrent' in target_set:
        active_modes.add('downloads')
    if 'media_center_aurral' in target_set or 'media_center_slskd' in target_set:
        active_modes.add('music')
    for log in reconcile_modes(active_modes):
        yield log


def release_external_mounts_with_logs(power_down=None):
    """Generator that unmounts external drive mounts in WSL/Podman VM, flushes Windows volume buffers,
    and puts the drive offline & spins down motor (0 RPM) whenever no container actually mounts the external drive."""
    try:
        if power_down is None:
            power_down = (get_disk_wake_policy() in ('media_only', 'manual'))
        machine_running = is_podman_machine_running()
        if machine_running:
            using_ext = get_containers_using_external_disk()
            if using_ext:
                # One or more running containers actively hold an external-disk mount; do not unmount
                return

        letters = set()
        active_disk = disk_manager.get_active_disk()
        if active_disk and active_disk.get('letter'):
            letters.add(active_disk['letter'][0].lower() if os.name == 'nt' else active_disk['letter'])
        else:
            saved_letter = disk_manager.get_saved_disk_letter()
            if saved_letter:
                letters.add(saved_letter[0].lower() if os.name == 'nt' else saved_letter)

        if not letters:
            return

        drive_label = f"{active_disk.get('label', 'External Disk')} ({active_disk.get('letter')})" if active_disk and active_disk.get('letter') else "External Disk"
        rt_info = container_runtime.get_runtime_info()

        if machine_running and os.name == 'nt' and rt_info.get('is_podman'):
            yield f"[-] Unmounting {drive_label} from Podman VM & WSL (/mnt/...)...\n"
            unmount_cmds = " ; ".join([f"sudo umount -l /mnt/{l} 2>/dev/null" for l in letters])
            subprocess.run(['podman', 'machine', 'ssh', unmount_cmds], capture_output=True, text=True, **subproc_kwargs())
            for l in letters:
                subprocess.run(['wsl', '-d', 'podman-machine-default', '-u', 'root', 'umount', '-l', f'/mnt/{l}'], capture_output=True, text=True, **subproc_kwargs())

        if os.name == 'nt':
            if power_down:
                yield f"[-] Putting {drive_label} into Offline & Standby (Motor Spin-Down) mode...\n"
            else:
                yield f"[-] Flushing volume buffers & releasing Windows locks for {drive_label}...\n"
            any_released = False
            for l in letters:
                if disk_manager.safely_release_drive(l, power_down=power_down):
                    any_released = True
            if any_released:
                if power_down:
                    yield f"[✓] {drive_label} powered down (Offline / 0 RPM) and protected.\n"
                else:
                    yield f"[✓] {drive_label} safely unmounted and ready to eject.\n"
    except Exception as e:
        print("Error releasing external mounts:", e)


def release_external_mounts(power_down=None):
    """Safely unmounts external drive mounts in WSL and flushes/sleeps drive when no container uses the external disk."""
    for _ in release_external_mounts_with_logs(power_down=power_down):
        pass


def stop_all_containers_sync(power_down=True):
    """Synchronously stops all running PodMedia containers and powers down external disks (used on application exit)."""
    remove_state_file()
    for m in VALID_MODES:
        remove_mode_state_file(m)
    try:
        if is_podman_machine_running():
            containers = sorted(container_runtime.list_running_containers('media_center_'))
            if containers:
                container_runtime.stop_containers(containers, timeout_sec=6)
        container_runtime.clear_running_cache()
        clear_mount_mode_cache()
        release_external_mounts(power_down=power_down)
    except Exception as e:
        print("Error during sync container cleanup:", e)


def stop_all_containers(power_down=None):
    """Stops all running PodMedia containers and releases/sleeps external disk according to policy."""
    for m in VALID_MODES:
        remove_mode_state_file(m)
    rt_cli = container_runtime.cli()
    if is_podman_machine_running():
        yield "[!] Stopping all PodMedia services...\n"
        running = sorted(container_runtime.list_running_containers('media_center_'))
        if not running:
            yield "[i] No running PodMedia containers found.\n"
        for c in running:
            yield f"[-] Stopping: {c}...\n"
            for log in run_command_generator(f'{rt_cli} stop {c}'):
                yield log
    else:
        yield f"[i] {rt_cli.capitalize()} runtime is already offline.\n"
    container_runtime.clear_running_cache()
    clear_mount_mode_cache()
    for log in release_external_mounts_with_logs(power_down=power_down):
        yield log
    yield "\n[✓] ALL SERVICES STOPPED (External disk released)!\n"


def _maybe_sync_bazarr_media_server(bazarr_running=None):
    """Triggers async Bazarr re-sync after Plex/Jellyfin startup when Bazarr is enabled and running."""
    if not features.get_features().get('enable_bazarr'):
        return
    if bazarr_running is None:
        bazarr_running = bool(container_runtime.list_running_containers('media_center_bazarr'))
    if not bazarr_running:
        return
    try:
        import bootstrapper
        bootstrapper.run_auto_bootstrap(async_mode=True, targets={'bazarr'}, wait_seconds=15)
    except Exception:
        pass


def start_single_app(app_name):
    """Selectively starts a single application container."""
    for log in ensure_podman_machine():
        yield log
    cname = f"media_center_{app_name}"
    use_ext = True
    if cname in EXTERNAL_DISK_CONTAINERS:
        if app_name in ('plex', 'jellyfin'):
            use_ext = True
        elif app_name in ('radarr', 'sonarr', 'bazarr'):
            use_ext = (get_disk_wake_policy() == 'always') or (get_plex_disk_mode() == 'external')
        else:
            use_ext = (get_disk_wake_policy() == 'always')
        for log in ensure_external_mounts(use_external_disk=use_ext, target_containers={cname}):
            yield log
    for log in ensure_network():
        yield log

    app_map = {
        'plex': ('plex', 'plex'),
        'jellyfin': ('jellyfin', 'jellyfin'),
        'plextraktsync': ('tools', 'plextraktsync'),
        'radarr': ('tools', 'radarr'),
        'sonarr': ('tools', 'sonarr'),
        'prowlarr': ('tools', 'prowlarr'),
        'qbittorrent': ('tools', 'qbittorrent'),
        'flaresolverr': ('tools', 'flaresolverr'),
        'bazarr': ('tools', 'bazarr'),
        'jellyseerr': ('tools', 'jellyseerr'),
        'gluetun': (os.path.join('tools', 'vpn'), 'gluetun'),
        'aurral': ('tools', 'aurral'),
        'slskd': ('tools', 'slskd')
    }

    if app_name in app_map:
        folder, service = app_map[app_name]
        if app_name == 'qbittorrent' and features.get_features().get('enable_vpn'):
            folder = os.path.join('tools', 'vpn')
        yield f"[+] Starting '{app_name.upper()}' service...\n"
        work_dir = os.path.join(project_root, 'services', folder)
        for log in run_command_generator(container_runtime.compose_up_cmd(service, cwd=work_dir), cwd=work_dir, force_stub=(not use_ext)):
            yield log
        if app_name in ('plex', 'jellyfin'):
            write_mode_state_file('video')
            if app_name == 'plex' and is_plextraktsync_configured():
                yield "[+] Starting PlexTraktSync companion service...\n"
                tools_dir = os.path.join(project_root, 'services', 'tools')
                for log in run_command_generator(container_runtime.compose_up_cmd('plextraktsync', cwd=tools_dir), cwd=tools_dir):
                    yield log
            if app_name == 'plex':
                try:
                    import media_watcher
                    media_watcher.trigger_plex_full_scan_on_startup()
                except Exception:
                    pass
                _maybe_sync_bazarr_media_server()
            elif app_name == 'jellyfin':
                yield "[+] Auto-provisioning Jellyfin account & media libraries (zero-touch)...\n"
                try:
                    import bootstrapper
                    rep = bootstrapper.run_auto_bootstrap(async_mode=False, targets={'jellyfin'}, wait_seconds=45)
                    jf_res = (rep or {}).get("services", {}).get("jellyfin", {})
                    if jf_res.get("changes"):
                        changes_str = ", ".join(jf_res["changes"])
                        jf_user = jf_res.get("username", "admin")
                        yield f"[✓] Jellyfin hazır! ({changes_str} · kullanıcı: {jf_user})\n"
                    elif jf_res.get("online"):
                        yield "[✓] Jellyfin kütüphaneleri ve hesabı hazır.\n"
                except Exception:
                    pass
                _maybe_sync_bazarr_media_server()
        elif app_name in ('radarr', 'sonarr', 'bazarr', 'prowlarr', 'jellyseerr'):
            try:
                import bootstrapper
                if app_name == 'bazarr':
                    yield "[*] Bazarr web arayüzü hazırlanıyor (ilk açılış ~30 sn sürebilir)...\n"
                    bootstrapper._wait_for_http("http://127.0.0.1:6767/", max_wait=45)
                elif app_name == 'jellyseerr':
                    yield "[*] Jellyseerr web arayüzü hazırlanıyor...\n"
                    bootstrapper._wait_for_http("http://127.0.0.1:5055/api/v1/status", max_wait=30)
                bootstrapper.run_auto_bootstrap(async_mode=True, targets={app_name}, wait_seconds=40)
            except Exception:
                pass
            if app_name in ('radarr', 'sonarr'):
                try:
                    import media_watcher
                    media_watcher.trigger_import_list_sync_on_startup(app_name)
                except Exception:
                    pass
        container_runtime.clear_running_cache()
        clear_mount_mode_cache(cname)
        yield f"\n[✓] '{app_name.upper()}' STARTED SUCCESSFULLY!\n"
    else:
        yield f"[X] Unknown service: {app_name}\n"


def stop_single_app(app_name):
    """Selectively stops a single application container."""
    if app_name in ('plex', 'jellyfin'):
        remove_mode_state_file('video')
    for log in ensure_podman_machine():
        yield log

    rt_cli = container_runtime.cli()
    container_name = f"media_center_{app_name}"
    yield f"[-] Stopping '{app_name.upper()}' service ({container_name})...\n"
    for log in run_command_generator(f'{rt_cli} stop {container_name}'):
        yield log
    if app_name == 'plex':
        if 'media_center_plextraktsync' in container_runtime.list_running_containers('media_center_plextraktsync'):
            yield "[-] Stopping PlexTraktSync companion service (media_center_plextraktsync)...\n"
            for log in run_command_generator(f'{rt_cli} stop media_center_plextraktsync'):
                yield log
    container_runtime.clear_running_cache()
    clear_mount_mode_cache(container_name)
    for log in release_external_mounts_with_logs():
        yield log
    yield f"\n[✓] '{app_name.upper()}' STOPPED SUCCESSFULLY!\n"
