import os
import re
import json
import time
import shutil
import socket
import sqlite3
import secrets
import platform
import threading
import subprocess
import configparser
import urllib.request
import urllib.parse
import urllib.error
import http.cookiejar
import xml.etree.ElementTree as ET

import features
import radarr_sonarr_sync

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")
_bootstrap_lock = threading.Lock()


def ensure_random_api_keys():
    """Replaces placeholder template API keys (e.g. *_secret_api_key_2026) with unique random keys on fresh installs.
    Never modifies already-personalized user keys."""
    changed = []
    for svc in ("radarr", "sonarr", "prowlarr"):
        xml_path = os.path.join(PROJECT_ROOT, "services", "tools", svc, "config", "config.xml")
        if not os.path.exists(xml_path):
            continue
        try:
            with open(xml_path, "r", encoding="utf-8") as f:
                txt = f.read()
            placeholder = f"{svc}_secret_api_key_2026"
            if placeholder in txt:
                new_key = secrets.token_hex(16)
                with open(xml_path, "w", encoding="utf-8") as f:
                    f.write(txt.replace(placeholder, new_key))
                changed.append(svc)
        except Exception:
            pass

    slskd_path = os.path.join(PROJECT_ROOT, "services", "tools", "slskd", "config", "slskd.yml")
    if os.path.exists(slskd_path):
        try:
            with open(slskd_path, "r", encoding="utf-8") as f:
                txt = f.read()
            if "slskd_secret_api_key_2026" in txt:
                new_key = secrets.token_hex(24)
                with open(slskd_path, "w", encoding="utf-8") as f:
                    f.write(txt.replace("slskd_secret_api_key_2026", new_key))
                changed.append("slskd")
        except Exception:
            pass
    return changed


def _read_jellyfin_creds():
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        try:
            cfg.read(CONFIG_FILE, encoding="utf-8")
        except Exception:
            pass
    return {
        "username": cfg.get("jellyfin", "username", fallback="admin").strip() or "admin",
        "password": cfg.get("jellyfin", "password", fallback="podmedia").strip() or "podmedia",
        "api_key": cfg.get("jellyfin", "api_key", fallback="").strip(),
        "ui_culture": cfg.get("jellyfin", "ui_culture", fallback="tr").strip() or "tr",
        "country": cfg.get("jellyfin", "country", fallback="TR").strip() or "TR",
    }


def _save_jellyfin_config(updates):
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8")
    if not cfg.has_section("jellyfin"):
        cfg.add_section("jellyfin")
    for k, v in updates.items():
        if v is not None:
            cfg.set("jellyfin", k, str(v))
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        cfg.write(f)


