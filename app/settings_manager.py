import os
import re
import json
import socket
import configparser
import subprocess
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
import podman_manager
import radarr_sonarr_sync

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PROPERTIES_PATH = os.path.join(PROJECT_ROOT, "config.properties")
PLEX_ENV_PATH = os.path.join(PROJECT_ROOT, "services", "plex", ".env")
PLEX_PREFS_PATH = os.path.join(
    PROJECT_ROOT, "services", "plex", "config",
    "Library", "Application Support", "Plex Media Server", "Preferences.xml"
)
TRAKT_YML_PATH = os.path.join(PROJECT_ROOT, "services", "tools", "plextraktsync", "config", "config.yml")
TRAKT_SERVERS_YML_PATH = os.path.join(PROJECT_ROOT, "services", "tools", "plextraktsync", "config", "servers.yml")
SLSKD_YML_PATH = os.path.join(PROJECT_ROOT, "services", "tools", "slskd", "config", "slskd.yml")
ARR_CONFIGS = [
    ("radarr", os.path.join(PROJECT_ROOT, "services", "tools", "radarr", "config", "config.xml")),
    ("sonarr", os.path.join(PROJECT_ROOT, "services", "tools", "sonarr", "config", "config.xml")),
    ("prowlarr", os.path.join(PROJECT_ROOT, "services", "tools", "prowlarr", "config", "config.xml")),
]


def _detect_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _read_env_file(path):
    data = {}
    if not os.path.exists(path):
        return data
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                data[k.strip()] = v.strip()
    except Exception:
        pass
    return data


def _write_env_file(path, updates):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    written = set()
    new_lines = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}")
                written.add(k)
                continue
        new_lines.append(line)
    for k, v in updates.items():
        if k not in written:
            new_lines.append(f"{k}={v}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")


