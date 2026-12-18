import os
import re
import json
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from .base import MediaServerProvider

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLEX_PREFS_PATH = os.path.join(
    PROJECT_ROOT, "services", "plex", "config",
    "Library", "Application Support", "Plex Media Server", "Preferences.xml"
)
PLEX_ENV_PATH = os.path.join(PROJECT_ROOT, "services", "plex", ".env")


class PlexProvider(MediaServerProvider):
    name = "plex"
    display_name = "Plex"
    port = 32400
    container_name = "media_center_plex"
    service_dir_name = "plex"
    compose_service_name = "plex"

    def get_token(self):
        if os.path.exists(PLEX_PREFS_PATH):
            try:
                return ET.parse(PLEX_PREFS_PATH).getroot().attrib.get("PlexOnlineToken", "")
            except Exception:
                pass
        return ""

    def _headers(self, accept_json=False):
        h = {}
        tok = self.get_token()
        if tok:
            h["X-Plex-Token"] = tok
        if accept_json:
            h["Accept"] = "application/json"
        return h

    def is_configured(self):
        return bool(self.get_token())

    def is_online(self):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/identity", headers=self._headers())
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                return resp.status == 200
        except Exception:
            return False

    def get_integration_info(self, running=False):
        info = {"provider": "plex", "connected": False, "username": "", "server_name": "", "online": bool(running)}
        if os.path.exists(PLEX_PREFS_PATH):
            try:
                attrs = ET.parse(PLEX_PREFS_PATH).getroot().attrib
                tok = attrs.get("PlexOnlineToken", "")
                info["username"] = attrs.get("PlexOnlineUsername", "")
                info["server_name"] = attrs.get("FriendlyName", "")
                info["connected"] = bool(tok or info["username"])
            except Exception:
                pass
        return info

    def get_player_url(self, host="localhost"):
        return f"http://{host}:{self.port}/web"

    def _get_section_id(self, category):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/library/sections", headers=self._headers())
            with urllib.request.urlopen(req, timeout=3) as resp:
                root = ET.fromstring(resp.read())
                for directory in root.findall("Directory"):
                    sec_id = directory.attrib.get("key")
                    sec_type = directory.attrib.get("type")
                    if category == "movies" and sec_type == "movie":
                        return sec_id
                    if category == "series" and sec_type in ("show", "series"):
                        return sec_id
                    if category == "music" and sec_type in ("artist", "music"):
                        return sec_id
        except Exception:
            pass
        return None

    def refresh_library(self, category=None):
        sec_id = self._get_section_id(category) if category else None
        url = (
            f"http://127.0.0.1:{self.port}/library/sections/{sec_id}/refresh"
            if sec_id else f"http://127.0.0.1:{self.port}/library/sections/all/refresh"
        )
        try:
            req = urllib.request.Request(url, headers=self._headers())
            urllib.request.urlopen(req, timeout=4).close()
            return True
        except Exception:
            return False

    def empty_trash(self, category=None):
        sec_id = self._get_section_id(category) if category else None
        url = (
            f"http://127.0.0.1:{self.port}/library/sections/{sec_id}/emptyTrash"
            if sec_id else f"http://127.0.0.1:{self.port}/library/sections/all/emptyTrash"
        )
        try:
            req = urllib.request.Request(url, headers=self._headers(), method="PUT")
            urllib.request.urlopen(req, timeout=5).close()
            return True
        except Exception:
            return False

    def get_active_session_ids(self):
        active = set()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/status/sessions", headers=self._headers(accept_json=True))
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                for m in data.get("MediaContainer", {}).get("Metadata", []) or []:
                    for k in ("ratingKey", "parentRatingKey", "grandparentRatingKey"):
                        if m.get(k):
                            active.add(str(m[k]))
        except Exception:
            pass
        return active

    def get_watched_movies(self):
        out = []
        sec_id = self._get_section_id("movies")
        if not sec_id:
            return out
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/library/sections/{sec_id}/all?includeGuids=1",
                headers=self._headers(accept_json=True),
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                items = json.loads(resp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []
            for item in items:
                tmdb_id = None
                imdb_id = None
                for g in item.get("Guid") or []:
                    gid = g.get("id", "")
                    if gid.startswith("tmdb://"):
                        try:
                            tmdb_id = int(gid.replace("tmdb://", ""))
                        except Exception:
                            pass
                    elif gid.startswith("imdb://"):
                        imdb_id = gid.replace("imdb://", "")
                out.append({
                    "item_id": str(item.get("ratingKey", "")),
                    "title": item.get("title", ""),
                    "year": item.get("year"),
                    "tmdb_id": tmdb_id,
                    "imdb_id": imdb_id,
                    "external_guid": str(item.get("guid") or "").rsplit("/", 1)[-1],
                    "view_count": int(item.get("viewCount") or 0),
                    "last_viewed_ts": int(item.get("lastViewedAt") or 0),
                    "last_rated_ts": int(item.get("lastRatedAt") or 0),
                    "rating": item.get("userRating"),
                    "added_at": int(item.get("addedAt") or 0),
                })
        except Exception:
            pass
        return out

    def configure_network(self, advertise_url, hostname=None):
        if not advertise_url or not os.path.exists(PLEX_PREFS_PATH):
            return False
        tok = self.get_token()
        if tok:
            try:
                params = {"customConnections": advertise_url}
                if hostname:
                    params["FriendlyName"] = hostname
                qs = urllib.parse.urlencode(params)
                req = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/:/prefs?{qs}",
                    headers={"X-Plex-Token": tok},
                    method="PUT",
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    if resp.status in (200, 204):
                        return True
            except Exception:
                pass
        try:
            with open(PLEX_PREFS_PATH, "r", encoding="utf-8") as f:
                xml_text = f.read()
            if 'customConnections="' in xml_text:
                new_text = re.sub(r'customConnections="[^"]*"', f'customConnections="{advertise_url}"', xml_text, count=1)
            else:
                new_text = re.sub(r'(\s*/?>)\s*$', f' customConnections="{advertise_url}"\\1', xml_text, count=1)
            if new_text != xml_text:
                with open(PLEX_PREFS_PATH, "w", encoding="utf-8") as f:
                    f.write(new_text)
                return True
        except Exception:
            pass
        return False
