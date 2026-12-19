import os
import re
import json
import time
import threading
import configparser
import subprocess
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")
VERSIONS_FILE = os.path.join(PROJECT_ROOT, "versions.json")

DEFAULT_CATALOG_URL = "https://raw.githubusercontent.com/semudu/podmedia/main/versions.json"
REMOTE_CACHE_TTL = 21600  # 6 hours

_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_status_cache = {"ts": 0.0, "data": None}
_remote_cache = {"ts": 0.0, "catalog": None, "updated_at": "", "error": ""}
_checker_started = False
_checker_lock = threading.Lock()

# Built-in fallback baseline matching versions.json: (repository, pinned_tag, compose_env_var)
PINNED_IMAGES = {
    "plex":          ("lscr.io/linuxserver/plex",          "1.43.6",              "PLEX_IMAGE"),
    "jellyfin":      ("lscr.io/linuxserver/jellyfin",      "version-12.4ubu2604", "JELLYFIN_IMAGE"),
    "radarr":        ("lscr.io/linuxserver/radarr",        "7.0.3",               "RADARR_IMAGE"),
    "sonarr":        ("lscr.io/linuxserver/sonarr",        "4.0.20",              "SONARR_IMAGE"),
    "prowlarr":      ("lscr.io/linuxserver/prowlarr",      "3.1.0",               "PROWLARR_IMAGE"),
    "qbittorrent":   ("lscr.io/linuxserver/qbittorrent",   "5.3.1",               "QBITTORRENT_IMAGE"),
    "flaresolverr":  ("ghcr.io/flaresolverr/flaresolverr", "v3.5.2",              "FLARESOLVERR_IMAGE"),
    "slskd":         ("ghcr.io/slskd/slskd",               "0.26.2",              "SLSKD_IMAGE"),
    "aurral":        ("ghcr.io/lklynet/aurral",            "3.2.0",               "AURRAL_IMAGE"),
    "plextraktsync": ("ghcr.io/taxel/plextraktsync",       "0.36.0",              "PLEXTRAKTSYNC_IMAGE"),
    "bazarr":        ("lscr.io/linuxserver/bazarr",        "1.6.3",               "BAZARR_IMAGE"),
    "jellyseerr":    ("docker.io/fallenbagel/jellyseerr",  "2.7.3",               "JELLYSEERR_IMAGE"),
    "gluetun":       ("docker.io/qmcgaw/gluetun",          "v3.41.3",             "GLUETUN_IMAGE"),
}


def clear_status_cache():
    """Clears the cached per-service image status dictionary."""
    _status_cache["ts"] = 0.0
    _status_cache["data"] = None


def clear_remote_cache():
    """Clears the cached remote verified version catalog."""
    _remote_cache["ts"] = 0.0
    _remote_cache["catalog"] = None
    _remote_cache["updated_at"] = ""
    _remote_cache["error"] = ""


def validate_tag(tag):
    """Validates a container image tag string (e.g. '1.6.3', 'v3.5.2', 'latest')."""
    return bool(tag and isinstance(tag, str) and _TAG_RE.match(tag.strip()))


def _normalize_service(service):
    return str(service or "").strip().lower()


def _split_image_tag(image_ref):
    """Splits '<repo>:<tag>' while respecting registry host:port prefixes."""
    ref = str(image_ref or "").strip()
    if not ref:
        return "", ""
    last_slash = ref.rfind("/")
    last_colon = ref.rfind(":")
    if last_colon > last_slash:
        return ref[:last_colon], ref[last_colon + 1:]
    return ref, ""