def _http_json(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    hdrs = dict(headers or {})
    if data is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    fn = opener.open if opener else urllib.request.urlopen
    with fn(req, timeout=timeout) as resp:
        raw = resp.read()
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return raw.decode("utf-8", errors="ignore")


def _wait_for_http(url, max_wait=40):
    deadline = time.time() + max_wait
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status < 500:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


def _ensure_media_dirs():
    """Ensures expected local media & stub directories exist so Jellyfin/Radarr/Sonarr never reject missing paths on fresh clones."""
    for rel in (
        os.path.join("media", "movies"),
        os.path.join("media", "series"),
        os.path.join("media", "music"),
        os.path.join("media_external_stub", "movies"),
        os.path.join("media_external_stub", "series"),
        "downloads",
    ):
        try:
            os.makedirs(os.path.join(PROJECT_ROOT, rel), exist_ok=True)
        except Exception:
            pass


def _bootstrap_jellyfin(wait_seconds=45):
    """Zero-touch Jellyfin setup:
    1) Automatically completes Jellyfin's entire Startup Wizard (culture, admin user, remote access).
    2) Authenticates and creates a persistent PodMedia API key saved into config.properties.
    3) Automatically creates Movies (/media/movies + /media_external/movies),
       Series (/media/series + /media_external/series), and Music (/media/music if enabled) libraries.
    User never sees Jellyfin's own multi-step setup wizard."""
    _ensure_media_dirs()
    base = "http://127.0.0.1:8096"
    if not _wait_for_http(f"{base}/System/Info/Public", max_wait=wait_seconds):
        return {"online": False, "changes": []}

    changes = []
    creds = _read_jellyfin_creds()
    feats = features.get_features()
    auth_client_hdr = 'MediaBrowser Client="PodMedia", Device="PodMedia", DeviceId="podmedia-orchestrator", Version="1.0.0"'

    try:
        pub = _http_json(f"{base}/System/Info/Public", headers={"Accept": "application/json"}) or {}
    except Exception:
        return {"online": False, "changes": []}

    # 1. Auto-complete Jellyfin Startup Wizard if not yet completed
    if not pub.get("StartupWizardCompleted"):
        try:
            _http_json(
                f"{base}/Startup/Configuration",
                method="POST",
                headers={"Authorization": auth_client_hdr},
                payload={
                    "UICulture": creds["ui_culture"],
                    "MetadataCountryCode": creds["country"],
                    "PreferredMetadataLanguage": "en",
                },
            )
            try:
                _http_json(f"{base}/Startup/FirstUser", method="GET", headers={"Authorization": auth_client_hdr})
            except Exception:
                try:
                    _http_json(f"{base}/Startup/User", method="GET", headers={"Authorization": auth_client_hdr})
                except Exception:
                    pass
            _http_json(
                f"{base}/Startup/User",
                method="POST",
                headers={"Authorization": auth_client_hdr},
                payload={"Name": creds["username"], "Password": creds["password"]},
            )
            _http_json(
                f"{base}/Startup/RemoteAccess",
                method="POST",
                headers={"Authorization": auth_client_hdr},
                payload={"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False},
            )
            _http_json(f"{base}/Startup/Complete", method="POST", headers={"Authorization": auth_client_hdr})
            changes.append("wizard:completed")
            print(f"🟣 [Bootstrapper] Auto-completed Jellyfin Startup Wizard (user: {creds['username']})")
            time.sleep(1.5)
        except Exception as e:
            print(f"⚠️ [Bootstrapper] Jellyfin startup wizard step note: {e}")

    # 2. Ensure persistent API key exists in config.properties
    api_key = creds["api_key"]
    if not api_key:
        try:
            auth_res = _http_json(
                f"{base}/Users/AuthenticateByName",
                method="POST",
                headers={"Authorization": auth_client_hdr, "Accept": "application/json"},
                payload={"Username": creds["username"], "Pw": creds["password"]},
            ) or {}
            access_token = auth_res.get("AccessToken", "")
            if access_token:
                tok_hdrs = {
                    "X-Emby-Token": access_token,
                    "Authorization": f'{auth_client_hdr}, Token="{access_token}"',
                    "Accept": "application/json",
                }
                existing_keys = (_http_json(f"{base}/Auth/Keys", headers=tok_hdrs) or {}).get("Items") or []
                pm_key = next((k.get("AccessToken") for k in existing_keys if k.get("AppName") == "PodMedia"), "")
                if not pm_key:
                    _http_json(f"{base}/Auth/Keys?app=PodMedia", method="POST", headers=tok_hdrs)
                    existing_keys = (_http_json(f"{base}/Auth/Keys", headers=tok_hdrs) or {}).get("Items") or []
                    pm_key = next((k.get("AccessToken") for k in existing_keys if k.get("AppName") == "PodMedia"), "")
                api_key = pm_key or access_token
                _save_jellyfin_config({"username": creds["username"], "api_key": api_key})
                changes.append("api_key:created")
        except Exception as e:
            print(f"⚠️ [Bootstrapper] Jellyfin API key creation skipped: {e}")

    # 3. Auto-create Movies, Series, and (if enabled) Music libraries with hybrid paths
    if api_key:
        try:
            hdrs = {
                "X-Emby-Token": api_key,
                "Authorization": f'{auth_client_hdr}, Token="{api_key}"',
                "Accept": "application/json",
            }
            vfolders = _http_json(f"{base}/Library/VirtualFolders", headers=hdrs) or []
            existing_types = {str(v.get("CollectionType", "")).lower() for v in vfolders}
            existing_names = {str(v.get("Name", "")).lower() for v in vfolders}

            desired_libs = [
                ("Movies", "movies", ["/media/movies", "/media_external/movies"]),
                ("Series", "tvshows", ["/media/series", "/media_external/series"]),
            ]
            if feats.get("enable_music"):
                desired_libs.append(("Music", "music", ["/media/music"]))

            for name, ctype, paths in desired_libs:
                if ctype in existing_types or name.lower() in existing_names:
                    continue
                qs = urllib.parse.urlencode({"name": name, "collectionType": ctype, "refreshLibrary": "true"})
                payload = {
                    "LibraryOptions": {
                        "EnableRealtimeMonitor": True,
                        "PathInfos": [{"Path": p} for p in paths],
                    }
                }
                try:
                    _http_json(f"{base}/Library/VirtualFolders?{qs}", method="POST", headers=hdrs, payload=payload)
                    changes.append(f"library:{name}")
                except Exception as le:
                    print(f"⚠️ [Bootstrapper] Jellyfin library '{name}' note: {le}")

            if any(c.startswith("library:") for c in changes):
                try:
                    _http_json(f"{base}/Library/Refresh", method="POST", headers=hdrs)
                except Exception:
                    pass
                print(f"🟣 [Bootstrapper] Auto-configured Jellyfin libraries: {', '.join(changes)}")
        except Exception as e:
            print(f"⚠️ [Bootstrapper] Jellyfin library setup skipped: {e}")

    return {"online": True, "username": creds["username"], "changes": changes}


def _bootstrap_jellyseerr(wait_seconds=25):
    """Zero-touch Jellyseerr setup: links Jellyfin admin account + syncs libraries + wires Radarr & Sonarr."""
    base = "http://127.0.0.1:5055"
    if not _wait_for_http(f"{base}/api/v1/status", max_wait=wait_seconds):
        return {"online": False, "changes": []}

    changes = []
    try:
        st = _http_json(f"{base}/api/v1/status") or {}
        if st.get("initialized"):
            return {"online": True, "changes": []}
    except Exception:
        return {"online": False, "changes": []}

    creds = _read_jellyfin_creds()
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    try:
        # 1. Authenticate & initialize admin against local Jellyfin container
        _http_json(
            f"{base}/api/v1/auth/jellyfin",
            method="POST",
            payload={
                "hostname": "media_center_jellyfin",
                "port": 8096,
                "useSsl": False,
                "urlBase": "",
                "email": f"{creds['username']}@podmedia.local",
                "username": creds["username"],
                "password": creds["password"],
                "serverType": 2,
            },
            opener=opener,
            timeout=15,
        )
        changes.append("jellyseerr:jellyfin_auth")

        # 2. Sync & enable Jellyfin libraries
        try:
            libs = _http_json(f"{base}/api/v1/settings/jellyfin/library?sync=true", opener=opener, timeout=15) or []
            lib_ids = ",".join(str(l["id"]) for l in libs if l.get("id"))
            if lib_ids:
                _http_json(f"{base}/api/v1/settings/jellyfin/library?enable={urllib.parse.quote(lib_ids)}", opener=opener)
                changes.append("jellyseerr:libraries")
        except Exception:
            pass

        # 3. Wire Radarr if online
        rkey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
        if rkey:
            try:
                import arr_profiles
                rprofs = _arr_api(7878, rkey, "/api/v3/qualityprofile") or []
                pref_rid = arr_profiles.get_preferred_profile_id("radarr", 7878, rkey, api_fn=_arr_api)
                prof = next((p for p in rprofs if p.get("id") == pref_rid), None) or (rprofs[0] if rprofs else {"id": 1, "name": "Any"})
                _http_json(
                    f"{base}/api/v1/settings/radarr",
                    method="POST",
                    payload={
                        "name": "Radarr",
                        "hostname": "media_center_radarr",
                        "port": 7878,
                        "apiKey": rkey,
                        "useSsl": False,
                        "baseUrl": "",
                        "activeProfileId": prof["id"],
                        "activeProfileName": prof["name"],
                        "activeDirectory": "/movies",
                        "is4k": False,
                        "minimumAvailability": "released",
                        "isDefault": True,
                        "externalUrl": "",
                        "syncEnabled": True,
                        "preventSearch": False,
                    },
                    opener=opener,
                )
                changes.append("jellyseerr:radarr")
            except Exception:
                pass

        # 4. Wire Sonarr if online
        skey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
        if skey:
            try:
                import arr_profiles
                sprofs = _arr_api(8989, skey, "/api/v3/qualityprofile") or []
                pref_sid = arr_profiles.get_preferred_profile_id("sonarr", 8989, skey, api_fn=_arr_api)
                prof = next((p for p in sprofs if p.get("id") == pref_sid), None) or (sprofs[0] if sprofs else {"id": 1, "name": "Any"})
                _http_json(
                    f"{base}/api/v1/settings/sonarr",
                    method="POST",
                    payload={
                        "name": "Sonarr",
                        "hostname": "media_center_sonarr",
                        "port": 8989,
                        "apiKey": skey,
                        "useSsl": False,
                        "baseUrl": "",
                        "activeProfileId": prof["id"],
                        "activeProfileName": prof["name"],
                        "activeDirectory": "/tv",
                        "is4k": False,
                        "enableSeasonFolders": True,
                        "isDefault": True,
                        "externalUrl": "",
                        "syncEnabled": True,
                        "preventSearch": False,
                    },
                    opener=opener,
                )
                changes.append("jellyseerr:sonarr")
            except Exception:
                pass

        # 5. Complete Jellyseerr initialization
        _http_json(f"{base}/api/v1/settings/initialize", method="POST", payload={}, opener=opener)
        changes.append("jellyseerr:initialized")
        print(f"🍿 [Bootstrapper] Auto-configured Jellyseerr: {', '.join(changes)}")
    except Exception as e:
        print(f"⚠️ [Bootstrapper] Jellyseerr auto-init skipped: {e}")

    return {"online": True, "changes": changes}


def _arr_api(port, key, ep, method="GET", payload=None, timeout=8):
    return radarr_sonarr_sync._api_request(f"http://127.0.0.1:{port}", key, ep, method=method, payload=payload, timeout=timeout)


def _sync_arr_media_server_notification(kind, port, key):
    """Idempotently wires PodMedia Plex or Jellyfin Connect notifications into Radarr/Sonarr."""
    changes = []
    media_server = features.get_features().get("media_server", "jellyfin")
    existing_all = _arr_api(port, key, "/api/v3/notification") or []
    map_from, map_to = ("/movies", "/media/movies") if kind == "radarr" else ("/tv", "/media/series")

    stale_target = (
        ("PodMedia Jellyfin", "mediabrowser") if media_server == "plex" else ("PodMedia Plex", "plexserver")
    )
    for n in existing_all:
        if n.get("name") == stale_target[0] and str(n.get("implementation", "")).lower() == stale_target[1]:
            try:
                _arr_api(port, key, f"/api/v3/notification/{n['id']}", method="DELETE")
                changes.append(f"connect:removed:{stale_target[0]}")
            except Exception:
                pass

    if media_server == "plex":
        token = _read_plex_prefs().get("token", "")
        if not token:
            return changes
        target_impl = "plexserver"
        target_name = "PodMedia Plex"
        expected_host = "media_center_plex"
        desired_fields = {
            "host": expected_host,
            "port": 32400,
            "useSsl": False,
            "authToken": token,
            "updateLibrary": True,
            "mapFrom": map_from,
            "mapTo": map_to,
        }
    elif media_server == "jellyfin":
        jf_key = _read_jellyfin_creds().get("api_key", "")
        if not jf_key:
            return changes
        target_impl = "mediabrowser"
        target_name = "PodMedia Jellyfin"
        expected_host = "media_center_jellyfin"
        desired_fields = {
            "host": expected_host,
            "port": 8096,
            "useSsl": False,
            "apiKey": jf_key,
            "notify": False,
            "updateLibrary": True,
            "mapFrom": map_from,
            "mapTo": map_to,
        }
    else:
        return changes

    desired_triggers = {"onDownload": True, "onUpgrade": True, "onRename": True}
    if kind == "radarr":
        desired_triggers.update({
            "onMovieDelete": True,
            "onMovieFileDelete": True,
            "onMovieFileDeleteForUpgrade": True,
        })
    else:
        desired_triggers.update({
            "onSeriesDelete": True,
            "onEpisodeFileDelete": True,
            "onEpisodeFileDeleteForUpgrade": True,
        })

    def _host_val(item):
        for f in item.get("fields") or []:
            if f.get("name") == "host":
                return str(f.get("value") or "").strip()
        return ""

    existing = next(
        (
            n for n in existing_all
            if str(n.get("implementation", "")).lower() == target_impl
            and (n.get("name") == target_name or _host_val(n) == expected_host)
        ),
        None,
    )

    if existing:
        dirty = (existing.get("name") != target_name)
        for tk, tv in desired_triggers.items():
            if existing.get(tk) is not tv:
                existing[tk] = tv
                dirty = True
        masked_fields = []
        for f in existing.get("fields") or []:
            fn = f.get("name")
            if fn not in desired_fields:
                continue
            cur_val = f.get("value")
            # Radarr/Sonarr redact saved apiKey/password fields as asterisks in GET responses
            is_masked = (
                f.get("privacy") in ("apiKey", "password")
                and isinstance(cur_val, str)
                and len(cur_val) > 0
                and set(cur_val) == {"*"}
            )
            if is_masked:
                masked_fields.append(f)
                continue
            if cur_val != desired_fields[fn]:
                f["value"] = desired_fields[fn]
                dirty = True
        if dirty:
            for f in masked_fields:
                f["value"] = desired_fields[f["name"]]
            _arr_api(port, key, f"/api/v3/notification/{existing['id']}?forceSave=true", method="PUT", payload=existing)
            changes.append(f"connect:{target_name}")
        return changes

    schemas = _arr_api(port, key, "/api/v3/notification/schema") or []
    schema = next((s for s in schemas if str(s.get("implementation", "")).lower() == target_impl), None)
    if schema:
        schema["name"] = target_name
        for tk, tv in desired_triggers.items():
            if tk in schema:
                schema[tk] = tv
        for f in schema.get("fields") or []:
            if f.get("name") in desired_fields:
                f["value"] = desired_fields[f["name"]]
        _arr_api(port, key, "/api/v3/notification?forceSave=true", method="POST", payload=schema)
        changes.append(f"connect:{target_name}")
    return changes


def _bootstrap_arr_instance(kind, port, xml_path, default_roots, qbit_category, category_field, wait_seconds=15):
    """Idempotently wires qBittorrent, Root Folders, clean naming, anti-redownload settings, and safe Custom Formats into Radarr/Sonarr."""
    _ensure_media_dirs()
    if wait_seconds > 0:
        _wait_for_http(f"http://127.0.0.1:{port}/ping", max_wait=wait_seconds)
    key = radarr_sonarr_sync._get_api_key(xml_path)
    if not key or not radarr_sonarr_sync._is_service_online(f"http://127.0.0.1:{port}", key):
        return {"online": False, "changes": []}

    changes = []
    # 1. Ensure primary root folder exists (/movies or /tv)
    try:
        roots = _arr_api(port, key, "/api/v3/rootfolder") or []
        existing_paths = {str(r.get("path", "")).rstrip("/") for r in roots}
        for rp in default_roots:
            if rp.rstrip("/") not in existing_paths:
                try:
                    _arr_api(port, key, "/api/v3/rootfolder", method="POST", payload={"path": rp})
                    changes.append(f"root:{rp}")
                except Exception:
                    pass
    except Exception:
        pass

    # 2. Ensure qBittorrent Download Client is wired (and matches VPN host when toggled)
    try:
        expected_qbit_host = "media_center_gluetun" if features.get_features().get("enable_vpn") else "media_center_qbittorrent"
        clients = _arr_api(port, key, "/api/v3/downloadclient") or []
        qbit_client = next((c for c in clients if str(c.get("implementation", "")).lower() == "qbittorrent"), None)
        if not qbit_client:
            schemas = _arr_api(port, key, "/api/v3/downloadclient/schema") or []
            qschema = next((s for s in schemas if str(s.get("implementation", "")).lower() == "qbittorrent"), None)
            if qschema:
                qschema["name"] = "qBittorrent"
                qschema["enable"] = True
                qschema["removeCompletedDownloads"] = True
                qschema["removeFailedDownloads"] = True
                overrides = {
                    "host": expected_qbit_host,
                    "port": 8080,
                    "useSsl": False,
                    category_field: qbit_category,
                }
                for f in qschema.get("fields") or []:
                    if f.get("name") in overrides:
                        f["value"] = overrides[f["name"]]
                _arr_api(port, key, "/api/v3/downloadclient", method="POST", payload=qschema)
                changes.append("downloadclient:qBittorrent")
        else:
            host_field = next((f for f in (qbit_client.get("fields") or []) if f.get("name") == "host"), None)
            cur_host = str(host_field.get("value", "")).strip() if host_field else ""
            if host_field is not None and cur_host in ("media_center_qbittorrent", "media_center_gluetun") and cur_host != expected_qbit_host:
                host_field["value"] = expected_qbit_host
                _arr_api(port, key, f"/api/v3/downloadclient/{qbit_client['id']}", method="PUT", payload=qbit_client)
                changes.append(f"downloadclient:host={expected_qbit_host}")
    except Exception:
        pass

    # 3. Ensure autoUnmonitorPreviouslyDownloaded + deleteEmptyFolders (prevents re-download loops!)
    try:
        mm = _arr_api(port, key, "/api/v3/config/mediamanagement") or {}
        mm_key = "autoUnmonitorPreviouslyDownloadedMovies" if kind == "radarr" else "autoUnmonitorPreviouslyDownloadedEpisodes"
        if mm and (not mm.get(mm_key) or not mm.get("deleteEmptyFolders")):
            mm[mm_key] = True
            mm["deleteEmptyFolders"] = True
            _arr_api(port, key, f"/api/v3/config/mediamanagement/{mm['id']}", method="PUT", payload=mm)
            changes.append("mediamanagement:autoUnmonitor")
    except Exception:
        pass

    # 4. Ensure clean {tmdb}/{tvdb} naming enabled
    try:
        nc = _arr_api(port, key, "/api/v3/config/naming") or {}
        rename_key = "renameMovies" if kind == "radarr" else "renameEpisodes"
        if nc and not nc.get(rename_key):
            nc[rename_key] = True
            if kind == "radarr":
                nc["standardMovieFormat"] = "{Movie Title} ({Release Year}) {tmdb-{TmdbId}}"
                nc["movieFolderFormat"] = "{Movie Title} ({Release Year}) {tmdb-{TmdbId}}"
            else:
                nc["seriesFolderFormat"] = "{Series TitleYear} {tvdb-{TvdbId}}"
            _arr_api(port, key, f"/api/v3/config/naming/{nc['id']}", method="PUT", payload=nc)
            changes.append("naming:enabled")
    except Exception:
        pass

    # 5. Ensure safe PodMedia Custom Formats, Quality Profiles, Quality Definitions & Import List defaults
    try:
        import arr_profiles
        prof_res = arr_profiles.sync_arr_profiles(kind, port, key, api_fn=_arr_api)
        changes.extend((prof_res or {}).get("changes") or [])
    except Exception:
        pass

    # 6. Wire PodMedia Plex or Jellyfin Connect notification with container path mapping
    try:
        changes.extend(_sync_arr_media_server_notification(kind, port, key))
    except Exception:
        pass

    return {"online": True, "changes": changes}


def _bootstrap_prowlarr(wait_seconds=15):
    """Idempotently wires Radarr, Sonarr, and FlareSolverr proxy into Prowlarr."""
    if wait_seconds > 0:
        _wait_for_http("http://127.0.0.1:9696/ping", max_wait=wait_seconds)
    pxml = os.path.join(PROJECT_ROOT, "services", "tools", "prowlarr", "config", "config.xml")
    pkey = radarr_sonarr_sync._get_api_key(pxml)
    if not pkey or not radarr_sonarr_sync._is_service_online("http://127.0.0.1:9696", pkey):
        return {"online": False, "changes": []}

    changes = []
    try:
        proxies = _arr_api(9696, pkey, "/api/v1/indexerproxy") or []
        if not any(str(p.get("implementation", "")).lower() == "flaresolverr" for p in proxies):
            schemas = _arr_api(9696, pkey, "/api/v1/indexerproxy/schema") or []
            fs = next((s for s in schemas if str(s.get("implementation", "")).lower() == "flaresolverr"), None)
            if fs:
                fs["name"] = "FlareSolverr"
                for f in fs.get("fields") or []:
                    if f.get("name") == "host":
                        f["value"] = "http://media_center_flaresolverr:8191/"
                    elif f.get("name") == "requestTimeout":
                        f["value"] = 60
                _arr_api(9696, pkey, "/api/v1/indexerproxy", method="POST", payload=fs)
                changes.append("proxy:FlareSolverr")
    except Exception:
        pass

    try:
        apps = _arr_api(9696, pkey, "/api/v1/applications") or []
        app_schemas = _arr_api(9696, pkey, "/api/v1/applications/schema") or []
        targets = [
            ("Radarr", "http://media_center_radarr:7878", radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))),
            ("Sonarr", "http://media_center_sonarr:8989", radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))),
        ]
        for impl_name, base_url, arr_key in targets:
            if not arr_key:
                continue
            if any(str(a.get("implementation", "")).lower() == impl_name.lower() for a in apps):
                continue
            sc = next((s for s in app_schemas if str(s.get("implementation", "")).lower() == impl_name.lower()), None)
            if sc:
                sc["name"] = impl_name
                sc["syncLevel"] = "fullSync"
                for f in sc.get("fields") or []:
                    if f.get("name") == "prowlarrUrl":
                        f["value"] = "http://media_center_prowlarr:9696"
                    elif f.get("name") == "baseUrl":
                        f["value"] = base_url
                    elif f.get("name") == "apiKey":
                        f["value"] = arr_key
                try:
                    _arr_api(9696, pkey, "/api/v1/applications", method="POST", payload=sc)
                    changes.append(f"app:{impl_name}")
                except Exception:
                    pass
    except Exception:
        pass

    return {"online": True, "changes": changes}


