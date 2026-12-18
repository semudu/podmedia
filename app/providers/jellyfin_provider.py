import os
import json
import configparser
import urllib.request
import urllib.parse
from datetime import datetime
from .base import MediaServerProvider

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")
JELLYFIN_CONFIG_DIR = os.path.join(PROJECT_ROOT, "services", "jellyfin", "config")
JELLYFIN_ENV_PATH = os.path.join(PROJECT_ROOT, "services", "jellyfin", ".env")


def _iso_to_ts(val):
    if not val:
        return 0
    try:
        return int(datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


class JellyfinProvider(MediaServerProvider):
    name = "jellyfin"
    display_name = "Jellyfin"
    port = 8096
    container_name = "media_center_jellyfin"
    service_dir_name = "jellyfin"
    compose_service_name = "jellyfin"

    def get_api_key(self):
        cfg = configparser.ConfigParser()
        if os.path.exists(CONFIG_FILE):
            try:
                cfg.read(CONFIG_FILE, encoding="utf-8")
                return cfg.get("jellyfin", "api_key", fallback="").strip()
            except Exception:
                pass
        return ""

    def _headers(self):
        h = {"Accept": "application/json", "Content-Type": "application/json"}
        key = self.get_api_key()
        if key:
            h["X-Emby-Token"] = key
        return h

    def is_configured(self):
        for rel in ("system.xml", os.path.join("config", "system.xml")):
            sys_xml = os.path.join(JELLYFIN_CONFIG_DIR, rel)
            if os.path.exists(sys_xml):
                try:
                    with open(sys_xml, "r", encoding="utf-8", errors="ignore") as f:
                        txt = f.read()
                    if "<IsStartupWizardCompleted>true</IsStartupWizardCompleted>" in txt:
                        return True
                except Exception:
                    pass
        return bool(self.get_api_key())

    def is_online(self):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/System/Info/Public", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                return resp.status == 200
        except Exception:
            return False

    def get_integration_info(self, running=False):
        info = {
            "provider": "jellyfin",
            "connected": self.is_configured(),
            "username": "",
            "server_name": "PodMedia Jellyfin",
            "online": bool(running),
            "version": "",
        }
        if running:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{self.port}/System/Info/Public", headers={"Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=2.5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    info["server_name"] = data.get("ServerName") or info["server_name"]
                    info["version"] = data.get("Version", "")
                    if data.get("StartupWizardCompleted"):
                        info["connected"] = True
            except Exception:
                pass
        return info

    def get_player_url(self, host="localhost"):
        return f"http://{host}:{self.port}"

    def refresh_library(self, category=None):
        if not self.get_api_key():
            return False
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/Library/Refresh",
                headers=self._headers(),
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5).close()
            return True
        except Exception:
            return False

    def empty_trash(self, category=None):
        # Jellyfin automatically removes missing items during Library/Refresh
        return self.refresh_library(category)

    def get_active_session_ids(self):
        active = set()
        if not self.get_api_key():
            return active
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/Sessions", headers=self._headers())
            with urllib.request.urlopen(req, timeout=4) as resp:
                sessions = json.loads(resp.read().decode("utf-8")) or []
            for s in sessions:
                np = s.get("NowPlayingItem") or {}
                for k in ("Id", "SeriesId", "SeasonId"):
                    if np.get(k):
                        active.add(str(np[k]))
        except Exception:
            pass
        return active

    def _get_primary_user_id(self):
        if not self.get_api_key():
            return None
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/Users", headers=self._headers())
            with urllib.request.urlopen(req, timeout=4) as resp:
                users = json.loads(resp.read().decode("utf-8")) or []
            for u in users:
                if (u.get("Policy") or {}).get("IsAdministrator"):
                    return u.get("Id")
            if users:
                return users[0].get("Id")
        except Exception:
            pass
        return None

    def get_watched_movies(self):
        out = []
        uid = self._get_primary_user_id()
        if not uid:
            return out
        try:
            url = (
                f"http://127.0.0.1:{self.port}/Users/{uid}/Items"
                "?IncludeItemTypes=Movie&Recursive=true&Fields=ProviderIds,DateCreated,UserData"
            )
            req = urllib.request.Request(url, headers=self._headers())
            with urllib.request.urlopen(req, timeout=8) as resp:
                items = (json.loads(resp.read().decode("utf-8")) or {}).get("Items") or []
            for item in items:
                ud = item.get("UserData") or {}
                pids = item.get("ProviderIds") or {}
                tmdb_id = None
                if pids.get("Tmdb"):
                    try:
                        tmdb_id = int(pids["Tmdb"])
                    except Exception:
                        pass
                imdb_id = pids.get("Imdb") or None
                played = bool(ud.get("Played")) or int(ud.get("PlayCount") or 0) > 0
                is_fav = bool(ud.get("IsFavorite"))
                out.append({
                    "item_id": str(item.get("Id", "")),
                    "title": item.get("Name", ""),
                    "year": item.get("ProductionYear"),
                    "tmdb_id": tmdb_id,
                    "imdb_id": imdb_id,
                    "external_guid": "",
                    "view_count": int(ud.get("PlayCount") or (1 if played else 0)),
                    "last_viewed_ts": _iso_to_ts(ud.get("LastPlayedDate")),
                    "last_rated_ts": _iso_to_ts(ud.get("LastPlayedDate")) if is_fav else 0,
                    "rating": 10.0 if is_fav else None,
                    "added_at": _iso_to_ts(item.get("DateCreated")),
                })
        except Exception:
            pass
        return out

    def configure_network(self, advertise_url, hostname=None):
        """Updates services/jellyfin/.env with JELLYFIN_PublishedServerUrl."""
        if not advertise_url:
            return False
        primary_url = str(advertise_url).split(",")[0].strip()
        try:
            os.makedirs(os.path.dirname(JELLYFIN_ENV_PATH), exist_ok=True)
            lines = []
            if os.path.exists(JELLYFIN_ENV_PATH):
                with open(JELLYFIN_ENV_PATH, "r", encoding="utf-8") as f:
                    lines = f.read().splitlines()
            updates = {"JELLYFIN_PublishedServerUrl": primary_url}
            if hostname:
                updates["JELLYFIN_HOSTNAME"] = hostname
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
            with open(JELLYFIN_ENV_PATH, "w", encoding="utf-8") as f:
                f.write("\n".join(new_lines) + "\n")
            return True
        except Exception:
            return False