def load_local_catalog():
    """Loads baseline service versions from versions.json, falling back cleanly to PINNED_IMAGES."""
    services = {
        svc: {"repo": repo, "tag": tag, "env_var": env_var}
        for svc, (repo, tag, env_var) in PINNED_IMAGES.items()
    }
    updated_at = ""
    vpath = os.path.join(PROJECT_ROOT, "versions.json")
    if os.path.exists(vpath):
        try:
            with open(vpath, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                updated_at = str(raw.get("updated_at") or "").strip()
                raw_svcs = raw.get("services") or {}
                if isinstance(raw_svcs, dict):
                    for svc, meta in raw_svcs.items():
                        key = _normalize_service(svc)
                        if key not in PINNED_IMAGES or not isinstance(meta, dict):
                            continue
                        trusted_repo, _, default_env = PINNED_IMAGES[key]
                        repo = str(meta.get("repo") or "").strip()
                        tag = str(meta.get("tag") or "").strip()
                        env_var = str(meta.get("env_var") or default_env).strip() or default_env
                        if repo == trusted_repo and validate_tag(tag) and tag.lower() != "latest":
                            services[key] = {"repo": repo, "tag": tag, "env_var": env_var}
        except Exception:
            pass
    return {"updated_at": updated_at, "services": services}


def get_catalog_url():
    """Returns URL of the remote verified versions.json catalog."""
    env_url = os.environ.get("PODMEDIA_CATALOG_URL", "").strip()
    if env_url:
        return env_url
    if os.path.exists(CONFIG_FILE):
        try:
            cfg = configparser.ConfigParser()
            cfg.read(CONFIG_FILE, encoding="utf-8")
            val = cfg.get("updates", "catalog_url", fallback="").strip()
            if val:
                return val
        except Exception:
            pass
    return DEFAULT_CATALOG_URL


def fetch_remote_catalog(force=False, timeout=5):
    """Fetches static verified versions.json catalog from repo cleanly with 6h caching.
    Validates each repository against PINNED_IMAGES to prevent untrusted image injection."""
    now = time.time()
    if not force and _remote_cache["catalog"] is not None and (now - _remote_cache["ts"] < REMOTE_CACHE_TTL):
        return dict(_remote_cache["catalog"])

    url = get_catalog_url()
    if not url or url.lower() in ("off", "none", "disabled"):
        return None

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "PodMedia-VersionCheck/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        if not isinstance(payload, dict):
            raise ValueError("Invalid remote versions payload")

        raw_svcs = payload.get("services") or {}
        if not isinstance(raw_svcs, dict):
            raise ValueError("Invalid services section in versions.json")

        validated = {}
        for svc, meta in raw_svcs.items():
            key = _normalize_service(svc)
            if key not in PINNED_IMAGES or not isinstance(meta, dict):
                continue
            trusted_repo, _, default_env = PINNED_IMAGES[key]
            repo = str(meta.get("repo") or "").strip()
            tag = str(meta.get("tag") or "").strip()
            env_var = str(meta.get("env_var") or default_env).strip() or default_env
            if repo != trusted_repo or not validate_tag(tag) or tag.lower() == "latest":
                continue
            validated[key] = {"repo": repo, "tag": tag, "env_var": env_var}

        _remote_cache["ts"] = now
        _remote_cache["catalog"] = validated
        _remote_cache["updated_at"] = str(payload.get("updated_at") or "").strip()
        _remote_cache["error"] = ""
        clear_status_cache()
        return dict(validated)
    except Exception as exc:
        _remote_cache["error"] = str(exc)
        return dict(_remote_cache["catalog"]) if _remote_cache["catalog"] is not None else None


def start_catalog_checker():
    """Starts lightweight read-only daemon thread that periodically checks repo versions.json (never pulls/restarts)."""
    global _checker_started
    with _checker_lock:
        if _checker_started:
            return
        _checker_started = True

    def _loop():
        time.sleep(20)
        while True:
            try:
                fetch_remote_catalog(force=False, timeout=6)
            except Exception:
                pass
            time.sleep(REMOTE_CACHE_TTL)

    threading.Thread(target=_loop, daemon=True).start()


def _read_config_section(section_name):
    out = {}
    if not os.path.exists(CONFIG_FILE):
        return out
    try:
        cfg = configparser.ConfigParser()
        cfg.read(CONFIG_FILE, encoding="utf-8")
        if cfg.has_section(section_name):
            for k, v in cfg.items(section_name):
                svc = _normalize_service(k)
                tag = str(v or "").strip()
                if svc in PINNED_IMAGES and validate_tag(tag):
                    out[svc] = tag
    except Exception:
        pass
    return out


def get_image_overrides():
    """Reads per-service image tag overrides from [image_overrides] in config.properties."""
    return _read_config_section("image_overrides")


def get_previous_tags():
    """Reads prior per-service tags from [image_previous] for safe 1-click rollback."""
    return _read_config_section("image_previous")


def set_previous_tag(service, tag):
    """Records a service's previous tag before updating so rollback can restore it cleanly."""
    svc = _normalize_service(service)
    t = str(tag or "").strip()
    if svc not in PINNED_IMAGES or not validate_tag(t):
        return
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8")
    if not cfg.has_section("image_previous"):
        cfg.add_section("image_previous")
    cfg.set("image_previous", svc, t)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        cfg.write(f)


def clear_previous_tag(service):
    """Clears recorded prior rollback tag for a service."""
    svc = _normalize_service(service)
    if not os.path.exists(CONFIG_FILE):
        return
    cfg = configparser.ConfigParser()
    cfg.read(CONFIG_FILE, encoding="utf-8")
    if cfg.has_section("image_previous") and cfg.has_option("image_previous", svc):
        cfg.remove_option("image_previous", svc)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            cfg.write(f)


def set_image_override(service, tag):
    """Persists a per-service image tag override into [image_overrides]."""
    svc = _normalize_service(service)
    if svc not in PINNED_IMAGES:
        raise ValueError(f"Unknown service: {service}")
    t = str(tag or "").strip()
    if not validate_tag(t):
        raise ValueError(f"Invalid image tag: {tag}")

    baseline = load_local_catalog()["services"][svc]
    repo, pinned_tag = baseline["repo"], baseline["tag"]
    if t == pinned_tag:
        return clear_image_override(svc)

    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8")
    if not cfg.has_section("image_overrides"):
        cfg.add_section("image_overrides")
    cfg.set("image_overrides", svc, t)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        cfg.write(f)
    clear_status_cache()
    return f"{repo}:{t}"


def clear_image_override(service):
    """Removes a per-service tag override so the service reverts to PodMedia's local pinned release tag."""
    svc = _normalize_service(service)
    if svc not in PINNED_IMAGES:
        raise ValueError(f"Unknown service: {service}")
    baseline = load_local_catalog()["services"][svc]
    repo, pinned_tag = baseline["repo"], baseline["tag"]
    if os.path.exists(CONFIG_FILE):
        cfg = configparser.ConfigParser()
        cfg.read(CONFIG_FILE, encoding="utf-8")
        if cfg.has_section("image_overrides") and cfg.has_option("image_overrides", svc):
            cfg.remove_option("image_overrides", svc)
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                cfg.write(f)
    clear_status_cache()
    return f"{repo}:{pinned_tag}"


def get_effective_image(service):
    """Returns (full_image_ref, tag, is_overridden_in_config) for a service."""
    svc = _normalize_service(service)
    if svc not in PINNED_IMAGES:
        raise ValueError(f"Unknown service: {service}")
    baseline = load_local_catalog()["services"][svc]
    repo, pinned_tag = baseline["repo"], baseline["tag"]
    overrides = get_image_overrides()
    tag = overrides.get(svc, pinned_tag)
    if not validate_tag(tag):
        tag = pinned_tag
    return f"{repo}:{tag}", tag, (tag != pinned_tag)


def get_compose_image_env():
    """Returns environment variables mapping every compose *_IMAGE key to its effective repo:tag."""
    env_map = {}
    local_svcs = load_local_catalog()["services"]
    overrides = get_image_overrides()
    for svc, meta in local_svcs.items():
        pinned_tag = meta["tag"]
        tag = overrides.get(svc, pinned_tag)
        if not validate_tag(tag):
            tag = pinned_tag
        env_map[meta["env_var"]] = f"{meta['repo']}:{tag}"
    return env_map


def _resolve_service_location(service):
    """Returns (container_name, compose_dir) honoring active VPN coupling for qBittorrent."""
    svc = _normalize_service(service)
    if svc not in PINNED_IMAGES:
        return None, None
    services_dir = os.path.join(PROJECT_ROOT, "services")
    if svc == "plex":
        return "media_center_plex", os.path.join(services_dir, "plex")
    if svc == "jellyfin":
        return "media_center_jellyfin", os.path.join(services_dir, "jellyfin")
    if svc == "gluetun":
        return "media_center_gluetun", os.path.join(services_dir, "tools", "vpn")
    if svc == "qbittorrent":
        try:
            import features
            if features.get_features().get("enable_vpn"):
                return "media_center_qbittorrent", os.path.join(services_dir, "tools", "vpn")
        except Exception:
            pass
    return f"media_center_{svc}", os.path.join(services_dir, "tools")


def get_all_image_status(force=False, check_remote=False):
    """Returns per-service baseline, repo-verified, and running container status via a single batch ps call."""
    import container_runtime

    if check_remote:
        fetch_remote_catalog(force=force)
        force = True

    now = time.time()
    if not force and _status_cache["data"] is not None and (now - _status_cache["ts"] < 10):
        return {k: dict(v) for k, v in _status_cache["data"].items()}

    local_cat = load_local_catalog()
    local_svcs = local_cat["services"]
    remote_svcs = _remote_cache["catalog"] or {}
    container_map = container_runtime.list_container_states_and_images("media_center_")
    overrides = get_image_overrides()
    prev_tags = get_previous_tags()
    out = {}

    for svc, meta in local_svcs.items():
        repo = meta["repo"]
        pinned_tag = meta["tag"]
        env_var = meta["env_var"]
        cname = f"media_center_{svc}"

        active_tag = overrides.get(svc, pinned_tag)
        remote_tag = (remote_svcs.get(svc) or {}).get("tag", "")
        verified_tag = remote_tag or pinned_tag
        prev_tag = prev_tags.get(svc, "")

        pinned_image = f"{repo}:{pinned_tag}"
        target_image = f"{repo}:{active_tag}"

        cinfo = container_map.get(cname) or {}
        running_image = cinfo.get("image", "")
        _, running_tag = _split_image_tag(running_image)

        cfg_overridden = (svc in overrides and active_tag != pinned_tag)
        diverged = bool(running_tag and running_tag != pinned_tag)
        update_available = bool(remote_tag and remote_tag != active_tag)
        can_rollback = bool(
            (prev_tag and prev_tag != active_tag)
            or cfg_overridden
            or diverged
        )

        out[svc] = {
            "service": svc,
            "env_var": env_var,
            "repo": repo,
            "pinned_tag": pinned_tag,
            "pinned_image": pinned_image,
            "verified_tag": verified_tag,
            "active_tag": active_tag,
            "target_tag": active_tag,
            "target_image": target_image,
            "previous_tag": prev_tag,
            "running_image": running_image,
            "running_tag": running_tag or active_tag,
            "is_running": bool(cinfo.get("running", False)),
            "is_overridden": (cfg_overridden or diverged),
            "update_available": update_available,
            "can_rollback": can_rollback,
        }

    _status_cache["ts"] = time.time()
    _status_cache["data"] = {k: dict(v) for k, v in out.items()}
    return out


def get_catalog_summary(force=False, check_remote=False):
    """Returns per-service image map alongside available repo updates and catalog metadata."""
    images = get_all_image_status(force=force, check_remote=check_remote)
    local_cat = load_local_catalog()
    available = sorted(svc for svc, info in images.items() if info.get("update_available"))
    return {
        "images": images,
        "available_updates": available,
        "catalog_updated_at": _remote_cache["updated_at"] or local_cat.get("updated_at") or "",
        "last_checked_ts": _remote_cache["ts"],
        "catalog_error": _remote_cache["error"],
    }


def _apply_service_tag_gen(svc, tag, record_previous=True):
    """Internal generator: pulls target repo:tag first, updates config, gracefully restarts running container."""
    try:
        from transfer_manager import transfer_manager
        if (transfer_manager.get_status() or {}).get("active"):
            yield "[X] Disk aktarimi devam ederken konteyner guncellenemez.\n"
            return
    except Exception:
        pass

    import container_runtime
    import podman_manager

    local_svcs = load_local_catalog()["services"]
    meta = local_svcs[svc]
    repo = meta["repo"]
    pinned_tag = meta["tag"]
    target_image = f"{repo}:{tag}"
    cname, compose_dir = _resolve_service_location(svc)
    rt_cli = container_runtime.cli()

    running_set = container_runtime.list_running_containers("media_center_")
    was_running = cname in running_set
    existing_img = container_runtime.inspect_format(cname, "{{.Config.Image}}")
    _, prior_running_tag = _split_image_tag(existing_img)
    prior_active_tag = get_image_overrides().get(svc, pinned_tag)
    prior_tag = prior_running_tag or prior_active_tag
    was_stub = (podman_manager.get_container_mount_mode(cname) == "stub")

    yield f"[+] Pulling {target_image}...\n"
    try:
        pull_res = subprocess.run(
            [rt_cli, "pull", target_image],
            capture_output=True,
            text=True,
            **container_runtime.subproc_kwargs(),
        )
        if pull_res.returncode != 0:
            err = (pull_res.stderr or pull_res.stdout or "").strip()
            yield f"[X] Image pull failed for {target_image}: {err}\n"
            return
        yield f"[✓] Pulled {target_image}\n"
    except Exception as e:
        yield f"[X] Image pull failed for {target_image}: {e}\n"
        return

    if record_previous and validate_tag(prior_tag) and prior_tag != tag:
        set_previous_tag(svc, prior_tag)

    if tag == pinned_tag:
        clear_image_override(svc)
    else:
        set_image_override(svc, tag)

    qbit_was_running = False
    if svc == "gluetun":
        try:
            import features
            qbit_was_running = ("media_center_qbittorrent" in running_set) and bool(features.get_features().get("enable_vpn"))
        except Exception:
            qbit_was_running = False

    if existing_img:
        if was_running:
            yield f"[-] Gracefully stopping {cname}...\n"
            container_runtime.stop_containers([cname], timeout_sec=10)
        container_runtime.remove_container(cname, force=True)

    if was_running:
        for log in podman_manager.ensure_network():
            yield log
        yield f"[+] Starting {svc} ({target_image})...\n"
        up_cmd = container_runtime.compose_up_cmd(svc, cwd=compose_dir)
        for log in podman_manager.run_command_generator(up_cmd, cwd=compose_dir, force_stub=was_stub):
            yield log

        if qbit_was_running:
            yield "[+] Re-attaching qBittorrent to updated Gluetun VPN network...\n"
            container_runtime.stop_containers(["media_center_qbittorrent"], timeout_sec=8)
            container_runtime.remove_container("media_center_qbittorrent", force=True)
            vpn_dir = os.path.join(PROJECT_ROOT, "services", "tools", "vpn")
            qbit_cmd = container_runtime.compose_up_cmd("qbittorrent", cwd=vpn_dir)
            for log in podman_manager.run_command_generator(qbit_cmd, cwd=vpn_dir, force_stub=False):
                yield log

    clear_status_cache()
    yield f"\n[✓] {svc.upper()} -> {target_image} ready.\n"


def update_service_image_gen(service, target_tag="verified"):
    """Updates a single service safely to the CI-verified catalog version (or explicit tag)."""
    svc = _normalize_service(service)
    if svc not in PINNED_IMAGES:
        yield f"[X] Unknown service: {service}\n"
        return

    raw_tag = str(target_tag or "verified").strip()
    if raw_tag.lower() in ("", "verified"):
        if _remote_cache["catalog"] is None:
            fetch_remote_catalog(force=False)
        remote_entry = (_remote_cache["catalog"] or {}).get(svc) or {}
        local_entry = load_local_catalog()["services"][svc]
        tag = remote_entry.get("tag") or local_entry["tag"]
    else:
        tag = raw_tag

    if not validate_tag(tag):
        yield f"[X] Invalid image tag: {tag}\n"
        return

    for log in _apply_service_tag_gen(svc, tag, record_previous=True):
        yield log


def rollback_service_image_gen(service):
    """Rolls a service back to its previous working tag (or PodMedia's local release baseline)."""
    svc = _normalize_service(service)
    if svc not in PINNED_IMAGES:
        yield f"[X] Unknown service: {service}\n"
        return

    local_entry = load_local_catalog()["services"][svc]
    pinned_tag = local_entry["tag"]
    active_tag = get_image_overrides().get(svc, pinned_tag)
    prev_tag = get_previous_tags().get(svc, "")

    if prev_tag and validate_tag(prev_tag) and prev_tag != active_tag:
        rollback_tag = prev_tag
    else:
        rollback_tag = pinned_tag

    yield f"[i] Rolling back {svc} to {rollback_tag}...\n"
    for log in _apply_service_tag_gen(svc, rollback_tag, record_previous=False):
        yield log
        if f"{svc.upper()} -> " in log and "ready." in log:
            clear_previous_tag(svc)


def _enabled_services_set():
    """Returns set of service keys currently enabled by features.get_features()."""
    try:
        import features
        import podman_manager
        feats = features.get_features()
    except Exception:
        return set(PINNED_IMAGES.keys())

    svcs = {"plex"} if feats.get("media_server") == "plex" else {"jellyfin"}
    try:
        if feats.get("media_server") == "plex" and podman_manager.is_plextraktsync_configured():
            svcs.add("plextraktsync")
    except Exception:
        pass
    if feats.get("enable_downloads"):
        svcs.update({"radarr", "sonarr", "prowlarr", "qbittorrent", "flaresolverr"})
        if feats.get("enable_bazarr"):
            svcs.add("bazarr")
        if feats.get("enable_jellyseerr"):
            svcs.add("jellyseerr")
        if feats.get("enable_vpn"):
            svcs.add("gluetun")
    if feats.get("enable_music"):
        svcs.update({"aurral", "slskd"})
    return svcs


def update_all_available_gen(enabled_only=True):
    """Updates all services that currently have a newer CI-verified version in PodMedia's catalog."""
    status = get_all_image_status(force=True, check_remote=False)
    allowed = _enabled_services_set() if enabled_only else set(PINNED_IMAGES.keys())
    targets = [
        svc for svc, info in status.items()
        if info.get("update_available") and svc in allowed
    ]
    if not targets:
        yield "[✓] Tüm etkin servisler doğrulanmış güncel sürümde.\n"
        return

    # Update gluetun before qbittorrent so VPN re-linking runs smoothly once
    targets.sort(key=lambda s: (0 if s == "gluetun" else (2 if s == "qbittorrent" else 1), s))
    yield f"[+] Güncellenecek doğrulanmış servisler: {', '.join(targets)}\n"
    for svc in targets:
        for log in update_service_image_gen(svc, target_tag="verified"):
            yield log
    yield "\n[✓] Tüm uygun servis güncellemeleri tamamlandı.\n"


def update_service_image(service, target_tag="verified"):
    logs = list(update_service_image_gen(service, target_tag=target_tag))
    ok = any("[✓]" in l and "ready." in l for l in logs)
    return {"status": "ok" if ok else "error", "logs": "".join(logs), **get_all_image_status().get(_normalize_service(service), {})}


def rollback_service_image(service):
    logs = list(rollback_service_image_gen(service))
    ok = any("[✓]" in l and "ready." in l for l in logs)
    return {"status": "ok" if ok else "error", "logs": "".join(logs), **get_all_image_status().get(_normalize_service(service), {})}