DEFAULT_FREE_BAZARR_PROVIDERS = [
    "embeddedsubtitles",
    "bsplayer",
    "yifysubtitles",
    "subtitlecat",
    "subvault",
    "tvsubtitles",
    "animetosho",
]

DESIRED_SUBZERO_MODS = ("common", "remove_tags", "OCR_fixes", "remove_HI")
VALID_BAZARR_TRANSLATORS = ("off", "google_translate", "gemini", "openai_compatible")
DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
RETIRED_GEMINI_MODELS = {"gemini-2.0-flash", "gemini-2.5-flash"}
DEFAULT_GEMINI_BATCH_SIZE = 250
VALID_GEMINI_TIERS = ("free", "paid")
DEFAULT_GEMINI_TIER = "free"
DEFAULT_TRANSLATOR_SCORE_LLM = 90
DEFAULT_TRANSLATOR_SCORE_BASIC = 70


def _normalize_bazarr_translator_mode(val):
    m = str(val or "off").strip().lower()
    return m if m in VALID_BAZARR_TRANSLATORS else "off"


def _normalize_gemini_model(val):
    model = str(val or "").strip()
    if not model or model.lower() in RETIRED_GEMINI_MODELS:
        return DEFAULT_GEMINI_MODEL
    return model


def _normalize_iso_lang2(val, default="en"):
    code = str(val or "").strip().lower()
    if len(code) == 2 and code.isalpha():
        return code
    return default


def _parse_gemini_keys(raw):
    if isinstance(raw, (list, tuple)):
        parts = raw
    else:
        parts = re.split(r"[,;\r\n]+", str(raw or ""))
    keys = []
    for part in parts:
        k = str(part or "").strip()
        if k and k not in keys:
            keys.append(k)
    return keys


def _normalize_gemini_tier(val):
    m = str(val or "").strip().lower()
    if m in ("paid", "payg", "pay_as_you_go", "tier1"):
        return "paid"
    return DEFAULT_GEMINI_TIER


def get_gemini_rate_profile(tier=DEFAULT_GEMINI_TIER, key_count=1):
    """Returns rate-limit pacing and concurrency parameters scaled by Gemini tier & distinct key count."""
    t = _normalize_gemini_tier(tier)
    try:
        k = max(1, int(key_count or 1))
    except (TypeError, ValueError):
        k = 1
    if t == "paid":
        return {
            "tier": "paid",
            "key_count": k,
            "concurrent_jobs": 3,
            "max_batch": 30,
            "pace_seconds": 0.0,
            "sequential": False,
        }
    if k >= 3:
        return {
            "tier": "free",
            "key_count": k,
            "concurrent_jobs": 2,
            "max_batch": 15,
            "pace_seconds": 5.0,
            "sequential": True,
        }
    if k == 2:
        return {
            "tier": "free",
            "key_count": k,
            "concurrent_jobs": 1,
            "max_batch": 10,
            "pace_seconds": 8.0,
            "sequential": True,
        }
    return {
        "tier": "free",
        "key_count": k,
        "concurrent_jobs": 1,
        "max_batch": 5,
        "pace_seconds": 15.0,
        "sequential": True,
    }


def _read_bazarr_creds():
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        try:
            cfg.read(CONFIG_FILE, encoding="utf-8")
        except Exception:
            pass
    return {
        "opensubtitles_user": cfg.get("bazarr", "opensubtitles_user", fallback="").strip(),
        "opensubtitles_pass": cfg.get("bazarr", "opensubtitles_pass", fallback="").strip(),
        "subdl_api_key": cfg.get("bazarr", "subdl_api_key", fallback="").strip(),
        "translator_mode": _normalize_bazarr_translator_mode(
            cfg.get("bazarr", "translator_mode", fallback="off")
        ),
        "translator_source_lang": _normalize_iso_lang2(
            cfg.get("bazarr", "translator_source_lang", fallback="en"),
            default="en",
        ),
        "gemini_keys": _parse_gemini_keys(cfg.get("bazarr", "gemini_api_key", fallback="")),
        "gemini_model": _normalize_gemini_model(
            cfg.get("bazarr", "gemini_model", fallback=DEFAULT_GEMINI_MODEL)
        ),
        "gemini_tier": _normalize_gemini_tier(
            cfg.get("bazarr", "gemini_tier", fallback=DEFAULT_GEMINI_TIER)
        ),
        "openai_base_url": cfg.get("bazarr", "openai_base_url", fallback="").strip(),
        "openai_model": cfg.get("bazarr", "openai_model", fallback="").strip(),
        "openai_api_key": cfg.get("bazarr", "openai_api_key", fallback="").strip(),
    }


def _build_bazarr_allowed_hosts():
    """Builds normalized allowed_hosts for Bazarr (converts *.domain -> .domain, avoids bare * wildcards)."""
    hosts = []
    candidates = []
    try:
        import settings_manager
        candidates.extend((settings_manager._read_allowed_hosts() or "").split(","))
    except Exception:
        pass
    try:
        import network_watchdog
        lan_ip = network_watchdog.detect_lan_ip()
        if lan_ip and lan_ip != "127.0.0.1":
            candidates.append(lan_ip)
        ts = network_watchdog.get_tailscale_status()
        if ts.get("connected"):
            if ts.get("ip"):
                candidates.append(ts["ip"])
            if ts.get("dns_name"):
                candidates.append(ts["dns_name"])
    except Exception:
        pass
    candidates.extend(["localhost", "127.0.0.1", ".local", "bazarr", "media_center_bazarr"])

    for raw in candidates:
        h = str(raw or "").strip().lower().rstrip(".")
        if not h or h in ("*", "0.0.0.0", "::"):
            continue
        if h.startswith("*."):
            h = h[1:]  # Bazarr HostCheckMiddleware uses leading dot (.domain), not *.domain
        if h not in hosts:
            hosts.append(h)
    return hosts


