import sys
import os
import json
import time
import locale
import urllib.request
import urllib.parse
import webbrowser
import threading
try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None
    ImageDraw = None

try:
    import pystray
except ImportError:
    pystray = None

import autostart
import features
import podman_manager


def _detect_tray_lang():
    """Detects OS UI language ('tr' or 'en') cleanly without deprecated locale warnings."""
    try:
        if os.name == "nt":
            import ctypes
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            # Turkish primary language ID = 0x1F (31)
            if (lang_id & 0x3FF) == 0x1F:
                return "tr"
    except Exception:
        pass
    try:
        for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
            val = os.environ.get(env_key, "").strip().lower()
            if val.startswith("tr"):
                return "tr"
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("tr") or "turkish" in loc:
            return "tr"
    except Exception:
        pass
    return "en"


_TRAY_STRINGS = {
    "tr": {
        "open_app": "PodMedia Panelini Aç (:{port})",
        "open_jellyfin": "Jellyfin Oynatıcıyı Aç",
        "open_plex": "Plex Oynatıcıyı Aç",
        "open_jellyseerr": "İstek Portalı (Jellyseerr)",
        "open_aurral": "Müzik Keşfi (Aurral)",
        "mode_video": "Film & Dizi (Sinema)",
        "mode_downloads": "İndirme Otomasyonu",
        "mode_music": "Müzik Arşivi",
        "start_all": "Tüm Servisleri Başlat",
        "stop_all": "Tüm Servisleri Durdur",
        "disk_sleep": "Harici Diski Uyut (0 RPM)",
        "disk_wake": "Harici Diski Uyandır",
        "sync_trakt": "Watchlist Eşitle (Trakt)",
        "autostart": "Sistem Açılışında Başlat",
        "quit": "PodMedia'yı Kapat",
    },
    "en": {
        "open_app": "Open PodMedia (:{port})",
        "open_jellyfin": "Open Jellyfin Player",
        "open_plex": "Open Plex Player",
        "open_jellyseerr": "Open Requests (Jellyseerr)",
        "open_aurral": "Open Music Discovery (Aurral)",
        "mode_video": "Video & Cinema",
        "mode_downloads": "Download Automation",
        "mode_music": "Music Archive",
        "start_all": "Start All Services",
        "stop_all": "Stop All Services",
        "disk_sleep": "Sleep External Disk (0 RPM)",
        "disk_wake": "Wake External Disk",
        "sync_trakt": "Sync Watchlist (Trakt)",
        "autostart": "Start on System Boot",
        "quit": "Quit PodMedia",
    },
}


def _is_system_taskbar_dark():
    """Returns True when the Windows taskbar uses a dark background (SystemUsesLightTheme == 0)."""
    if os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                0,
                winreg.KEY_READ,
            )
            val, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
            winreg.CloseKey(key)
            return int(val) == 0
        except Exception:
            return True
    return False


def create_tray_icon():
    """Loads the transparent, full-scale PodMedia mark matching taskbar theme (with transparent fallback)."""
    if Image is None:
        raise RuntimeError("Pillow (PIL) is required for System Tray icon")
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = (
        ("web/logo-mark-dark.png", "favicon.ico", "web/logo-mark-light.png")
        if _is_system_taskbar_dark()
        else ("web/logo-mark-light.png", "favicon.ico", "web/logo-mark-dark.png")
    )
    for rel in candidates:
        icon_path = os.path.join(base_dir, *rel.split("/"))
        if os.path.exists(icon_path):
            try:
                resampling = getattr(Image, "Resampling", Image).LANCZOS
                with Image.open(icon_path) as im:
                    return im.convert("RGBA").resize((64, 64), resampling)
            except Exception:
                pass

    # Transparent full-scale fallback Play mark (no white background box)
    width = 64
    height = 64
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.polygon([(12, 8), (12, 56), (54, 32)], fill=(37, 99, 235, 255))
    return image