def _sync_plex_custom_connections(plex_ip, plex_host=None):
    """Syncs PLEX_ADVERTISE_IP directly to Plex's live /:/prefs API (when online) and Preferences.xml (when offline)
    so LAN clients like Apple TV always receive the updated IP instead of a stale customConnections entry."""
    if not plex_ip or not os.path.exists(PLEX_PREFS_PATH):
        return False
    token = ""
    current_cc = ""
    try:
        tree = ET.parse(PLEX_PREFS_PATH)
        root = tree.getroot()
        token = root.attrib.get("PlexOnlineToken", "")
        current_cc = root.attrib.get("customConnections", "")
    except Exception:
        return False

    # 1. Try updating live Plex server via HTTP API (immediately persists & publishes to Plex.tv Cloud)
    updated_live = False
    if token:
        try:
            params = {"customConnections": plex_ip}
            if plex_host:
                params["FriendlyName"] = plex_host
            qs = urllib.parse.urlencode(params)
            req = urllib.request.Request(
                f"http://127.0.0.1:32400/:/prefs?{qs}",
                headers={"X-Plex-Token": token},
                method="PUT",
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                if resp.status in (200, 204):
                    updated_live = True
        except Exception:
            updated_live = False

    # 2. If Plex is offline (or live update didn't run), update Preferences.xml directly on disk
    if not updated_live and current_cc != plex_ip:
        try:
            with open(PLEX_PREFS_PATH, "r", encoding="utf-8") as f:
                xml_text = f.read()
            if 'customConnections="' in xml_text:
                new_text = re.sub(r'customConnections="[^"]*"', f'customConnections="{plex_ip}"', xml_text, count=1)
            else:
                new_text = re.sub(r'(\s*/?>)\s*$', f' customConnections="{plex_ip}"\\1', xml_text, count=1)
            if new_text != xml_text:
                with open(PLEX_PREFS_PATH, "w", encoding="utf-8") as f:
                    f.write(new_text)
                return True
        except Exception:
            pass
    return updated_live


def _sync_trakt_servers_ip(plex_ip):
    """Updates stale LAN IP (192.168.x.x / 10.x.x.x) in PlexTraktSync servers.yml when Plex Advertise IP changes."""
    if not plex_ip or not os.path.exists(TRAKT_SERVERS_YML_PATH):
        return False
    m = re.search(r"https?://((?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+)", plex_ip)
    if not m:
        return False
    new_ip = m.group(1)
    new_dash = new_ip.replace(".", "-")
    try:
        with open(TRAKT_SERVERS_YML_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        new_text = re.sub(r"http://192\.168\.\d+\.\d+:32400", f"http://{new_ip}:32400", text)
        new_text = re.sub(r"https://192-168-\d+-\d+(\.[a-f0-9]+\.plex\.direct:32400)", rf"https://{new_dash}\1", new_text)
        if new_text != text:
            with open(TRAKT_SERVERS_YML_PATH, "w", encoding="utf-8") as f:
                f.write(new_text)
            return True
    except Exception:
        pass
    return False


def _read_trakt_yml():
    res = {"available": os.path.exists(TRAKT_YML_PATH), "sync_ratings": True, "sync_watched": True, "scrobble_threshold": 80}
    if not res["available"]:
        return res
    try:
        with open(TRAKT_YML_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        m_rat = re.search(r"^\s*ratings:\s*(true|false)", text, re.MULTILINE | re.IGNORECASE)
        if m_rat:
            res["sync_ratings"] = m_rat.group(1).lower() == "true"
        m_wat = re.search(r"^\s*watched_status:\s*(true|false)", text, re.MULTILINE | re.IGNORECASE)
        if m_wat:
            res["sync_watched"] = m_wat.group(1).lower() == "true"
        m_thr = re.search(r"^\s*scrobble_threshold:\s*(\d+)", text, re.MULTILINE)
        if m_thr:
            res["scrobble_threshold"] = int(m_thr.group(1))
    except Exception:
        pass
    return res


def _write_trakt_yml(sync_ratings, sync_watched, scrobble_threshold):
    if not os.path.exists(TRAKT_YML_PATH):
        return False
    try:
        with open(TRAKT_YML_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        r_val = "true" if sync_ratings else "false"
        w_val = "true" if sync_watched else "false"
        thr = max(50, min(99, int(scrobble_threshold)))
        new_text = re.sub(r"(^\s*ratings:\s*)(?:true|false)", rf"\g<1>{r_val}", text, flags=re.MULTILINE | re.IGNORECASE)
        new_text = re.sub(r"(^\s*watched_status:\s*)(?:true|false)", rf"\g<1>{w_val}", new_text, flags=re.MULTILINE | re.IGNORECASE)
        new_text = re.sub(r"(^\s*scrobble_threshold:\s*)\d+", rf"\g<1>{thr}", new_text, flags=re.MULTILINE)
        if new_text != text:
            with open(TRAKT_YML_PATH, "w", encoding="utf-8") as f:
                f.write(new_text)
            return True
    except Exception:
        pass
    return False


def _read_slskd_yml():
    res = {"available": os.path.exists(SLSKD_YML_PATH), "username": "", "listen_port": 50300, "share_music": True}
    if not res["available"]:
        return res
    try:
        with open(SLSKD_YML_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        m_user = re.search(r'^\s*username:\s*["\']?([^"\'\r\n#]+)["\']?', text, re.MULTILINE)
        if m_user:
            res["username"] = m_user.group(1).strip()
        m_port = re.search(r"^\s*listen_port:\s*(\d+)", text, re.MULTILINE)
        if m_port:
            res["listen_port"] = int(m_port.group(1))
        res["share_music"] = bool(re.search(r"^\s*-\s*/music\b", text, re.MULTILINE))
    except Exception:
        pass
    return res


def _write_slskd_yml(username, listen_port, share_music):
    if not os.path.exists(SLSKD_YML_PATH):
        return False
    try:
        with open(SLSKD_YML_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        new_text = text
        clean_user = str(username or "").strip().replace('"', "")
        if clean_user:
            new_text = re.sub(
                r'(^\s*username:\s*)[^\r\n]+',
                rf'\g<1>"{clean_user}"',
                new_text,
                count=1,
                flags=re.MULTILINE,
            )
        port_val = max(1024, min(65535, int(listen_port or 50300)))
        new_text = re.sub(
            r"(^\s*listen_port:\s*)\d+",
            rf"\g<1>{port_val}",
            new_text,
            count=1,
            flags=re.MULTILINE,
        )
        has_music = bool(re.search(r"^\s*-\s*/music\b", new_text, re.MULTILINE))
        if share_music and not has_music:
            if re.search(r"^\s*directories:\s*\[\s*\]", new_text, re.MULTILINE):
                new_text = re.sub(r"(^\s*directories:)\s*\[\s*\]", r"\g<1>\n    - /music", new_text, count=1, flags=re.MULTILINE)
            elif re.search(r"^shares:\s*\n\s*directories:", new_text, re.MULTILINE):
                new_text = re.sub(r"(^shares:\s*\n\s*directories:)", r"\g<1>\n    - /music", new_text, count=1, flags=re.MULTILINE)
        elif not share_music and has_music:
            new_text = re.sub(r"^\s*-\s*/music\s*\r?\n?", "", new_text, flags=re.MULTILINE)
            new_text = re.sub(r"(^shares:\s*\n\s*directories:)(\s*\n\s*\n|\s*$)", r"\g<1> []\n\n", new_text, count=1, flags=re.MULTILINE)
        if new_text != text:
            with open(SLSKD_YML_PATH, "w", encoding="utf-8") as f:
                f.write(new_text)
            return True
    except Exception:
        pass
    return False


def _read_qbit_limits():
    try:
        req = urllib.request.Request("http://127.0.0.1:8080/api/v2/app/preferences")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        dl_mb = round((d.get("dl_limit", 0) or 0) / (1024 * 1024), 1)
        up_kb = int(round((d.get("up_limit", 0) or 0) / 1024))
        return {"online": True, "dl_limit_mbps": dl_mb, "up_limit_kbps": up_kb}
    except Exception:
        return {"online": False, "dl_limit_mbps": 0, "up_limit_kbps": 0}


def _write_qbit_limits(dl_limit_mbps, up_limit_kbps):
    try:
        dl_bytes = max(0, int(round(float(dl_limit_mbps or 0) * 1024 * 1024)))
        up_bytes = max(0, int(round(float(up_limit_kbps or 0) * 1024)))
        body = urllib.parse.urlencode({"json": json.dumps({"dl_limit": dl_bytes, "up_limit": up_bytes})}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:8080/api/v2/app/setPreferences",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3):
            return True
    except Exception:
        return False


def _read_arr_rename():
    val = None
    online = False
    for port, cfg_dir, field in [
        (7878, radarr_sonarr_sync.RADARR_DIR, "renameMovies"),
        (8989, radarr_sonarr_sync.SONARR_DIR, "renameEpisodes"),
    ]:
        key = radarr_sonarr_sync._get_api_key(os.path.join(cfg_dir, "config.xml"))
        if not key:
            continue
        try:
            d = radarr_sonarr_sync._api_request(f"http://127.0.0.1:{port}", key, "/api/v3/config/naming", timeout=2.5)
            if d is not None:
                online = True
                val = bool(d.get(field, True)) if val is None else (val and bool(d.get(field, True)))
        except Exception:
            pass
    return {"online": online, "auto_rename": True if val is None else val}


def _write_arr_rename(enabled):
    changed = False
    for port, cfg_dir, field in [
        (7878, radarr_sonarr_sync.RADARR_DIR, "renameMovies"),
        (8989, radarr_sonarr_sync.SONARR_DIR, "renameEpisodes"),
    ]:
        key = radarr_sonarr_sync._get_api_key(os.path.join(cfg_dir, "config.xml"))
        if not key:
            continue
        try:
            d = radarr_sonarr_sync._api_request(f"http://127.0.0.1:{port}", key, "/api/v3/config/naming", timeout=3)
            if d is not None and bool(d.get(field)) != bool(enabled):
                d[field] = bool(enabled)
                radarr_sonarr_sync._api_request(f"http://127.0.0.1:{port}", key, "/api/v3/config/naming", method="PUT", payload=d, timeout=4)
                changed = True
        except Exception:
            pass
    return changed


def _read_allowed_hosts():
    # Read shared user-facing hosts (excluding internal media_center_* tokens)
    for _, path in ARR_CONFIGS:
        if os.path.exists(path):
            try:
                root = ET.parse(path).getroot()
                el = root.find("AllowedHosts")
                if el is not None and el.text:
                    tokens = [t.strip() for t in el.text.split(",") if t.strip() and not t.strip().startswith("media_center_")]
                    if tokens:
                        return ",".join(tokens)
            except Exception:
                pass
    local_ip = _detect_local_ip()
    return f"localhost,127.0.0.1,*.local,{local_ip}"


def _write_allowed_hosts(hosts_csv):
    base_tokens = []
    for tok in (hosts_csv or "").split(","):
        t = tok.strip()
        if t and not t.startswith("media_center_") and t not in base_tokens:
            base_tokens.append(t)
    if not base_tokens:
        base_tokens = ["localhost", "127.0.0.1", "*.local"]

    changed_services = []
    for svc, path in ARR_CONFIGS:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
            full_val = ",".join(base_tokens + [f"media_center_{svc}"])
            if "<AllowedHosts>" in text:
                new_text = re.sub(r"<AllowedHosts>.*?</AllowedHosts>", f"<AllowedHosts>{full_val}</AllowedHosts>", text, flags=re.DOTALL)
            else:
                new_text = text.replace("</Config>", f"  <AllowedHosts>{full_val}</AllowedHosts>\n</Config>")
            if new_text != text:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(new_text)
                changed_services.append(svc)
        except Exception:
            pass
    return changed_services


_VALID_MOVIE_ACTIONS = ("keep", "delete_after_rating", "delete_after_24h", "delete_immediate")
_VALID_TV_ACTIONS = ("keep", "delete_season_after_rating", "delete_episode_after_24h", "delete_episode_immediate")
_VALID_TV_STRATEGIES = ("all", "first_season", "first_season_progressive", "pilot_progressive")
_LEGACY_TO_TV_ACTION = {
    "keep": "keep",
    "delete_after_rating": "delete_season_after_rating",
    "delete_after_24h": "delete_episode_after_24h",
    "delete_immediate": "delete_episode_immediate",
}


def _normalize_movie_keep_rating(value):
    try:
        ival = int(value)
        if ival in (0, 8, 9, 10):
            return ival
    except Exception:
        pass
    return 10


def _normalize_stalled_torrent_hours(value):
    try:
        ival = int(value)
        if ival in (0, 1, 3, 6, 12):
            return ival
    except Exception:
        pass
    return 3


def _sync_sonarr_import_list_monitor(strategy):
    """Aligns Sonarr Import List shouldMonitor and monitorNewItems with tv_download_strategy."""
    target_monitor = "all" if strategy == "all" else ("pilot" if strategy == "pilot_progressive" else "firstSeason")
    target_new = "all" if target_monitor == "all" else "none"
    key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
    if not key or not radarr_sonarr_sync._is_service_online("http://127.0.0.1:8989", key):
        return False
    changed = False
    try:
        lists = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", key, "/api/v3/importlist", timeout=4) or []
        for lst in lists:
            if not isinstance(lst, dict) or not lst.get("id"):
                continue
            if lst.get("shouldMonitor") != target_monitor or lst.get("monitorNewItems") != target_new:
                lst["shouldMonitor"] = target_monitor
                lst["monitorNewItems"] = target_new
                radarr_sonarr_sync._api_request(
                    "http://127.0.0.1:8989",
                    key,
                    f"/api/v3/importlist/{lst['id']}",
                    method="PUT",
                    payload=lst,
                    timeout=5,
                )
                changed = True
    except Exception:
        pass
    return changed


def save_quality_presets(movie_preset, tv_preset):
    """Persists ONLY movie_quality_preset and tv_quality_preset into [automation] without altering other settings."""
    import arr_profiles

    mv = arr_profiles.normalize_quality_preset(movie_preset)
    tv = arr_profiles.normalize_quality_preset(tv_preset)
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_PROPERTIES_PATH):
        cfg.read(CONFIG_PROPERTIES_PATH, encoding="utf-8")
    if not cfg.has_section("automation"):
        cfg.add_section("automation")
    cfg.set("automation", "movie_quality_preset", mv)
    cfg.set("automation", "tv_quality_preset", tv)
    os.makedirs(os.path.dirname(CONFIG_PROPERTIES_PATH), exist_ok=True)
    with open(CONFIG_PROPERTIES_PATH, "w", encoding="utf-8") as f:
        cfg.write(f)
    return {"movie_quality_preset": mv, "tv_quality_preset": tv}


def _sync_arr_quality_profiles(movie_preset, tv_preset, apply_to_existing=False):
    """Applies configured PodMedia Quality Profiles directly to online Radarr and Sonarr instances."""
    import arr_profiles

    results = {}
    targets = (
        ("radarr", 7878, radarr_sonarr_sync.RADARR_DIR, movie_preset),
        ("sonarr", 8989, radarr_sonarr_sync.SONARR_DIR, tv_preset),
    )
    for kind, port, cfg_dir, preset in targets:
        key = radarr_sonarr_sync._get_api_key(os.path.join(cfg_dir, "config.xml"))
        if not key or not radarr_sonarr_sync._is_service_online(f"http://127.0.0.1:{port}", key):
            continue
        try:
            results[kind] = arr_profiles.sync_arr_profiles(
                kind,
                port,
                key,
                preset=preset,
                apply_to_existing=bool(apply_to_existing),
            )
        except Exception as exc:
            results[kind] = {"error": str(exc)}
    return results


def _sync_arr_quality_profiles_async(movie_preset, tv_preset, apply_to_existing=False):
    import threading
    threading.Thread(
        target=_sync_arr_quality_profiles,
        args=(movie_preset, tv_preset, bool(apply_to_existing)),
        daemon=True,
    ).start()


def get_settings():
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_PROPERTIES_PATH):
        cfg.read(CONFIG_PROPERTIES_PATH, encoding="utf-8")

    plex_env = _read_env_file(PLEX_ENV_PATH)
    trakt_cfg = _read_trakt_yml()
    slskd_cfg = _read_slskd_yml()
    qbit = _read_qbit_limits()
    arr_ren = _read_arr_rename()

    import features
    import container_runtime
    import arr_profiles
    feats = features.get_features()
    rt_info = container_runtime.get_runtime_info()

    movie_quality_preset = arr_profiles.normalize_quality_preset(
        cfg.get("automation", "movie_quality_preset", fallback=arr_profiles.DEFAULT_QUALITY_PRESET)
    )
    tv_quality_preset = arr_profiles.normalize_quality_preset(
        cfg.get("automation", "tv_quality_preset", fallback=arr_profiles.DEFAULT_QUALITY_PRESET)
    )

    legacy_watched = cfg.get("automation", "watched_media_action", fallback="keep").strip()
    if legacy_watched not in _VALID_MOVIE_ACTIONS:
        legacy_watched = "keep"
    watched_movie_action = cfg.get("automation", "watched_movie_action", fallback="").strip() or legacy_watched
    if watched_movie_action not in _VALID_MOVIE_ACTIONS:
        watched_movie_action = legacy_watched
    raw_tv_action = cfg.get("automation", "watched_tv_action", fallback="").strip()
    watched_tv_action = raw_tv_action if raw_tv_action in _VALID_TV_ACTIONS else _LEGACY_TO_TV_ACTION.get(legacy_watched, "keep")
    movie_keep_min_rating = _normalize_movie_keep_rating(cfg.get("automation", "movie_keep_min_rating", fallback="10"))
    tv_strategy = cfg.get("automation", "tv_download_strategy", fallback="first_season_progressive").strip()
    if tv_strategy not in _VALID_TV_STRATEGIES:
        tv_strategy = "first_season_progressive"
    try:
        tv_buffer = max(1, min(10, int(cfg.get("automation", "tv_prefetch_buffer", fallback="3") or 3)))
    except Exception:
        tv_buffer = 3
    stalled_torrent_hours = _normalize_stalled_torrent_hours(
        cfg.get("automation", "stalled_torrent_hours", fallback="3")
    )

    import bootstrapper as _bs
    gemini_model = _bs._normalize_gemini_model(
        cfg.get("bazarr", "gemini_model", fallback=_bs.DEFAULT_GEMINI_MODEL)
    )
    return {
        "server_port": cfg.getint("server", "port", fallback=3000),
        "watchlist_sync_minutes": cfg.getint("automation", "watchlist_sync_minutes", fallback=5),
        "watched_media_action": watched_movie_action,
        "watched_movie_action": watched_movie_action,
        "movie_keep_min_rating": movie_keep_min_rating,
        "watched_tv_action": watched_tv_action,
        "tv_download_strategy": tv_strategy,
        "tv_prefetch_buffer": tv_buffer,
        "stalled_torrent_hours": stalled_torrent_hours,
        "movie_quality_preset": movie_quality_preset,
        "tv_quality_preset": tv_quality_preset,
        "disk_wake_policy": cfg.get("automation", "disk_wake_policy", fallback="media_only"),
        "idle_exit": feats["idle_exit"],
        "subtitle_languages": feats["subtitle_languages"],
        "media_server": feats["media_server"],
        "enable_downloads": feats["enable_downloads"],
        "enable_music": feats["enable_music"],
        "enable_bazarr": feats["enable_bazarr"],
        "enable_vpn": feats["enable_vpn"],
        "enable_jellyseerr": feats["enable_jellyseerr"],
        "onboarding_completed": feats["onboarding_completed"],
        "runtime": feats["runtime"],
        "runtime_detected": rt_info["engine"],
        "has_podman": rt_info["has_podman"],
        "has_docker": rt_info["has_docker"],
        "tailscale_enabled": feats["tailscale_enabled"],
        "bazarr_archive_schedule": cfg.get("automation", "bazarr_archive_schedule", fallback="weekly"),
        "bazarr_opensubtitles_user": cfg.get("bazarr", "opensubtitles_user", fallback="").strip(),
        "bazarr_opensubtitles_pass_set": bool(cfg.get("bazarr", "opensubtitles_pass", fallback="").strip()),
        "bazarr_subdl_key_set": bool(cfg.get("bazarr", "subdl_api_key", fallback="").strip()),
        "bazarr_translator_mode": (lambda m: m if m in ("off", "google_translate", "gemini", "openai_compatible") else "off")(
            cfg.get("bazarr", "translator_mode", fallback="off").strip().lower()
        ),
        "bazarr_translator_source_lang": (
            cfg.get("bazarr", "translator_source_lang", fallback="en").strip().lower()[:2] or "en"
        ) if len(cfg.get("bazarr", "translator_source_lang", fallback="en").strip()) == 2 and cfg.get("bazarr", "translator_source_lang", fallback="en").strip().isalpha() else "en",
        "bazarr_gemini_key_set": bool(cfg.get("bazarr", "gemini_api_key", fallback="").strip()),
        "bazarr_gemini_key_count": len(_bs._parse_gemini_keys(cfg.get("bazarr", "gemini_api_key", fallback=""))),
        "bazarr_gemini_model": gemini_model,
        "bazarr_gemini_tier": _bs._normalize_gemini_tier(
            cfg.get("bazarr", "gemini_tier", fallback=_bs.DEFAULT_GEMINI_TIER)
        ),
        "bazarr_openai_base_url": cfg.get("bazarr", "openai_base_url", fallback="").strip(),
        "bazarr_openai_model": cfg.get("bazarr", "openai_model", fallback="").strip(),
        "bazarr_openai_key_set": bool(cfg.get("bazarr", "openai_api_key", fallback="").strip()),
        "music_start_slskd": cfg.getboolean("automation", "music_start_slskd", fallback=True),
        "delete_disliked_music": cfg.getboolean("automation", "delete_disliked_music", fallback=True),
        "sync_music_ratings": cfg.getboolean("automation", "sync_music_ratings", fallback=True),
        "music_discovery_schedule": cfg.get("automation", "music_discovery_schedule", fallback="weekly"),
        "music_discovery_size": cfg.getint("automation", "music_discovery_size", fallback=20),
        "aurral_user_api_key_set": bool(cfg.get("automation", "aurral_user_api_key", fallback="").strip()),
        "listenbrainz_token_set": bool(cfg.get("automation", "listenbrainz_token", fallback="").strip()),
        "slskd_available": slskd_cfg["available"],
        "slskd_username": slskd_cfg["username"],
        "slskd_listen_port": slskd_cfg["listen_port"],
        "slskd_share_music": slskd_cfg["share_music"],
        "qbit_online": qbit["online"],
        "dl_limit_mbps": qbit["dl_limit_mbps"],
        "up_limit_kbps": qbit["up_limit_kbps"],
        "arr_online": arr_ren["online"],
        "auto_rename_media": arr_ren["auto_rename"],
        "allowed_hosts": _read_allowed_hosts(),
        "plex_advertise_ip": plex_env.get("PLEX_ADVERTISE_IP", f"http://{_detect_local_ip()}:32400"),
        "plex_hostname": plex_env.get("PLEX_HOSTNAME", "podmedia"),
        "jellyfin_username": cfg.get("jellyfin", "username", fallback="admin").strip() or "admin",
        "jellyfin_password_set": bool(cfg.get("jellyfin", "password", fallback="").strip()),
        "timezone": plex_env.get("TZ", "UTC"),
        "trakt_available": trakt_cfg["available"],
        "trakt_sync_ratings": trakt_cfg["sync_ratings"],
        "trakt_sync_watched": trakt_cfg["sync_watched"],
        "trakt_scrobble_threshold": trakt_cfg["scrobble_threshold"],
    }


def save_settings(payload):
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_PROPERTIES_PATH):
        cfg.read(CONFIG_PROPERTIES_PATH, encoding="utf-8")

    for section in ("server", "paths", "podman", "automation"):
        if not cfg.has_section(section):
            cfg.add_section(section)

    old_port = cfg.getint("server", "port", fallback=3000)
    old_env = _read_env_file(PLEX_ENV_PATH)
    restart_targets = []

    port = max(1024, min(65535, int(payload.get("server_port", old_port))))
    sync_min = max(1, min(180, int(payload.get("watchlist_sync_minutes", cfg.getint("automation", "watchlist_sync_minutes", fallback=5)))))

    legacy_in = str(payload.get("watched_media_action", "") or "").strip()
    existing_legacy = cfg.get("automation", "watched_media_action", fallback="keep").strip()
    if "watched_movie_action" in payload:
        watched_movie_action = str(payload.get("watched_movie_action") or "keep").strip()
    elif legacy_in:
        watched_movie_action = legacy_in
    else:
        watched_movie_action = cfg.get("automation", "watched_movie_action", fallback=existing_legacy).strip()
    if watched_movie_action not in _VALID_MOVIE_ACTIONS:
        watched_movie_action = "keep"

    if "watched_tv_action" in payload:
        watched_tv_action = str(payload.get("watched_tv_action") or "keep").strip()
    elif "watched_media_action" in payload and legacy_in in _LEGACY_TO_TV_ACTION:
        watched_tv_action = _LEGACY_TO_TV_ACTION[legacy_in]
    else:
        existing_tv = cfg.get("automation", "watched_tv_action", fallback="").strip()
        watched_tv_action = existing_tv if existing_tv in _VALID_TV_ACTIONS else _LEGACY_TO_TV_ACTION.get(watched_movie_action, "keep")
    if watched_tv_action not in _VALID_TV_ACTIONS:
        watched_tv_action = "keep"

    watched_action = watched_movie_action
    movie_keep_min_rating = (
        _normalize_movie_keep_rating(payload.get("movie_keep_min_rating"))
        if "movie_keep_min_rating" in payload
        else _normalize_movie_keep_rating(cfg.get("automation", "movie_keep_min_rating", fallback="10"))
    )
    tv_download_strategy = str(
        payload.get("tv_download_strategy")
        or cfg.get("automation", "tv_download_strategy", fallback="first_season_progressive")
    ).strip()
    if tv_download_strategy not in _VALID_TV_STRATEGIES:
        tv_download_strategy = "first_season_progressive"
    try:
        raw_buf = payload.get("tv_prefetch_buffer", cfg.get("automation", "tv_prefetch_buffer", fallback="3"))
        tv_prefetch_buffer = max(1, min(10, int(raw_buf or 3)))
    except Exception:
        tv_prefetch_buffer = 3
    stalled_torrent_hours = (
        _normalize_stalled_torrent_hours(payload.get("stalled_torrent_hours"))
        if "stalled_torrent_hours" in payload
        else _normalize_stalled_torrent_hours(cfg.get("automation", "stalled_torrent_hours", fallback="3"))
    )

    import arr_profiles
    old_movie_preset = arr_profiles.normalize_quality_preset(
        cfg.get("automation", "movie_quality_preset", fallback=arr_profiles.DEFAULT_QUALITY_PRESET)
    )
    old_tv_preset = arr_profiles.normalize_quality_preset(
        cfg.get("automation", "tv_quality_preset", fallback=arr_profiles.DEFAULT_QUALITY_PRESET)
    )
    movie_quality_preset = arr_profiles.normalize_quality_preset(
        payload.get("movie_quality_preset", old_movie_preset)
    )
    tv_quality_preset = arr_profiles.normalize_quality_preset(
        payload.get("tv_quality_preset", old_tv_preset)
    )
    apply_quality_existing = bool(payload.get("apply_quality_to_existing", False))

    disk_wake = str(payload.get("disk_wake_policy", "media_only")).strip().lower()
    if disk_wake not in ("media_only", "manual", "always"):
        disk_wake = "media_only"
    music_start_slskd = bool(payload.get("music_start_slskd", True))
    delete_disliked_music = bool(payload.get("delete_disliked_music", True))
    sync_music_ratings = bool(payload.get("sync_music_ratings", True))
    disc_sched = str(payload.get("music_discovery_schedule", "weekly")).strip().lower()
    if disc_sched not in ("off", "daily", "weekly", "biweekly", "monthly"):
        disc_sched = "weekly"
    disc_size = max(5, min(50, int(payload.get("music_discovery_size", 20) or 20)))
    baz_arch_sched = str(payload.get("bazarr_archive_schedule", "weekly")).strip().lower()
    if baz_arch_sched not in ("off", "daily", "every_3_days", "weekly"):
        baz_arch_sched = "weekly"

    cfg.set("server", "port", str(port))
    if not cfg.has_option("paths", "media_dir"):
        cfg.set("paths", "media_dir", "./media")
    if not cfg.has_option("paths", "downloads_dir"):
        cfg.set("paths", "downloads_dir", "./downloads")
    if not cfg.has_option("podman", "network"):
        cfg.set("podman", "network", "media_center_net")
    cfg.set("automation", "watchlist_sync_minutes", str(sync_min))
    cfg.set("automation", "watched_media_action", watched_action)
    cfg.set("automation", "watched_movie_action", watched_movie_action)
    cfg.set("automation", "movie_keep_min_rating", str(movie_keep_min_rating))
    cfg.set("automation", "watched_tv_action", watched_tv_action)
    cfg.set("automation", "tv_download_strategy", tv_download_strategy)
    cfg.set("automation", "tv_prefetch_buffer", str(tv_prefetch_buffer))
    cfg.set("automation", "stalled_torrent_hours", str(stalled_torrent_hours))
    cfg.set("automation", "movie_quality_preset", movie_quality_preset)
    cfg.set("automation", "tv_quality_preset", tv_quality_preset)
    cfg.set("automation", "disk_wake_policy", disk_wake)
    cfg.set("automation", "music_start_slskd", "true" if music_start_slskd else "false")
    cfg.set("automation", "delete_disliked_music", "true" if delete_disliked_music else "false")
    cfg.set("automation", "sync_music_ratings", "true" if sync_music_ratings else "false")
    cfg.set("automation", "music_discovery_schedule", disc_sched)
    cfg.set("automation", "music_discovery_size", str(disc_size))
    cfg.set("automation", "bazarr_archive_schedule", baz_arch_sched)

    # Preserve existing tokens unless a new non-empty token is entered
    new_aurral_key = str(payload.get("aurral_user_api_key", "") or "").strip()
    if new_aurral_key:
        cfg.set("automation", "aurral_user_api_key", new_aurral_key)
    new_lb_token = str(payload.get("listenbrainz_token", "") or "").strip()
    if new_lb_token:
        cfg.set("automation", "listenbrainz_token", new_lb_token)

    jf_user = str(payload.get("jellyfin_username", "") or "").strip()
    jf_pass = str(payload.get("jellyfin_password", "") or "").strip()
    if jf_user or jf_pass:
        if not cfg.has_section("jellyfin"):
            cfg.add_section("jellyfin")
        if jf_user:
            cfg.set("jellyfin", "username", jf_user)
        if jf_pass:
            cfg.set("jellyfin", "password", jf_pass)

    import bootstrapper

    bazarr_changed = False
    b_os_user = str(payload.get("bazarr_opensubtitles_user", "") or "").strip() if "bazarr_opensubtitles_user" in payload else None
    b_os_pass = str(payload.get("bazarr_opensubtitles_pass", "") or "").strip() if "bazarr_opensubtitles_pass" in payload else ""
    b_subdl_key = str(payload.get("bazarr_subdl_key", "") or "").strip() if "bazarr_subdl_key" in payload else ""
    b_trans_mode = (
        bootstrapper._normalize_bazarr_translator_mode(payload.get("bazarr_translator_mode"))
        if "bazarr_translator_mode" in payload else None
    )
    b_trans_src = (
        bootstrapper._normalize_iso_lang2(payload.get("bazarr_translator_source_lang"), default="en")
        if "bazarr_translator_source_lang" in payload else None
    )
    b_gem_key = str(payload.get("bazarr_gemini_api_key", "") or "").strip() if "bazarr_gemini_api_key" in payload else ""
    b_gem_model = (
        bootstrapper._normalize_gemini_model(payload.get("bazarr_gemini_model"))
        if "bazarr_gemini_model" in payload else None
    )
    b_gem_tier = (
        bootstrapper._normalize_gemini_tier(payload.get("bazarr_gemini_tier"))
        if "bazarr_gemini_tier" in payload else None
    )
    b_oai_url = str(payload.get("bazarr_openai_base_url", "") or "").strip() if "bazarr_openai_base_url" in payload else None
    b_oai_model = str(payload.get("bazarr_openai_model", "") or "").strip() if "bazarr_openai_model" in payload else None
    b_oai_key = str(payload.get("bazarr_openai_api_key", "") or "").strip() if "bazarr_openai_api_key" in payload else ""

    if any(x is not None for x in (b_os_user, b_trans_mode, b_trans_src, b_gem_model, b_gem_tier, b_oai_url, b_oai_model)) or b_os_pass or b_subdl_key or b_gem_key or b_oai_key:
        if not cfg.has_section("bazarr"):
            cfg.add_section("bazarr")
        if b_os_user is not None:
            if b_os_user != cfg.get("bazarr", "opensubtitles_user", fallback=""):
                bazarr_changed = True
            cfg.set("bazarr", "opensubtitles_user", b_os_user)
        if b_os_pass:
            cfg.set("bazarr", "opensubtitles_pass", b_os_pass)
            bazarr_changed = True
        if b_subdl_key:
            cfg.set("bazarr", "subdl_api_key", b_subdl_key)
            bazarr_changed = True
        if b_trans_mode is not None:
            if b_trans_mode != cfg.get("bazarr", "translator_mode", fallback="off"):
                bazarr_changed = True
            cfg.set("bazarr", "translator_mode", b_trans_mode)
        if b_trans_src is not None:
            if b_trans_src != cfg.get("bazarr", "translator_source_lang", fallback="en"):
                bazarr_changed = True
            cfg.set("bazarr", "translator_source_lang", b_trans_src)
        if b_gem_key:
            cfg.set("bazarr", "gemini_api_key", b_gem_key)
            bazarr_changed = True
        if b_gem_model is not None:
            if b_gem_model != cfg.get("bazarr", "gemini_model", fallback=bootstrapper.DEFAULT_GEMINI_MODEL):
                bazarr_changed = True
            cfg.set("bazarr", "gemini_model", b_gem_model)
        if b_gem_tier is not None:
            if b_gem_tier != cfg.get("bazarr", "gemini_tier", fallback=bootstrapper.DEFAULT_GEMINI_TIER):
                bazarr_changed = True
            cfg.set("bazarr", "gemini_tier", b_gem_tier)
        if b_oai_url is not None:
            if b_oai_url != cfg.get("bazarr", "openai_base_url", fallback=""):
                bazarr_changed = True
            cfg.set("bazarr", "openai_base_url", b_oai_url)
        if b_oai_model is not None:
            if b_oai_model != cfg.get("bazarr", "openai_model", fallback=""):
                bazarr_changed = True
            cfg.set("bazarr", "openai_model", b_oai_model)
        if b_oai_key:
            cfg.set("bazarr", "openai_api_key", b_oai_key)
            bazarr_changed = True

    with open(CONFIG_PROPERTIES_PATH, "w", encoding="utf-8") as f:
        cfg.write(f)

    # Persist modular [features] / runtime / idle_exit fields if supplied
    feature_keys = (
        "media_server", "enable_downloads", "enable_music", "enable_bazarr",
        "enable_vpn", "enable_jellyseerr", "onboarding_completed",
        "idle_exit", "runtime", "subtitle_languages", "tailscale_enabled",
    )
    import features
    prev_feats = features.get_features()
    feat_updates = {k: payload[k] for k in feature_keys if k in payload}
    if feat_updates:
        new_feats = features.save_features(feat_updates)
        if prev_feats.get("subtitle_languages") != new_feats.get("subtitle_languages"):
            bazarr_changed = True
        # If the user intentionally switched media server or toggled VPN while modes are active, reconcile cleanly
        if prev_feats.get("media_server") != new_feats.get("media_server"):
            restart_targets.append("switch_media_server")
            bazarr_changed = True
        if prev_feats.get("enable_vpn") != new_feats.get("enable_vpn"):
            restart_targets.append("reconcile_modes")
            restart_targets.extend(["radarr", "sonarr"])
    else:
        new_feats = prev_feats

    if port != old_port:
        restart_targets.append("podmedia")

    # Apply live Watchlist interval, watched-media policies, TV prefetch & music rating sync immediately
    try:
        import media_watcher
        if media_watcher.watcher_instance:
            media_watcher.watcher_instance.import_list_sync_interval = sync_min * 60
            media_watcher.watcher_instance.watched_media_action = watched_action
            media_watcher.watcher_instance.watched_movie_action = watched_movie_action
            media_watcher.watcher_instance.movie_keep_min_rating = movie_keep_min_rating
            media_watcher.watcher_instance.watched_tv_action = watched_tv_action
            media_watcher.watcher_instance.tv_download_strategy = tv_download_strategy
            media_watcher.watcher_instance.tv_prefetch_buffer = tv_prefetch_buffer
            media_watcher.watcher_instance.stalled_torrent_hours = stalled_torrent_hours
            media_watcher.watcher_instance.delete_disliked_music = delete_disliked_music
            media_watcher.watcher_instance.sync_music_ratings = sync_music_ratings
            media_watcher.watcher_instance.music_discovery_schedule = disc_sched
            media_watcher.watcher_instance.music_discovery_size = disc_size
            media_watcher.watcher_instance.bazarr_archive_schedule = baz_arch_sched
        if new_aurral_key or new_lb_token or sync_music_ratings:
            import threading
            threading.Thread(
                target=media_watcher.sync_music_ratings_and_recommendations,
                kwargs={"delete_disliked": delete_disliked_music, "sync_ratings": sync_music_ratings},
                daemon=True,
            ).start()
    except Exception:
        pass
    _sync_sonarr_import_list_monitor(tv_download_strategy)
    if (
        movie_quality_preset != old_movie_preset
        or tv_quality_preset != old_tv_preset
        or apply_quality_existing
    ):
        _sync_arr_quality_profiles_async(
            movie_quality_preset,
            tv_quality_preset,
            apply_to_existing=apply_quality_existing,
        )
    if disk_wake in ("media_only", "manual"):
        try:
            if not podman_manager.get_containers_using_external_disk():
                podman_manager.release_external_mounts(power_down=True)
        except Exception:
            pass

    # Apply live qBittorrent speed limits
    if "dl_limit_mbps" in payload or "up_limit_kbps" in payload:
        _write_qbit_limits(payload.get("dl_limit_mbps", 0), payload.get("up_limit_kbps", 0))

    # Apply live Radarr/Sonarr auto-rename
    if "auto_rename_media" in payload:
        _write_arr_rename(bool(payload.get("auto_rename_media", True)))

    # Update AllowedHosts across Radarr, Sonarr, Prowlarr (and queue live Bazarr sync)
    if "allowed_hosts" in payload:
        changed_arr = _write_allowed_hosts(payload.get("allowed_hosts", ""))
        restart_targets.extend(changed_arr)
        bazarr_changed = True

    if new_feats.get("enable_bazarr") and bazarr_changed:
        try:
            import bootstrapper
            import threading
            threading.Thread(
                target=bootstrapper._bootstrap_bazarr,
                kwargs={"wait_seconds": 4, "force_sync": True},
                daemon=True,
            ).start()
        except Exception:
            pass

    # Update Plex .env, Preferences.xml customConnections & PlexTraktSync servers.yml
    plex_ip = str(payload.get("plex_advertise_ip", old_env.get("PLEX_ADVERTISE_IP", ""))).strip()
    plex_host = str(payload.get("plex_hostname", old_env.get("PLEX_HOSTNAME", "podmedia"))).strip() or "podmedia"
    tz = str(payload.get("timezone", old_env.get("TZ", "UTC"))).strip() or "UTC"
    if (
        plex_ip != old_env.get("PLEX_ADVERTISE_IP", "")
        or plex_host != old_env.get("PLEX_HOSTNAME", "")
        or tz != old_env.get("TZ", "")
    ):
        _write_env_file(PLEX_ENV_PATH, {
            "PLEX_ADVERTISE_IP": plex_ip,
            "PLEX_HOSTNAME": plex_host,
            "TZ": tz,
        })
        restart_targets.append("plex")
    if plex_ip:
        _sync_plex_custom_connections(plex_ip, plex_host)
        if _sync_trakt_servers_ip(plex_ip):
            restart_targets.append("plextraktsync")

    # Update PlexTraktSync config.yml
    if os.path.exists(TRAKT_YML_PATH):
        trakt_changed = _write_trakt_yml(
            bool(payload.get("trakt_sync_ratings", True)),
            bool(payload.get("trakt_sync_watched", True)),
            int(payload.get("trakt_scrobble_threshold", 80)),
        )
        if trakt_changed:
            restart_targets.append("plextraktsync")

    # Update Slskd config/slskd.yml
    if os.path.exists(SLSKD_YML_PATH) and (
        "slskd_username" in payload or "slskd_listen_port" in payload or "slskd_share_music" in payload
    ):
        slskd_cur = _read_slskd_yml()
        slskd_changed = _write_slskd_yml(
            payload.get("slskd_username", slskd_cur["username"]),
            payload.get("slskd_listen_port", slskd_cur["listen_port"]),
            bool(payload.get("slskd_share_music", slskd_cur["share_music"])),
        )
        if slskd_changed:
            restart_targets.append("slskd")

    # Deduplicate while preserving order
    seen = set()
    restart_targets = [x for x in restart_targets if not (x in seen or seen.add(x))]

    return {
        "status": "ok",
        "restart_needed": len(restart_targets) > 0,
        "restart_targets": restart_targets,
        "settings": get_settings(),
    }


def reset_to_defaults():
    local_ip = _detect_local_ip()
    defaults = {
        "server_port": 3000,
        "watchlist_sync_minutes": 5,
        "watched_media_action": "keep",
        "watched_movie_action": "keep",
        "movie_keep_min_rating": 10,
        "watched_tv_action": "keep",
        "tv_download_strategy": "first_season_progressive",
        "tv_prefetch_buffer": 3,
        "stalled_torrent_hours": 3,
        "movie_quality_preset": "balanced_1080p",
        "tv_quality_preset": "balanced_1080p",
        "disk_wake_policy": "media_only",
        "music_start_slskd": True,
        "delete_disliked_music": True,
        "sync_music_ratings": True,
        "music_discovery_schedule": "weekly",
        "music_discovery_size": 20,
        "bazarr_archive_schedule": "weekly",
        "bazarr_translator_mode": "off",
        "bazarr_translator_source_lang": "en",
        "bazarr_gemini_model": "gemini-flash-lite-latest",
        "slskd_listen_port": 50300,
        "slskd_share_music": True,
        "dl_limit_mbps": 0,
        "up_limit_kbps": 0,
        "auto_rename_media": True,
        "allowed_hosts": f"localhost,127.0.0.1,*.local,{local_ip}",
        "plex_advertise_ip": f"http://{local_ip}:32400",
        "plex_hostname": "podmedia",
        "timezone": "UTC",
        "trakt_sync_ratings": True,
        "trakt_sync_watched": True,
        "trakt_scrobble_threshold": 80,
    }
    res = save_settings(defaults)
    res["reset"] = True
    return res


def restart_services_generator(target_csv=""):
    """Restarts requested (or all currently running) services to apply changed config/env settings."""
    states, _ = podman_manager.get_container_states()
    requested = [t.strip().lower() for t in (target_csv or "").split(",") if t.strip()]
    if not requested:
        # Restart all currently running PodMedia containers
        requested = [name.replace("media_center_", "") for name, running in states.items() if running]

    if not requested:
        yield "[i] Çalışan servis bulunamadı.\n"
        return

    import container_runtime
    rt_cli = container_runtime.cli()
    services_dir = os.path.join(PROJECT_ROOT, "services")
    for svc in requested:
        if svc == "podmedia":
            continue
        if svc in ("switch_media_server", "reconcile_modes"):
            active_modes = {m for m in podman_manager.VALID_MODES if podman_manager.is_mode_state_active(m)}
            if active_modes:
                yield "[+] Reconciling active services with updated configuration...\n"
                for log in podman_manager.reconcile_modes(active_modes):
                    yield log
                sync_targets = {"radarr", "sonarr", "bazarr"} if svc == "switch_media_server" else {"radarr", "sonarr"}
                wait_sec = 15 if svc == "switch_media_server" else 10
                try:
                    import bootstrapper
                    bootstrapper.run_auto_bootstrap(async_mode=True, targets=sync_targets, wait_seconds=wait_sec)
                except Exception:
                    pass
            continue
        cname = f"media_center_{svc}"
        if not states.get(cname, False):
            yield f"[i] {svc.upper()} şu an kapalı (yeniden başlatma atlandı).\n"
            continue
        if svc in ("plex", "jellyfin"):
            yield f"[+] Recreating {svc.capitalize()} container with updated environment...\n"
            cmd = container_runtime.compose_up_cmd(svc, force_recreate=True)
            for log in podman_manager.run_command_generator(cmd, cwd=os.path.join(services_dir, svc)):
                yield log
        else:
            yield f"[+] Restarting {svc.upper()} ({cname})...\n"
            for log in podman_manager.run_command_generator(f"{rt_cli} restart {cname}"):
                yield log

    container_runtime.clear_running_cache()
    podman_manager.clear_mount_mode_cache()
    yield "\n[✓] SERVİSLER YENİDEN BAŞLATILDI — Ayarlar aktif!\n"