def _as_str_list(val):
    if isinstance(val, (list, tuple)):
        return [str(x) for x in val if x is not None and str(x) != ""]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def _read_plex_prefs():
    """Reads non-secret connection metadata and PlexOnlineToken locally from Plex Preferences.xml."""
    res = {"token": "", "machine_id": "", "server_name": "", "username": "", "email": ""}
    prefs_path = os.path.join(
        PROJECT_ROOT, "services", "plex", "config", "Library",
        "Application Support", "Plex Media Server", "Preferences.xml",
    )
    if not os.path.exists(prefs_path):
        return res
    try:
        root = ET.parse(prefs_path).getroot()
        res["token"] = (root.attrib.get("PlexOnlineToken") or "").strip()
        res["machine_id"] = (root.attrib.get("MachineIdentifier") or "").strip()
        res["server_name"] = (root.attrib.get("FriendlyName") or "").strip() or "PodMedia Plex"
        res["username"] = (root.attrib.get("PlexOnlineUsername") or "").strip()
        res["email"] = (root.attrib.get("PlexOnlineMail") or "").strip()
    except Exception:
        pass
    return res


def _discover_plex_libraries(plex_token):
    """Discovers Plex movie and series libraries via live API, falling back to read-only SQLite if stopped."""
    libs = {"movie_names": [], "movie_ids": [], "series_names": [], "series_ids": []}
    if plex_token:
        try:
            data = _http_json(
                "http://127.0.0.1:32400/library/sections",
                headers={"X-Plex-Token": plex_token, "Accept": "application/json"},
                timeout=4,
            ) or {}
            dirs = (data.get("MediaContainer") or {}).get("Directory") or []
            if isinstance(dirs, dict):
                dirs = [dirs]
            for d in dirs:
                ltype = str(d.get("type") or "").lower()
                title = str(d.get("title") or "").strip()
                lid = str(d.get("key") or "").strip()
                if not title or not lid:
                    continue
                if ltype == "movie":
                    libs["movie_names"].append(title)
                    libs["movie_ids"].append(lid)
                elif ltype == "show":
                    libs["series_names"].append(title)
                    libs["series_ids"].append(lid)
        except Exception:
            pass

    if not libs["movie_ids"] and not libs["series_ids"]:
        db_path = os.path.join(
            PROJECT_ROOT, "services", "plex", "config", "Library",
            "Application Support", "Plex Media Server", "Plug-in Support",
            "Databases", "com.plexapp.plugins.library.db",
        )
        if os.path.exists(db_path):
            con = None
            try:
                uri = f"file:{urllib.parse.quote(db_path.replace(os.sep, '/'), safe='/:')}?mode=ro"
                con = sqlite3.connect(uri, uri=True, timeout=1.5)
                for row_id, name, sec_type in con.execute(
                    "SELECT id, name, section_type FROM library_sections WHERE section_type IN (1, 2) ORDER BY id"
                ):
                    title = str(name or "").strip()
                    lid = str(row_id)
                    if not title:
                        continue
                    if sec_type == 1:
                        libs["movie_names"].append(title)
                        libs["movie_ids"].append(lid)
                    elif sec_type == 2:
                        libs["series_names"].append(title)
                        libs["series_ids"].append(lid)
            except Exception:
                pass
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass
    return libs


def _discover_jellyfin_libraries(jf_key, bazarr_key=""):
    """Discovers Jellyfin movie and series library names and ItemIds via Bazarr API or direct Jellyfin."""
    libs = {"movie_names": [], "movie_ids": [], "series_names": [], "series_ids": []}
    if not jf_key:
        return libs

    if bazarr_key:
        try:
            q_url = urllib.parse.quote("http://media_center_jellyfin:8096", safe="")
            q_key = urllib.parse.quote(jf_key, safe="")
            resp = _http_json(
                f"http://127.0.0.1:6767/api/jellyfin/libraries?url={q_url}&apikey={q_key}",
                headers={"X-API-KEY": bazarr_key, "Accept": "application/json"},
                timeout=5,
            ) or {}
            for item in (resp.get("data") or []):
                ltype = str(item.get("type") or "").lower()
                name = str(item.get("name") or "").strip()
                lid = str(item.get("id") or "").strip()
                if not name or not lid:
                    continue
                if ltype == "movies":
                    libs["movie_names"].append(name)
                    libs["movie_ids"].append(lid)
                elif ltype == "tvshows":
                    libs["series_names"].append(name)
                    libs["series_ids"].append(lid)
        except Exception:
            pass

    if not libs["movie_ids"] and not libs["series_ids"]:
        try:
            vfolders = _http_json(
                "http://127.0.0.1:8096/Library/VirtualFolders",
                headers={"X-Emby-Token": jf_key, "Accept": "application/json"},
                timeout=4,
            ) or []
            if isinstance(vfolders, list):
                for vf in vfolders:
                    ltype = str(vf.get("CollectionType") or "").lower()
                    name = str(vf.get("Name") or "").strip()
                    lid = str(vf.get("ItemId") or "").strip()
                    if not name or not lid:
                        continue
                    if ltype == "movies":
                        libs["movie_names"].append(name)
                        libs["movie_ids"].append(lid)
                    elif ltype == "tvshows":
                        libs["series_names"].append(name)
                        libs["series_ids"].append(lid)
        except Exception:
            pass
    return libs


def _get_desired_bazarr_hostname(current_hostname="", prefer_lan_ip=False):
    """Chooses container-internal 'bazarr:6767' by default (immune to LAN IP changes), or '<lan_ip>:6767' when needed."""
    lan_ip = ""
    try:
        import network_watchdog
        detected = network_watchdog.detect_lan_ip()
        if detected and detected != "127.0.0.1":
            lan_ip = detected
    except Exception:
        pass
    if prefer_lan_ip:
        return f"{lan_ip}:6767" if lan_ip else "bazarr:6767"
    cur = str(current_hostname or "").strip()
    if lan_ip and cur == f"{lan_ip}:6767":
        return cur
    return "bazarr:6767"


