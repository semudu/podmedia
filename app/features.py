import os
import configparser

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")

VALID_MEDIA_SERVERS = ("jellyfin", "plex")
VALID_UI_LANGUAGES = ("tr", "en")


def _detect_legacy_defaults():
    """Backwards-compatible defaults for existing installs whose config.properties lacks [features].
    Guarantees existing Plex + Downloads + Music setups keep working without breaking or triggering onboarding."""
    plex_prefs = os.path.join(
        PROJECT_ROOT, "services", "plex", "config",
        "Library", "Application Support", "Plex Media Server", "Preferences.xml"
    )
    has_existing_plex = os.path.exists(plex_prefs)
    has_existing_config = os.path.exists(CONFIG_FILE)
    if has_existing_plex or has_existing_config:
        return {
            "media_server": "plex" if has_existing_plex else "jellyfin",
            "enable_downloads": True,
            "enable_music": True,
            "enable_bazarr": False,
            "enable_vpn": False,
            "enable_jellyseerr": False,
            "idle_exit": True,
            "onboarding_completed": has_existing_plex,
        }
    return {
        "media_server": "jellyfin",
        "enable_downloads": False,
        "enable_music": False,
        "enable_bazarr": False,
        "enable_vpn": False,
        "enable_jellyseerr": False,
        "idle_exit": False,
        "onboarding_completed": False,
    }


def get_features():
    """Returns active modular feature flags, runtime settings, and derived UI/service capabilities."""
    defaults = _detect_legacy_defaults()
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        try:
            cfg.read(CONFIG_FILE, encoding="utf-8")
        except Exception:
            pass

    media_server = cfg.get("features", "media_server", fallback=defaults["media_server"]).strip().lower()
    if media_server not in VALID_MEDIA_SERVERS:
        media_server = defaults["media_server"]

    enable_downloads = cfg.getboolean("features", "enable_downloads", fallback=defaults["enable_downloads"])
    enable_music = cfg.getboolean("features", "enable_music", fallback=defaults["enable_music"])
    enable_bazarr = cfg.getboolean("features", "enable_bazarr", fallback=defaults["enable_bazarr"])
    enable_vpn = cfg.getboolean("features", "enable_vpn", fallback=defaults["enable_vpn"])
    enable_jellyseerr = cfg.getboolean("features", "enable_jellyseerr", fallback=defaults["enable_jellyseerr"])
    idle_exit = cfg.getboolean("automation", "idle_exit", fallback=defaults["idle_exit"])
    onboarding_completed = cfg.getboolean("features", "onboarding_completed", fallback=defaults["onboarding_completed"])
    runtime_pref = cfg.get("container", "runtime", fallback="auto").strip().lower()
    if runtime_pref not in ("auto", "podman", "docker"):
        runtime_pref = "auto"

    tailscale_enabled = cfg.getboolean("network", "tailscale_enabled", fallback=False)
    subtitle_languages = cfg.get("automation", "subtitle_languages", fallback="tr,en").strip() or "tr,en"
    ui_language = cfg.get("ui", "language", fallback="").strip().lower()
    if ui_language not in VALID_UI_LANGUAGES:
        ui_language = ""

    enabled_modes = ["video"]
    if enable_downloads:
        enabled_modes.append("downloads")
    if enable_music:
        enabled_modes.append("music")

    player_meta = (
        {"name": "Plex", "port": 32400, "path": "/web", "container": "media_center_plex", "music_app": "Plexamp"}
        if media_server == "plex"
        else {"name": "Jellyfin", "port": 8096, "path": "", "container": "media_center_jellyfin", "music_app": "Finamp / Jellyfin"}
    )

    return {
        "media_server": media_server,
        "enable_downloads": enable_downloads,
        "enable_music": enable_music,
        "enable_bazarr": bool(enable_downloads and enable_bazarr),
        "enable_vpn": bool(enable_downloads and enable_vpn),
        # Jellyseerr is coupled to Jellyfin + Downloads (Plex already uses Plex Watchlist + Trakt)
        "enable_jellyseerr": bool(media_server == "jellyfin" and enable_downloads and enable_jellyseerr),
        "idle_exit": idle_exit,
        "onboarding_completed": onboarding_completed,
        "runtime": runtime_pref,
        "tailscale_enabled": tailscale_enabled,
        "subtitle_languages": subtitle_languages,
        "ui_language": ui_language,
        "enabled_modes": enabled_modes,
        "player": player_meta,
    }


def save_features(updates):
    """Persists feature flags, runtime preference, and idle_exit policy into config.properties."""
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8")

    for sec in ("server", "paths", "podman", "container", "features", "automation", "network"):
        if not cfg.has_section(sec):
            cfg.add_section(sec)

    current = get_features()

    if "media_server" in updates:
        ms = str(updates["media_server"]).strip().lower()
        if ms in VALID_MEDIA_SERVERS:
            cfg.set("features", "media_server", ms)
    elif not cfg.has_option("features", "media_server"):
        cfg.set("features", "media_server", current["media_server"])

    for key in ("enable_downloads", "enable_music", "enable_bazarr", "enable_vpn", "enable_jellyseerr", "onboarding_completed"):
        if key in updates:
            cfg.set("features", key, "true" if bool(updates[key]) else "false")
        elif not cfg.has_option("features", key):
            cfg.set("features", key, "true" if current[key] else "false")

    if "idle_exit" in updates:
        cfg.set("automation", "idle_exit", "true" if bool(updates["idle_exit"]) else "false")
    if "subtitle_languages" in updates:
        langs = str(updates["subtitle_languages"] or "tr,en").strip().lower()
        cfg.set("automation", "subtitle_languages", langs)
    if "runtime" in updates:
        rt = str(updates["runtime"]).strip().lower()
        if rt in ("auto", "podman", "docker"):
            cfg.set("container", "runtime", rt)
            try:
                import container_runtime
                container_runtime.clear_runtime_cache()
            except Exception:
                pass
    if "tailscale_enabled" in updates:
        cfg.set("network", "tailscale_enabled", "true" if bool(updates["tailscale_enabled"]) else "false")
    if "ui_language" in updates:
        lang = str(updates["ui_language"] or "").strip().lower()
        if lang in VALID_UI_LANGUAGES:
            if not cfg.has_section("ui"):
                cfg.add_section("ui")
            cfg.set("ui", "language", lang)

    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        cfg.write(f)

    return get_features()