class PodMediaTrayApp:
    def __init__(self, port, on_quit_callback=None):
        self.port = port
        self.on_quit_callback = on_quit_callback
        self.icon = None
        self._stop_poller = False
        initial_feats = {}
        try:
            initial_feats = features.get_features() or {}
        except Exception:
            initial_feats = {}
        self.lang = self._resolve_lang(initial_feats)
        saved_disk = False
        try:
            from disk_manager import disk_manager
            saved_disk = bool(disk_manager.get_saved_disk_letter() or disk_manager.get_active_disk())
        except Exception:
            saved_disk = False

        self._state = {
            "groups": {"video": False, "downloads": False, "music": False},
            "containers": {},
            "features": initial_feats,
            "is_busy": False,
            "trakt_configured": podman_manager.is_plextraktsync_configured(),
            "external_disk": {"connected": False},
            "has_registered_disk": saved_disk,
        }

    def _resolve_lang(self, feats=None):
        ui_lang = str((feats or {}).get("ui_language", "") or "").strip().lower()
        if ui_lang in ("tr", "en"):
            return ui_lang
        return _detect_tray_lang()

    def apply_features(self, feats):
        feats_dict = dict(feats or {})
        self._state["features"] = feats_dict
        self.lang = self._resolve_lang(feats_dict)
        if self.icon is not None:
            try:
                self.icon.update_menu()
            except Exception:
                pass

    def _tr(self, key):
        lang_map = _TRAY_STRINGS.get(self.lang, _TRAY_STRINGS["en"])
        return lang_map.get(key) or _TRAY_STRINGS["en"].get(key) or key

    def _media_server(self):
        return (self._state.get("features") or {}).get("media_server", "jellyfin")

    def _is_feat(self, key, default=False):
        feats = self._state.get("features") or {}
        return bool(feats.get(key, default))

    def _multi_mode_enabled(self):
        modes = (self._state.get("features") or {}).get("enabled_modes")
        if isinstance(modes, list):
            return len(modes) > 1
        return self._is_feat("enable_downloads", False) or self._is_feat("enable_music", False)

    def _refresh_state_once(self):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/status")
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ext_disk = data.get("external_disk") or {"connected": False}
            has_reg = bool(ext_disk.get("connected") or ext_disk.get("drive_letter"))
            if not has_reg:
                try:
                    from disk_manager import disk_manager
                    has_reg = bool(disk_manager.get_saved_disk_letter())
                except Exception:
                    pass
            new_state = {
                "groups": data.get("groups") or {"video": False, "downloads": False, "music": False},
                "containers": data.get("containers") or {},
                "features": data.get("features") or self._state.get("features") or {},
                "is_busy": bool(data.get("is_busy", False)),
                "trakt_configured": bool(data.get("trakt_configured", False)),
                "external_disk": ext_disk,
                "has_registered_disk": has_reg,
            }
            new_lang = self._resolve_lang(new_state["features"])
            changed = (new_state != self._state) or (new_lang != self.lang)
            self.lang = new_lang
            self._state = new_state
            if changed and self.icon:
                try:
                    self.icon.update_menu()
                except Exception:
                    pass
        except Exception:
            pass

    def _state_poll_loop(self):
        time.sleep(1.0)
        while not self._stop_poller:
            self._refresh_state_once()
            for _ in range(6):
                if self._stop_poller:
                    return
                time.sleep(1.0)

    def _run_api_action(self, action, target=""):
        """Delegates service actions to the local PodMedia HTTP API so state files,
        is_busy lock, PlexTraktSync coupling, and ImportListSync stay 100% consistent."""
        def _worker():
            try:
                qs = urllib.parse.urlencode({"action": action, "target": target})
                req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/stream?{qs}")
                with urllib.request.urlopen(req, timeout=180) as resp:
                    while resp.read(4096):
                        pass
            except Exception as e:
                print(f"[Tray] Action '{action}' ({target}) notice:", e)
            finally:
                self._refresh_state_once()

        threading.Thread(target=_worker, daemon=True).start()

    def _run_post_or_get(self, path):
        def _worker():
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST")
                urllib.request.urlopen(req, timeout=30).close()
            except Exception as e:
                print(f"[Tray] Request '{path}' notice:", e)
            finally:
                self._refresh_state_once()

        threading.Thread(target=_worker, daemon=True).start()

    def open_app(self, icon=None, item=None):
        webbrowser.open(f"http://localhost:{self.port}")

    def open_player(self, icon=None, item=None):
        if self._media_server() == "jellyfin":
            webbrowser.open("http://localhost:8096")
        else:
            webbrowser.open("http://localhost:32400/web")

    def open_plex(self, icon=None, item=None):
        self.open_player(icon, item)

    def open_jellyseerr(self, icon=None, item=None):
        webbrowser.open("http://localhost:5055")

    def open_aurral(self, icon=None, item=None):
        webbrowser.open("http://localhost:3001")

    def toggle_mode(self, mode):
        def _handler(icon=None, item=None):
            self._run_api_action("toggle-group", mode)
        return _handler

    def start_all_services(self, icon=None, item=None):
        self._run_api_action("start-all")

    def stop_all_services(self, icon=None, item=None):
        self._run_api_action("stop-all")

    def toggle_disk_power(self, icon=None, item=None):
        ext_connected = bool((self._state.get("external_disk") or {}).get("connected"))
        self._run_post_or_get("/api/v1/disk/sleep" if ext_connected else "/api/v1/disk/wake")

    def sync_trakt_watchlist(self, icon=None, item=None):
        def _worker():
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/trakt/sync")
                urllib.request.urlopen(req, timeout=30).close()
            except Exception as e:
                print("[Tray] Trakt sync notice:", e)
            finally:
                self._refresh_state_once()
        threading.Thread(target=_worker, daemon=True).start()

    def toggle_autostart(self, icon, item):
        currently_enabled = autostart.is_autostart_enabled()
        autostart.set_autostart(not currently_enabled)
        icon.update_menu()

    def stop(self):
        """Stops poller and removes taskbar/dock tray icon cleanly before exit."""
        self._stop_poller = True
        if self.icon is not None:
            try:
                self.icon.visible = False
            except Exception:
                pass
            try:
                self.icon.stop()
            except Exception:
                pass

    def quit_app(self, icon, item):
        print("[!] Quitting PodMedia: Stopping all running containers & releasing external disk...")
        self._stop_poller = True
        try:
            import media_watcher
            media_watcher.stop_media_watcher()
        except Exception:
            pass
        podman_manager.stop_all_containers_sync()
        podman_manager.remove_state_file()
        if self.on_quit_callback:
            self.on_quit_callback()
        self.stop()
        os._exit(0)

    def build_menu(self):
        if pystray is None:
            raise RuntimeError("pystray is required for System Tray menu")
        def _player_label(item):
            return self._tr("open_jellyfin") if self._media_server() == "jellyfin" else self._tr("open_plex")

        def _player_running(item):
            cname = "media_center_jellyfin" if self._media_server() == "jellyfin" else "media_center_plex"
            return bool(self._state["containers"].get(cname, False))

        def _disk_label(item):
            ext_connected = bool((self._state.get("external_disk") or {}).get("connected"))
            return self._tr("disk_sleep") if ext_connected else self._tr("disk_wake")

        def _disk_enabled(item):
            if self._state["is_busy"]:
                return False
            ext_connected = bool((self._state.get("external_disk") or {}).get("connected"))
            if ext_connected:
                groups = self._state.get("groups") or {}
                return not (groups.get("video") or groups.get("downloads"))
            return True

        return pystray.Menu(
            pystray.MenuItem(
                lambda item: self._tr("open_app").format(port=self.port),
                self.open_app,
                default=True,
            ),
            pystray.MenuItem(
                _player_label,
                self.open_player,
                enabled=_player_running,
            ),
            pystray.MenuItem(
                lambda item: self._tr("open_jellyseerr"),
                self.open_jellyseerr,
                enabled=lambda item: bool(self._state["containers"].get("media_center_jellyseerr", False)),
                visible=lambda item: self._is_feat("enable_jellyseerr", False),
            ),
            pystray.MenuItem(
                lambda item: self._tr("open_aurral"),
                self.open_aurral,
                enabled=lambda item: bool(self._state["containers"].get("media_center_aurral", False)),
                visible=lambda item: self._is_feat("enable_music", False),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: self._tr("mode_video"),
                self.toggle_mode("video"),
                checked=lambda item: bool(self._state["groups"].get("video", False)),
                enabled=lambda item: not self._state["is_busy"],
            ),
            pystray.MenuItem(
                lambda item: self._tr("mode_downloads"),
                self.toggle_mode("downloads"),
                checked=lambda item: bool(self._state["groups"].get("downloads", False)),
                enabled=lambda item: not self._state["is_busy"],
                visible=lambda item: self._is_feat("enable_downloads", False),
            ),
            pystray.MenuItem(
                lambda item: self._tr("mode_music"),
                self.toggle_mode("music"),
                checked=lambda item: bool(self._state["groups"].get("music", False)),
                enabled=lambda item: not self._state["is_busy"],
                visible=lambda item: self._is_feat("enable_music", False),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: self._tr("start_all"),
                self.start_all_services,
                enabled=lambda item: not self._state["is_busy"],
                visible=lambda item: self._multi_mode_enabled(),
            ),
            pystray.MenuItem(
                lambda item: self._tr("stop_all"),
                self.stop_all_services,
                enabled=lambda item: not self._state["is_busy"],
                visible=lambda item: self._multi_mode_enabled(),
            ),
            pystray.MenuItem(
                _disk_label,
                self.toggle_disk_power,
                enabled=_disk_enabled,
                visible=lambda item: bool(self._state.get("has_registered_disk")),
            ),
            pystray.MenuItem(
                lambda item: self._tr("sync_trakt"),
                self.sync_trakt_watchlist,
                visible=lambda item: (self._media_server() == "plex") and bool(self._state.get("trakt_configured", False)),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: self._tr("autostart"),
                self.toggle_autostart,
                checked=lambda item: autostart.is_autostart_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: self._tr("quit"),
                self.quit_app,
            ),
        )

    def run(self):
        if pystray is None or Image is None:
            raise RuntimeError("System tray dependencies (pystray/Pillow) are not installed")
        image = create_tray_icon()
        menu = self.build_menu()
        self.icon = pystray.Icon("PodMedia", image, "PodMedia", menu)
        threading.Thread(target=self._state_poll_loop, daemon=True).start()
        print("[✓] PodMedia System Tray Icon initialized.")
        self.icon.run()