def _ensure_bazarr_plex_webhook(bazarr_key, hdrs, current_hostname="", base_url="", instance_name="Bazarr"):
    """If Plex Pass webhooks are available, registers Bazarr's playback webhook and cleans stale Bazarr entries."""
    if features.get_features().get("media_server") != "plex" or not _read_plex_prefs().get("token"):
        return False

    try:
        wh_resp = _http_json("http://127.0.0.1:6767/api/plex/webhook/list", headers=hdrs, timeout=8) or {}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False
        return False
    except Exception:
        return False

    data = wh_resp.get("data") or {}
    plex_pass = data.get("plexPassSubscription") or {}
    if not plex_pass.get("has_webhooks_feature"):
        return False

    lan_ip = ""
    try:
        import network_watchdog
        detected = network_watchdog.detect_lan_ip()
        if detected and detected != "127.0.0.1":
            lan_ip = detected
    except Exception:
        pass

    clean_base = str(base_url or "").rstrip("/")
    inst_param = urllib.parse.quote_plus(str(instance_name or "Bazarr"))
    acceptable_urls = {f"http://bazarr:6767{clean_base}/api/webhooks/plex?apikey={bazarr_key}&instance={inst_param}"}
    if lan_ip:
        acceptable_urls.add(f"http://{lan_ip}:6767{clean_base}/api/webhooks/plex?apikey={bazarr_key}&instance={inst_param}")

    existing_urls = [str(w.get("url") or "").strip() for w in (data.get("webhooks") or []) if isinstance(w, dict) and w.get("url")]
    changed = False
    for stale_u in [u for u in existing_urls if "/api/webhooks/plex" in u and u not in acceptable_urls]:
        try:
            _http_json(
                "http://127.0.0.1:6767/api/plex/webhook/delete",
                method="POST",
                headers=hdrs,
                payload={"webhook_url": stale_u},
                timeout=8,
            )
            changed = True
        except Exception:
            pass

    if any(u in acceptable_urls for u in existing_urls):
        return changed

    try:
        _http_json("http://127.0.0.1:6767/api/plex/webhook/create", method="POST", headers=hdrs, payload={}, timeout=10)
        return True
    except urllib.error.HTTPError as e:
        if e.code in (400, 422, 502) and lan_ip and current_hostname != f"{lan_ip}:6767":
            try:
                fallback_host = _get_desired_bazarr_hostname(current_hostname, prefer_lan_ip=True)
                enc = urllib.parse.urlencode([("settings-general-hostname", fallback_host)]).encode("utf-8")
                req = urllib.request.Request(
                    "http://127.0.0.1:6767/api/system/settings",
                    data=enc,
                    headers={"X-API-KEY": bazarr_key, "Content-Type": "application/x-www-form-urlencoded"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=8).close()
                _http_json("http://127.0.0.1:6767/api/plex/webhook/create", method="POST", headers=hdrs, payload={}, timeout=10)
                return True
            except Exception:
                return changed
        return changed
    except Exception:
        return changed


def _sync_bazarr_quality_and_subsync(settings, form_pairs, changes):
    """Configures optimal Bazarr subtitle scoring, UTF-8/embedded handling, Subzero cleanup, and ffsubsync."""
    gen = settings.get("general") or {}
    subsync = settings.get("subsync") or {}
    checker = subsync.get("checker") or {}

    desired_general = (
        ("minimum_score", 85, int),
        ("minimum_score_movie", 72, int),
        ("upgrade_subs", False, bool),
        ("days_to_upgrade_subs", 14, int),
        ("upgrade_frequency", 12, int),
        ("upgrade_manual", False, bool),
        ("adaptive_searching", True, bool),
        ("wanted_search_frequency", 6, int),
        ("wanted_search_frequency_movie", 6, int),
        ("utf8_encode", True, bool),
        ("use_embedded_subs", True, bool),
        ("embedded_subs_show_desired", True, bool),
        ("parse_embedded_audio_track", True, bool),
        ("ignore_pgs_subs", True, bool),
        ("ignore_vobsub_subs", True, bool),
    )

    desired_subsync = (
        ("use_subsync", True, bool),
        ("engine", "ffsubsync", str),
        ("no_fix_framerate", False, bool),
        ("gss", True, bool),
        ("max_offset_seconds", 120, int),
        ("quality_min_score", 0.1, float),
        ("quality_max_offset_seconds", 60, int),
        ("quality_max_framerate_deviation", 0.1, float),
        ("force_audio", False, bool),
        ("use_original_language", False, bool),
        ("auto_use_original_language", False, bool),
        ("use_subsync_threshold", True, bool),
        ("subsync_threshold", 96, int),
        ("use_subsync_movie_threshold", True, bool),
        ("subsync_movie_threshold", 96, int),
        ("concurrent_syncs", 1, int),
    )

    def _matches(cur, exp, typ):
        if cur is None:
            return False
        if typ is bool:
            return cur is exp
        if typ is int:
            if isinstance(cur, bool):
                return False
            try:
                return int(cur) == exp
            except (TypeError, ValueError):
                return False
        if typ is float:
            try:
                return abs(float(cur) - exp) < 1e-6
            except (TypeError, ValueError):
                return False
        return str(cur) == exp

    def _fmt(val, typ):
        if typ is bool:
            return "true" if val else "false"
        return str(val)

    dirty = False
    for k, exp, typ in desired_general:
        if not _matches(gen.get(k), exp, typ):
            form_pairs.append((f"settings-general-{k}", _fmt(exp, typ)))
            dirty = True

    raw_mods = gen.get("subzero_mods")
    if isinstance(raw_mods, str):
        cur_mods = [m.strip() for m in raw_mods.split(",") if m.strip()]
    else:
        cur_mods = [m.strip() for x in (raw_mods or []) for m in str(x).split(",") if m.strip()]
    for mod in DESIRED_SUBZERO_MODS:
        if mod not in cur_mods:
            form_pairs.append((f"subzero-{mod}", "true"))
            dirty = True

    for k, exp, typ in desired_subsync:
        if not _matches(subsync.get(k), exp, typ):
            form_pairs.append((f"settings-subsync-{k}", _fmt(exp, typ)))
            dirty = True

    existing_bl = _as_str_list(checker.get("blacklisted_providers"))
    if "embeddedsubtitles" not in existing_bl:
        desired_bl = list(existing_bl) + ["embeddedsubtitles"]
        for p in desired_bl:
            form_pairs.append(("settings-subsync-checker-blacklisted_providers", p))
        dirty = True

    if dirty:
        changes.append("bazarr:quality_subsync")
    return dirty


def _sync_bazarr_translator(settings, b_creds, form_pairs, changes):
    """Configures Bazarr 1.6.3 built-in fallback subtitle translation (Google Translate, Gemini, or OpenAI-compatible)."""
    gen = settings.get("general") or {}
    cur = settings.get("translator") or {}
    mode = b_creds.get("translator_mode", "off")
    if mode == "off":
        if bool(cur.get("translate_fallback_enabled")):
            form_pairs.append(("settings-translator-translate_fallback_enabled", "false"))
            try:
                cur_cj = int(gen.get("concurrent_jobs")) if gen.get("concurrent_jobs") is not None else None
            except (TypeError, ValueError):
                cur_cj = None
            if cur_cj is not None and cur_cj != 4:
                form_pairs.append(("settings-general-concurrent_jobs", "4"))
            changes.append("bazarr:translator_off")
            return True
        return False

    effective_keys = b_creds.get("gemini_keys") or _as_str_list(cur.get("gemini_keys"))
    eff_oai_url = b_creds.get("openai_base_url") or str(cur.get("openai_base_url") or "").strip()
    eff_oai_model = b_creds.get("openai_model") or str(cur.get("openai_model") or "").strip()
    can_enable = (
        (mode == "google_translate")
        or (mode == "gemini" and bool(effective_keys))
        or (mode == "openai_compatible" and bool(eff_oai_url and eff_oai_model))
    )

    dirty = False
    if bool(cur.get("translate_fallback_enabled")) != bool(can_enable):
        form_pairs.append(("settings-translator-translate_fallback_enabled", "true" if can_enable else "false"))
        dirty = True

    src_lang = b_creds.get("translator_source_lang", "en")
    if str(cur.get("translate_fallback_source_language") or "").strip().lower() != src_lang:
        form_pairs.append(("settings-translator-translate_fallback_source_language", src_lang))
        dirty = True

    if str(cur.get("translator_type") or "").strip().lower() != mode:
        form_pairs.append(("settings-translator-translator_type", mode))
        dirty = True

    desired_score = DEFAULT_TRANSLATOR_SCORE_LLM if mode in ("gemini", "openai_compatible") else DEFAULT_TRANSLATOR_SCORE_BASIC
    try:
        cur_score = int(cur.get("default_score") or 0)
    except (TypeError, ValueError):
        cur_score = 0
    if cur_score != desired_score:
        form_pairs.append(("settings-translator-default_score", str(desired_score)))
        dirty = True

    if mode == "gemini" and can_enable:
        desired_cj = get_gemini_rate_profile(
            b_creds.get("gemini_tier", DEFAULT_GEMINI_TIER),
            len(effective_keys),
        )["concurrent_jobs"]
    elif mode == "openai_compatible" and can_enable:
        desired_cj = 2
    else:
        desired_cj = 4
    try:
        cur_cj = int(gen.get("concurrent_jobs") or 0)
    except (TypeError, ValueError):
        cur_cj = 0
    if cur_cj != desired_cj:
        form_pairs.append(("settings-general-concurrent_jobs", str(desired_cj)))
        dirty = True

    if mode == "gemini":
        gem_model = b_creds.get("gemini_model") or DEFAULT_GEMINI_MODEL
        if str(cur.get("gemini_model") or "").strip() != gem_model:
            form_pairs.append(("settings-translator-gemini_model", gem_model))
            dirty = True
        try:
            cur_gb = int(cur.get("gemini_batch_size") or 0)
        except (TypeError, ValueError):
            cur_gb = 0
        if cur_gb != DEFAULT_GEMINI_BATCH_SIZE:
            form_pairs.append(("settings-translator-gemini_batch_size", str(DEFAULT_GEMINI_BATCH_SIZE)))
            dirty = True
        if b_creds.get("gemini_keys") and _as_str_list(cur.get("gemini_keys")) != b_creds["gemini_keys"]:
            for gkey in b_creds["gemini_keys"]:
                form_pairs.append(("settings-translator-gemini_keys", gkey))
            dirty = True

    elif mode == "openai_compatible":
        if b_creds.get("openai_base_url") and str(cur.get("openai_base_url") or "") != b_creds["openai_base_url"]:
            form_pairs.append(("settings-translator-openai_base_url", b_creds["openai_base_url"]))
            dirty = True
        if b_creds.get("openai_model") and str(cur.get("openai_model") or "") != b_creds["openai_model"]:
            form_pairs.append(("settings-translator-openai_model", b_creds["openai_model"]))
            dirty = True
        if b_creds.get("openai_api_key") and str(cur.get("openai_api_key") or "") != b_creds["openai_api_key"]:
            form_pairs.append(("settings-translator-openai_api_key", b_creds["openai_api_key"]))
            dirty = True
        try:
            cur_ob = int(cur.get("openai_batch_size") or 0)
        except (TypeError, ValueError):
            cur_ob = 0
        if cur_ob != 12:
            form_pairs.append(("settings-translator-openai_batch_size", "12"))
            dirty = True

    if dirty:
        changes.append(f"bazarr:translator_{mode}")
    return dirty


def _sync_bazarr_media_server(settings, bazarr_key, hdrs, form_pairs, changes, force_sync=False):
    """Aligns Bazarr's built-in Plex or Jellyfin integration with PodMedia's active media_server."""
    media_server = features.get_features().get("media_server", "jellyfin")
    gen = settings.get("general") or {}
    plex_cfg = settings.get("plex") or {}
    jf_cfg = settings.get("jellyfin") or {}

    if media_server == "plex":
        plex_prefs = _read_plex_prefs()
        # Respect user-configured Plex OAuth in Bazarr rather than overwriting auth_method/token with apikey mode.
        is_oauth = bool(gen.get("use_plex") and plex_cfg.get("auth_method") == "oauth" and plex_cfg.get("token"))
        if not is_oauth and not plex_prefs["token"]:
            if gen.get("use_jellyfin"):
                form_pairs.append(("settings-general-use_jellyfin", "false"))
                changes.append("bazarr:jellyfin_off")
                return True
            return False

        pushed_key = False
        if not is_oauth and (not plex_cfg.get("apikey") or not plex_cfg.get("apikey_encrypted") or force_sync):
            try:
                _http_json(
                    "http://127.0.0.1:6767/api/plex/apikey",
                    method="POST",
                    headers=hdrs,
                    payload={"apikey": plex_prefs["token"]},
                    timeout=6,
                )
                pushed_key = True
                if "bazarr:plex" not in changes:
                    changes.append("bazarr:plex")
            except Exception:
                if not plex_cfg.get("apikey"):
                    return False

        libs = _discover_plex_libraries(plex_prefs["token"])
        desired_hostname = _get_desired_bazarr_hostname(str(gen.get("hostname") or "").strip())
        in_sync = (
            bool(gen.get("use_plex")) is True
            and bool(gen.get("use_jellyfin")) is False
            and str(gen.get("hostname") or "").strip() == desired_hostname
            and str(plex_cfg.get("server_url") or "") == "http://media_center_plex:32400"
            and bool(plex_cfg.get("server_local")) is True
            and bool(plex_cfg.get("update_movie_library")) is True
            and bool(plex_cfg.get("update_series_library")) is True
            and bool(plex_cfg.get("set_movie_added")) is False
            and bool(plex_cfg.get("set_episode_added")) is False
        )

        opt_meta = []
        if not is_oauth:
            if (
                str(plex_cfg.get("auth_method") or "apikey") != "apikey"
                or str(plex_cfg.get("ip") or "") != "media_center_plex"
                or int(plex_cfg.get("port") or 0) != 32400
                or bool(plex_cfg.get("ssl")) is not False
                or bool(plex_cfg.get("disable_auto_migration")) is not True
            ):
                in_sync = False
            opt_meta = [
                ("server_name", plex_prefs["server_name"]),
                ("server_machine_id", plex_prefs["machine_id"]),
                ("username", plex_prefs["username"]),
                ("email", plex_prefs["email"]),
            ]
            for mk, mv in opt_meta:
                if mv and str(plex_cfg.get(mk) or "") != mv:
                    in_sync = False

        lib_pairs = []
        if libs["movie_names"] and libs["movie_ids"]:
            if (_as_str_list(plex_cfg.get("movie_library")) != libs["movie_names"]
                    or _as_str_list(plex_cfg.get("movie_library_ids")) != libs["movie_ids"]):
                in_sync = False
            lib_pairs.extend(("settings-plex-movie_library", v) for v in libs["movie_names"])
            lib_pairs.extend(("settings-plex-movie_library_ids", v) for v in libs["movie_ids"])
        if libs["series_names"] and libs["series_ids"]:
            if (_as_str_list(plex_cfg.get("series_library")) != libs["series_names"]
                    or _as_str_list(plex_cfg.get("series_library_ids")) != libs["series_ids"]):
                in_sync = False
            lib_pairs.extend(("settings-plex-series_library", v) for v in libs["series_names"])
            lib_pairs.extend(("settings-plex-series_library_ids", v) for v in libs["series_ids"])

        if in_sync:
            return False

        # Never send settings-plex-apikey or apikey_encrypted here: /api/plex/apikey stores it Fernet-encrypted.
        form_pairs.extend([
            ("settings-general-use_plex", "true"),
            ("settings-general-use_jellyfin", "false"),
            ("settings-general-hostname", desired_hostname),
            ("settings-plex-server_url", "http://media_center_plex:32400"),
            ("settings-plex-server_local", "true"),
            ("settings-plex-update_movie_library", "true"),
            ("settings-plex-update_series_library", "true"),
            ("settings-plex-set_movie_added", "false"),
            ("settings-plex-set_episode_added", "false"),
        ])
        if not is_oauth:
            form_pairs.extend([
                ("settings-plex-auth_method", "apikey"),
                ("settings-plex-ip", "media_center_plex"),
                ("settings-plex-port", "32400"),
                ("settings-plex-ssl", "false"),
                ("settings-plex-disable_auto_migration", "true"),
            ])
            for mk, mv in opt_meta:
                if mv:
                    form_pairs.append((f"settings-plex-{mk}", mv))
        form_pairs.extend(lib_pairs)
        if "bazarr:plex" not in changes:
            changes.append("bazarr:plex")
        return True

    if media_server == "jellyfin":
        jf_key = _read_jellyfin_creds().get("api_key", "")
        if not jf_key:
            if gen.get("use_plex"):
                form_pairs.append(("settings-general-use_plex", "false"))
                changes.append("bazarr:plex_off")
                return True
            return False

        libs = _discover_jellyfin_libraries(jf_key, bazarr_key=bazarr_key)
        in_sync = (
            bool(gen.get("use_jellyfin")) is True
            and bool(gen.get("use_plex")) is False
            and str(jf_cfg.get("url") or "").rstrip("/") == "http://media_center_jellyfin:8096"
            and str(jf_cfg.get("apikey") or "") == jf_key
            and bool(jf_cfg.get("update_movie_library")) is True
            and bool(jf_cfg.get("update_series_library")) is True
            and str(jf_cfg.get("refresh_method") or "") == "immediate"
        )

        lib_pairs = []
        if libs["movie_names"] and libs["movie_ids"]:
            if (_as_str_list(jf_cfg.get("movie_library")) != libs["movie_names"]
                    or _as_str_list(jf_cfg.get("movie_library_ids")) != libs["movie_ids"]):
                in_sync = False
            lib_pairs.extend(("settings-jellyfin-movie_library", v) for v in libs["movie_names"])
            lib_pairs.extend(("settings-jellyfin-movie_library_ids", v) for v in libs["movie_ids"])
        if libs["series_names"] and libs["series_ids"]:
            if (_as_str_list(jf_cfg.get("series_library")) != libs["series_names"]
                    or _as_str_list(jf_cfg.get("series_library_ids")) != libs["series_ids"]):
                in_sync = False
            lib_pairs.extend(("settings-jellyfin-series_library", v) for v in libs["series_names"])
            lib_pairs.extend(("settings-jellyfin-series_library_ids", v) for v in libs["series_ids"])

        if in_sync:
            return False

        form_pairs.extend([
            ("settings-general-use_jellyfin", "true"),
            ("settings-general-use_plex", "false"),
            ("settings-jellyfin-url", "http://media_center_jellyfin:8096"),
            ("settings-jellyfin-apikey", jf_key),
            ("settings-jellyfin-update_movie_library", "true"),
            ("settings-jellyfin-update_series_library", "true"),
            ("settings-jellyfin-refresh_method", "immediate"),
        ])
        form_pairs.extend(lib_pairs)
        changes.append("bazarr:jellyfin")
        return True

    return False


def _bootstrap_bazarr(wait_seconds=35, force_sync=False):
    """Idempotently wires Radarr, Sonarr, default subtitle language profile (tr/en),
    and verified free zero-login subtitle providers into Bazarr via Bazarr's REST API."""
    if wait_seconds > 0:
        _wait_for_http("http://127.0.0.1:6767/", max_wait=wait_seconds)
    cfg_yaml = os.path.join(PROJECT_ROOT, "services", "tools", "bazarr", "config", "config", "config.yaml")
    if wait_seconds > 0 and not os.path.exists(cfg_yaml):
        deadline = time.time() + min(wait_seconds, 15)
        while time.time() < deadline and not os.path.exists(cfg_yaml):
            time.sleep(1.5)
    if not os.path.exists(cfg_yaml):
        return {"online": False, "changes": []}

    rkey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml")) or ""
    skey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml")) or ""
    if not (rkey or skey):
        return {"online": False, "changes": []}

    bazarr_key = ""
    try:
        with open(cfg_yaml, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        m = re.search(r"apikey:\s*([a-fA-F0-9]{16,})", txt)
        if m:
            bazarr_key = m.group(1).strip()
    except Exception:
        return {"online": False, "changes": []}

    if not bazarr_key:
        return {"online": False, "changes": []}

    changes = []
    hdrs = {"X-API-KEY": bazarr_key, "Accept": "application/json"}
    try:
        settings = _http_json("http://127.0.0.1:6767/api/system/settings", headers=hdrs, timeout=6) or {}
        gen = settings.get("general") or {}
        rad_cfg = settings.get("radarr") or {}
        son_cfg = settings.get("sonarr") or {}
        need_update = False
        form_pairs = []

        if rkey and (not gen.get("use_radarr") or rad_cfg.get("apikey") != rkey):
            form_pairs.extend([
                ("settings-general-use_radarr", "true"),
                ("settings-radarr-ip", "media_center_radarr"),
                ("settings-radarr-port", "7878"),
                ("settings-radarr-apikey", rkey),
            ])
            need_update = True
            changes.append("bazarr:radarr")
        if skey and (not gen.get("use_sonarr") or son_cfg.get("apikey") != skey):
            form_pairs.extend([
                ("settings-general-use_sonarr", "true"),
                ("settings-sonarr-ip", "media_center_sonarr"),
                ("settings-sonarr-port", "8989"),
                ("settings-sonarr-apikey", skey),
            ])
            need_update = True
            changes.append("bazarr:sonarr")

        # 2. Ensure free zero-auth subtitle providers + optional OpenSubtitles.com / SubDL are enabled
        existing_providers = [str(p).strip() for p in (gen.get("enabled_providers") or []) if str(p).strip()]
        b_creds = _read_bazarr_creds()
        trans_cur = settings.get("translator") or {}
        eff_gem_keys = b_creds["gemini_keys"] or _as_str_list(trans_cur.get("gemini_keys"))
        eff_oai_url = b_creds["openai_base_url"] or str(trans_cur.get("openai_base_url") or "").strip()
        eff_oai_model = b_creds["openai_model"] or str(trans_cur.get("openai_model") or "").strip()
        llm_fallback_active = (
            (b_creds["translator_mode"] == "gemini" and bool(eff_gem_keys))
            or (b_creds["translator_mode"] == "openai_compatible" and bool(eff_oai_url and eff_oai_model))
        )

        desired_providers = list(existing_providers)
        if not desired_providers or force_sync:
            for prov in DEFAULT_FREE_BAZARR_PROVIDERS:
                if llm_fallback_active and prov == "subtitlecat":
                    continue
                if prov not in desired_providers:
                    desired_providers.append(prov)
        if llm_fallback_active and "subtitlecat" in desired_providers:
            desired_providers = [p for p in desired_providers if p != "subtitlecat"]
            if not desired_providers:
                desired_providers = [p for p in DEFAULT_FREE_BAZARR_PROVIDERS if p != "subtitlecat"]

        subf2m_ua = str((settings.get("subf2m") or {}).get("user_agent") or "").strip()
        if (not subf2m_ua) and ("subf2m" in desired_providers):
            desired_providers = [p for p in desired_providers if p != "subf2m"]

        if b_creds["opensubtitles_user"] and b_creds["opensubtitles_pass"]:
            if "opensubtitlescom" not in desired_providers:
                desired_providers.append("opensubtitlescom")
            os_cur = settings.get("opensubtitlescom") or {}
            if os_cur.get("username") != b_creds["opensubtitles_user"] or os_cur.get("password") != b_creds["opensubtitles_pass"]:
                form_pairs.extend([
                    ("settings-opensubtitlescom-username", b_creds["opensubtitles_user"]),
                    ("settings-opensubtitlescom-password", b_creds["opensubtitles_pass"]),
                ])
                need_update = True
                changes.append("bazarr:opensubtitlescom")

        if b_creds["subdl_api_key"]:
            if "subdl" not in desired_providers:
                desired_providers.append("subdl")
            subdl_cur = settings.get("subdl") or {}
            if subdl_cur.get("api_key") != b_creds["subdl_api_key"]:
                form_pairs.append(("settings-subdl-api_key", b_creds["subdl_api_key"]))
                need_update = True
                changes.append("bazarr:subdl")

        if desired_providers != existing_providers:
            for prov in desired_providers:
                form_pairs.append(("settings-general-enabled_providers", prov))
            need_update = True
            changes.append("bazarr:providers")

        # 3. Ensure allowed_hosts is populated (prevents DNS rebinding warning in Bazarr Status)
        existing_hosts = [str(h).strip().lower() for h in (gen.get("allowed_hosts") or []) if str(h).strip()]
        desired_hosts = _build_bazarr_allowed_hosts()
        if desired_hosts and (not existing_hosts or (force_sync and existing_hosts != desired_hosts)):
            for h in desired_hosts:
                form_pairs.append(("settings-general-allowed_hosts", h))
            need_update = True
            changes.append("bazarr:allowed_hosts")

        # 4. Auto-enable subtitle languages & create/sync default language profile
        try:
            profiles = _http_json("http://127.0.0.1:6767/api/system/languages/profiles", headers=hdrs, timeout=5) or []
            lang_codes = [
                c.strip().lower()
                for c in str(features.get_features().get("subtitle_languages", "tr,en")).split(",")
                if c.strip()
            ] or ["tr", "en"]
            expected_name = "PodMedia (" + "/".join(c.upper() for c in lang_codes) + ")"
            cur_langs = []
            if profiles and isinstance(profiles, list):
                cur_langs = [str(it.get("language", "")).lower() for it in (profiles[0].get("items") or [])]

            if not profiles or (force_sync and cur_langs != lang_codes):
                for code in lang_codes:
                    form_pairs.append(("languages-enabled", code))
                items = [
                    {
                        "id": idx + 1,
                        "language": code,
                        "audio_exclude": "False",
                        "hi": "False",
                        "forced": "False",
                        "audio_only_include": "False",
                    }
                    for idx, code in enumerate(lang_codes)
                ]
                profile_id = int(profiles[0].get("profileId", 1)) if profiles else 1
                updated_profiles = list(profiles) if profiles else []
                new_prof = {
                    "profileId": profile_id,
                    "name": expected_name,
                    "cutoff": 1,
                    "items": items,
                    "mustContain": [],
                    "mustNotContain": [],
                    "originalFormat": False,
                    "profileType": "basic",
                }
                if updated_profiles:
                    updated_profiles[0] = {**updated_profiles[0], **new_prof}
                else:
                    updated_profiles = [new_prof]
                form_pairs.extend([
                    ("languages-profiles", json.dumps(updated_profiles)),
                    ("settings-general-serie_default_enabled", "true"),
                    ("settings-general-movie_default_enabled", "true"),
                    ("settings-general-serie_default_profile", str(profile_id)),
                    ("settings-general-movie_default_profile", str(profile_id)),
                ])
                need_update = True
                changes.append("bazarr:lang_profile")
        except Exception:
            pass

        if _sync_bazarr_quality_and_subsync(settings, form_pairs, changes):
            need_update = True

        if _sync_bazarr_translator(settings, b_creds, form_pairs, changes):
            need_update = True

        if _sync_bazarr_media_server(settings, bazarr_key, hdrs, form_pairs, changes, force_sync=force_sync):
            need_update = True

        try:
            import bazarr_archive
            if not bazarr_archive._scan_lock.locked():
                mount_state = bazarr_archive.get_bazarr_mount_state()
                rad_excl = [str(t).strip() for t in (rad_cfg.get("excluded_tags") or []) if str(t).strip()]
                son_excl = [str(t).strip() for t in (son_cfg.get("excluded_tags") or []) if str(t).strip()]
                if mount_state == "stub":
                    rad_next = bazarr_archive._compute_excluded_tags(rad_excl, exclude=True)
                    son_next = bazarr_archive._compute_excluded_tags(son_excl, exclude=True)
                    if rad_next != rad_excl or son_next != son_excl:
                        for tag_val in (rad_next or [""]):
                            form_pairs.append(("settings-radarr-excluded_tags", tag_val))
                        for tag_val in (son_next or [""]):
                            form_pairs.append(("settings-sonarr-excluded_tags", tag_val))
                        need_update = True
                        changes.append("bazarr:archive_stub_exclude")
                    threading.Thread(target=bazarr_archive.sync_archive_tags_in_arr, daemon=True).start()
                elif mount_state == "external" and bazarr_archive.is_bazarr_mount_healthy_external():
                    rad_next = bazarr_archive._compute_excluded_tags(rad_excl, exclude=False)
                    son_next = bazarr_archive._compute_excluded_tags(son_excl, exclude=False)
                    if rad_next != rad_excl or son_next != son_excl:
                        for tag_val in (rad_next or [""]):
                            form_pairs.append(("settings-radarr-excluded_tags", tag_val))
                        for tag_val in (son_next or [""]):
                            form_pairs.append(("settings-sonarr-excluded_tags", tag_val))
                        need_update = True
                        changes.append("bazarr:archive_ext_include")
        except Exception:
            pass

        if need_update:
            encoded = urllib.parse.urlencode(form_pairs).encode("utf-8")
            post_req = urllib.request.Request(
                "http://127.0.0.1:6767/api/system/settings",
                data=encoded,
                headers={"X-API-KEY": bazarr_key, "Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            urllib.request.urlopen(post_req, timeout=8).close()
            if any(c in changes for c in ("bazarr:opensubtitlescom", "bazarr:subdl", "bazarr:providers")):
                try:
                    rreq = urllib.request.Request(
                        "http://127.0.0.1:6767/api/providers?action=reset",
                        data=b"",
                        headers={"X-API-KEY": bazarr_key},
                        method="POST",
                    )
                    urllib.request.urlopen(rreq, timeout=5).close()
                except Exception:
                    pass
            for task_id in ("update_movies", "update_series", "check_health"):
                try:
                    treq = urllib.request.Request(
                        f"http://127.0.0.1:6767/api/system/tasks?taskid={task_id}",
                        data=b"",
                        headers={"X-API-KEY": bazarr_key},
                        method="POST",
                    )
                    urllib.request.urlopen(treq, timeout=5).close()
                except Exception:
                    pass

        try:
            cur_host = _get_desired_bazarr_hostname(str(gen.get("hostname") or "").strip()) if features.get_features().get("media_server") == "plex" else str(gen.get("hostname") or "").strip()
            if _ensure_bazarr_plex_webhook(
                bazarr_key,
                hdrs,
                current_hostname=cur_host,
                base_url=str(gen.get("base_url") or ""),
                instance_name=str(gen.get("instance_name") or "Bazarr"),
            ):
                changes.append("bazarr:plex_webhook")
        except Exception:
            pass

        if changes:
            print(f"🧩 [Bootstrapper] Auto-wired Bazarr: {', '.join(changes)}")
        return {"online": True, "changes": changes}
    except Exception as e:
        print(f"⚠️ [Bootstrapper] Bazarr auto-config skipped: {e}")
        return {"online": False, "changes": []}


def initialize_workspace(project_root=None):
    """Idempotently creates required directories, copies missing *.example templates, and rotates default API keys.
    Safe to run at every startup or standalone launch; never overwrites user-customized files."""
    root = os.path.abspath(project_root or PROJECT_ROOT)
    dirs = [
        "scripts",
        "run",
        os.path.join("media", "movies"),
        os.path.join("media", "series"),
        os.path.join("media", "music"),
        os.path.join("media_external_stub", "movies"),
        os.path.join("media_external_stub", "series"),
        os.path.join("downloads", "movies"),
        os.path.join("downloads", "series"),
        os.path.join("downloads", "music", "incomplete"),
        os.path.join("downloads", "music", "complete"),
        os.path.join("services", "jellyfin", "config"),
        os.path.join("services", "plex", "config"),
        os.path.join("services", "tools", "bazarr", "config"),
        os.path.join("services", "tools", "jellyseerr", "config"),
        os.path.join("services", "tools", "vpn", "config"),
        os.path.join("services", "tools", "slskd", "config"),
        os.path.join("services", "tools", "qbittorrent", "config", "qBittorrent"),
        os.path.join("services", "tools", "sonarr", "config"),
        os.path.join("services", "tools", "radarr", "config"),
        os.path.join("services", "tools", "prowlarr", "config"),
        os.path.join("services", "tools", "aurral", "config"),
        os.path.join("services", "tools", "plextraktsync", "config"),
    ]
    for rel in dirs:
        try:
            os.makedirs(os.path.join(root, rel), exist_ok=True)
        except Exception:
            pass

    templates = [
        ("config.properties.example", "config.properties"),
        (os.path.join("services", "plex", ".env.example"), os.path.join("services", "plex", ".env")),
        (os.path.join("services", "jellyfin", ".env.example"), os.path.join("services", "jellyfin", ".env")),
        (os.path.join("services", "tools", "vpn", ".env.example"), os.path.join("services", "tools", "vpn", ".env")),
        (os.path.join("services", "tools", "slskd", "slskd.yml.example"), os.path.join("services", "tools", "slskd", "config", "slskd.yml")),
        (os.path.join("services", "tools", "qbittorrent", "qBittorrent.conf.example"), os.path.join("services", "tools", "qbittorrent", "config", "qBittorrent", "qBittorrent.conf")),
        (os.path.join("services", "tools", "sonarr", "config.xml.example"), os.path.join("services", "tools", "sonarr", "config", "config.xml")),
        (os.path.join("services", "tools", "radarr", "config.xml.example"), os.path.join("services", "tools", "radarr", "config", "config.xml")),
        (os.path.join("services", "tools", "prowlarr", "config.xml.example"), os.path.join("services", "tools", "prowlarr", "config", "config.xml")),
        (os.path.join("services", "tools", "plextraktsync", "config.yml.example"), os.path.join("services", "tools", "plextraktsync", "config", "config.yml")),
    ]
    copied = []
    for src_rel, dst_rel in templates:
        src = os.path.join(root, src_rel)
        dst = os.path.join(root, dst_rel)
        if not os.path.exists(dst) and os.path.exists(src):
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
                copied.append(dst_rel.replace("\\", "/"))
            except Exception:
                pass

    orig_root = PROJECT_ROOT
    keys_gen = []
    try:
        if root != orig_root:
            globals()["PROJECT_ROOT"] = root
        keys_gen = ensure_random_api_keys()
    finally:
        globals()["PROJECT_ROOT"] = orig_root
    return {"copied": copied, "keys_generated": keys_gen}


def _write_key_value_env(path, updates):
    """Safely updates or appends KEY=VAL lines in an .env file without removing comments or unrelated keys."""
    if not updates:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except Exception:
            lines = []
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


def apply_onboarding_config(payload):
    """Single source of truth for Web Onboarding Wizard and Headless CLI setup.
    Applies media server, modules, storage paths, timezone, Plex Claim, VPN, Bazarr, and Slskd settings."""
    payload = dict(payload or {})
    initialize_workspace(PROJECT_ROOT)

    feat_updates = {"onboarding_completed": True}
    for fk in (
        "media_server", "enable_downloads", "enable_music", "enable_bazarr",
        "enable_vpn", "enable_jellyseerr", "idle_exit", "subtitle_languages",
        "tailscale_enabled", "runtime",
    ):
        if fk in payload and payload[fk] is not None:
            feat_updates[fk] = payload[fk]
    updated = features.save_features(feat_updates)

    # Update [paths], [automation], and optional [bazarr] keys in config.properties
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8")
    for sec in ("paths", "automation", "bazarr"):
        if not cfg.has_section(sec):
            cfg.add_section(sec)

    media_dir_val = str(payload.get("media_dir", "") or "").strip()
    downloads_dir_val = str(payload.get("downloads_dir", "") or "").strip()
    if media_dir_val:
        cfg.set("paths", "media_dir", media_dir_val)
    if downloads_dir_val:
        cfg.set("paths", "downloads_dir", downloads_dir_val)

    disk_policy = str(payload.get("disk_wake_policy", "") or "").strip().lower()
    if disk_policy in ("media_only", "always", "manual"):
        cfg.set("automation", "disk_wake_policy", disk_policy)

    lb_tok = str(payload.get("listenbrainz_token", "") or "").strip()
    if lb_tok:
        cfg.set("automation", "listenbrainz_token", lb_tok)

    if updated.get("enable_bazarr"):
        os_user = str(payload.get("bazarr_opensubtitles_user", "") or "").strip()
        os_pass = str(payload.get("bazarr_opensubtitles_pass", "") or "").strip()
        subdl_k = str(payload.get("bazarr_subdl_key", "") or "").strip()
        if os_user:
            cfg.set("bazarr", "opensubtitles_user", os_user)
        if os_pass:
            cfg.set("bazarr", "opensubtitles_pass", os_pass)
        if subdl_k:
            cfg.set("bazarr", "subdl_api_key", subdl_k)
        if "bazarr_translator_mode" in payload and payload["bazarr_translator_mode"] is not None:
            cfg.set("bazarr", "translator_mode", _normalize_bazarr_translator_mode(payload["bazarr_translator_mode"]))
        if "bazarr_translator_source_lang" in payload and payload["bazarr_translator_source_lang"] is not None:
            cfg.set("bazarr", "translator_source_lang", _normalize_iso_lang2(payload["bazarr_translator_source_lang"], default="en"))
        if payload.get("bazarr_gemini_api_key"):
            cfg.set("bazarr", "gemini_api_key", str(payload["bazarr_gemini_api_key"]).strip())
        if payload.get("bazarr_gemini_model"):
            cfg.set("bazarr", "gemini_model", _normalize_gemini_model(payload["bazarr_gemini_model"]))
        if "bazarr_openai_base_url" in payload and payload["bazarr_openai_base_url"] is not None:
            cfg.set("bazarr", "openai_base_url", str(payload["bazarr_openai_base_url"]).strip())
        if "bazarr_openai_model" in payload and payload["bazarr_openai_model"] is not None:
            cfg.set("bazarr", "openai_model", str(payload["bazarr_openai_model"]).strip())
        if payload.get("bazarr_openai_api_key"):
            cfg.set("bazarr", "openai_api_key", str(payload["bazarr_openai_api_key"]).strip())

    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        cfg.write(f)

    # Ensure custom media/download subfolders exist if configured
    try:
        eff_media = media_dir_val or cfg.get("paths", "media_dir", fallback="./media")
        eff_dl = downloads_dir_val or cfg.get("paths", "downloads_dir", fallback="./downloads")
        abs_media = os.path.abspath(os.path.join(PROJECT_ROOT, eff_media)) if not os.path.isabs(eff_media) else eff_media
        abs_dl = os.path.abspath(os.path.join(PROJECT_ROOT, eff_dl)) if not os.path.isabs(eff_dl) else eff_dl
        for sub in ("movies", "series", "music"):
            os.makedirs(os.path.join(abs_media, sub), exist_ok=True)
        for sub in ("movies", "series", os.path.join("music", "incomplete"), os.path.join("music", "complete")):
            os.makedirs(os.path.join(abs_dl, sub), exist_ok=True)
    except Exception:
        pass

    # Timezone & Plex Claim in compose .env files
    tz = str(payload.get("timezone", "") or "").strip().replace("\r", "").replace("\n", "")
    plex_env_path = os.path.join(PROJECT_ROOT, "services", "plex", ".env")
    jf_env_path = os.path.join(PROJECT_ROOT, "services", "jellyfin", ".env")
    vpn_env_path = os.path.join(PROJECT_ROOT, "services", "tools", "vpn", ".env")

    if tz:
        for ep in (plex_env_path, jf_env_path, vpn_env_path):
            _write_key_value_env(ep, {"TZ": tz})

    if updated.get("media_server") == "jellyfin":
        jf_updates = {}
        jf_user = str(payload.get("jellyfin_username", "") or "").strip()
        jf_pass = str(payload.get("jellyfin_password", "") or "").strip()
        if jf_user:
            jf_updates["username"] = jf_user
        elif not cfg.get("jellyfin", "username", fallback="").strip():
            jf_updates["username"] = "admin"
        if jf_pass:
            jf_updates["password"] = jf_pass
        elif not cfg.get("jellyfin", "password", fallback="").strip():
            jf_updates["password"] = "podmedia"
        for jk in ("ui_culture", "country"):
            if payload.get(f"jellyfin_{jk}"):
                jf_updates[jk] = str(payload[f"jellyfin_{jk}"]).strip()
        if jf_updates:
            _save_jellyfin_config(jf_updates)
    elif updated.get("media_server") == "plex":
        claim = str(payload.get("plex_claim", "") or "").strip().replace("\r", "").replace("\n", "")
        if claim.startswith("claim-"):
            _write_key_value_env(plex_env_path, {"PLEX_CLAIM": claim})

    # Optional Gluetun VPN credentials
    if updated.get("enable_vpn"):
        vpn_map = {
            "VPN_SERVICE_PROVIDER": str(payload.get("vpn_provider", "") or "").strip().lower(),
            "VPN_TYPE": str(payload.get("vpn_type", "") or "").strip().lower(),
            "WIREGUARD_PRIVATE_KEY": str(payload.get("wg_private_key", "") or "").strip(),
            "WIREGUARD_ADDRESSES": str(payload.get("wg_addresses", "") or "").strip(),
            "SERVER_COUNTRIES": str(payload.get("vpn_countries", "") or "").strip(),
            "OPENVPN_USER": str(payload.get("openvpn_user", "") or "").strip(),
            "OPENVPN_PASSWORD": str(payload.get("openvpn_password", "") or "").strip(),
        }
        vpn_updates = {k: v for k, v in vpn_map.items() if v}
        if vpn_updates:
            _write_key_value_env(vpn_env_path, vpn_updates)

    # Optional Slskd (Soulseek) credentials
    if updated.get("enable_music"):
        slsk_user = str(payload.get("slskd_username", "") or "").strip().replace('"', "").replace("\r", "").replace("\n", "")
        slsk_pass = str(payload.get("slskd_password", "") or "").strip().replace('"', "").replace("\r", "").replace("\n", "")
        slskd_yml = os.path.join(PROJECT_ROOT, "services", "tools", "slskd", "config", "slskd.yml")
        if (slsk_user or slsk_pass) and os.path.exists(slskd_yml):
            try:
                with open(slskd_yml, "r", encoding="utf-8") as f:
                    yml_txt = f.read()
                if slsk_user:
                    yml_txt = re.sub(r'(^\s*username:\s*)[^\r\n]+', rf'\g<1>"{slsk_user}"', yml_txt, count=1, flags=re.MULTILINE)
                if slsk_pass:
                    yml_txt = re.sub(r'(^\s*password:\s*)[^\r\n]+', rf'\g<1>"{slsk_pass}"', yml_txt, count=1, flags=re.MULTILINE)
                with open(slskd_yml, "w", encoding="utf-8") as f:
                    f.write(yml_txt)
            except Exception:
                pass

    # Optional external archive disk registration
    ext_letter = str(payload.get("external_disk_letter", "") or "").strip()
    disk_res = None
    if ext_letter:
        try:
            from disk_manager import DiskManager
            dm = DiskManager(PROJECT_ROOT)
            disk_res = dm.set_target_disk(ext_letter)
        except Exception as de:
            disk_res = {"status": "error", "message": str(de)}

    ensure_random_api_keys()
    net_res = {}
    try:
        import network_watchdog
        net_res = network_watchdog.sync_network_configuration()
    except Exception:
        pass

    return {"status": "ok", "features": updated, "network": net_res, "disk": disk_res}


def run_doctor():
    """Returns non-secret environment, container runtime, disk, network, port, and readiness diagnostics."""
    import container_runtime
    import network_watchdog
    from disk_manager import DiskManager

    rt = container_runtime.get_runtime_info(force=True)
    rt["machine_running"] = container_runtime.is_machine_running()
    feats = features.get_features()
    net = network_watchdog.get_network_summary()

    try:
        usage = shutil.disk_usage(PROJECT_ROOT)
        free_gb = round(usage.free / (1024 ** 3), 1)
    except Exception:
        free_gb = 0.0

    dm = DiskManager(PROJECT_ROOT)
    try:
        drives = dm.list_available_drives()
        active_disk = dm.get_active_disk()
    except Exception:
        drives = []
        active_disk = None

    try:
        running_names = container_runtime.list_running_containers("media_center_")
    except Exception:
        running_names = []

    server_port = 3000
    if os.path.exists(CONFIG_FILE):
        try:
            cp = configparser.ConfigParser()
            cp.read(CONFIG_FILE, encoding="utf-8")
            server_port = cp.getint("server", "port", fallback=3000)
        except Exception:
            pass

    player_port = int((feats.get("player") or {}).get("port") or 8096)
    port_checks = {}
    for p in sorted({server_port, player_port, 6767}):
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=0.25):
                port_checks[str(p)] = True
        except Exception:
            port_checks[str(p)] = False

    win_portproxy_missing = []
    if os.name == "nt" and rt.get("is_podman"):
        try:
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW}
            pp = subprocess.run(["netsh", "interface", "portproxy", "show", "v4tov4"], capture_output=True, text=True, timeout=4, **kw)
            out = pp.stdout or ""
            for check_p in (32400, 8096, 6767, 5055):
                if f" {check_p} " not in out and f"\t{check_p}" not in out and not re.search(rf"\b{check_p}\b", out):
                    win_portproxy_missing.append(check_p)
        except Exception:
            pass

    return {
        "os": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "python_version": platform.python_version(),
        "workspace_ready": (
            os.path.exists(CONFIG_FILE)
            and os.path.exists(
                os.path.join(
                    PROJECT_ROOT,
                    "services",
                    "jellyfin",
                    container_runtime.resolve_compose_file(os.path.join(PROJECT_ROOT, "services", "jellyfin")),
                )
            )
            and os.path.exists(
                os.path.join(
                    PROJECT_ROOT,
                    "services",
                    "plex",
                    container_runtime.resolve_compose_file(os.path.join(PROJECT_ROOT, "services", "plex")),
                )
            )
        ),
        "runtime": rt,
        "features": feats,
        "network": net,
        "disk": {
            "free_gb": free_gb,
            "active_external_disk": active_disk,
            "available_drives_count": len(drives),
        },
        "containers_running": sorted(running_names),
        "ports_open": port_checks,
        "windows_portproxy_missing": win_portproxy_missing,
    }


def run_auto_bootstrap(async_mode=False, targets=None, wait_seconds=None):
    """Runs idempotent zero-touch auto-provisioning across Jellyfin, Jellyseerr, Radarr, Sonarr, Prowlarr, and Bazarr."""
    def _exec():
        if not _bootstrap_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            feats = features.get_features()
            tgt = set(targets) if targets else None
            default_wait = wait_seconds if wait_seconds is not None else (35 if async_mode else 5)
            report = {"keys_generated": ensure_random_api_keys(), "services": {}}

            if feats.get("media_server") == "jellyfin" and (tgt is None or "jellyfin" in tgt):
                jf_wait = wait_seconds if wait_seconds is not None else (45 if async_mode else 10)
                report["services"]["jellyfin"] = _bootstrap_jellyfin(wait_seconds=jf_wait)

            if feats.get("enable_downloads"):
                if tgt is None or "radarr" in tgt:
                    report["services"]["radarr"] = _bootstrap_arr_instance(
                        "radarr", 7878,
                        os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"),
                        ["/movies"], "radarr", "movieCategory",
                        wait_seconds=default_wait,
                    )
                if tgt is None or "sonarr" in tgt:
                    report["services"]["sonarr"] = _bootstrap_arr_instance(
                        "sonarr", 8989,
                        os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"),
                        ["/tv"], "tv-sonarr", "tvCategory",
                        wait_seconds=default_wait,
                    )
                if tgt is None or "prowlarr" in tgt:
                    report["services"]["prowlarr"] = _bootstrap_prowlarr(wait_seconds=default_wait)
                if feats.get("enable_bazarr") and (tgt is None or "bazarr" in tgt):
                    report["services"]["bazarr"] = _bootstrap_bazarr(wait_seconds=default_wait)
                if feats.get("enable_jellyseerr") and (tgt is None or "jellyseerr" in tgt):
                    report["services"]["jellyseerr"] = _bootstrap_jellyseerr(wait_seconds=default_wait)

            any_changes = [f"{k}:{v['changes']}" for k, v in report["services"].items() if v.get("changes")]
            if any_changes:
                print(f"🧩 [Bootstrapper] Auto-provisioned services: {', '.join(any_changes)}")
            report["status"] = "ok"
            return report
        finally:
            _bootstrap_lock.release()

    if async_mode:
        def _delayed():
            time.sleep(3)
            _exec()
        threading.Thread(target=_delayed, daemon=True).start()
        return {"status": "scheduled"}
    return _exec()
