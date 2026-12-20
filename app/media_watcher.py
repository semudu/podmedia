import os
import re
import time
import threading
import subprocess
import xml.etree.ElementTree as ET
import urllib.request
from disk_manager import disk_manager

def subproc_kwargs():
    kwargs = {}
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    return kwargs

def _get_plex_token():
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    prefs_path = os.path.join(project_root, "services", "plex", "config", "Library", "Application Support", "Plex Media Server", "Preferences.xml")
    if os.path.exists(prefs_path):
        try:
            root = ET.parse(prefs_path).getroot()
            return root.attrib.get("PlexOnlineToken", "")
        except Exception:
            pass
    return ""

def _plex_headers():
    tok = _get_plex_token()
    return {"X-Plex-Token": tok} if tok else {}

_VALID_MOVIE_MODES = ("keep", "delete_after_rating", "delete_after_24h", "delete_immediate")
_VALID_TV_MODES = ("keep", "delete_season_after_rating", "delete_episode_after_24h", "delete_episode_immediate")
_VALID_TV_STRATEGIES = ("all", "first_season", "first_season_progressive", "pilot_progressive")
_LEGACY_TO_TV_MODE = {
    "keep": "keep",
    "delete_after_rating": "delete_season_after_rating",
    "delete_after_24h": "delete_episode_after_24h",
    "delete_immediate": "delete_episode_immediate",
}


def _read_automation_cfg():
    import configparser
    cfg = configparser.ConfigParser()
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.properties")
    if os.path.exists(cfg_path):
        try:
            cfg.read(cfg_path, encoding="utf-8")
        except Exception:
            pass
    return cfg


def _map_legacy_tv_mode(legacy_mode):
    return _LEGACY_TO_TV_MODE.get(str(legacy_mode or "keep").strip(), "keep")


def _read_watched_media_action():
    """Reads configured watched_media_action (or watched_movie_action) from config.properties."""
    try:
        cfg = _read_automation_cfg()
        act = (
            cfg.get("automation", "watched_movie_action", fallback="").strip()
            or cfg.get("automation", "watched_media_action", fallback="keep").strip()
        )
        if act in _VALID_MOVIE_MODES:
            return act
    except Exception:
        pass
    return "keep"


def _read_watched_movie_action():
    return _read_watched_media_action()


def _read_movie_keep_min_rating():
    try:
        cfg = _read_automation_cfg()
        raw = int(cfg.get("automation", "movie_keep_min_rating", fallback="10").strip() or 10)
        if raw in (0, 8, 9, 10):
            return raw
    except Exception:
        pass
    return 10


def _read_watched_tv_action():
    try:
        cfg = _read_automation_cfg()
        act = cfg.get("automation", "watched_tv_action", fallback="").strip()
        if act in _VALID_TV_MODES:
            return act
        legacy = cfg.get("automation", "watched_media_action", fallback="keep").strip()
        return _map_legacy_tv_mode(legacy)
    except Exception:
        pass
    return "keep"


def _read_tv_download_strategy():
    try:
        cfg = _read_automation_cfg()
        st = cfg.get("automation", "tv_download_strategy", fallback="first_season_progressive").strip()
        if st in _VALID_TV_STRATEGIES:
            return st
    except Exception:
        pass
    return "first_season_progressive"


def _read_tv_prefetch_buffer():
    try:
        cfg = _read_automation_cfg()
        val = int(cfg.get("automation", "tv_prefetch_buffer", fallback="3").strip() or 3)
        return max(1, min(10, val))
    except Exception:
        pass
    return 3


_STALLED_TORRENT_HOURS_CHOICES = (0, 1, 3, 6, 12)


def _read_stalled_torrent_hours():
    """Reads auto-recovery threshold in hours for dead torrents (0 = disabled, default 3)."""
    try:
        cfg = _read_automation_cfg()
        raw = cfg.get("automation", "stalled_torrent_hours", fallback="3").strip()
        val = int(raw if raw != "" else 3)
        if val in _STALLED_TORRENT_HOURS_CHOICES:
            return val
    except Exception:
        pass
    return 3


class MediaWatcher(threading.Thread):
    def __init__(self, media_dir, poll_interval=3, quiet_seconds=6):
        super().__init__(daemon=True)
        self.media_dir = os.path.abspath(media_dir)
        self.poll_interval = poll_interval
        self.quiet_seconds = quiet_seconds
        self.running = True
        self.snapshots = {}
        self.fast_signatures = {}
        self.last_import_list_sync = 0
        self.last_music_cleanup = 0
        self.last_bazarr_archive_check = 0
        self.last_plex_sub_sync = 0
        self.last_stalled_check = 0
        self.last_wrong_audio_check = 0
        self.import_list_sync_interval = self._load_sync_interval()
        self.watched_media_action = _read_watched_media_action()
        self.watched_movie_action = _read_watched_movie_action()
        self.movie_keep_min_rating = _read_movie_keep_min_rating()
        self.watched_tv_action = _read_watched_tv_action()
        self.tv_download_strategy = _read_tv_download_strategy()
        self.tv_prefetch_buffer = _read_tv_prefetch_buffer()
        self.stalled_torrent_hours = _read_stalled_torrent_hours()
        self.delete_disliked_music = self._load_bool_automation("delete_disliked_music", True)
        self.sync_music_ratings = self._load_bool_automation("sync_music_ratings", True)
        self.music_discovery_schedule = self._load_str_automation("music_discovery_schedule", "weekly")
        self.music_discovery_size = self._load_int_automation("music_discovery_size", 20, 5, 50)
        self.bazarr_archive_schedule = self._load_str_automation("bazarr_archive_schedule", "weekly")
        self.target_folders = {
            'movies': os.path.join(self.media_dir, 'movies'),
            'series': os.path.join(self.media_dir, 'series'),
            'music': os.path.join(self.media_dir, 'music')
        }

    def _load_sync_interval(self):
        try:
            import configparser
            cfg = configparser.ConfigParser()
            cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.properties")
            if os.path.exists(cfg_path):
                cfg.read(cfg_path, encoding="utf-8")
                mins = cfg.getint("automation", "watchlist_sync_minutes", fallback=5)
                return max(60, mins * 60)
        except Exception:
            pass
        return 300

    def _load_watched_action(self):
        return _read_watched_media_action()

    def _load_bool_automation(self, key, default=True):
        try:
            import configparser
            cfg = configparser.ConfigParser()
            cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.properties")
            if os.path.exists(cfg_path):
                cfg.read(cfg_path, encoding="utf-8")
                return cfg.getboolean("automation", key, fallback=default)
        except Exception:
            pass
        return default

    def _load_str_automation(self, key, default=""):
        try:
            import configparser
            cfg = configparser.ConfigParser()
            cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.properties")
            if os.path.exists(cfg_path):
                cfg.read(cfg_path, encoding="utf-8")
                val = cfg.get("automation", key, fallback=default).strip().lower()
                if val:
                    return val
        except Exception:
            pass
        return default

    def _load_int_automation(self, key, default=20, min_val=5, max_val=50):
        try:
            import configparser
            cfg = configparser.ConfigParser()
            cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.properties")
            if os.path.exists(cfg_path):
                cfg.read(cfg_path, encoding="utf-8")
                v = cfg.getint("automation", key, fallback=default)
                return max(min_val, min(max_val, v))
        except Exception:
            pass
        return default

    def are_containers_running(self):
        """Quickly checks if any PodMedia containers are currently running (Podman or Docker)."""
        try:
            import container_runtime
            return bool(container_runtime.list_running_containers('media_center_', max_age=3.0))
        except Exception:
            return False

    def get_fast_signature(self, path, depth=1):
        """Lightweight signature based on root and child directory mtimes.
        depth=1 avoids spinning mechanical external disks; depth=2 for local SSD music catches Artist/Album upgrades."""
        if not os.path.exists(path):
            return None
        try:
            stat = os.stat(path)
            sig = [stat.st_mtime]
            with os.scandir(path) as it:
                for entry in it:
                    try:
                        s = entry.stat()
                        sig.append((entry.name, s.st_mtime, s.st_size if entry.is_file() else 0))
                        if depth >= 2 and entry.is_dir():
                            with os.scandir(entry.path) as sub_it:
                                for sub in sub_it:
                                    try:
                                        ss = sub.stat()
                                        sig.append((entry.name + "/" + sub.name, ss.st_mtime, ss.st_size if sub.is_file() else 0))
                                    except Exception:
                                        pass
                    except Exception:
                        pass
            return tuple(sig)
        except Exception:
            return None
        
    def get_folder_snapshot(self, path):
        """Returns (total_files, total_bytes, latest_mtime) for a directory tree."""
        if not os.path.exists(path):
            return 0, 0, 0
        total_files = 0
        total_bytes = 0
        latest_mtime = 0
        try:
            for root, dirs, files in os.walk(path):
                for f in files:
                    total_files += 1
                    fp = os.path.join(root, f)
                    try:
                        stat = os.stat(fp)
                        total_bytes += stat.st_size
                        if stat.st_mtime > latest_mtime:
                            latest_mtime = stat.st_mtime
                    except Exception:
                        pass
        except Exception:
            pass
        return total_files, total_bytes, latest_mtime

    def is_any_file_locked(self, path):
        """Checks if any file modified in the last 60 seconds is still open/locked for writing."""
        if not os.path.exists(path):
            return False
        now = time.time()
        try:
            for root, dirs, files in os.walk(path):
                for f in files:
                    fp = os.path.join(root, f)
                    try:
                        mtime = os.path.getmtime(fp)
                        if now - mtime < 60:
                            # Try opening file to verify it is no longer locked by Windows Explorer/Downloader
                            with open(fp, 'r+b'):
                                pass
                    except (IOError, OSError):
                        return True  # File is currently locked / being written to
        except Exception:
            pass
        return False

    def wait_for_copy_completion(self, cat, path):
        """Waits until folder file count, total size, and mtime remain 100% stable with no locks."""
        print(f"⏳ [MediaWatcher] Change detected in '{cat}' ({path}). Waiting for file copy/write to complete...")
        last_snap = self.get_folder_snapshot(path)
        stable_start = time.time()
        
        while self.running:
            time.sleep(2)
            current_snap = self.get_folder_snapshot(path)
            locked = self.is_any_file_locked(path)
            
            if current_snap != last_snap or locked:
                # Active file copy or write still in progress! Reset quiet timer
                last_snap = current_snap
                stable_start = time.time()
            else:
                # No new file writes or size changes detected
                elapsed = time.time() - stable_start
                if elapsed >= self.quiet_seconds:
                    print(f"✓ [MediaWatcher] Copy/write settled for '{cat}' library ({current_snap[0]} files, {current_snap[1]} bytes).")
                    return current_snap

    def get_plex_section_mapping(self):
        mapping = {}
        try:
            url = "http://localhost:32400/library/sections"
            req = urllib.request.Request(url, headers=_plex_headers())
            with urllib.request.urlopen(req, timeout=2) as resp:
                xml_data = resp.read()
                root = ET.fromstring(xml_data)
                for directory in root.findall('Directory'):
                    sec_id = directory.attrib.get('key')
                    sec_type = directory.attrib.get('type')  # 'movie', 'show', 'artist'
                    
                    if sec_type == 'movie':
                        mapping['movies'] = sec_id
                    elif sec_type in ('show', 'series'):
                        mapping['series'] = sec_id
                    elif sec_type in ('artist', 'music'):
                        mapping['music'] = sec_id
        except Exception:
            pass
        return mapping

    def trigger_plex_refresh(self, category):
        """Triggers library scan on the active media server (Plex or Jellyfin)."""
        try:
            from providers import get_media_server_provider
            prov = get_media_server_provider()
            if prov.refresh_library(category):
                print(f"[MediaWatcher] Triggered {prov.display_name} library refresh for '{category}'")
        except Exception:
            pass

    def trigger_plex_empty_trash(self, category):
        """Purges deleted items from the active media server (Plex or Jellyfin)."""
        try:
            from providers import get_media_server_provider
            prov = get_media_server_provider()
            if prov.empty_trash(category):
                print(f"[MediaWatcher] Triggered {prov.display_name} emptyTrash for '{category}'")
        except Exception:
            pass

    def run(self):
        # Trigger a full scan of all Plex libraries on startup
        trigger_plex_full_scan_on_startup()

        for cat, path in self.target_folders.items():
            self.fast_signatures[cat] = self.get_fast_signature(path, depth=2 if cat == 'music' else 1)
            self.snapshots[cat] = self.get_folder_snapshot(path)

        last_ext_connected = False
        containers_active = True
        was_transferring = False
        loop_counter = 0

        while self.running:
            time.sleep(self.poll_interval)
            loop_counter += 1

            # Pause watcher & periodic sync/cleanup work during active external disk transfers
            transfer_active = False
            try:
                from transfer_manager import transfer_manager
                transfer_active = bool((transfer_manager.get_status() or {}).get("active"))
            except Exception:
                pass
            if transfer_active:
                was_transferring = True
                continue
            if was_transferring:
                was_transferring = False
                for cat, path in list(self.target_folders.items()):
                    try:
                        self.fast_signatures[cat] = self.get_fast_signature(path, depth=2 if cat == 'music' else 1)
                        self.snapshots[cat] = self.get_folder_snapshot(path)
                    except Exception:
                        pass

            # Check container status every 3 iterations (~9 seconds)
            if loop_counter % 3 == 0:
                containers_active = self.are_containers_running()

            # If NO media containers are running, do NOT touch external drives!
            # Keeps mechanical drives asleep and frees handles so drives can be safely ejected.
            if not containers_active:
                continue

            # Periodic ImportListSync & watched-media watchlist/disk hygiene (feature-aware)
            now_ts = time.time()
            try:
                import features as _feats_mod
                _cur_feats = _feats_mod.get_features()
            except Exception:
                _cur_feats = {"enable_downloads": True, "enable_music": True}

            if _cur_feats.get("enable_downloads", True) and (now_ts - self.last_import_list_sync >= self.import_list_sync_interval):
                self.last_import_list_sync = now_ts
                threading.Thread(target=sync_trakt_and_import_lists, daemon=True).start()
                threading.Thread(
                    target=cleanup_watched_media,
                    kwargs={
                        "movie_mode": self.watched_movie_action,
                        "tv_mode": self.watched_tv_action,
                        "movie_keep_min_rating": self.movie_keep_min_rating,
                    },
                    daemon=True,
                ).start()
                if self.tv_download_strategy in ("first_season_progressive", "pilot_progressive"):
                    threading.Thread(
                        target=advance_tv_series_progress,
                        kwargs={
                            "strategy": self.tv_download_strategy,
                            "prefetch_buffer": self.tv_prefetch_buffer,
                        },
                        daemon=True,
                    ).start()

            # Periodic Music rating sync (Aurral + ListenBrainz), <2★ disliked cleanup & scheduled discovery downloads
            if _cur_feats.get("enable_music", True) and (now_ts - self.last_music_cleanup >= 60):
                self.last_music_cleanup = now_ts
                if self.delete_disliked_music or self.sync_music_ratings:
                    threading.Thread(
                        target=sync_music_ratings_and_recommendations,
                        kwargs={
                            "delete_disliked": self.delete_disliked_music,
                            "sync_ratings": self.sync_music_ratings,
                            "music_dir": self.target_folders.get("music"),
                        },
                        daemon=True,
                    ).start()
                if self.music_discovery_schedule and self.music_discovery_schedule != "off":
                    threading.Thread(
                        target=run_scheduled_music_discovery,
                        kwargs={"force": False},
                        daemon=True,
                    ).start()

            # Periodic Bazarr archive subtitle scan (wakes external disk temporarily, scans archive, returns to 0 RPM)
            if _cur_feats.get("enable_bazarr") and self.bazarr_archive_schedule != "off" and (now_ts - self.last_bazarr_archive_check >= 600):
                self.last_bazarr_archive_check = now_ts
                try:
                    import bazarr_archive
                    app_mod = sys.modules.get("__main__") or sys.modules.get("app")
                    if not getattr(app_mod, "is_busy", False) and bazarr_archive.is_scan_due():
                        threading.Thread(
                            target=bazarr_archive.run_scheduled_archive_scan,
                            kwargs={"force": False},
                            daemon=True,
                        ).start()
                except Exception:
                    pass

            # Reconcile offline-downloaded or webhook-missed Bazarr subtitles into external Plex library
            if _cur_feats.get("enable_bazarr") and _cur_feats.get("media_server", "plex") == "plex" and (now_ts - self.last_plex_sub_sync >= 300):
                self.last_plex_sub_sync = now_ts
                try:
                    import podman_manager
                    import bazarr_archive
                    if podman_manager.get_container_mount_mode("media_center_plex") != "stub":
                        threading.Thread(
                            target=bazarr_archive.sync_new_subtitles_to_plex,
                            kwargs={"full_audit": True},
                            daemon=True,
                        ).start()
                except Exception:
                    pass

            # Periodic Stalled Torrent Recovery (dead swarms with 0 seeds & incomplete availability)
            if _cur_feats.get("enable_downloads", True) and self.stalled_torrent_hours > 0 and (now_ts - self.last_stalled_check >= 900):
                self.last_stalled_check = now_ts
                threading.Thread(
                    target=recover_stalled_torrents,
                    kwargs={"stalled_hours": self.stalled_torrent_hours},
                    daemon=True,
                ).start()

            # Periodic Original-Audio Verification (auto-replaces mislabeled foreign-dubbed imports)
            if _cur_feats.get("enable_downloads", True) and (now_ts - self.last_wrong_audio_check >= 600):
                self.last_wrong_audio_check = now_ts
                threading.Thread(
                    target=recover_wrong_audio_imports,
                    daemon=True,
                ).start()

            # Dynamically update external disk paths (only when a container actually mounts the external disk)
            if loop_counter == 1 or loop_counter % 5 == 0:
                try:
                    import podman_manager
                    ext_svcs_active = bool(podman_manager.get_containers_using_external_disk())
                    active_disk = disk_manager.get_active_disk() if ext_svcs_active else None
                    is_ext_connected = bool(active_disk and active_disk.get('connected'))
                    if is_ext_connected:
                        self.target_folders['movies_ext'] = active_disk['movies_path']
                        self.target_folders['series_ext'] = active_disk['series_path']
                        if not last_ext_connected:
                            print(f"🔌 [MediaWatcher] External disk connected ({active_disk.get('label')}, {active_disk.get('letter')}). Refreshing Plex & syncing Radarr/Sonarr...")
                            try:
                                import radarr_sonarr_sync
                                radarr_sonarr_sync.sync_all()
                            except Exception:
                                pass
                            self.trigger_plex_refresh('movies')
                            self.trigger_plex_refresh('series')
                    else:
                        self.target_folders.pop('movies_ext', None)
                        self.target_folders.pop('series_ext', None)
                    last_ext_connected = is_ext_connected
                except Exception:
                    pass

            for cat, path in list(self.target_folders.items()):
                if not os.path.exists(path):
                    # Directory is offline / unmounted (e.g. external disk detached)
                    # Skip without triggering false deletion scan in Plex!
                    continue

                # Fast signature check (depth=2 for local SSD music to catch Artist/Album upgrades)
                sig_depth = 2 if cat == 'music' else 1
                current_fast_sig = self.get_fast_signature(path, depth=sig_depth)
                last_fast_sig = self.fast_signatures.get(cat)

                if current_fast_sig == last_fast_sig and current_fast_sig is not None:
                    # Nothing changed at all; skip without touching deeper files!
                    continue

                self.fast_signatures[cat] = current_fast_sig
                current_snapshot = self.get_folder_snapshot(path)
                last_snapshot = self.snapshots.get(cat, (0, 0, 0))
                
                if current_snapshot != last_snapshot:
                    settled_snapshot = self.wait_for_copy_completion(cat, path)
                    if cat == 'music':
                        cleanup_music_hygiene(path)
                        settled_snapshot = self.get_folder_snapshot(path)
                    self.snapshots[cat] = settled_snapshot
                    self.fast_signatures[cat] = self.get_fast_signature(path, depth=sig_depth)
                    plex_cat = cat.replace('_ext', '')
                    
                    # Refresh Plex library; for Music (local SSD), run delayed emptyTrash after scan settles
                    # so upgraded/deleted tracks never linger as ghost duplicates in Plexamp.
                    self.trigger_plex_refresh(plex_cat)
                    if plex_cat == 'music':
                        schedule_plex_empty_trash('music', delay=8)
                    else:
                        # Only empty trash for movies/series when external disk is actually mounted & online
                        try:
                            import podman_manager
                            if podman_manager.get_container_mount_mode("media_center_plex") != "stub":
                                schedule_plex_empty_trash(plex_cat, delay=8)
                                if _cur_feats.get("enable_bazarr") and _cur_feats.get("media_server", "plex") == "plex":
                                    import bazarr_archive
                                    threading.Thread(
                                        target=bazarr_archive.sync_new_subtitles_to_plex,
                                        kwargs={"full_audit": True},
                                        daemon=True,
                                    ).start()
                        except Exception:
                            pass

                    # Synchronize Radarr and Sonarr so deleted items are unmonitored and never re-downloaded
                    if plex_cat in ('movies', 'series'):
                        try:
                            import radarr_sonarr_sync
                            radarr_sonarr_sync.sync_all()
                        except Exception as e:
                            print("Sync error during watcher event:", e)

    def stop(self):
        self.running = False

def schedule_plex_empty_trash(category, delay=8):
    """Empties Plex trash for a single section AFTER scan finishes so upgraded/deleted tracks disappear cleanly."""
    def _worker():
        time.sleep(max(1, delay))
        try:
            sec_id = _get_plex_section_id(category)
            if not sec_id:
                return
            url = f"http://127.0.0.1:32400/library/sections/{sec_id}/emptyTrash"
            req = urllib.request.Request(url, headers=_plex_headers(), method='PUT')
            urllib.request.urlopen(req, timeout=5).close()
            print(f"🧹 [MediaWatcher] Emptied Plex '{category}' trash (section {sec_id}).")
        except Exception:
            pass
    threading.Thread(target=_worker, daemon=True).start()


def _get_plex_section_id(category):
    try:
        req = urllib.request.Request("http://127.0.0.1:32400/library/sections", headers=_plex_headers())
        with urllib.request.urlopen(req, timeout=3) as resp:
            root = ET.fromstring(resp.read())
            for directory in root.findall('Directory'):
                sec_id = directory.attrib.get('key')
                sec_type = directory.attrib.get('type')
                if category == 'movies' and sec_type == 'movie':
                    return sec_id
                if category == 'series' and sec_type in ('show', 'series'):
                    return sec_id
                if category == 'music' and sec_type in ('artist', 'music'):
                    return sec_id
    except Exception:
        pass
    return None


def trigger_plex_full_scan_on_startup():
    """Waits asynchronously for Plex Web server startup, then scans active libraries.
    When Plex runs in disk-free stub mode (Music/Plexamp), scans & purges trash ONLY for Music."""
    def _worker():
        for _ in range(15):
            time.sleep(2)
            try:
                stub_mode = False
                try:
                    import podman_manager
                    stub_mode = (podman_manager.get_plex_disk_mode() == 'stub')
                except Exception:
                    pass
                if stub_mode:
                    sec_id = _get_plex_section_id('music')
                    if not sec_id:
                        continue
                    url = f"http://127.0.0.1:32400/library/sections/{sec_id}/refresh"
                    req = urllib.request.Request(url, headers=_plex_headers())
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        if resp.status == 200:
                            print("🚀 [Plex Startup] Triggered Music section scan (stub mode).")
                            schedule_plex_empty_trash('music', delay=10)
                            return
                else:
                    url = "http://127.0.0.1:32400/library/sections/all/refresh"
                    req = urllib.request.Request(url, headers=_plex_headers())
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        if resp.status == 200:
                            print("🚀 [Plex Startup] Triggered full library scan for all sections on Plex startup.")
                            schedule_plex_empty_trash('music', delay=10)
                            try:
                                import features as _feats_mod
                                import bazarr_archive
                                if _feats_mod.get_features().get("enable_bazarr"):
                                    time.sleep(4)
                                    bazarr_archive.sync_new_subtitles_to_plex(full_audit=True)
                            except Exception:
                                pass
                            return
            except Exception:
                pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()

_trakt_sync_lock = threading.Lock()

def _push_item_to_radarr_or_sonarr(kind, obj):
    """Pushes a Watchlist movie/show directly to Radarr/Sonarr if online and not already present or excluded."""
    import radarr_sonarr_sync
    ids = obj.get("ids") or {}

    if kind == "movie" and ids.get("tmdb"):
        tmdb_id = int(ids["tmdb"])
        imdb_id = ids.get("imdb") or ""
        if radarr_sonarr_sync.is_media_excluded("movie", tmdb_id=tmdb_id, imdb_id=imdb_id):
            return
        api_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
        if not api_key or not radarr_sonarr_sync._is_service_online("http://127.0.0.1:7878", api_key):
            return
        try:
            existing = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, f"/api/v3/movie?tmdbId={tmdb_id}")
            if existing:
                return
            exclusions = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, "/api/v3/exclusions") or []
            if any(int(e.get("tmdbId") or 0) == tmdb_id for e in exclusions):
                return
            lists = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, "/api/v3/importlist") or []
            q_id = lists[0].get("qualityProfileId") if lists else None
            root_path = lists[0].get("rootFolderPath") if lists else None
            if not q_id:
                try:
                    import arr_profiles
                    q_id = arr_profiles.get_preferred_profile_id("radarr", 7878, api_key)
                except Exception:
                    q_id = None
            if not q_id:
                profs = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, "/api/v3/qualityprofile") or []
                q_id = profs[0]["id"] if profs else 1
            if not root_path:
                roots = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, "/api/v3/rootfolder") or []
                root_path = roots[0]["path"] if roots else "/movies"
            lookup = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, f"/api/v3/movie/lookup/tmdb?tmdbId={tmdb_id}", timeout=15)
            if not lookup:
                return
            lookup["qualityProfileId"] = q_id
            lookup["rootFolderPath"] = root_path
            lookup["monitored"] = True
            lookup["addOptions"] = {"monitor": "movieOnly", "searchForMovie": True}
            radarr_sonarr_sync._api_request("http://127.0.0.1:7878", api_key, "/api/v3/movie", method="POST", payload=lookup, timeout=15)
            radarr_sonarr_sync.reconcile_arr_deletions()
            print(f"🎬 [Trakt->Radarr] Added & searching: {obj.get('title')} ({obj.get('year')})")
        except Exception as e:
            print(f"⚠️ [Trakt->Radarr] Could not add {obj.get('title')}: {e}")

    elif kind == "show" and ids.get("tvdb"):
        tvdb_id = int(ids["tvdb"])
        imdb_id = ids.get("imdb") or ""
        if radarr_sonarr_sync.is_media_excluded("show", tvdb_id=tvdb_id, imdb_id=imdb_id):
            return
        api_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
        if not api_key or not radarr_sonarr_sync._is_service_online("http://127.0.0.1:8989", api_key):
            return
        try:
            existing = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, f"/api/v3/series?tvdbId={tvdb_id}")
            if existing:
                return
            exclusions = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, "/api/v3/importlistexclusion") or []
            if any(int(e.get("tvdbId") or 0) == tvdb_id for e in exclusions):
                return
            lists = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, "/api/v3/importlist") or []
            q_id = lists[0].get("qualityProfileId") if lists else None
            root_path = lists[0].get("rootFolderPath") if lists else None
            if not q_id:
                try:
                    import arr_profiles
                    q_id = arr_profiles.get_preferred_profile_id("sonarr", 8989, api_key)
                except Exception:
                    q_id = None
            if not q_id:
                profs = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, "/api/v3/qualityprofile") or []
                q_id = profs[0]["id"] if profs else 1
            if not root_path:
                roots = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, "/api/v3/rootfolder") or []
                root_path = roots[0]["path"] if roots else "/tv"
            lookup_list = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, f"/api/v3/series/lookup?term=tvdb:{tvdb_id}", timeout=15)
            if not lookup_list:
                return
            lookup = lookup_list[0]
            strategy = _read_tv_download_strategy()
            monitor_val = "all" if strategy == "all" else ("pilot" if strategy == "pilot_progressive" else "firstSeason")
            lookup["qualityProfileId"] = q_id
            lookup["rootFolderPath"] = root_path
            lookup["monitored"] = True
            lookup["monitorNewItems"] = "all" if monitor_val == "all" else "none"
            lookup["addOptions"] = {"monitor": monitor_val, "searchForMissingEpisodes": True}
            radarr_sonarr_sync._api_request("http://127.0.0.1:8989", api_key, "/api/v3/series", method="POST", payload=lookup, timeout=15)
            radarr_sonarr_sync.reconcile_arr_deletions()
            print(f"📺 [Trakt->Sonarr] Added & searching: {obj.get('title')} ({obj.get('year')})")
        except Exception as e:
            print(f"⚠️ [Trakt->Sonarr] Could not add {obj.get('title')}: {e}")


def _make_watchlist_key(kind, tmdb=None, tvdb=None, imdb=None, plex_guid=None):
    if kind == "movie":
        if tmdb:
            return f"movie:tmdb:{int(tmdb)}"
        if imdb:
            return f"movie:imdb:{str(imdb)}"
    else:
        if tvdb:
            return f"show:tvdb:{int(tvdb)}"
        if tmdb:
            return f"show:tmdb:{int(tmdb)}"
        if imdb:
            return f"show:imdb:{str(imdb)}"
    if plex_guid:
        return f"{kind}:plex:{plex_guid}"
    return None


def sync_trakt_watchlist():
    """Two-way exclusion-aware Watchlist sync between Trakt Watchlist, Plex Watchlist, Radarr, and Sonarr.
    - Detects Radarr/Sonarr UI deletions first so deleted items never get re-added.
    - Propagates Watchlist removals across both Plex & Trakt instead of resurrecting removed items.
    - Blocks excluded items unless freshly re-added to Trakt Watchlist after exclusion timestamp."""
    import json
    import radarr_sonarr_sync

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pytrakt_path = os.path.join(project_root, "services", "tools", "plextraktsync", "config", ".pytrakt.json")
    plex_token = _get_plex_token()
    if not plex_token:
        return False
    if not _trakt_sync_lock.acquire(blocking=False):
        return False
    try:
        # Step 0: Catch any movie/series deleted in Radarr/Sonarr UI BEFORE touching Watchlists
        radarr_sonarr_sync.reconcile_arr_deletions()

        trakt_configured = False
        trakt_wl = []
        if os.path.exists(pytrakt_path):
            with open(pytrakt_path, "r", encoding="utf-8") as f:
                trakt_cfg = json.load(f)
            client_id = trakt_cfg.get("CLIENT_ID")
            oauth_token = trakt_cfg.get("OAUTH_TOKEN")
            if client_id and oauth_token:
                trakt_req = urllib.request.Request(
                    "https://api.trakt.tv/sync/watchlist",
                    headers={
                        "Content-Type": "application/json",
                        "trakt-api-version": "2",
                        "trakt-api-key": client_id,
                        "Authorization": f"Bearer {oauth_token}",
                        "User-Agent": "PodMedia/1.0",
                    },
                )
                with urllib.request.urlopen(trakt_req, timeout=10) as resp:
                    trakt_wl = json.loads(resp.read().decode("utf-8")) or []
                trakt_configured = True

        # Step 1: Fetch full Plex Watchlist with cached external GUIDs (tmdb, tvdb, imdb)
        plex_items = radarr_sonarr_sync.resolve_plex_watchlist_items(plex_token)

        # Build keyed maps & purge any already-excluded items lingering on either Watchlist
        plex_map = {}
        plex_rks = set()
        for p in plex_items:
            rk = p.get("ratingKey")
            if rk:
                plex_rks.add(str(rk))
            kind = p.get("kind", "movie")
            tmdb = p.get("tmdb")
            tvdb = p.get("tvdb")
            imdb = p.get("imdb")

            excl = radarr_sonarr_sync.is_media_excluded(kind, tmdb_id=tmdb, tvdb_id=tvdb, imdb_id=imdb)
            if excl:
                # Stale/cached excluded item on Plex Watchlist -> purge it unless freshly re-added on Trakt below
                radarr_sonarr_sync.remove_from_watchlists(
                    kind, tmdb_id=tmdb, tvdb_id=tvdb, imdb_id=imdb, plex_guid=rk, title=p.get("title", ""), year=p.get("year")
                )
                plex_rks.discard(str(rk))
                continue

            wkey = _make_watchlist_key(kind, tmdb=tmdb, tvdb=tvdb, imdb=imdb, plex_guid=rk)
            if wkey:
                plex_map[wkey] = p

        trakt_map = {}
        for item in trakt_wl:
            raw_kind = item.get("type")
            if raw_kind not in ("movie", "show"):
                continue
            obj = item.get(raw_kind) or {}
            ids = obj.get("ids") or {}
            tmdb = int(ids["tmdb"]) if ids.get("tmdb") else None
            tvdb = int(ids["tvdb"]) if ids.get("tvdb") else None
            imdb = str(ids["imdb"]) if ids.get("imdb") else None
            pg = (ids.get("plex") or {}).get("guid") if isinstance(ids.get("plex"), dict) else None
            listed_ts = _parse_iso_ts(item.get("listed_at"))

            excl = radarr_sonarr_sync.is_media_excluded(raw_kind, tmdb_id=tmdb, tvdb_id=tvdb, imdb_id=imdb)
            if excl:
                excl_ts = int(excl.get("ts") or 0)
                if listed_ts > 0 and listed_ts > (excl_ts + 120):
                    # User intentionally re-added this title to Trakt Watchlist AFTER deleting/excluding it!
                    radarr_sonarr_sync.unexclude_media(raw_kind, tmdb if raw_kind == "movie" else tvdb)
                    print(f"♻️ [Watchlist] Lifted exclusion for freshly re-watchlisted {raw_kind}: {obj.get('title')}")
                else:
                    radarr_sonarr_sync.remove_from_watchlists(
                        raw_kind, tmdb_id=tmdb, tvdb_id=tvdb, imdb_id=imdb, plex_guid=pg, title=obj.get("title", ""), year=obj.get("year")
                    )
                    continue

            wkey = _make_watchlist_key(raw_kind, tmdb=tmdb, tvdb=tvdb, imdb=imdb, plex_guid=pg)
            if wkey:
                trakt_map[wkey] = {
                    "kind": raw_kind,
                    "obj": obj,
                    "tmdb": tmdb,
                    "tvdb": tvdb,
                    "imdb": imdb,
                    "plex_guid": pg,
                    "title": obj.get("title", ""),
                    "year": obj.get("year"),
                    "listed_ts": listed_ts,
                }

        # Step 2: Two-way removal propagation using previous synced_watchlist snapshot
        state = radarr_sonarr_sync.load_media_sync_state()
        prev_wl = state.get("synced_watchlist") or {}

        for wkey, prev_entry in list(prev_wl.items()):
            was_trakt = bool(prev_entry.get("in_trakt"))
            was_plex = bool(prev_entry.get("in_plex"))
            now_trakt = wkey in trakt_map
            now_plex = wkey in plex_map
            p_kind = prev_entry.get("kind", "movie")

            if trakt_configured and was_trakt and not now_trakt:
                # User (or Trakt scrobble) removed item from Trakt Watchlist -> remove from Plex Watchlist too!
                if now_plex:
                    p_item = plex_map.pop(wkey, {})
                    radarr_sonarr_sync.remove_from_watchlists(
                        p_kind,
                        tmdb_id=prev_entry.get("tmdb") or p_item.get("tmdb"),
                        tvdb_id=prev_entry.get("tvdb") or p_item.get("tvdb"),
                        imdb_id=prev_entry.get("imdb") or p_item.get("imdb"),
                        plex_guid=p_item.get("ratingKey") or prev_entry.get("plex_guid"),
                        title=prev_entry.get("title", ""),
                        year=prev_entry.get("year"),
                    )
                    if p_item.get("ratingKey"):
                        plex_rks.discard(str(p_item["ratingKey"]))
                    print(f"🧹 [Trakt->Plex] Propagated Trakt Watchlist removal to Plex: {prev_entry.get('title')}")
            elif was_plex and not now_plex:
                # User removed item from Plex Watchlist -> remove from Trakt Watchlist instead of resurrecting!
                if trakt_configured and now_trakt:
                    t_item = trakt_map.pop(wkey, {})
                    radarr_sonarr_sync.remove_from_watchlists(
                        p_kind,
                        tmdb_id=prev_entry.get("tmdb") or t_item.get("tmdb"),
                        tvdb_id=prev_entry.get("tvdb") or t_item.get("tvdb"),
                        imdb_id=prev_entry.get("imdb") or t_item.get("imdb"),
                        plex_guid=prev_entry.get("plex_guid") or t_item.get("plex_guid"),
                        title=prev_entry.get("title", ""),
                        year=prev_entry.get("year"),
                    )
                    print(f"🧹 [Plex->Trakt] Propagated Plex Watchlist removal to Trakt: {prev_entry.get('title')}")

        # Step 3: Push active Trakt Watchlist items to Plex Watchlist & Radarr/Sonarr
        for wkey, t_entry in trakt_map.items():
            pg = t_entry.get("plex_guid")
            if pg and pg not in plex_rks and wkey not in plex_map:
                put_req = urllib.request.Request(
                    f"https://discover.provider.plex.tv/actions/addToWatchlist?ratingKey={pg}",
                    headers={
                        "X-Plex-Token": plex_token,
                        "X-Plex-Client-Identifier": "podmedia-sync",
                        "User-Agent": "PodMedia/1.0",
                    },
                    method="PUT",
                )
                try:
                    with urllib.request.urlopen(put_req, timeout=10) as pr:
                        if pr.status in (200, 204):
                            plex_rks.add(pg)
                            plex_map[wkey] = {
                                "ratingKey": pg,
                                "kind": t_entry["kind"],
                                "tmdb": t_entry["tmdb"],
                                "tvdb": t_entry["tvdb"],
                                "imdb": t_entry["imdb"],
                                "title": t_entry["title"],
                                "year": t_entry["year"],
                            }
                            print(f"🔄 [Trakt->Plex] Added to Plex Watchlist: {t_entry.get('title')} ({t_entry.get('year')})")
                except Exception as e:
                    print(f"⚠️ [Trakt->Plex] Failed to add {t_entry.get('title')}: {e}")

            _push_item_to_radarr_or_sonarr(t_entry["kind"], t_entry["obj"])

        # Also push any Plex-only Watchlist items straight to Radarr/Sonarr (unless excluded)
        for wkey, p_entry in plex_map.items():
            if wkey in trakt_map:
                continue
            ids_dict = {}
            if p_entry.get("tmdb"):
                ids_dict["tmdb"] = p_entry["tmdb"]
            if p_entry.get("tvdb"):
                ids_dict["tvdb"] = p_entry["tvdb"]
            if p_entry.get("imdb"):
                ids_dict["imdb"] = p_entry["imdb"]
            if ids_dict:
                _push_item_to_radarr_or_sonarr(
                    p_entry.get("kind", "movie"),
                    {"title": p_entry.get("title", ""), "year": p_entry.get("year"), "ids": ids_dict},
                )

        # Step 4: Persist unified Watchlist snapshot
        new_wl = {}
        all_keys = set(trakt_map.keys()) | set(plex_map.keys())
        for wkey in all_keys:
            te = trakt_map.get(wkey) or {}
            pe = plex_map.get(wkey) or {}
            new_wl[wkey] = {
                "kind": te.get("kind") or pe.get("kind") or "movie",
                "tmdb": te.get("tmdb") or pe.get("tmdb"),
                "tvdb": te.get("tvdb") or pe.get("tvdb"),
                "imdb": te.get("imdb") or pe.get("imdb"),
                "plex_guid": pe.get("ratingKey") or te.get("plex_guid"),
                "title": te.get("title") or pe.get("title") or "",
                "year": te.get("year") or pe.get("year"),
                "in_trakt": wkey in trakt_map,
                "in_plex": wkey in plex_map,
            }
        state = radarr_sonarr_sync.load_media_sync_state()
        state["synced_watchlist"] = new_wl
        radarr_sonarr_sync.save_media_sync_state(state)
        return True
    except Exception as e:
        print(f"⚠️ [WatchlistSync] Watchlist sync skipped: {e}")
    finally:
        _trakt_sync_lock.release()
    return False


def sync_trakt_and_import_lists(target='both'):
    """Reconciles Radarr/Sonarr deletions, syncs Trakt <-> Plex Watchlists, then triggers ImportListSync."""
    try:
        import radarr_sonarr_sync
        radarr_sonarr_sync.reconcile_arr_deletions()
    except Exception:
        pass
    sync_trakt_watchlist()
    try:
        import radarr_sonarr_sync
        if target in ('both', 'radarr'):
            radarr_sonarr_sync.trigger_radarr_command("ImportListSync")
        if target in ('both', 'sonarr'):
            radarr_sonarr_sync.trigger_sonarr_command("ImportListSync")
    except Exception:
        pass


def trigger_import_list_sync_on_startup(target='both'):
    """Waits asynchronously for Radarr/Sonarr API startup, then reconciles deletions & syncs Watchlists."""
    def _worker():
        import radarr_sonarr_sync
        targets = []
        if target in ('both', 'radarr'):
            targets.append(('radarr', 'http://127.0.0.1:7878', os.path.join(radarr_sonarr_sync.RADARR_DIR, 'config.xml'), radarr_sonarr_sync.trigger_radarr_command))
        if target in ('both', 'sonarr'):
            targets.append(('sonarr', 'http://127.0.0.1:8989', os.path.join(radarr_sonarr_sync.SONARR_DIR, 'config.xml'), radarr_sonarr_sync.trigger_sonarr_command))

        pending = list(targets)
        synced_trakt = False
        for _ in range(15):
            if not pending:
                return
            time.sleep(2)
            still_pending = []
            for name, base_url, xml_path, trigger_fn in pending:
                key = radarr_sonarr_sync._get_api_key(xml_path)
                if key and radarr_sonarr_sync._is_service_online(base_url, key):
                    radarr_sonarr_sync.reconcile_arr_deletions()
                    if not synced_trakt:
                        sync_trakt_watchlist()
                        synced_trakt = True
                    trigger_fn("ImportListSync")
                    print(f"🚀 [{name.capitalize()} Startup] Triggered immediate ImportListSync (Plex/Trakt Watchlists).")
                else:
                    still_pending.append((name, base_url, xml_path, trigger_fn))
            pending = still_pending

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


_stalled_recovery_lock = threading.Lock()


def recover_stalled_torrents(stalled_hours=None, min_low_progress_minutes=30, dry_run=False):
    """Detects dead-swarm *arr torrents (0 seeds, 0 speed, availability < 1.0) idle beyond threshold,
    then blocklists and triggers an automatic replacement search via Radarr/Sonarr Queue API."""
    hours = _read_stalled_torrent_hours() if stalled_hours is None else int(stalled_hours)
    if hours <= 0:
        return {"status": "disabled", "checked": 0, "recovered": [], "skipped": 0}

    if not _stalled_recovery_lock.acquire(blocking=False):
        return {"status": "busy", "checked": 0, "recovered": [], "skipped": 0}

    try:
        import json
        import radarr_sonarr_sync

        try:
            req = urllib.request.Request("http://127.0.0.1:8080/api/v2/torrents/info")
            with urllib.request.urlopen(req, timeout=5) as resp:
                torrents = json.loads(resp.read().decode("utf-8") or "[]")
            if not isinstance(torrents, list):
                torrents = []
        except Exception:
            return {"status": "offline", "checked": 0, "recovered": [], "skipped": 0}

        cat_map = {
            "radarr": ("radarr", 7878, radarr_sonarr_sync.RADARR_DIR),
            "movies": ("radarr", 7878, radarr_sonarr_sync.RADARR_DIR),
            "sonarr": ("sonarr", 8989, radarr_sonarr_sync.SONARR_DIR),
            "tv-sonarr": ("sonarr", 8989, radarr_sonarr_sync.SONARR_DIR),
            "tv": ("sonarr", 8989, radarr_sonarr_sync.SONARR_DIR),
        }
        ignored_states = {
            "pausedDL", "stoppedDL", "pausedUP", "stoppedUP",
            "uploading", "stalledUP", "queuedUP", "forcedUP",
            "checkingDL", "checkingUP", "checkingResumeData",
            "moving", "allocating", "queuedDL",
        }

        now = time.time()
        skipped = 0
        by_service = {}

        for t in torrents:
            if not isinstance(t, dict):
                continue
            cat = str(t.get("category") or "").strip().lower()
            state = str(t.get("state") or "").strip()
            t_hash = str(t.get("hash") or "").strip()
            if cat not in cat_map or state in ignored_states or not t_hash:
                skipped += 1
                continue

            progress = float(t.get("progress") or 0.0)
            dlspeed = int(t.get("dlspeed") or 0)
            num_seeds = int(t.get("num_seeds") or 0)
            raw_avail = t.get("availability")
            availability = float(raw_avail) if raw_avail is not None else -1.0

            # Never cancel healthy or complete swarms (availability >= 1.0 or actively downloading)
            if not (0.0 <= progress < 1.0) or dlspeed > 0 or num_seeds > 0 or availability >= 0.999:
                skipped += 1
                continue

            last_act = int(t.get("last_activity") or 0)
            added_on = int(t.get("added_on") or 0)
            ref_ts = last_act if last_act > 0 else added_on
            if ref_ts <= 0:
                skipped += 1
                continue

            idle_sec = max(0, now - ref_ts)
            low_sec = min(hours * 3600, max(60, int(min_low_progress_minutes) * 60))
            threshold_sec = low_sec if progress < 0.10 else (hours * 3600)
            if idle_sec < threshold_sec or (added_on > 0 and (now - added_on) < threshold_sec):
                skipped += 1
                continue

            svc, port, cfg_dir = cat_map[cat]
            entry = {
                "service": svc,
                "name": str(t.get("name") or t_hash),
                "hash": t_hash,
                "progress_pct": round(progress * 100.0, 1),
                "availability": round(max(0.0, availability), 3),
                "idle_hours": round(idle_sec / 3600.0, 2),
            }
            by_service.setdefault(svc, (port, cfg_dir, []))[2].append(entry)

        recovered = []
        for svc, (port, cfg_dir, cands) in by_service.items():
            key = radarr_sonarr_sync._get_api_key(os.path.join(cfg_dir, "config.xml"))
            if not key:
                skipped += len(cands)
                continue
            base_url = f"http://127.0.0.1:{port}"
            try:
                q_data = radarr_sonarr_sync._api_request(base_url, key, "/api/v3/queue?pageSize=200", timeout=15) or {}
            except Exception:
                skipped += len(cands)
                continue

            records = q_data.get("records") if isinstance(q_data, dict) else []
            hash_to_qids = {}
            for rec in (records or []):
                if not isinstance(rec, dict):
                    continue
                did = str(rec.get("downloadId") or "").strip().lower()
                rec_id = rec.get("id")
                if did and rec_id is not None:
                    q_list = hash_to_qids.setdefault(did, [])
                    if rec_id not in q_list:
                        q_list.append(rec_id)

            for cand in cands:
                q_ids = hash_to_qids.get(cand["hash"].lower()) or []
                if not q_ids:
                    skipped += 1
                    continue
                try:
                    if not dry_run:
                        if len(q_ids) == 1:
                            radarr_sonarr_sync._api_request(
                                base_url,
                                key,
                                f"/api/v3/queue/{q_ids[0]}?removeFromClient=true&blocklist=true&skipRedownload=false",
                                method="DELETE",
                                timeout=15,
                            )
                        else:
                            radarr_sonarr_sync._api_request(
                                base_url,
                                key,
                                "/api/v3/queue/bulk?removeFromClient=true&blocklist=true&skipRedownload=false",
                                method="DELETE",
                                payload={"ids": q_ids},
                                timeout=15,
                            )
                    cand_out = dict(cand)
                    cand_out["queue_ids"] = list(q_ids)
                    recovered.append(cand_out)
                    prefix = "[DRY-RUN] " if dry_run else ""
                    print(
                        f"🧹 [StalledRecovery] {prefix}Removed & blocklisted dead torrent via {svc.capitalize()}: "
                        f"{cand['name']} ({cand['progress_pct']}% · avail {cand['availability']:.3f} · idle {cand['idle_hours']}h)"
                    )
                except Exception:
                    skipped += 1

        return {"status": "ok", "checked": len(torrents), "recovered": recovered, "skipped": skipped}
    finally:
        _stalled_recovery_lock.release()


_wrong_audio_lock = threading.Lock()
_wrong_audio_attempts = {}  # attempt_key -> list of epoch timestamps within 24h

_ORIG_LANG_ISO_MAP = {
    "english": frozenset({"en", "eng", "english"}),
    "french": frozenset({"fr", "fre", "fra", "french"}),
    "german": frozenset({"de", "ger", "deu", "german"}),
    "italian": frozenset({"it", "ita", "italian"}),
    "spanish": frozenset({"es", "spa", "spanish"}),
    "russian": frozenset({"ru", "rus", "russian"}),
    "turkish": frozenset({"tr", "tur", "turkish"}),
    "persian": frozenset({"fa", "per", "fas", "persian", "farsi"}),
    "korean": frozenset({"ko", "kor", "korean"}),
    "japanese": frozenset({"ja", "jpn", "japanese"}),
    "chinese": frozenset({"zh", "chi", "zho", "cmn", "yue", "chinese", "mandarin", "cantonese"}),
    "swedish": frozenset({"sv", "swe", "swedish"}),
    "finnish": frozenset({"fi", "fin", "finnish"}),
    "norwegian": frozenset({"no", "nor", "nob", "nno", "norwegian"}),
    "danish": frozenset({"da", "dan", "danish"}),
    "portuguese": frozenset({"pt", "por", "portuguese"}),
    "arabic": frozenset({"ar", "ara", "arabic"}),
    "hindi": frozenset({"hi", "hin", "hindi"}),
    "bengali": frozenset({"bn", "ben", "bengali"}),
    "dutch": frozenset({"nl", "dut", "nld", "dutch"}),
    "polish": frozenset({"pl", "pol", "polish"}),
    "czech": frozenset({"cs", "cze", "ces", "czech"}),
    "greek": frozenset({"el", "gre", "ell", "greek"}),
    "hebrew": frozenset({"he", "heb", "iw", "hebrew"}),
    "thai": frozenset({"th", "tha", "thai"}),
    "vietnamese": frozenset({"vi", "vie", "vietnamese"}),
    "indonesian": frozenset({"id", "ind", "indonesian"}),
    "romanian": frozenset({"ro", "rum", "ron", "romanian"}),
    "hungarian": frozenset({"hu", "hun", "hungarian"}),
    "ukrainian": frozenset({"uk", "ukr", "ukrainian"}),
    "icelandic": frozenset({"is", "ice", "isl", "icelandic"}),
    "catalan": frozenset({"ca", "cat", "catalan"}),
    "tamil": frozenset({"ta", "tam", "tamil"}),
    "telugu": frozenset({"te", "tel", "telugu"}),
    "malayalam": frozenset({"ml", "mal", "malayalam"}),
}
_UNSPECIFIED_AUDIO_TOKENS = frozenset({"", "und", "unknown", "zxx", "mul", "mis", "qaa", "none", "null"})


def _extract_media_info_audio_langs(media_info):
    """Extracts lowercase audio language codes from Sonarr or Radarr MediaInfo metadata."""
    if not isinstance(media_info, dict):
        return []
    raw_streams = media_info.get("audioStreams")
    if isinstance(raw_streams, list) and raw_streams:
        tokens = []
        for st in raw_streams:
            if isinstance(st, dict):
                tokens.append(str(st.get("language") or "").strip().lower())
            else:
                tokens.append(str(st or "").strip().lower())
        return tokens
    al = media_info.get("audioLanguages")
    if isinstance(al, list):
        tokens = []
        for item in al:
            if isinstance(item, dict):
                tokens.append(str(item.get("language") or item.get("name") or "").strip().lower())
            else:
                parts = re.split(r"[/,;]+", str(item or "").strip().lower())
                if parts == [""]:
                    tokens.append("")
                else:
                    tokens.extend(p.strip() for p in parts if p.strip())
        return tokens
    if isinstance(al, str):
        raw = al.strip().lower()
        if raw:
            return [p.strip() for p in re.split(r"[/,;]+", raw) if p.strip()]
    return []


def _is_confirmed_wrong_audio_file(orig_lang_name, media_info):
    """Returns True ONLY when every audio track is explicitly tagged and NONE matches original language."""
    lang_key = str(orig_lang_name or "").strip().lower()
    expected = _ORIG_LANG_ISO_MAP.get(lang_key)
    if not expected:
        return False
    langs = _extract_media_info_audio_langs(media_info)
    if not langs:
        return False
    if any(t in _UNSPECIFIED_AUDIO_TOKENS for t in langs):
        return False
    if any(t in expected for t in langs):
        return False
    return True


def _recent_wrong_audio_attempts(attempt_key, now_ts):
    recent = [ts for ts in _wrong_audio_attempts.get(attempt_key, []) if (now_ts - ts) < 86400.0]
    _wrong_audio_attempts[attempt_key] = recent
    return recent


def recover_wrong_audio_imports(max_retries_per_item=2, dry_run=False):
    """Detects mislabeled foreign-dubbed imports (zero original audio streams), blocklists the grab,
    deletes the dubbed file, keeps the item monitored, and triggers an original-language re-search."""
    summary = {"status": "ok", "movies_replaced": 0, "episodes_replaced": 0, "blocklisted": 0, "items": []}
    if not _wrong_audio_lock.acquire(blocking=False):
        return {"status": "busy", **summary}

    try:
        import features
        import podman_manager
        import radarr_sonarr_sync

        feats = features.get_features()
        if not feats.get("enable_downloads", True):
            return {"status": "skipped", "reason": "disabled", **summary}

        now_ts = time.time()

        # 1. Sonarr check
        skey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
        surl = "http://127.0.0.1:8989"
        if skey and radarr_sonarr_sync._is_service_online(surl, skey):
            sonarr_stub = podman_manager.get_container_mount_mode("media_center_sonarr") == "stub"
            try:
                series_list = radarr_sonarr_sync._api_request(surl, skey, "/api/v3/series", timeout=10) or []
            except Exception:
                series_list = []

            for s in series_list:
                if not isinstance(s, dict) or not s.get("id"):
                    continue
                sid = int(s["id"])
                ep_cnt = int((s.get("statistics") or {}).get("episodeFileCount") or 0)
                orig_name = str((s.get("originalLanguage") or {}).get("name") or "").strip()
                spath = str(s.get("path") or "")
                if ep_cnt <= 0 or not orig_name or orig_name.lower() not in _ORIG_LANG_ISO_MAP:
                    continue
                if sonarr_stub and (spath.startswith("/tv_external/") or spath.startswith("/series_external/")):
                    continue

                try:
                    ep_files = radarr_sonarr_sync._api_request(surl, skey, f"/api/v3/episodefile?seriesId={sid}", timeout=10) or []
                except Exception:
                    continue
                if not ep_files:
                    continue

                bad_efs = [ef for ef in ep_files if isinstance(ef, dict) and ef.get("id") and _is_confirmed_wrong_audio_file(orig_name, ef.get("mediaInfo"))]
                if not bad_efs:
                    continue

                try:
                    eps = radarr_sonarr_sync._api_request(surl, skey, f"/api/v3/episode?seriesId={sid}", timeout=10) or []
                except Exception:
                    eps = []

                ef_to_eps = {}
                for ep in eps:
                    if isinstance(ep, dict) and ep.get("episodeFileId"):
                        ef_to_eps.setdefault(int(ep["episodeFileId"]), []).append(ep)

                by_season = {}
                for ef in bad_efs:
                    ef_id = int(ef["id"])
                    matched_eps = ef_to_eps.get(ef_id) or []
                    if matched_eps:
                        snum = int(matched_eps[0].get("seasonNumber") if matched_eps[0].get("seasonNumber") is not None else ef.get("seasonNumber") or 0)
                    else:
                        snum = int(ef.get("seasonNumber") or 0)
                    bucket = by_season.setdefault(snum, {"ef_ids": [], "ep_ids": []})
                    bucket["ef_ids"].append(ef_id)
                    for ep in matched_eps:
                        if ep.get("id") and int(ep["id"]) not in bucket["ep_ids"]:
                            bucket["ep_ids"].append(int(ep["id"]))

                try:
                    hist_rows = radarr_sonarr_sync._api_request(surl, skey, f"/api/v3/history/series?seriesId={sid}&eventType=1", timeout=25) or []
                except Exception:
                    hist_rows = []

                for snum, bucket in sorted(by_season.items()):
                    attempt_key = f"sonarr:{sid}:{snum}"
                    if len(_recent_wrong_audio_attempts(attempt_key, now_ts)) >= max_retries_per_item:
                        continue

                    ep_set = set(bucket["ep_ids"])
                    seen_releases = set()
                    fail_hist_ids = []
                    for hr in hist_rows:
                        if not isinstance(hr, dict) or not hr.get("id"):
                            continue
                        h_ep = hr.get("episodeId")
                        if ep_set and (h_ep not in ep_set):
                            continue
                        rel_key = str(hr.get("downloadId") or hr.get("sourceTitle") or hr["id"])
                        if rel_key in seen_releases:
                            continue
                        seen_releases.add(rel_key)
                        fail_hist_ids.append(int(hr["id"]))
                        if len(fail_hist_ids) >= 3:
                            break

                    if not dry_run:
                        for hid in fail_hist_ids:
                            try:
                                radarr_sonarr_sync._api_request(surl, skey, f"/api/v3/history/failed/{hid}", method="POST", timeout=10)
                                summary["blocklisted"] += 1
                            except Exception:
                                pass
                        for ef_id in bucket["ef_ids"]:
                            try:
                                radarr_sonarr_sync._api_request(surl, skey, f"/api/v3/episodefile/{ef_id}", method="DELETE", timeout=20)
                                summary["episodes_replaced"] += 1
                            except Exception:
                                pass
                        if bucket["ep_ids"]:
                            try:
                                radarr_sonarr_sync._api_request(
                                    surl,
                                    skey,
                                    "/api/v3/episode/monitor",
                                    method="PUT",
                                    payload={"episodeIds": bucket["ep_ids"], "monitored": True},
                                    timeout=10,
                                )
                            except Exception:
                                pass
                        try:
                            if len(bucket["ep_ids"]) >= 2 or len(bucket["ef_ids"]) >= 2:
                                radarr_sonarr_sync._api_request(
                                    surl,
                                    skey,
                                    "/api/v3/command",
                                    method="POST",
                                    payload={"name": "SeasonSearch", "seriesId": sid, "seasonNumber": snum},
                                    timeout=10,
                                )
                            elif bucket["ep_ids"]:
                                radarr_sonarr_sync._api_request(
                                    surl,
                                    skey,
                                    "/api/v3/command",
                                    method="POST",
                                    payload={"name": "EpisodeSearch", "episodeIds": bucket["ep_ids"]},
                                    timeout=10,
                                )
                        except Exception:
                            pass
                        _wrong_audio_attempts.setdefault(attempt_key, []).append(now_ts)

                    summary["items"].append(f"{s.get('title', sid)} S{snum:02d}")
                    print(
                        f"🧹 [OrigAudioGuard] Replaced {len(bucket['ef_ids'])} dubbed episode file(s) for "
                        f"'{s.get('title')}' S{snum:02d} (expected {orig_name}; blocklisted & searching original)."
                    )

        # 2. Radarr check
        rkey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
        rurl = "http://127.0.0.1:7878"
        if rkey and radarr_sonarr_sync._is_service_online(rurl, rkey):
            radarr_stub = podman_manager.get_container_mount_mode("media_center_radarr") == "stub"
            try:
                movies = radarr_sonarr_sync._api_request(rurl, rkey, "/api/v3/movie", timeout=12) or []
            except Exception:
                movies = []

            for m in movies:
                if not isinstance(m, dict) or not m.get("id") or not m.get("hasFile"):
                    continue
                mf = m.get("movieFile") or {}
                mf_id = mf.get("id") or m.get("movieFileId")
                orig_name = str((m.get("originalLanguage") or {}).get("name") or "").strip()
                mpath = str(m.get("path") or "")
                if not mf_id or not orig_name or orig_name.lower() not in _ORIG_LANG_ISO_MAP:
                    continue
                if radarr_stub and mpath.startswith("/movies_external/"):
                    continue
                if not _is_confirmed_wrong_audio_file(orig_name, mf.get("mediaInfo")):
                    continue

                mid = int(m["id"])
                attempt_key = f"radarr:{mid}"
                if len(_recent_wrong_audio_attempts(attempt_key, now_ts)) >= max_retries_per_item:
                    continue

                try:
                    mhist = radarr_sonarr_sync._api_request(rurl, rkey, f"/api/v3/history/movie?movieId={mid}&eventType=1", timeout=25) or []
                except Exception:
                    mhist = []
                grab_hid = next((int(h["id"]) for h in mhist if isinstance(h, dict) and h.get("id")), None)

                if not dry_run:
                    if grab_hid is not None:
                        try:
                            radarr_sonarr_sync._api_request(rurl, rkey, f"/api/v3/history/failed/{grab_hid}", method="POST", timeout=10)
                            summary["blocklisted"] += 1
                        except Exception:
                            pass
                    try:
                        radarr_sonarr_sync._api_request(rurl, rkey, f"/api/v3/moviefile/{int(mf_id)}", method="DELETE", timeout=20)
                        summary["movies_replaced"] += 1
                    except Exception:
                        pass
                    if not m.get("monitored"):
                        try:
                            m_upd = dict(m)
                            m_upd["monitored"] = True
                            radarr_sonarr_sync._api_request(rurl, rkey, f"/api/v3/movie/{mid}", method="PUT", payload=m_upd, timeout=10)
                        except Exception:
                            pass
                    try:
                        radarr_sonarr_sync._api_request(
                            rurl,
                            rkey,
                            "/api/v3/command",
                            method="POST",
                            payload={"name": "MoviesSearch", "movieIds": [mid]},
                            timeout=10,
                        )
                    except Exception:
                        pass
                    _wrong_audio_attempts.setdefault(attempt_key, []).append(now_ts)

                summary["items"].append(str(m.get("title") or mid))
                print(
                    f"🧹 [OrigAudioGuard] Replaced dubbed movie '{m.get('title')}' "
                    f"(expected {orig_name}; blocklisted & searching original)."
                )

        return summary
    finally:
        _wrong_audio_lock.release()


_watched_cleanup_lock = threading.Lock()
MAINTENANCE_STATE_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "run",
    "maintenance_state.json",
)
_maintenance_state_lock = threading.Lock()


def load_maintenance_state():
    """Loads persisted last-run timestamps and summaries for maintenance tasks."""
    with _maintenance_state_lock:
        if os.path.exists(MAINTENANCE_STATE_FILE):
            try:
                import json
                with open(MAINTENANCE_STATE_FILE, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        return {}


def _save_maintenance_state(state):
    with _maintenance_state_lock:
        try:
            import json
            os.makedirs(os.path.dirname(MAINTENANCE_STATE_FILE), exist_ok=True)
            with open(MAINTENANCE_STATE_FILE, "w", encoding="utf-8") as fp:
                json.dump(state, fp, indent=2, ensure_ascii=False)
        except Exception:
            pass


def record_maintenance_run(task_key, status, summary=""):
    """Records a maintenance run timestamp, status, and human-readable summary."""
    state = load_maintenance_state()
    state[str(task_key)] = {
        "last_run_ts": int(time.time()),
        "last_status": str(status or "ok"),
        "last_summary": str(summary or ""),
    }
    _save_maintenance_state(state)


def get_maintenance_status():
    """Returns consolidated non-secret status for the Maintenance & Cleanup UI panel."""
    if watcher_instance:
        movie_action = getattr(watcher_instance, "watched_movie_action", _read_watched_movie_action())
        tv_action = getattr(watcher_instance, "watched_tv_action", _read_watched_tv_action())
        keep_rating = getattr(watcher_instance, "movie_keep_min_rating", _read_movie_keep_min_rating())
        tv_strategy = getattr(watcher_instance, "tv_download_strategy", _read_tv_download_strategy())
        tv_buffer = getattr(watcher_instance, "tv_prefetch_buffer", _read_tv_prefetch_buffer())
    else:
        movie_action = _read_watched_movie_action()
        tv_action = _read_watched_tv_action()
        keep_rating = _read_movie_keep_min_rating()
        tv_strategy = _read_tv_download_strategy()
        tv_buffer = _read_tv_prefetch_buffer()

    bz_status = {}
    try:
        import bazarr_archive
        bz_status = bazarr_archive.get_archive_status()
    except Exception:
        bz_status = {}

    excl_counts = {"movies": 0, "series": 0}
    try:
        import radarr_sonarr_sync
        sync_state = radarr_sonarr_sync.load_media_sync_state() or {}
        excl_counts = {
            "movies": len(sync_state.get("excluded_movies") or {}),
            "series": len(sync_state.get("excluded_series") or {}),
        }
    except Exception:
        pass

    return {
        "watched_media_action": movie_action,
        "watched_movie_action": movie_action,
        "movie_keep_min_rating": keep_rating,
        "watched_tv_action": tv_action,
        "tv_download_strategy": tv_strategy,
        "tv_prefetch_buffer": tv_buffer,
        "bazarr_archive": bz_status,
        "exclusions": excl_counts,
        "last_runs": load_maintenance_state(),
    }


def _empty_cleanup_summary(mode, status="ok", reason="", movie_mode=None, tv_mode=None, keep_rating=10):
    return {
        "status": status,
        "reason": reason,
        "mode": mode,
        "movie_mode": movie_mode or mode,
        "tv_mode": tv_mode or _map_legacy_tv_mode(mode),
        "movie_keep_min_rating": int(keep_rating),
        "movies_deleted": 0,
        "movies_protected": 0,
        "movies_excluded": 0,
        "episodes_deleted": 0,
        "seasons_unmonitored": 0,
        "shows_excluded": 0,
        "synced_pending_next_cycle": 0,
        "items": [],
    }


def _parse_iso_ts(iso_str):
    if not iso_str:
        return 0
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return 0


def _cleanup_watched_jellyfin(mode, delete_files, min_age, stub_mode, summary=None, movie_keep_min_rating=10):
    """Manages watched/favorited movies for Jellyfin users and mirrors cleanup/exclusion into Radarr."""
    if summary is None:
        summary = _empty_cleanup_summary(mode, movie_mode=mode, keep_rating=movie_keep_min_rating)
    try:
        from providers import JellyfinProvider
        import radarr_sonarr_sync

        prov = JellyfinProvider()
        if not prov.get_api_key() or not prov.is_online():
            summary["status"] = "skipped"
            summary["reason"] = "jellyfin_offline"
            return summary

        active_ids = prov.get_active_session_ids()
        movies = prov.get_watched_movies()
        if not movies:
            return summary

        now_ts = time.time()
        radarr_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
        radarr_online = bool(radarr_key and radarr_sonarr_sync._is_service_online("http://127.0.0.1:7878", radarr_key))
        radarr_movies = None
        if radarr_online:
            try:
                radarr_movies = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", radarr_key, "/api/v3/movie", timeout=5) or []
            except Exception:
                radarr_movies = []

        cleaned_any = False
        for item in movies:
            iid = str(item.get("item_id", ""))
            if not iid or iid in active_ids:
                continue
            tmdb_id = item.get("tmdb_id")
            imdb_id = item.get("imdb_id")
            watched = (item.get("view_count") or 0) > 0
            eff_rating = float(item.get("rating") or 0)
            is_fav = eff_rating > 0
            if not watched and not (mode == "delete_after_rating" and is_fav):
                continue
            if mode == "delete_after_rating" and not is_fav:
                continue
            ref_ts = max(item.get("last_viewed_ts") or 0, item.get("last_rated_ts") or 0, item.get("added_at") or 0)
            if ref_ts > 0 and (now_ts - ref_ts) < min_age:
                continue
            if not delete_files and tmdb_id and radarr_sonarr_sync.is_media_excluded("movie", tmdb_id=tmdb_id, imdb_id=imdb_id):
                continue

            if tmdb_id:
                radarr_sonarr_sync.exclude_and_purge_media(
                    "movie",
                    tmdb_id=tmdb_id,
                    imdb_id=imdb_id,
                    title=item.get("title", ""),
                    year=item.get("year", 0),
                    reason=f"jellyfin_watched_{mode}",
                    cancel_queue=delete_files,
                )
                summary["movies_excluded"] += 1
            if not delete_files:
                continue
            if radarr_online and radarr_movies is not None and tmdb_id:
                for rm in radarr_movies:
                    if rm.get("tmdbId") == tmdb_id:
                        rm_path = str(rm.get("path") or "")
                        if stub_mode and rm_path.startswith("/movies_external/"):
                            break
                        mf_id = (rm.get("movieFile") or {}).get("id") or rm.get("movieFileId")
                        if rm.get("monitored"):
                            rm["monitored"] = False
                            try:
                                radarr_sonarr_sync._api_request("http://127.0.0.1:7878", radarr_key, f"/api/v3/movie/{rm['id']}", method="PUT", payload=rm, timeout=6)
                            except Exception:
                                pass
                        if movie_keep_min_rating > 0 and eff_rating >= float(movie_keep_min_rating):
                            if mf_id:
                                summary["movies_protected"] += 1
                                summary["items"].append(f"Protected movie: {item.get('title', '')}")
                                print(f"⭐ [WatchedCleanup] Protected favorite Jellyfin movie ({eff_rating}/10 >= {movie_keep_min_rating}): {item.get('title')}")
                            break
                        if mf_id:
                            try:
                                radarr_sonarr_sync._api_request("http://127.0.0.1:7878", radarr_key, f"/api/v3/moviefile/{mf_id}", method="DELETE", timeout=8)
                                cleaned_any = True
                                summary["movies_deleted"] += 1
                                summary["items"].append(f"Movie: {item.get('title', '')}")
                                print(f"🧹 [WatchedCleanup] Jellyfin deleted & excluded watched movie: {item.get('title')}")
                            except Exception:
                                pass
                        break

        if cleaned_any and not stub_mode:
            prov.empty_trash("movies")
    except Exception as exc:
        summary["status"] = "error"
        summary["reason"] = str(exc)
    return summary


def _trakt_post_json(url, headers, payload, timeout=8):
    """Sends a JSON POST request to Trakt and returns True on HTTP 200/201/204."""
    import json
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status in (200, 201, 204)


def _sync_plex_trakt_tv_season(
    s_num,
    s_eps,
    season_rk,
    show_rk,
    plex_headers,
    trakt_headers,
    show_ids,
    plex_season_rating,
    trakt_season_rating,
    plex_show_rating,
    trakt_show_rating,
    used_show_rating,
    is_ep_watched_trakt_fn,
    delete_files,
    now_ts,
    show_sync_state,
):
    """Synchronizes episode watched status plus season/show ratings two-way between Plex and Trakt.
    Returns (ok, synced_to_plex_now)."""
    from datetime import datetime, timezone

    # 1. Push Plex -> Trakt before deleting any file
    if trakt_headers and show_ids:
        plex_only_eps = []
        for pep in s_eps:
            e_num = pep.get("index")
            if e_num is not None and int(pep.get("viewCount") or 0) > 0 and not is_ep_watched_trakt_fn(s_num, int(e_num)):
                w_ts = int(pep.get("lastViewedAt") or now_ts)
                plex_only_eps.append({
                    "number": int(e_num),
                    "watched_at": datetime.fromtimestamp(w_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                })
        if plex_only_eps:
            try:
                ok_h = _trakt_post_json(
                    "https://api.trakt.tv/sync/history",
                    trakt_headers,
                    {"shows": [{"ids": show_ids, "seasons": [{"number": int(s_num), "episodes": plex_only_eps}]}]},
                )
                if not ok_h and delete_files:
                    return False, False
            except Exception:
                if delete_files:
                    return False, False

        if plex_season_rating and not trakt_season_rating:
            try:
                score_int = max(1, min(10, int(round(float(plex_season_rating)))))
                ok_sr = _trakt_post_json(
                    "https://api.trakt.tv/sync/ratings",
                    trakt_headers,
                    {"shows": [{"ids": show_ids, "seasons": [{"number": int(s_num), "rating": score_int}]}]},
                )
                if not ok_sr and delete_files:
                    return False, False
            except Exception:
                if delete_files:
                    return False, False

        if used_show_rating and plex_show_rating and not trakt_show_rating and not show_sync_state.get("show_pushed"):
            try:
                score_int = max(1, min(10, int(round(float(plex_show_rating)))))
                ok_shr = _trakt_post_json(
                    "https://api.trakt.tv/sync/ratings",
                    trakt_headers,
                    {"shows": [{"ids": show_ids, "rating": score_int}]},
                )
                if not ok_shr and delete_files:
                    return False, False
                show_sync_state["show_pushed"] = True
            except Exception:
                if delete_files:
                    return False, False

    # 2. Pull Trakt -> Plex
    synced_to_plex_now = False
    for pep in s_eps:
        ep_rk = str(pep.get("ratingKey") or "")
        e_num = pep.get("index")
        if ep_rk and e_num is not None and int(pep.get("viewCount") or 0) <= 0 and is_ep_watched_trakt_fn(s_num, int(e_num)):
            try:
                sc_req = urllib.request.Request(
                    f"http://127.0.0.1:32400/:/scrobble?identifier=com.plexapp.plugins.library&key={ep_rk}",
                    headers=plex_headers,
                    method="GET",
                )
                urllib.request.urlopen(sc_req, timeout=5).close()
                synced_to_plex_now = True
            except Exception:
                if delete_files:
                    return False, synced_to_plex_now

    if trakt_season_rating and not plex_season_rating and season_rk:
        try:
            pr_req = urllib.request.Request(
                f"http://127.0.0.1:32400/:/rate?identifier=com.plexapp.plugins.library&key={season_rk}&rating={trakt_season_rating}",
                headers=plex_headers,
                method="PUT",
            )
            urllib.request.urlopen(pr_req, timeout=5).close()
            synced_to_plex_now = True
        except Exception:
            if delete_files:
                return False, synced_to_plex_now

    if used_show_rating and trakt_show_rating and not plex_show_rating and show_rk and not show_sync_state.get("show_pulled"):
        try:
            shr_req = urllib.request.Request(
                f"http://127.0.0.1:32400/:/rate?identifier=com.plexapp.plugins.library&key={show_rk}&rating={trakt_show_rating}",
                headers=plex_headers,
                method="PUT",
            )
            urllib.request.urlopen(shr_req, timeout=5).close()
            synced_to_plex_now = True
            show_sync_state["show_pulled"] = True
        except Exception:
            if delete_files:
                return False, synced_to_plex_now

    return True, synced_to_plex_now


def _mode_min_age(action_mode, ignore_min_age):
    if ignore_min_age:
        return 0
    if action_mode in ("delete_after_24h", "delete_episode_after_24h"):
        return 86400
    if action_mode in ("keep", "delete_after_rating", "delete_season_after_rating"):
        return 60
    return 600


def cleanup_watched_media(
    mode=None,
    ignore_min_age=False,
    movie_mode=None,
    tv_mode=None,
    movie_keep_min_rating=None,
):
    """Manages watched/rated movies (Radarr) and TV shows/seasons (Sonarr) across Plex & Trakt (or Jellyfin)
    with independent movie vs TV cleanup policies and favorite-movie rating protection."""
    if mode is not None:
        eff_movie_mode = movie_mode or str(mode).strip()
        eff_tv_mode = tv_mode or _map_legacy_tv_mode(mode)
    else:
        eff_movie_mode = movie_mode or _read_watched_movie_action()
        eff_tv_mode = tv_mode or _read_watched_tv_action()

    if eff_movie_mode not in _VALID_MOVIE_MODES:
        eff_movie_mode = "keep"
    if eff_tv_mode not in _VALID_TV_MODES:
        eff_tv_mode = "keep"

    try:
        eff_keep_min_rating = int(float(movie_keep_min_rating)) if movie_keep_min_rating is not None else _read_movie_keep_min_rating()
    except Exception:
        eff_keep_min_rating = _read_movie_keep_min_rating()
    if eff_keep_min_rating not in (0, 8, 9, 10):
        eff_keep_min_rating = 10

    summary = _empty_cleanup_summary(
        eff_movie_mode,
        movie_mode=eff_movie_mode,
        tv_mode=eff_tv_mode,
        keep_rating=eff_keep_min_rating,
    )
    if not _watched_cleanup_lock.acquire(blocking=False):
        summary["status"] = "busy"
        summary["reason"] = "already_running"
        return summary
    try:
        import json
        from datetime import datetime, timezone
        import radarr_sonarr_sync
        import podman_manager
        import features

        plex_stub_mode = (podman_manager.get_plex_disk_mode() == "stub")
        radarr_stub_mode = plex_stub_mode or (podman_manager.get_container_mount_mode("media_center_radarr") == "stub")
        sonarr_stub_mode = plex_stub_mode or (podman_manager.get_container_mount_mode("media_center_sonarr") == "stub")

        movie_delete_files = eff_movie_mode in ("delete_after_rating", "delete_after_24h", "delete_immediate")
        movie_min_age = _mode_min_age(eff_movie_mode, ignore_min_age)
        tv_delete_files = eff_tv_mode in ("delete_season_after_rating", "delete_episode_after_24h", "delete_episode_immediate")
        tv_min_age = _mode_min_age(eff_tv_mode, ignore_min_age)
        any_delete_files = movie_delete_files or tv_delete_files

        if features.get_features().get("media_server") == "jellyfin":
            _cleanup_watched_jellyfin(
                eff_movie_mode,
                movie_delete_files,
                movie_min_age,
                radarr_stub_mode,
                summary=summary,
                movie_keep_min_rating=eff_keep_min_rating,
            )
            if ignore_min_age or summary["movies_deleted"] or summary["movies_protected"] or summary["movies_excluded"]:
                record_maintenance_run(
                    "watched_cleanup",
                    summary["status"],
                    f"Film: -{summary['movies_deleted']} (korunan {summary['movies_protected']}, dışlama +{summary['movies_excluded']})",
                )
            return summary

        plex_token = _get_plex_token()
        if not plex_token:
            summary["status"] = "skipped"
            summary["reason"] = "plex_token_missing"
            return summary
        headers = {"X-Plex-Token": plex_token, "Accept": "application/json"}
        now_ts = time.time()

        # 1. Check active Plex streaming sessions so we NEVER touch a file or series currently being played
        active_keys = set()
        try:
            sreq = urllib.request.Request("http://127.0.0.1:32400/status/sessions", headers=headers)
            with urllib.request.urlopen(sreq, timeout=4) as sresp:
                sdata = json.loads(sresp.read().decode("utf-8"))
                for m in sdata.get("MediaContainer", {}).get("Metadata", []) or []:
                    for kname in ("ratingKey", "parentRatingKey", "grandparentRatingKey"):
                        if m.get(kname):
                            active_keys.add(str(m[kname]))
        except Exception:
            summary["status"] = "skipped"
            summary["reason"] = "plex_offline"
            return summary

        # Load Trakt credentials if available
        trakt_headers = radarr_sonarr_sync._get_trakt_headers()

        trakt_watched_tmdb = {}
        trakt_watched_imdb = {}
        trakt_ratings_tmdb = {}
        trakt_ratings_imdb = {}
        trakt_show_ratings_tvdb = {}
        trakt_show_ratings_imdb = {}
        trakt_season_ratings_tvdb = {}
        trakt_season_ratings_imdb = {}
        trakt_watched_eps_tvdb = {}
        trakt_watched_eps_imdb = {}
        if trakt_headers:
            try:
                tw_req = urllib.request.Request("https://api.trakt.tv/sync/watched/movies", headers=trakt_headers)
                with urllib.request.urlopen(tw_req, timeout=8) as tw_resp:
                    for entry in json.loads(tw_resp.read().decode("utf-8")) or []:
                        w_ts = _parse_iso_ts(entry.get("last_watched_at"))
                        m_ids = (entry.get("movie") or {}).get("ids") or {}
                        if m_ids.get("tmdb"):
                            trakt_watched_tmdb[int(m_ids["tmdb"])] = w_ts
                        if m_ids.get("imdb"):
                            trakt_watched_imdb[str(m_ids["imdb"])] = w_ts

                tr_req = urllib.request.Request("https://api.trakt.tv/sync/ratings/movies", headers=trakt_headers)
                with urllib.request.urlopen(tr_req, timeout=8) as tr_resp:
                    for entry in json.loads(tr_resp.read().decode("utf-8")) or []:
                        r_score = entry.get("rating")
                        r_ts = _parse_iso_ts(entry.get("rated_at"))
                        m_ids = (entry.get("movie") or {}).get("ids") or {}
                        if r_score:
                            pair = (int(r_score), r_ts)
                            if m_ids.get("tmdb"):
                                trakt_ratings_tmdb[int(m_ids["tmdb"])] = pair
                            if m_ids.get("imdb"):
                                trakt_ratings_imdb[str(m_ids["imdb"])] = pair

                trs_req = urllib.request.Request("https://api.trakt.tv/sync/ratings/shows", headers=trakt_headers)
                with urllib.request.urlopen(trs_req, timeout=8) as trs_resp:
                    for entry in json.loads(trs_resp.read().decode("utf-8")) or []:
                        r_score = entry.get("rating")
                        r_ts = _parse_iso_ts(entry.get("rated_at"))
                        s_ids = (entry.get("show") or {}).get("ids") or {}
                        if r_score:
                            pair = (int(r_score), r_ts)
                            if s_ids.get("tvdb"):
                                trakt_show_ratings_tvdb[int(s_ids["tvdb"])] = pair
                            if s_ids.get("imdb"):
                                trakt_show_ratings_imdb[str(s_ids["imdb"])] = pair

                trss_req = urllib.request.Request("https://api.trakt.tv/sync/ratings/seasons", headers=trakt_headers)
                with urllib.request.urlopen(trss_req, timeout=8) as trss_resp:
                    for entry in json.loads(trss_resp.read().decode("utf-8")) or []:
                        r_score = entry.get("rating")
                        r_ts = _parse_iso_ts(entry.get("rated_at"))
                        s_num = (entry.get("season") or {}).get("number")
                        s_ids = (entry.get("show") or {}).get("ids") or {}
                        if r_score and s_num is not None:
                            pair = (int(r_score), r_ts)
                            sn_int = int(s_num)
                            if s_ids.get("tvdb"):
                                trakt_season_ratings_tvdb[(int(s_ids["tvdb"]), sn_int)] = pair
                            if s_ids.get("imdb"):
                                trakt_season_ratings_imdb[(str(s_ids["imdb"]), sn_int)] = pair

                tws_req = urllib.request.Request("https://api.trakt.tv/sync/watched/shows", headers=trakt_headers)
                with urllib.request.urlopen(tws_req, timeout=8) as tws_resp:
                    for entry in json.loads(tws_resp.read().decode("utf-8")) or []:
                        s_ids = (entry.get("show") or {}).get("ids") or {}
                        s_tvdb = int(s_ids["tvdb"]) if s_ids.get("tvdb") else None
                        s_imdb = str(s_ids["imdb"]) if s_ids.get("imdb") else None
                        for se in entry.get("seasons") or []:
                            sn = se.get("number")
                            if sn is None:
                                continue
                            sn_int = int(sn)
                            for ep in se.get("episodes") or []:
                                en = ep.get("number")
                                if en is None:
                                    continue
                                ew_ts = _parse_iso_ts(ep.get("last_watched_at") or entry.get("last_watched_at"))
                                if s_tvdb:
                                    trakt_watched_eps_tvdb[(s_tvdb, sn_int, int(en))] = ew_ts
                                if s_imdb:
                                    trakt_watched_eps_imdb[(s_imdb, sn_int, int(en))] = ew_ts
            except Exception:
                if any_delete_files:
                    summary["status"] = "skipped"
                    summary["reason"] = "trakt_unreachable"
                    return summary  # Trakt configured but unreachable -> skip file deletion safely

        # 2. Fetch Plex library sections
        sec_req = urllib.request.Request("http://127.0.0.1:32400/library/sections", headers=headers)
        with urllib.request.urlopen(sec_req, timeout=5) as resp:
            sections = json.loads(resp.read().decode("utf-8")).get("MediaContainer", {}).get("Directory", []) or []

        radarr_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
        radarr_online = bool(radarr_key and radarr_sonarr_sync._is_service_online("http://127.0.0.1:7878", radarr_key))
        radarr_movies = None
        if radarr_online:
            try:
                radarr_movies = radarr_sonarr_sync._api_request("http://127.0.0.1:7878", radarr_key, "/api/v3/movie", timeout=5) or []
            except Exception:
                radarr_movies = []

        sonarr_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
        sonarr_online = bool(sonarr_key and radarr_sonarr_sync._is_service_online("http://127.0.0.1:8989", sonarr_key))
        sonarr_series = None
        if sonarr_online:
            try:
                sonarr_series = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", sonarr_key, "/api/v3/series", timeout=5) or []
            except Exception:
                sonarr_series = []

        for sec in sections:
            sec_type = sec.get("type")
            sec_key = sec.get("key")

            # =========================================================
            # MOVIES (Radarr + Plex + Trakt)
            # =========================================================
            if sec_type == "movie":
                cleaned_any_movie = False
                m_req = urllib.request.Request(f"http://127.0.0.1:32400/library/sections/{sec_key}/all?includeGuids=1", headers=headers)
                with urllib.request.urlopen(m_req, timeout=8) as mresp:
                    items = json.loads(mresp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []

                for item in items:
                    rk = str(item.get("ratingKey", ""))
                    if not rk or rk in active_keys:
                        continue

                    added_at = int(item.get("addedAt") or 0)
                    view_count = int(item.get("viewCount") or 0)
                    last_viewed = int(item.get("lastViewedAt") or 0)
                    last_rated = int(item.get("lastRatedAt") or 0)
                    plex_rating = item.get("userRating")

                    tmdb_id = None
                    imdb_id = None
                    plex_guid = str(item.get("guid") or "").rsplit("/", 1)[-1]
                    for g in item.get("Guid") or []:
                        gid = g.get("id", "")
                        if gid.startswith("tmdb://"):
                            try:
                                tmdb_id = int(gid.replace("tmdb://", ""))
                            except Exception:
                                pass
                        elif gid.startswith("imdb://"):
                            imdb_id = gid.replace("imdb://", "")

                    # In 'keep' mode, if already excluded as watched, skip in O(1) without extra API calls
                    if not movie_delete_files and tmdb_id and radarr_sonarr_sync.is_media_excluded("movie", tmdb_id=tmdb_id, imdb_id=imdb_id):
                        continue

                    trakt_watched_ts = trakt_watched_tmdb.get(tmdb_id) or trakt_watched_imdb.get(imdb_id) or 0
                    trakt_rating_pair = trakt_ratings_tmdb.get(tmdb_id) or trakt_ratings_imdb.get(imdb_id)
                    trakt_rating = trakt_rating_pair[0] if trakt_rating_pair else None
                    trakt_rated_ts = trakt_rating_pair[1] if trakt_rating_pair else 0

                    plex_watched = view_count > 0
                    trakt_watched = trakt_watched_ts > 0

                    plex_eligible = plex_watched and (now_ts - max(last_viewed, last_rated)) >= movie_min_age
                    trakt_watched_eligible = (
                        trakt_watched
                        and trakt_watched_ts >= (added_at - 86400)
                        and (now_ts - trakt_watched_ts) >= movie_min_age
                    )
                    trakt_rated_eligible = (
                        eff_movie_mode == "delete_after_rating"
                        and bool(trakt_rating)
                        and trakt_rated_ts >= (added_at - 86400)
                        and (now_ts - trakt_rated_ts) >= movie_min_age
                    )

                    if not (plex_eligible or trakt_watched_eligible or trakt_rated_eligible):
                        continue

                    if movie_delete_files and trakt_headers and not (tmdb_id or imdb_id):
                        continue

                    ids_obj = {}
                    if tmdb_id:
                        ids_obj["tmdb"] = tmdb_id
                    if imdb_id:
                        ids_obj["imdb"] = imdb_id

                    if eff_movie_mode == "delete_after_rating" and not plex_rating and not trakt_rating:
                        continue

                    # Two-way sync BEFORE Watchlist removal / file deletion
                    if trakt_headers and ids_obj:
                        if plex_watched and not trakt_watched:
                            try:
                                w_iso = datetime.fromtimestamp(last_viewed or now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                                if not _trakt_post_json("https://api.trakt.tv/sync/history", trakt_headers, {"movies": [{"watched_at": w_iso, "ids": ids_obj}]}) and movie_delete_files:
                                    continue
                            except Exception:
                                if movie_delete_files:
                                    continue

                        if plex_rating and not trakt_rating:
                            try:
                                score_int = max(1, min(10, int(round(float(plex_rating)))))
                                if not _trakt_post_json("https://api.trakt.tv/sync/ratings", trakt_headers, {"movies": [{"rating": score_int, "ids": ids_obj}]}) and movie_delete_files:
                                    continue
                            except Exception:
                                if movie_delete_files:
                                    continue

                    synced_to_plex_now = False
                    if (trakt_watched or trakt_rating) and not plex_watched:
                        try:
                            sc_req = urllib.request.Request(
                                f"http://127.0.0.1:32400/:/scrobble?identifier=com.plexapp.plugins.library&key={rk}",
                                headers=headers,
                                method="GET",
                            )
                            urllib.request.urlopen(sc_req, timeout=5).close()
                            synced_to_plex_now = True
                        except Exception:
                            if movie_delete_files:
                                continue

                    if trakt_rating and not plex_rating:
                        try:
                            pr_req = urllib.request.Request(
                                f"http://127.0.0.1:32400/:/rate?identifier=com.plexapp.plugins.library&key={rk}&rating={trakt_rating}",
                                headers=headers,
                                method="PUT",
                            )
                            urllib.request.urlopen(pr_req, timeout=5).close()
                            synced_to_plex_now = True
                        except Exception:
                            if movie_delete_files:
                                continue

                    if movie_delete_files and synced_to_plex_now:
                        if ignore_min_age:
                            time.sleep(0.5)
                        else:
                            summary["synced_pending_next_cycle"] += 1
                            continue  # Wait 1 cycle before deleting file so Plex persists watched+rating

                    # Always remove watched movie from BOTH Watchlists & add Radarr Import Exclusion
                    if tmdb_id:
                        radarr_sonarr_sync.exclude_and_purge_media(
                            "movie",
                            tmdb_id=tmdb_id,
                            imdb_id=imdb_id,
                            plex_guid=plex_guid,
                            title=item.get("title", ""),
                            year=item.get("year", 0),
                            reason=f"watched_{eff_movie_mode}",
                            cancel_queue=movie_delete_files,
                        )
                        summary["movies_excluded"] += 1
                    else:
                        radarr_sonarr_sync.remove_from_watchlists(
                            "movie", imdb_id=imdb_id, plex_guid=plex_guid, title=item.get("title", ""), year=item.get("year")
                        )

                    if not movie_delete_files:
                        continue  # 'keep' mode: file stays safely on disk, Watchlist + Exclusion are now clean!

                    eff_movie_rating = max(float(plex_rating or 0), float(trakt_rating or 0))

                    # Delete file & unmonitor via Radarr (unless protected favorite or stub mount)
                    if radarr_online and radarr_movies is not None and tmdb_id:
                        for rm in radarr_movies:
                            if rm.get("tmdbId") == tmdb_id:
                                rm_path = str(rm.get("path") or "")
                                if radarr_stub_mode and rm_path.startswith("/movies_external/"):
                                    break
                                mf_id = (rm.get("movieFile") or {}).get("id") or rm.get("movieFileId")
                                if rm.get("monitored"):
                                    rm["monitored"] = False
                                    try:
                                        radarr_sonarr_sync._api_request("http://127.0.0.1:7878", radarr_key, f"/api/v3/movie/{rm['id']}", method="PUT", payload=rm, timeout=6)
                                    except Exception:
                                        pass
                                if eff_keep_min_rating > 0 and eff_movie_rating >= float(eff_keep_min_rating):
                                    if mf_id:
                                        summary["movies_protected"] += 1
                                        summary["items"].append(f"Protected movie: {item.get('title', '')}")
                                        print(f"⭐ [WatchedCleanup] Protected favorite movie ({eff_movie_rating}/10 >= {eff_keep_min_rating}): {item.get('title')}")
                                    break
                                if mf_id:
                                    try:
                                        radarr_sonarr_sync._api_request("http://127.0.0.1:7878", radarr_key, f"/api/v3/moviefile/{mf_id}", method="DELETE", timeout=8)
                                        cleaned_any_movie = True
                                        summary["movies_deleted"] += 1
                                        summary["items"].append(f"Movie: {item.get('title', '')}")
                                        print(f"🧹 [WatchedCleanup] Deleted watched movie file, unmonitored & excluded: {item.get('title')}")
                                    except Exception as e:
                                        print(f"⚠️ [WatchedCleanup] Could not delete {item.get('title')}: {e}")
                                break

                if cleaned_any_movie and not plex_stub_mode:
                    try:
                        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:32400/library/sections/{sec_key}/refresh", headers=headers), timeout=4).close()
                        schedule_plex_empty_trash("movies", delay=8)
                    except Exception:
                        pass

            # =========================================================
            # TV SHOWS & SEASONS (Sonarr + Plex + Trakt)
            # =========================================================
            elif sec_type in ("show", "series"):
                cleaned_any_show = False
                s_req = urllib.request.Request(f"http://127.0.0.1:32400/library/sections/{sec_key}/all?includeGuids=1", headers=headers)
                with urllib.request.urlopen(s_req, timeout=8) as sresp:
                    shows = json.loads(sresp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []

                sonarr_by_tvdb = {int(s["tvdbId"]): s for s in (sonarr_series or []) if s.get("tvdbId")}
                sonarr_by_imdb = {str(s["imdbId"]): s for s in (sonarr_series or []) if s.get("imdbId")}

                for show in shows:
                    show_rk = str(show.get("ratingKey", ""))
                    if not show_rk or show_rk in active_keys:
                        continue

                    tvdb_id = None
                    imdb_id = None
                    tmdb_show_id = None
                    plex_guid = str(show.get("guid") or "").rsplit("/", 1)[-1]
                    for g in show.get("Guid") or []:
                        gid = g.get("id", "")
                        if gid.startswith("tvdb://"):
                            try:
                                tvdb_id = int(gid.replace("tvdb://", ""))
                            except Exception:
                                pass
                        elif gid.startswith("imdb://"):
                            imdb_id = gid.replace("imdb://", "")
                        elif gid.startswith("tmdb://"):
                            try:
                                tmdb_show_id = int(gid.replace("tmdb://", ""))
                            except Exception:
                                pass

                    show_ids = {}
                    if tvdb_id:
                        show_ids["tvdb"] = tvdb_id
                    if imdb_id:
                        show_ids["imdb"] = imdb_id
                    if tmdb_show_id:
                        show_ids["tmdb"] = tmdb_show_id

                    s_obj = (sonarr_by_tvdb.get(tvdb_id) if tvdb_id else None) or (sonarr_by_imdb.get(imdb_id) if imdb_id else None)
                    series_ended = bool(s_obj and str(s_obj.get("status") or "").lower() == "ended")

                    plex_show_rating = show.get("userRating")
                    plex_show_rated_ts = int(show.get("lastRatedAt") or 0)
                    trakt_s_pair = (trakt_show_ratings_tvdb.get(tvdb_id) if tvdb_id else None) or (trakt_show_ratings_imdb.get(imdb_id) if imdb_id else None)
                    trakt_show_rating = trakt_s_pair[0] if trakt_s_pair else None
                    trakt_show_rated_ts = trakt_s_pair[1] if trakt_s_pair else 0

                    # Fetch Plex seasons & episodes
                    seasons_by_num = {}
                    try:
                        se_req = urllib.request.Request(f"http://127.0.0.1:32400/library/metadata/{show_rk}/children", headers=headers)
                        with urllib.request.urlopen(se_req, timeout=8) as se_resp:
                            for s_item in json.loads(se_resp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []:
                                sn = s_item.get("index")
                                if sn is not None and int(sn) > 0:
                                    seasons_by_num[int(sn)] = s_item
                    except Exception:
                        seasons_by_num = {}

                    plex_eps = []
                    try:
                        ep_req = urllib.request.Request(f"http://127.0.0.1:32400/library/metadata/{show_rk}/allLeaves", headers=headers)
                        with urllib.request.urlopen(ep_req, timeout=8) as ep_resp:
                            plex_eps = json.loads(ep_resp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []
                    except Exception:
                        plex_eps = []

                    eps_by_season = {}
                    for pep in plex_eps:
                        s_num = pep.get("parentIndex")
                        e_num = pep.get("index")
                        if s_num is None or e_num is None or int(s_num) <= 0:
                            continue
                        eps_by_season.setdefault(int(s_num), []).append(pep)

                    def _trakt_ep_ts(sn, en):
                        if tvdb_id and (tvdb_id, sn, en) in trakt_watched_eps_tvdb:
                            return trakt_watched_eps_tvdb[(tvdb_id, sn, en)]
                        if imdb_id and (imdb_id, sn, en) in trakt_watched_eps_imdb:
                            return trakt_watched_eps_imdb[(imdb_id, sn, en)]
                        return 0

                    def _is_ep_watched_trakt(sn, en):
                        if tvdb_id and (tvdb_id, sn, en) in trakt_watched_eps_tvdb:
                            return True
                        if imdb_id and (imdb_id, sn, en) in trakt_watched_eps_imdb:
                            return True
                        return False

                    def _is_ep_watched_any(pep):
                        if int(pep.get("viewCount") or 0) > 0:
                            return True
                        sn = pep.get("parentIndex")
                        en = pep.get("index")
                        return (sn is not None and en is not None and _is_ep_watched_trakt(int(sn), int(en)))

                    present_eps = [ep for slist in eps_by_season.values() for ep in slist]
                    leaf_count = int(show.get("leafCount") or 0)
                    viewed_leaf_count = int(show.get("viewedLeafCount") or 0)
                    if present_eps:
                        all_present_watched = all(_is_ep_watched_any(ep) for ep in present_eps)
                    else:
                        all_present_watched = leaf_count > 0 and viewed_leaf_count >= leaf_count

                    eligible_se_ep = set()
                    eligible_full_seasons = set()
                    show_sync_state = {"show_pushed": False, "show_pulled": False}
                    show_rated_ts = max(
                        plex_show_rated_ts if plex_show_rating else 0,
                        int(trakt_show_rated_ts or 0) if trakt_show_rating else 0,
                    )

                    if tv_delete_files:
                        if eff_tv_mode == "delete_season_after_rating":
                            for s_num, s_eps in sorted(eps_by_season.items()):
                                s_meta = seasons_by_num.get(s_num) or {}
                                season_rk = str(s_meta.get("ratingKey") or "")
                                if season_rk and season_rk in active_keys:
                                    continue
                                if any(str(ep.get("ratingKey") or "") in active_keys for ep in s_eps):
                                    continue
                                if not all(_is_ep_watched_any(ep) for ep in s_eps):
                                    continue
                                if trakt_headers and not show_ids:
                                    continue

                                season_max_viewed = max(
                                    [max(int(ep.get("lastViewedAt") or 0), _trakt_ep_ts(s_num, int(ep["index"]))) for ep in s_eps] + [0]
                                )
                                season_max_added = max([int(ep.get("addedAt") or 0) for ep in s_eps] + [0])

                                plex_season_rating = s_meta.get("userRating")
                                plex_season_rated_ts = int(s_meta.get("lastRatedAt") or 0)
                                trakt_ss_pair = (
                                    (trakt_season_ratings_tvdb.get((tvdb_id, s_num)) if tvdb_id else None)
                                    or (trakt_season_ratings_imdb.get((imdb_id, s_num)) if imdb_id else None)
                                )
                                trakt_season_rating = trakt_ss_pair[0] if trakt_ss_pair else None
                                trakt_season_rated_ts = trakt_ss_pair[1] if trakt_ss_pair else 0

                                plex_season_ok = (
                                    bool(plex_season_rating)
                                    and (now_ts - max(season_max_viewed, plex_season_rated_ts)) >= tv_min_age
                                )
                                trakt_season_ok = (
                                    bool(trakt_season_rating)
                                    and (season_max_added == 0 or trakt_season_rated_ts >= (season_max_added - 86400))
                                    and (now_ts - max(season_max_viewed, trakt_season_rated_ts)) >= tv_min_age
                                )
                                show_trigger_ok = (
                                    bool(plex_show_rating or trakt_show_rating)
                                    and all_present_watched
                                    and (show_rated_ts == 0 or series_ended or season_max_added == 0 or show_rated_ts >= (season_max_added - 86400))
                                    and (now_ts - max(season_max_viewed, show_rated_ts)) >= tv_min_age
                                )

                                if not (plex_season_ok or trakt_season_ok or show_trigger_ok):
                                    continue

                                ok_sync, synced_to_plex_now = _sync_plex_trakt_tv_season(
                                    s_num=s_num,
                                    s_eps=s_eps,
                                    season_rk=season_rk,
                                    show_rk=show_rk,
                                    plex_headers=headers,
                                    trakt_headers=trakt_headers,
                                    show_ids=show_ids,
                                    plex_season_rating=plex_season_rating,
                                    trakt_season_rating=trakt_season_rating,
                                    plex_show_rating=plex_show_rating,
                                    trakt_show_rating=trakt_show_rating,
                                    used_show_rating=show_trigger_ok,
                                    is_ep_watched_trakt_fn=_is_ep_watched_trakt,
                                    delete_files=tv_delete_files,
                                    now_ts=now_ts,
                                    show_sync_state=show_sync_state,
                                )
                                if not ok_sync:
                                    continue
                                if synced_to_plex_now:
                                    if ignore_min_age:
                                        time.sleep(0.5)
                                    else:
                                        summary["synced_pending_next_cycle"] += 1
                                        continue

                                eligible_full_seasons.add(s_num)
                                for ep in s_eps:
                                    eligible_se_ep.add((s_num, int(ep["index"])))
                        else:
                            # Per-episode cleanup (delete_episode_after_24h / delete_episode_immediate):
                            # delete any watched episode exceeding tv_min_age without requiring rating or season end
                            for s_num, s_eps in sorted(eps_by_season.items()):
                                candidate_eps = []
                                for pep in s_eps:
                                    ep_rk = str(pep.get("ratingKey", ""))
                                    if not ep_rk or ep_rk in active_keys:
                                        continue
                                    if not _is_ep_watched_any(pep):
                                        continue
                                    e_int = int(pep["index"])
                                    lv = max(
                                        int(pep.get("lastViewedAt") or 0),
                                        _trakt_ep_ts(s_num, e_int),
                                    )
                                    if lv and (now_ts - lv) < tv_min_age:
                                        continue
                                    candidate_eps.append(pep)

                                if not candidate_eps:
                                    continue
                                if trakt_headers and not show_ids:
                                    continue

                                # Push Plex-watched episodes to Trakt before deleting
                                if trakt_headers and show_ids:
                                    plex_only_eps = []
                                    for pep in candidate_eps:
                                        e_int = int(pep["index"])
                                        if int(pep.get("viewCount") or 0) > 0 and not _is_ep_watched_trakt(s_num, e_int):
                                            w_ts = int(pep.get("lastViewedAt") or now_ts)
                                            plex_only_eps.append({
                                                "number": e_int,
                                                "watched_at": datetime.fromtimestamp(w_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                            })
                                    if plex_only_eps:
                                        try:
                                            if not _trakt_post_json(
                                                "https://api.trakt.tv/sync/history",
                                                trakt_headers,
                                                {"shows": [{"ids": show_ids, "seasons": [{"number": int(s_num), "episodes": plex_only_eps}]}]},
                                            ):
                                                continue
                                        except Exception:
                                            continue

                                season_elig = set()
                                for pep in candidate_eps:
                                    ep_rk = str(pep.get("ratingKey", ""))
                                    e_int = int(pep["index"])
                                    synced_ep_now = False
                                    if int(pep.get("viewCount") or 0) <= 0 and _is_ep_watched_trakt(s_num, e_int):
                                        try:
                                            sc_req = urllib.request.Request(
                                                f"http://127.0.0.1:32400/:/scrobble?identifier=com.plexapp.plugins.library&key={ep_rk}",
                                                headers=headers,
                                                method="GET",
                                            )
                                            urllib.request.urlopen(sc_req, timeout=5).close()
                                            synced_ep_now = True
                                        except Exception:
                                            continue
                                    if synced_ep_now and not ignore_min_age:
                                        summary["synced_pending_next_cycle"] += 1
                                        continue
                                    season_elig.add((s_num, e_int))

                                eligible_se_ep |= season_elig
                                if s_eps and len(season_elig) == len(s_eps):
                                    eligible_full_seasons.add(s_num)

                    # Whole-show Watchlist & Exclusion hygiene ONLY when ended & completely watched
                    all_seasons_eligible = bool(eps_by_season) and all(sn in eligible_full_seasons for sn in eps_by_season)
                    if series_ended and all_present_watched and (
                        eff_tv_mode != "delete_season_after_rating"
                        or bool(plex_show_rating or trakt_show_rating)
                        or all_seasons_eligible
                    ):
                        if tvdb_id and not radarr_sonarr_sync.is_media_excluded("show", tvdb_id=tvdb_id, imdb_id=imdb_id):
                            radarr_sonarr_sync.exclude_and_purge_media(
                                "show",
                                tvdb_id=tvdb_id,
                                imdb_id=imdb_id,
                                plex_guid=plex_guid,
                                title=show.get("title", ""),
                                year=show.get("year", 0),
                                reason=f"watched_{eff_tv_mode}",
                                cancel_queue=False,
                            )
                            summary["shows_excluded"] += 1

                    if not tv_delete_files or not sonarr_online or not s_obj or not eligible_se_ep:
                        continue
                    s_path_str = str(s_obj.get("path") or "")
                    if sonarr_stub_mode and (s_path_str.startswith("/tv_external/") or s_path_str.startswith("/series_external/")):
                        continue

                    try:
                        if eligible_full_seasons and isinstance(s_obj.get("seasons"), list):
                            seasons_changed = 0
                            for son_se in s_obj["seasons"]:
                                if son_se.get("seasonNumber") in eligible_full_seasons and son_se.get("monitored"):
                                    son_se["monitored"] = False
                                    seasons_changed += 1
                            if seasons_changed:
                                try:
                                    radarr_sonarr_sync._api_request(
                                        "http://127.0.0.1:8989",
                                        sonarr_key,
                                        f"/api/v3/series/{s_obj['id']}",
                                        method="PUT",
                                        payload=s_obj,
                                        timeout=6,
                                    )
                                    summary["seasons_unmonitored"] += seasons_changed
                                except Exception:
                                    pass

                        sonarr_eps = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", sonarr_key, f"/api/v3/episode?seriesId={s_obj['id']}", timeout=6) or []
                        unmon_ids = []
                        del_ef_ids = set()
                        for sep in sonarr_eps:
                            key_se = (int(sep.get("seasonNumber") or -1), int(sep.get("episodeNumber") or -1))
                            if key_se in eligible_se_ep:
                                if sep.get("monitored") and sep.get("id"):
                                    unmon_ids.append(int(sep["id"]))
                                if sep.get("episodeFileId"):
                                    del_ef_ids.add(int(sep["episodeFileId"]))

                        if unmon_ids:
                            radarr_sonarr_sync._api_request(
                                "http://127.0.0.1:8989",
                                sonarr_key,
                                "/api/v3/episode/monitor",
                                method="PUT",
                                payload={"episodeIds": unmon_ids, "monitored": False},
                                timeout=6,
                            )
                        deleted_here = 0
                        for ef_id in del_ef_ids:
                            try:
                                radarr_sonarr_sync._api_request("http://127.0.0.1:8989", sonarr_key, f"/api/v3/episodefile/{ef_id}", method="DELETE", timeout=6)
                                cleaned_any_show = True
                                deleted_here += 1
                            except Exception:
                                pass
                        if deleted_here:
                            summary["episodes_deleted"] += deleted_here
                            se_tags = ",".join(f"S{sn:02d}" for sn in sorted(eligible_full_seasons))
                            label_suffix = f" ({se_tags})" if se_tags else ""
                            summary["items"].append(f"Show: {show.get('title', '')}{label_suffix}")
                            print(f"🧹 [WatchedCleanup] Deleted {deleted_here} watched episode file(s) & unmonitored in Sonarr: {show.get('title')}{label_suffix}")
                    except Exception:
                        pass

                if cleaned_any_show and not plex_stub_mode:
                    try:
                        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:32400/library/sections/{sec_key}/refresh", headers=headers), timeout=4).close()
                        schedule_plex_empty_trash("series", delay=8)
                    except Exception:
                        pass

        if ignore_min_age or summary["movies_deleted"] or summary["movies_protected"] or summary["movies_excluded"] or summary["episodes_deleted"] or summary["seasons_unmonitored"] or summary["shows_excluded"]:
            rec_summary = (
                f"Film: -{summary['movies_deleted']} (korunan {summary['movies_protected']}, dışlama +{summary['movies_excluded']}), "
                f"Bölüm: -{summary['episodes_deleted']}, Sezon unmonitor: {summary['seasons_unmonitored']}"
            )
            record_maintenance_run("watched_cleanup", summary["status"], rec_summary)
        return summary
    except Exception as e:
        print(f"⚠️ [WatchedCleanup] Skipped: {e}")
        summary["status"] = "error"
        summary["reason"] = str(e)
        return summary
    finally:
        _watched_cleanup_lock.release()


_tv_prefetch_lock = threading.Lock()


def _collect_watched_tv_episodes_map(media_server="plex"):
    """Returns ({tvdb_id: set((s, e))}, {imdb_id: set((s, e))}, any_source_online)."""
    import json
    import radarr_sonarr_sync

    by_tvdb = {}
    by_imdb = {}
    any_online = False

    if media_server == "jellyfin":
        try:
            from providers import JellyfinProvider
            prov = JellyfinProvider()
            uid = prov._get_primary_user_id() if (prov.get_api_key() and prov.is_online()) else None
            if uid:
                any_online = True
                series_ids_map = {}
                s_url = f"http://127.0.0.1:{prov.port}/Users/{uid}/Items?IncludeItemTypes=Series&Recursive=true&Fields=ProviderIds"
                with urllib.request.urlopen(urllib.request.Request(s_url, headers=prov._headers()), timeout=8) as sresp:
                    for sit in (json.loads(sresp.read().decode("utf-8")) or {}).get("Items") or []:
                        sid = str(sit.get("Id") or "")
                        pids = sit.get("ProviderIds") or {}
                        tvdb_v = int(pids["Tvdb"]) if pids.get("Tvdb") else None
                        imdb_v = str(pids["Imdb"]) if pids.get("Imdb") else ""
                        if sid and (tvdb_v or imdb_v):
                            series_ids_map[sid] = (tvdb_v, imdb_v)

                ep_url = f"http://127.0.0.1:{prov.port}/Users/{uid}/Items?IncludeItemTypes=Episode&Recursive=true&Filters=IsPlayed&Fields=SeriesId"
                with urllib.request.urlopen(urllib.request.Request(ep_url, headers=prov._headers()), timeout=10) as eresp:
                    for ep in (json.loads(eresp.read().decode("utf-8")) or {}).get("Items") or []:
                        sn = ep.get("ParentIndexNumber")
                        en = ep.get("IndexNumber")
                        sid = str(ep.get("SeriesId") or "")
                        if sn is None or en is None or int(sn) <= 0 or int(en) <= 0 or sid not in series_ids_map:
                            continue
                        tvdb_v, imdb_v = series_ids_map[sid]
                        pair = (int(sn), int(en))
                        if tvdb_v:
                            by_tvdb.setdefault(tvdb_v, set()).add(pair)
                        if imdb_v:
                            by_imdb.setdefault(imdb_v, set()).add(pair)
        except Exception:
            pass
        return by_tvdb, by_imdb, any_online

    # Plex watched episodes
    plex_token = _get_plex_token()
    if plex_token:
        hdrs = {"X-Plex-Token": plex_token, "Accept": "application/json"}
        try:
            with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:32400/library/sections", headers=hdrs), timeout=5) as resp:
                sections = json.loads(resp.read().decode("utf-8")).get("MediaContainer", {}).get("Directory", []) or []
            any_online = True
            for sec in sections:
                if sec.get("type") not in ("show", "series"):
                    continue
                sec_key = sec.get("key")
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:32400/library/sections/{sec_key}/all?includeGuids=1", headers=hdrs), timeout=8) as sresp:
                    shows = json.loads(sresp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []
                for show in shows:
                    srk = str(show.get("ratingKey") or "")
                    if not srk or int(show.get("viewedLeafCount") or 0) <= 0:
                        continue
                    tvdb_id = None
                    imdb_id = ""
                    for g in show.get("Guid") or []:
                        gid = g.get("id", "")
                        if gid.startswith("tvdb://"):
                            try:
                                tvdb_id = int(gid.replace("tvdb://", ""))
                            except Exception:
                                pass
                        elif gid.startswith("imdb://"):
                            imdb_id = gid.replace("imdb://", "")
                    if not (tvdb_id or imdb_id):
                        continue
                    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:32400/library/metadata/{srk}/allLeaves", headers=hdrs), timeout=8) as eresp:
                        eps = json.loads(eresp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []
                    for ep in eps:
                        sn = ep.get("parentIndex")
                        en = ep.get("index")
                        if sn is not None and en is not None and int(sn) > 0 and int(en) > 0 and int(ep.get("viewCount") or 0) > 0:
                            pair = (int(sn), int(en))
                            if tvdb_id:
                                by_tvdb.setdefault(tvdb_id, set()).add(pair)
                            if imdb_id:
                                by_imdb.setdefault(imdb_id, set()).add(pair)
        except Exception:
            pass

    # Trakt watched shows union
    trakt_headers = radarr_sonarr_sync._get_trakt_headers()
    if trakt_headers:
        try:
            with urllib.request.urlopen(urllib.request.Request("https://api.trakt.tv/sync/watched/shows", headers=trakt_headers), timeout=8) as tresp:
                entries = json.loads(tresp.read().decode("utf-8")) or []
            any_online = True
            for entry in entries:
                s_ids = (entry.get("show") or {}).get("ids") or {}
                s_tvdb = int(s_ids["tvdb"]) if s_ids.get("tvdb") else None
                s_imdb = str(s_ids["imdb"]) if s_ids.get("imdb") else ""
                for se in entry.get("seasons") or []:
                    sn = se.get("number")
                    if sn is None or int(sn) <= 0:
                        continue
                    for ep in se.get("episodes") or []:
                        en = ep.get("number")
                        if en is None or int(en) <= 0:
                            continue
                        pair = (int(sn), int(en))
                        if s_tvdb:
                            by_tvdb.setdefault(s_tvdb, set()).add(pair)
                        if s_imdb:
                            by_imdb.setdefault(s_imdb, set()).add(pair)
        except Exception:
            pass

    return by_tvdb, by_imdb, any_online


def advance_tv_series_progress(strategy=None, prefetch_buffer=None):
    """Progressively monitors & searches the next TV season (or next N episodes in pilot mode)
    in Sonarr as the user watches through existing episodes."""
    eff_strategy = str(
        strategy
        or (watcher_instance.tv_download_strategy if watcher_instance else _read_tv_download_strategy())
    ).strip()
    try:
        buf = int(
            prefetch_buffer
            if prefetch_buffer is not None
            else (watcher_instance.tv_prefetch_buffer if watcher_instance else _read_tv_prefetch_buffer())
        )
    except Exception:
        buf = 3
    buf = max(1, min(10, buf))

    res = {
        "status": "ok",
        "reason": "",
        "strategy": eff_strategy,
        "seasons_monitored": 0,
        "episodes_monitored": 0,
        "items": [],
    }
    if eff_strategy not in ("first_season_progressive", "pilot_progressive"):
        res["status"] = "skipped"
        res["reason"] = "strategy_not_progressive"
        return res

    if not _tv_prefetch_lock.acquire(blocking=False):
        res["status"] = "busy"
        res["reason"] = "already_running"
        return res

    try:
        import features
        import radarr_sonarr_sync

        sonarr_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
        if not sonarr_key or not radarr_sonarr_sync._is_service_online("http://127.0.0.1:8989", sonarr_key):
            res["status"] = "skipped"
            res["reason"] = "sonarr_offline"
            return res

        ms = features.get_features().get("media_server", "plex")
        watched_by_tvdb, watched_by_imdb, source_online = _collect_watched_tv_episodes_map(media_server=ms)
        if not source_online:
            res["status"] = "skipped"
            res["reason"] = "media_source_offline"
            return res

        sonarr_series = radarr_sonarr_sync._api_request("http://127.0.0.1:8989", sonarr_key, "/api/v3/series", timeout=6) or []
        sync_state = radarr_sonarr_sync.load_media_sync_state()
        prefetched_seasons = sync_state.setdefault("prefetched_seasons", {})
        prefetched_episodes = sync_state.setdefault("prefetched_episodes", {})
        state_dirty = False
        now_ts = time.time()

        for s_obj in sonarr_series:
            if not s_obj.get("monitored"):
                continue
            tvdb_id = int(s_obj["tvdbId"]) if s_obj.get("tvdbId") else None
            imdb_id = str(s_obj.get("imdbId") or "")
            if radarr_sonarr_sync.is_media_excluded("show", tvdb_id=tvdb_id, imdb_id=imdb_id):
                continue

            watched_se = set()
            if tvdb_id and tvdb_id in watched_by_tvdb:
                watched_se |= watched_by_tvdb[tvdb_id]
            if imdb_id and imdb_id in watched_by_imdb:
                watched_se |= watched_by_imdb[imdb_id]
            watched_se = {(s, e) for (s, e) in watched_se if s > 0 and e > 0}
            if not watched_se:
                continue

            sonarr_eps = radarr_sonarr_sync._api_request(
                "http://127.0.0.1:8989",
                sonarr_key,
                f"/api/v3/episode?seriesId={s_obj['id']}",
                timeout=6,
            ) or []

            aired_eps = []
            for ep in sonarr_eps:
                sn = int(ep.get("seasonNumber") or 0)
                en = int(ep.get("episodeNumber") or 0)
                if sn <= 0 or en <= 0:
                    continue
                air_str = ep.get("airDateUtc") or ep.get("airDate") or ""
                air_ts = _parse_iso_ts(air_str) if air_str else 0
                if air_ts and air_ts > now_ts:
                    continue
                if not air_str and not ep.get("hasFile"):
                    continue
                aired_eps.append(ep)
            aired_eps.sort(key=lambda e: (int(e["seasonNumber"]), int(e["episodeNumber"])))
            if not aired_eps:
                continue

            show_key = str(tvdb_id or imdb_id or s_obj.get("id"))
            max_s, max_e = max(watched_se)

            if eff_strategy == "first_season_progressive":
                cur_eps = [ep for ep in aired_eps if int(ep["seasonNumber"]) == max_s]
                if not cur_eps:
                    continue
                watched_in_cur = sum(1 for ep in cur_eps if (max_s, int(ep["episodeNumber"])) in watched_se)
                remaining_in_cur = len(cur_eps) - watched_in_cur
                if remaining_in_cur <= 2 or (watched_in_cur / len(cur_eps)) >= 0.75:
                    next_s = max_s + 1
                    pf_key = f"{show_key}:{next_s}"
                    next_eps = [ep for ep in aired_eps if int(ep["seasonNumber"]) == next_s]
                    season_obj = next((se for se in (s_obj.get("seasons") or []) if se.get("seasonNumber") == next_s), None)
                    if not next_eps or pf_key in prefetched_seasons:
                        continue
                    if season_obj and season_obj.get("monitored"):
                        continue
                    if any((next_s, int(ep["episodeNumber"])) in watched_se or ep.get("hasFile") for ep in next_eps):
                        continue

                    if season_obj is not None:
                        season_obj["monitored"] = True
                        radarr_sonarr_sync._api_request(
                            "http://127.0.0.1:8989",
                            sonarr_key,
                            f"/api/v3/series/{s_obj['id']}",
                            method="PUT",
                            payload=s_obj,
                            timeout=6,
                        )
                    ep_ids = [int(ep["id"]) for ep in next_eps if ep.get("id")]
                    if ep_ids:
                        radarr_sonarr_sync._api_request(
                            "http://127.0.0.1:8989",
                            sonarr_key,
                            "/api/v3/episode/monitor",
                            method="PUT",
                            payload={"episodeIds": ep_ids, "monitored": True},
                            timeout=6,
                        )
                    radarr_sonarr_sync._api_request(
                        "http://127.0.0.1:8989",
                        sonarr_key,
                        "/api/v3/command",
                        method="POST",
                        payload={"name": "SeasonSearch", "seriesId": s_obj["id"], "seasonNumber": next_s},
                        timeout=6,
                    )
                    prefetched_seasons[pf_key] = int(now_ts)
                    state_dirty = True
                    res["seasons_monitored"] += 1
                    res["items"].append(f"{s_obj.get('title', '')} S{next_s:02d}")
                    print(f"📺 [TVPrefetch] Auto-monitored & searching next season: {s_obj.get('title')} S{next_s:02d}")

            elif eff_strategy == "pilot_progressive":
                ahead_eps = [ep for ep in aired_eps if (int(ep["seasonNumber"]), int(ep["episodeNumber"])) > (max_s, max_e)]
                window = ahead_eps[:buf]
                to_monitor = []
                for ep in window:
                    sn = int(ep["seasonNumber"])
                    en = int(ep["episodeNumber"])
                    ep_key = f"{show_key}:{sn}:{en}"
                    if ep.get("monitored") or ep.get("hasFile") or (sn, en) in watched_se or ep_key in prefetched_episodes:
                        continue
                    if ep.get("id"):
                        to_monitor.append(ep)

                if to_monitor:
                    ep_ids = [int(ep["id"]) for ep in to_monitor]
                    radarr_sonarr_sync._api_request(
                        "http://127.0.0.1:8989",
                        sonarr_key,
                        "/api/v3/episode/monitor",
                        method="PUT",
                        payload={"episodeIds": ep_ids, "monitored": True},
                        timeout=6,
                    )
                    radarr_sonarr_sync._api_request(
                        "http://127.0.0.1:8989",
                        sonarr_key,
                        "/api/v3/command",
                        method="POST",
                        payload={"name": "EpisodeSearch", "episodeIds": ep_ids},
                        timeout=6,
                    )
                    for ep in to_monitor:
                        sn = int(ep["seasonNumber"])
                        en = int(ep["episodeNumber"])
                        prefetched_episodes[f"{show_key}:{sn}:{en}"] = int(now_ts)
                        res["items"].append(f"{s_obj.get('title', '')} S{sn:02d}E{en:02d}")
                    state_dirty = True
                    res["episodes_monitored"] += len(to_monitor)
                    print(f"📺 [TVPrefetch] Auto-monitored {len(to_monitor)} next episode(s) for {s_obj.get('title')}")

        if state_dirty:
            radarr_sonarr_sync.save_media_sync_state(sync_state)
        return res
    except Exception as e:
        res["status"] = "error"
        res["reason"] = str(e)
        return res
    finally:
        _tv_prefetch_lock.release()


_music_cleanup_lock = threading.Lock()
_AUDIO_EXTS = {'.flac', '.mp3', '.m4a', '.ogg', '.opus', '.wav', '.aac', '.wma', '.alac', '.aiff', '.webm'}
_JUNK_FILES = {'cover.jpg', 'cover.png', 'cover.webp', 'folder.jpg', 'folder.png', 'thumbs.db', '.ds_store', 'desktop.ini'}


def cleanup_music_hygiene(music_dir=None):
    """Removes stale Aurral .tmp import leftovers, orphaned cover-only 'Unknown Album' folders,
    and completely empty folders under media/music (never touches _playlists or audio files)."""
    if not music_dir:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        music_dir = os.path.join(project_root, "media", "music")
    music_dir = os.path.abspath(music_dir)
    if not os.path.isdir(music_dir):
        return {"tmp_removed": 0, "dirs_removed": 0}

    now_ts = time.time()
    tmp_removed = 0
    dirs_removed = 0

    for root, dirs, files in os.walk(music_dir, topdown=False):
        rel = os.path.relpath(root, music_dir)
        if rel == '.' or rel.split(os.sep)[0].lower() == '_playlists':
            continue

        # 1. Remove stale .aurral-import-*.tmp files older than 10 minutes
        for f in list(files):
            if f.startswith('.aurral-import-') and f.endswith('.tmp'):
                fp = os.path.join(root, f)
                try:
                    if now_ts - os.path.getmtime(fp) > 600:
                        os.remove(fp)
                        tmp_removed += 1
                except Exception:
                    pass

        # 2. Check current directory contents
        try:
            remaining = os.listdir(root)
        except Exception:
            continue

        base_lower = os.path.basename(root).lower()
        if not remaining:
            try:
                os.rmdir(root)
                dirs_removed += 1
            except Exception:
                pass
        elif base_lower == 'unknown album':
            # Only delete Unknown Album folder if it contains NO subdirectories and NO audio files
            has_audio_or_subdir = False
            for item in remaining:
                ip = os.path.join(root, item)
                if os.path.isdir(ip):
                    has_audio_or_subdir = True
                    break
                ext = os.path.splitext(item)[1].lower()
                if ext in _AUDIO_EXTS or item.lower() not in _JUNK_FILES:
                    has_audio_or_subdir = True
                    break
            if not has_audio_or_subdir:
                try:
                    for item in remaining:
                        os.remove(os.path.join(root, item))
                    os.rmdir(root)
                    dirs_removed += 1
                except Exception:
                    pass

    if tmp_removed or dirs_removed:
        print(f"🧹 [MusicHygiene] Cleaned {tmp_removed} stale .tmp file(s) and {dirs_removed} empty/orphan folder(s).")
    return {"tmp_removed": tmp_removed, "dirs_removed": dirs_removed}


def _load_music_automation_config():
    """Loads music rating/cleanup preferences & optional user tokens from config.properties."""
    import configparser
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg_path = os.path.join(project_root, "config.properties")
    res = {
        "delete_disliked_music": True,
        "sync_music_ratings": True,
        "music_discovery_schedule": "weekly",
        "music_discovery_size": 20,
        "aurral_user_api_key": "",
        "listenbrainz_token": "",
    }
    try:
        cfg = configparser.ConfigParser()
        if os.path.exists(cfg_path):
            cfg.read(cfg_path, encoding="utf-8")
            res["delete_disliked_music"] = cfg.getboolean("automation", "delete_disliked_music", fallback=True)
            res["sync_music_ratings"] = cfg.getboolean("automation", "sync_music_ratings", fallback=True)
            sched = cfg.get("automation", "music_discovery_schedule", fallback="weekly").strip().lower()
            res["music_discovery_schedule"] = sched if sched in ("off", "daily", "weekly", "biweekly", "monthly") else "weekly"
            res["music_discovery_size"] = max(5, min(50, cfg.getint("automation", "music_discovery_size", fallback=20)))
            res["aurral_user_api_key"] = cfg.get("automation", "aurral_user_api_key", fallback="").strip()
            res["listenbrainz_token"] = cfg.get("automation", "listenbrainz_token", fallback="").strip()
    except Exception:
        pass
    return res


def _music_ratings_state_path():
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    run_dir = os.path.join(project_root, "run")
    os.makedirs(run_dir, exist_ok=True)
    return os.path.join(run_dir, "music_ratings_state.json")


def _load_music_ratings_state():
    import json
    p = _music_ratings_state_path()
    default_state = {"tracks": {}, "artist_feedback": {}, "disliked_artists": {}, "mbid_cache": {}}
    if not os.path.exists(p):
        return default_state
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        for k, v in default_state.items():
            if not isinstance(d.get(k), dict):
                d[k] = dict(v)
        return d
    except Exception:
        return default_state


def _save_music_ratings_state(state):
    import json
    p = _music_ratings_state_path()
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def _read_aurral_music_catalog():
    """Reads read-only lookup maps from aurral.db: general API key, path->track info, artist track counts, exclusions."""
    import sqlite3
    import json
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    adb = os.path.join(project_root, "services", "tools", "aurral", "config", "aurral.db")
    out = {
        "general_api_key": "",
        "by_path": {},            # path -> {track_id, identity_key, mbid, title, artist_name, artist_mbid}
        "artist_counts": {},      # lower(artist_name) -> int available tracks
        "artist_mbids": {},       # lower(artist_name) -> (artist_name, mbid)
        "excluded_artists": {},   # lower(artist_name) -> (artist_name, artist_mbid, count)
    }
    if not os.path.exists(adb):
        return out
    con = None
    try:
        con = sqlite3.connect(f"file:{adb}?mode=ro", uri=True, timeout=2.0)
        cur = con.cursor()
        row = cur.execute("SELECT value FROM settings WHERE key='integrations'").fetchone()
        if row and row[0]:
            integ = json.loads(row[0])
            ak = (integ.get("general") or {}).get("apiKey", "")
            if ak and not str(ak).startswith("AURRAL_ENC:"):
                out["general_api_key"] = str(ak).strip()

        for aname, ambid in cur.execute("SELECT name, mbid FROM library_artists WHERE name IS NOT NULL").fetchall():
            k = str(aname).strip().lower()
            if k:
                out["artist_mbids"][k] = (str(aname).strip(), str(ambid or "").strip())

        for path, tid, ikey, tmbid, ttitle, tartist, aartist, ambid in cur.execute("""
            SELECT mf.path, mf.track_id, lt.identity_key, lt.mbid, lt.title, lt.artist_name, la.name, la.mbid
            FROM library_media_files mf
            LEFT JOIN library_tracks lt ON mf.track_id = lt.id
            LEFT JOIN library_albums alb ON mf.album_id = alb.id
            LEFT JOIN library_artists la ON alb.artist_id = la.id
            WHERE mf.available = 1
        """).fetchall():
            aname = str(aartist or tartist or "").strip()
            akey = aname.lower()
            if akey:
                out["artist_counts"][akey] = out["artist_counts"].get(akey, 0) + 1
                if ambid and akey not in out["artist_mbids"]:
                    out["artist_mbids"][akey] = (aname, str(ambid).strip())
            out["by_path"][path] = {
                "track_id": tid,
                "identity_key": str(ikey or "").strip(),
                "mbid": str(tmbid or "").strip(),
                "title": str(ttitle or "").strip(),
                "artist_name": aname,
                "artist_mbid": str(ambid or "").strip(),
            }

        for aname, ambid in cur.execute(
            "SELECT artist_name, artist_mbid FROM library_monitoring_exclusions WHERE artist_name IS NOT NULL AND artist_name != ''"
        ).fetchall():
            clean_a = str(aname).strip()
            k = clean_a.lower()
            prev = out["excluded_artists"].get(k)
            cnt = (prev[2] + 1) if prev else 1
            best_mbid = str(ambid or "").strip() or (prev[1] if prev else "")
            out["excluded_artists"][k] = (clean_a, best_mbid, cnt)
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return out


def _lookup_listenbrainz_mbid(artist_name, track_title, state):
    """Best-effort public ListenBrainz metadata lookup for tracks without an embedded MBID (cached)."""
    import urllib.parse
    import json
    cache_key = f"{artist_name.strip().lower()}::{track_title.strip().lower()}"
    if cache_key in state["mbid_cache"]:
        return state["mbid_cache"][cache_key]
    mbid = ""
    try:
        qs = urllib.parse.urlencode({"artist_name": artist_name, "recording_name": track_title})
        req = urllib.request.Request(
            f"https://api.listenbrainz.org/1/metadata/lookup/?{qs}",
            headers={"User-Agent": "PodMedia/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            d = json.loads(resp.read().decode("utf-8"))
            mbid = str(d.get("recording_mbid") or "").strip()
    except Exception:
        mbid = ""
    state["mbid_cache"][cache_key] = mbid
    return mbid


def _send_listenbrainz_feedback(token, recording_mbid, score):
    """Sends official ListenBrainz recording feedback: score in {1 (Love), 0 (Neutral), -1 (Hate)}."""
    import json
    if not token or not recording_mbid:
        return False
    try:
        payload = json.dumps({"recording_mbid": recording_mbid, "score": int(score)}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.listenbrainz.org/1/feedback/recording-feedback",
            data=payload,
            headers={
                "Authorization": f"Token {token}",
                "Content-Type": "application/json",
                "User-Agent": "PodMedia/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status in (200, 201)
    except Exception as e:
        print(f"⚠️ [MusicRatings] ListenBrainz feedback failed ({recording_mbid}, score={score}): {e}")
        return False


def _set_aurral_favorite(user_api_key, song_identity_key, starred):
    """Stars or unstars a track in Aurral Favorites (natural 1.4x recommendation weight) as the user."""
    import json
    import urllib.parse
    if not user_api_key or not song_identity_key:
        return False
    try:
        song_id = "song:" + urllib.parse.quote(song_identity_key, safe="")
        payload = json.dumps({"ids": [song_id], "starred": bool(starred)}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:3001/api/library/favorites",
            data=payload,
            headers={"X-Api-Key": user_api_key, "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status in (200, 204)
    except Exception as e:
        print(f"⚠️ [MusicRatings] Aurral favorite ({starred}) failed for {song_identity_key}: {e}")
        return False


def _add_aurral_artist_less_like_this(user_api_key, artist_name, artist_mbid=""):
    """Sends surgical artist-only 'less_like_this' (empty tagContext so genres stay natural & undistorted)."""
    import json
    if not user_api_key or not artist_name:
        return None
    try:
        body = {
            "action": "less_like_this",
            "artistName": artist_name,
            "sourceContext": "podmedia_plexamp",
            "tagContext": [],
            "seedContext": [],
        }
        if artist_mbid:
            body["artistId"] = artist_mbid
        req = urllib.request.Request(
            "http://127.0.0.1:3001/api/discovery/feedback",
            data=json.dumps(body).encode("utf-8"),
            headers={"X-Api-Key": user_api_key, "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            fb = data.get("feedback") or {}
            return fb.get("id") or "synced"
    except Exception as e:
        print(f"⚠️ [MusicRatings] Aurral less_like_this failed for {artist_name}: {e}")
        return None


def _remove_aurral_discovery_feedback(user_api_key, feedback_id):
    """Removes a previously added Aurral discovery feedback entry when the user later likes that artist."""
    if not user_api_key or not feedback_id or feedback_id == "synced":
        return False
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:3001/api/discovery/feedback/{feedback_id}",
            headers={"X-Api-Key": user_api_key, "Accept": "application/json"},
            method="DELETE",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status in (200, 204)
    except Exception:
        return False


def _is_aurral_online():
    try:
        req = urllib.request.Request("http://127.0.0.1:3001/api/health")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status < 500
    except Exception:
        try:
            req = urllib.request.Request("http://127.0.0.1:3001/")
            with urllib.request.urlopen(req, timeout=2) as resp:
                return resp.status < 500
        except Exception:
            return False


def sync_music_ratings_and_recommendations(
    delete_disliked=None,
    sync_ratings=None,
    delete_below_rating=4.0,
    music_dir=None,
    force_empty_trash=False,
):
    """Natural, algorithm-friendly Plexamp -> Aurral + ListenBrainz rating & recommendation engine:
    - >= 4★ (8.0-10.0): ListenBrainz Love (+1) + Aurral Favorites star (natural 1.4x boost); clears prior artist less_like_this.
    - 2★ - 3.5★ (4.0-7.0): Kept on disk; ListenBrainz Neutral (0) if previously non-zero; unstarred in Aurral.
    - < 2★ (0.5★, 1★, 1.5★ / userRating < 4.0): ListenBrainz Hate (-1), deleted via Aurral API (+monitoring exclusion),
      Plex Music trash purged, and artist-only 'less_like_this' (tagContext=[], preserving genres!) ONLY if the artist
      has no remaining library tracks and no loved tracks.
    """
    if not _music_cleanup_lock.acquire(blocking=False):
        return {"status": "busy", "deleted": [], "lb_synced": 0, "aurral_starred": 0, "artist_feedback": 0}

    deleted_items = []
    lb_synced = 0
    aurral_fav_synced = 0
    artist_fb_synced = 0
    skipped_aurral_offline = 0

    try:
        import json
        cfg = _load_music_automation_config()
        if delete_disliked is None:
            delete_disliked = cfg["delete_disliked_music"]
        if sync_ratings is None:
            sync_ratings = cfg["sync_music_ratings"]
        user_api_key = cfg["aurral_user_api_key"]
        lb_token = cfg["listenbrainz_token"]

        plex_token = _get_plex_token()
        if not plex_token:
            return {"status": "no_plex_token", "deleted": []}
        headers = {"X-Plex-Token": plex_token, "Accept": "application/json"}

        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if not music_dir:
            music_dir = os.path.join(project_root, "media", "music")
        music_dir = os.path.abspath(music_dir)

        # 1. Active Plex sessions (never delete a track currently playing)
        active_keys = set()
        try:
            s_req = urllib.request.Request("http://127.0.0.1:32400/status/sessions", headers=headers)
            with urllib.request.urlopen(s_req, timeout=4) as sresp:
                sdata = json.loads(sresp.read().decode("utf-8"))
                for m in sdata.get("MediaContainer", {}).get("Metadata", []) or []:
                    if m.get("ratingKey"):
                        active_keys.add(str(m["ratingKey"]))
        except Exception:
            return {"status": "plex_offline", "deleted": []}

        music_sec = _get_plex_section_id("music")
        if not music_sec:
            return {"status": "no_music_section", "deleted": []}

        t_req = urllib.request.Request(
            f"http://127.0.0.1:32400/library/sections/{music_sec}/all?type=10",
            headers=headers,
        )
        with urllib.request.urlopen(t_req, timeout=10) as tresp:
            tracks = json.loads(tresp.read().decode("utf-8")).get("MediaContainer", {}).get("Metadata", []) or []

        catalog = _read_aurral_music_catalog()
        state = _load_music_ratings_state()
        state_dirty = False
        aurral_online = None
        delete_api_key = user_api_key or catalog["general_api_key"]

        # Track per-artist loved counts from current Plex library
        artist_loved_counts = {}

        for item in tracks:
            rk = str(item.get("ratingKey", ""))
            if not rk:
                continue
            rating = item.get("userRating")
            if rating is None:
                continue
            try:
                rating_val = float(rating)
            except Exception:
                continue
            if rating_val <= 0.0:
                continue

            part_files = []
            for media_obj in item.get("Media") or []:
                for part in media_obj.get("Part") or []:
                    fp = part.get("file")
                    if fp and fp.startswith("/media/music/"):
                        part_files.append(fp)
            if not part_files:
                continue

            artist_name = str(item.get("grandparentTitle") or item.get("originalTitle") or "").strip()
            track_title = str(item.get("title") or "").strip()
            label = f"{artist_name} - {track_title}".strip(" -")
            artist_key = artist_name.lower()

            # Classify rating naturally
            is_loved = rating_val >= 8.0                      # >= 4★ (4★, 4.5★, 5★)
            is_disliked = rating_val < float(delete_below_rating)  # < 2★ (0.5★, 1★, 1.5★)
            desired_lb = 1 if is_loved else (-1 if is_disliked else 0)
            desired_star = True if is_loved else False

            if is_loved and artist_key:
                artist_loved_counts[artist_key] = artist_loved_counts.get(artist_key, 0) + 1

            for container_path in part_files:
                rel_path = container_path[len("/media/music/"):].replace("/", os.sep)
                host_path = os.path.abspath(os.path.join(music_dir, rel_path))
                if not host_path.startswith(music_dir + os.sep):
                    continue

                aurral_meta = catalog["by_path"].get(container_path) or {}
                aurral_track_id = aurral_meta.get("track_id")
                song_ikey = aurral_meta.get("identity_key", "")
                mbid = aurral_meta.get("mbid", "")
                eff_artist = aurral_meta.get("artist_name") or artist_name
                eff_artist_mbid = aurral_meta.get("artist_mbid") or ""
                eff_artist_key = eff_artist.lower()

                prev = state["tracks"].get(container_path) or {}

                # A) ListenBrainz Recording Feedback (+1 Love, 0 Neutral if previously non-zero, -1 Hate)
                if sync_ratings and lb_token:
                    prev_lb = prev.get("lb_score")
                    should_send_lb = (desired_lb != 0 and prev_lb != desired_lb) or (desired_lb == 0 and prev_lb in (1, -1))
                    if should_send_lb:
                        if not mbid and eff_artist and track_title:
                            mbid = _lookup_listenbrainz_mbid(eff_artist, track_title, state)
                            state_dirty = True
                        if mbid and _send_listenbrainz_feedback(lb_token, mbid, desired_lb):
                            prev["lb_score"] = desired_lb
                            prev["mbid"] = mbid
                            lb_synced += 1
                            state_dirty = True
                            print(f"🎵 [MusicRatings] ListenBrainz feedback ({desired_lb:+d}): {label}")

                # B) Aurral Favorites Star (natural 1.4x weight for >= 4★; unstar if downgraded)
                if sync_ratings and user_api_key and song_ikey and not is_disliked:
                    prev_star = prev.get("aurral_starred")
                    should_send_star = (desired_star and prev_star is not True) or (not desired_star and prev_star is True)
                    if should_send_star:
                        if aurral_online is None:
                            aurral_online = _is_aurral_online()
                        if aurral_online and _set_aurral_favorite(user_api_key, song_ikey, desired_star):
                            prev["aurral_starred"] = desired_star
                            aurral_fav_synced += 1
                            state_dirty = True
                            print(f"⭐ [MusicRatings] Aurral favorite ({'starred' if desired_star else 'unstarred'}): {label}")

                # Persist rating snapshot for kept tracks
                if not is_disliked:
                    if prev.get("rating") != rating_val:
                        prev["rating"] = rating_val
                        prev["artist_name"] = eff_artist
                        prev["track_title"] = track_title
                        state["tracks"][container_path] = prev
                        state_dirty = True
                    continue

                # C) Disliked (< 2★): unstar if starred, then delete & exclude if enabled and not playing
                if rk in active_keys:
                    continue

                if user_api_key and song_ikey and prev.get("aurral_starred") is True:
                    if aurral_online is None:
                        aurral_online = _is_aurral_online()
                    if aurral_online:
                        _set_aurral_favorite(user_api_key, song_ikey, False)

                if not delete_disliked:
                    prev["rating"] = rating_val
                    state["tracks"][container_path] = prev
                    state_dirty = True
                    continue

                deleted_ok = False
                if aurral_track_id is not None and delete_api_key:
                    if aurral_online is None:
                        aurral_online = _is_aurral_online()
                    if not aurral_online:
                        skipped_aurral_offline += 1
                        continue
                    try:
                        del_req = urllib.request.Request(
                            f"http://127.0.0.1:3001/api/library/tracks/{aurral_track_id}",
                            headers={"X-Api-Key": delete_api_key, "Accept": "application/json"},
                            method="DELETE",
                        )
                        with urllib.request.urlopen(del_req, timeout=15) as dresp:
                            if dresp.status in (200, 204):
                                deleted_ok = True
                                print(f"👎 [MusicCleanup] Deleted <2★ track via Aurral (+excluded, rating={rating_val}): {label}")
                    except Exception as e:
                        print(f"⚠️ [MusicCleanup] Aurral delete failed for {label} (id={aurral_track_id}): {e}")
                elif os.path.exists(host_path):
                    try:
                        os.remove(host_path)
                        deleted_ok = True
                        print(f"👎 [MusicCleanup] Deleted <2★ untracked file (rating={rating_val}): {label}")
                    except Exception as e:
                        print(f"⚠️ [MusicCleanup] File delete failed for {label}: {e}")

                if deleted_ok:
                    deleted_items.append({"label": label, "rating": rating_val, "path": container_path})
                    state["tracks"].pop(container_path, None)
                    if eff_artist_key:
                        if eff_artist_key in catalog["artist_counts"]:
                            catalog["artist_counts"][eff_artist_key] = max(0, catalog["artist_counts"][eff_artist_key] - 1)
                        d_entry = state["disliked_artists"].get(eff_artist_key) or {
                            "artist_name": eff_artist,
                            "artist_mbid": eff_artist_mbid,
                            "count": 0,
                        }
                        d_entry["count"] = int(d_entry.get("count", 0)) + 1
                        if eff_artist_mbid:
                            d_entry["artist_mbid"] = eff_artist_mbid
                        state["disliked_artists"][eff_artist_key] = d_entry
                    state_dirty = True

        # D) Surgical artist-only Aurral Discovery 'less_like_this' (tagContext=[] so genres are never distorted!)
        #    - Applied ONLY when an artist has disliked/excluded track(s), 0 remaining library tracks, and 0 loved tracks.
        #    - Automatically removed if the user later loves (>= 4★) any track by that artist.
        if sync_ratings and user_api_key:
            # Merge already-excluded artists (e.g. John Coltrane) with state['disliked_artists']
            candidate_disliked = dict(state["disliked_artists"])
            for akey, (aname, ambid, cnt) in catalog["excluded_artists"].items():
                if akey not in candidate_disliked:
                    candidate_disliked[akey] = {"artist_name": aname, "artist_mbid": ambid, "count": cnt}

            all_artist_keys = set(candidate_disliked.keys()) | set(state["artist_feedback"].keys()) | set(artist_loved_counts.keys())
            for akey in all_artist_keys:
                loved_n = artist_loved_counts.get(akey, 0)
                remaining_n = catalog["artist_counts"].get(akey, 0)
                is_disliked_artist = akey in candidate_disliked
                existing_fb = state["artist_feedback"].get(akey)

                want_less = bool(is_disliked_artist and loved_n == 0 and remaining_n == 0)
                if want_less and not existing_fb:
                    if aurral_online is None:
                        aurral_online = _is_aurral_online()
                    if aurral_online:
                        info = candidate_disliked[akey]
                        aname = info.get("artist_name") or catalog["artist_mbids"].get(akey, (akey, ""))[0]
                        ambid = info.get("artist_mbid") or catalog["artist_mbids"].get(akey, ("", ""))[1]
                        fb_id = _add_aurral_artist_less_like_this(user_api_key, aname, ambid)
                        if fb_id:
                            state["artist_feedback"][akey] = {"action": "less_like_this", "feedback_id": fb_id, "artist_name": aname}
                            artist_fb_synced += 1
                            state_dirty = True
                            print(f"🎯 [MusicRatings] Aurral discovery 'less_like_this' (artist-only): {aname}")
                elif not want_less and existing_fb and loved_n > 0:
                    if aurral_online is None:
                        aurral_online = _is_aurral_online()
                    if aurral_online:
                        _remove_aurral_discovery_feedback(user_api_key, existing_fb.get("feedback_id"))
                        state["artist_feedback"].pop(akey, None)
                        artist_fb_synced += 1
                        state_dirty = True
                        print(f"🎯 [MusicRatings] Cleared Aurral 'less_like_this' after >=4★ rating: {existing_fb.get('artist_name', akey)}")

        if state_dirty:
            _save_music_ratings_state(state)

        hygiene = cleanup_music_hygiene(music_dir)
        if deleted_items or force_empty_trash or hygiene["dirs_removed"] or hygiene["tmp_removed"]:
            try:
                urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:32400/library/sections/{music_sec}/refresh", headers=_plex_headers()),
                    timeout=5,
                ).close()
            except Exception:
                pass
            schedule_plex_empty_trash("music", delay=6)

        return {
            "status": "ok",
            "deleted": deleted_items,
            "lb_synced": lb_synced,
            "aurral_favorites_synced": aurral_fav_synced,
            "artist_feedback_synced": artist_fb_synced,
            "skipped_aurral_offline": skipped_aurral_offline,
            "has_listenbrainz_token": bool(lb_token),
            "has_aurral_user_key": bool(user_api_key),
            "hygiene": hygiene,
        }
    except Exception as e:
        print(f"⚠️ [MusicRatings] Skipped: {e}")
        return {"status": "error", "error": str(e), "deleted": deleted_items}
    finally:
        _music_cleanup_lock.release()


def cleanup_disliked_music_tracks(max_rating=3.9, music_dir=None, force_empty_trash=False):
    """Backward-compatible wrapper invoking the unified music rating sync & <2★ cleanup engine."""
    return sync_music_ratings_and_recommendations(
        delete_below_rating=float(max_rating) + 0.1 if float(max_rating) < 4.0 else float(max_rating),
        music_dir=music_dir,
        force_empty_trash=force_empty_trash,
    )


_music_discovery_lock = threading.Lock()
_DISCOVERY_INTERVALS = {
    "daily": 86400,
    "weekly": 7 * 86400,
    "biweekly": 14 * 86400,
    "monthly": 30 * 86400,
}


def run_scheduled_music_discovery(force=False):
    """Automatically refreshes & downloads Aurral recommendation Flows and auto-sync playlists
    on a configurable schedule (default: weekly), catching up cleanly even when Music Mode is not 24/7."""
    if not _music_discovery_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        import json
        cfg = _load_music_automation_config()
        schedule = cfg["music_discovery_schedule"]
        size = cfg["music_discovery_size"]
        if not force and schedule == "off":
            return {"status": "disabled"}

        interval_sec = _DISCOVERY_INTERVALS.get(schedule, 7 * 86400)
        state = _load_music_ratings_state()
        last_ts = float(state.get("last_discovery_run_ts") or 0)
        now_ts = time.time()

        if not force and last_ts > 0 and (now_ts - last_ts) < interval_sec:
            return {"status": "not_due", "next_in_hours": round((interval_sec - (now_ts - last_ts)) / 3600, 1)}

        if not _is_aurral_online():
            return {"status": "aurral_offline"}

        catalog = _read_aurral_music_catalog()
        user_key = cfg["aurral_user_api_key"]
        api_key = user_key or catalog["general_api_key"]
        if not api_key:
            return {"status": "no_api_key"}

        headers = {"X-Api-Key": api_key, "Content-Type": "application/json", "Accept": "application/json"}

        # 1. Inspect existing Aurral Flows & static playlists
        st_req = urllib.request.Request("http://127.0.0.1:3001/api/playlists/status", headers=headers)
        with urllib.request.urlopen(st_req, timeout=10) as sresp:
            st_data = json.loads(sresp.read().decode("utf-8"))

        flows = st_data.get("flows") or []
        static_pls = st_data.get("staticPlaylists") or []
        triggered_flows = []
        created_flow = None
        synced_playlists = []
        note = ""

        # 2. Trigger existing enabled Flows; if none exist and user API key is set, create Discover Weekly Flow
        enabled_flows = [f for f in flows if f.get("enabled") is not False]
        if not flows and user_key:
            try:
                c_body = json.dumps({
                    "templateId": "discover-weekly",
                    "name": "Discover Weekly",
                    "autoDownload": True,
                    "size": size,
                }).encode("utf-8")
                c_req = urllib.request.Request("http://127.0.0.1:3001/api/playlists/flows", data=c_body, headers=headers, method="POST")
                with urllib.request.urlopen(c_req, timeout=15) as cresp:
                    cdata = json.loads(cresp.read().decode("utf-8"))
                    flow_obj = cdata.get("flow") or {}
                    if flow_obj.get("id"):
                        created_flow = flow_obj.get("name") or "Discover Weekly"
                        enabled_flows = [flow_obj]
                        # Ensure enabled & target size applied
                        try:
                            en_req = urllib.request.Request(
                                f"http://127.0.0.1:3001/api/playlists/flows/{flow_obj['id']}/enabled",
                                data=json.dumps({"enabled": True}).encode("utf-8"),
                                headers=headers,
                                method="PUT",
                            )
                            urllib.request.urlopen(en_req, timeout=8).close()
                        except Exception:
                            pass
            except Exception as e:
                print(f"⚠️ [MusicDiscovery] Could not create Discover Weekly flow: {e}")
        elif not flows and not user_key:
            note = "Discover Weekly Flow oluşturmak için Aurral Kullanıcı API Anahtarı girin (şimdilik mevcut playlistler eşitlendi)."

        for fl in enabled_flows:
            fid = fl.get("id")
            if not fid:
                continue
            try:
                # Ensure autoDownload & updated size are respected
                if fl.get("autoDownload") is False or int(fl.get("size") or 0) != size:
                    try:
                        u_req = urllib.request.Request(
                            f"http://127.0.0.1:3001/api/playlists/flows/{fid}",
                            data=json.dumps({"autoDownload": True, "size": size}).encode("utf-8"),
                            headers=headers,
                            method="PUT",
                        )
                        urllib.request.urlopen(u_req, timeout=8).close()
                    except Exception:
                        pass
                run_req = urllib.request.Request(
                    f"http://127.0.0.1:3001/api/playlists/start/{fid}",
                    data=json.dumps({"limit": size}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(run_req, timeout=15) as rresp:
                    if rresp.status in (200, 202):
                        triggered_flows.append(fl.get("name") or fid)
                        print(f"✨ [MusicDiscovery] Started scheduled flow download ({size} tracks): {fl.get('name') or fid}")
            except Exception as e:
                print(f"⚠️ [MusicDiscovery] Flow start failed for {fid}: {e}")

        # 3. Also refresh any sync-enabled static playlists (e.g. Last.fm Mix)
        for pl in static_pls:
            pid = pl.get("id")
            imp = pl.get("importSource") or {}
            if pid and imp.get("syncEnabled"):
                try:
                    p_req = urllib.request.Request(
                        f"http://127.0.0.1:3001/api/playlists/{pid}/sync",
                        data=b"{}",
                        headers=headers,
                        method="POST",
                    )
                    with urllib.request.urlopen(p_req, timeout=15) as presp:
                        if presp.status in (200, 202):
                            synced_playlists.append(pl.get("name") or pid)
                            print(f"✨ [MusicDiscovery] Synced static playlist: {pl.get('name') or pid}")
                except Exception as e:
                    print(f"⚠️ [MusicDiscovery] Static playlist sync failed for {pid}: {e}")

        if triggered_flows or synced_playlists:
            state["last_discovery_run_ts"] = now_ts
            state["last_discovery_summary"] = {
                "ts": int(now_ts),
                "schedule": schedule,
                "flows": triggered_flows,
                "playlists": synced_playlists,
            }
            _save_music_ratings_state(state)

        return {
            "status": "ok",
            "schedule": schedule,
            "size": size,
            "created_flow": created_flow,
            "triggered_flows": triggered_flows,
            "synced_playlists": synced_playlists,
            "note": note,
        }
    except Exception as e:
        print(f"⚠️ [MusicDiscovery] Skipped: {e}")
        return {"status": "error", "error": str(e)}
    finally:
        _music_discovery_lock.release()


def _compose_up_container(cname, force_stub=False):
    """Yields compose-up output lines for a single managed media server or *arr container."""
    import container_runtime
    import podman_manager

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    services_dir = os.path.join(project_root, "services")
    if cname == "media_center_plex":
        cwd = os.path.join(services_dir, "plex")
        svc = "plex"
    elif cname == "media_center_jellyfin":
        cwd = os.path.join(services_dir, "jellyfin")
        svc = "jellyfin"
    else:
        cwd = os.path.join(services_dir, "tools")
        svc = podman_manager.TOOL_MAP.get(cname) or cname.replace("media_center_", "")
    for log in podman_manager.run_command_generator(
        container_runtime.compose_up_cmd(svc, cwd=cwd),
        cwd=cwd,
        force_stub=force_stub,
    ):
        yield log


def _wait_for_watched_cleanup_services(needed, ms_container, max_wait=45.0):
    """Waits up to max_wait seconds for active media server + Radarr/Sonarr HTTP APIs."""
    import bootstrapper
    import radarr_sonarr_sync

    deadline = time.time() + float(max_wait)
    if ms_container in needed:
        ms_url = "http://127.0.0.1:8096/" if ms_container == "media_center_jellyfin" else "http://127.0.0.1:32400/identity"
        bootstrapper._wait_for_http(ms_url, max_wait=max(2, int(deadline - time.time())))
    if "media_center_radarr" in needed:
        r_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
        while time.time() < deadline:
            if radarr_sonarr_sync._is_service_online("http://127.0.0.1:7878", r_key):
                break
            time.sleep(1.0)
    if "media_center_sonarr" in needed:
        s_key = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
        while time.time() < deadline:
            if radarr_sonarr_sync._is_service_online("http://127.0.0.1:8989", s_key):
                break
            time.sleep(1.0)


def run_watched_cleanup_gen(mode=None):
    """SSE generator for manual watched & rated media cleanup + progressive TV auto-prefetch.
    Temporarily brings up required containers / external disk if sleeping, runs immediate cleanup,
    and cleanly restores previous stub/sleep state afterwards."""
    import container_runtime
    import features
    import podman_manager
    import radarr_sonarr_sync

    try:
        from transfer_manager import transfer_manager
        if (transfer_manager.get_status() or {}).get("active"):
            yield "[!] Aktif harici disk aktarımı sürüyor; izlenen içerik temizliği ertelendi.\n"
            return
    except Exception:
        pass

    if mode is not None:
        movie_mode = str(mode).strip()
        tv_mode = _map_legacy_tv_mode(mode)
    else:
        movie_mode = watcher_instance.watched_movie_action if watcher_instance else _read_watched_movie_action()
        tv_mode = watcher_instance.watched_tv_action if watcher_instance else _read_watched_tv_action()
    keep_rating = watcher_instance.movie_keep_min_rating if watcher_instance else _read_movie_keep_min_rating()
    tv_strategy = watcher_instance.tv_download_strategy if watcher_instance else _read_tv_download_strategy()
    tv_buf = watcher_instance.tv_prefetch_buffer if watcher_instance else _read_tv_prefetch_buffer()

    feats = features.get_features()
    ms_container = podman_manager.get_active_media_server_container()
    needed = [ms_container]
    if feats.get("enable_downloads", True):
        needed.extend(["media_center_radarr", "media_center_sonarr"])

    temp_started = set()
    was_stub = set()
    had_external = False
    altered_state = False

    try:
        running = container_runtime.list_running_containers("media_center_")
        had_external = bool(podman_manager.get_containers_using_external_disk(running_names=running))
        was_stub = {c for c in needed if (c in running) and podman_manager.get_container_mount_mode(c) == "stub"}

        active_disk = disk_manager.get_active_disk()
        saved_letter = disk_manager.get_saved_disk_letter()
        ext_available = bool((active_disk and active_disk.get("connected")) or saved_letter)
        any_stopped = any(c not in running for c in needed)

        yield f"[*] İzlenen & puanlanan içerik bakımı başlatılıyor (Film: {movie_mode} · Dizi: {tv_mode})...\n"
        if any_stopped or (ext_available and was_stub):
            altered_state = True
            for log in podman_manager.ensure_podman_machine():
                yield log
            if ext_available and not (active_disk and active_disk.get("connected")) and disk_manager.wake_all_external_drives():
                yield "[+] Harici arşiv diski geçici olarak uyandırılıyor...\n"
                wake_deadline = time.time() + 8.0
                while time.time() < wake_deadline:
                    active_disk = disk_manager.get_active_disk()
                    if active_disk and active_disk.get("connected") and active_disk.get("letter"):
                        break
                    time.sleep(1.0)
                else:
                    active_disk = disk_manager.get_active_disk()

            use_ext = bool(active_disk and active_disk.get("connected"))
            for log in podman_manager.ensure_network():
                yield log
            if use_ext:
                for log in podman_manager.ensure_external_mounts(use_external_disk=True, target_containers=set(needed)):
                    yield log

            running_after_prep = container_runtime.list_running_containers("media_center_")
            for cname in needed:
                if cname not in running_after_prep:
                    if cname not in was_stub:
                        temp_started.add(cname)
                    yield f"[+] Servis geçici olarak hazırlanıyor: {cname}...\n"
                    for log in _compose_up_container(cname, force_stub=(not use_ext)):
                        yield log

            yield "[*] Medya sunucusu ve Radarr/Sonarr bağlantıları bekleniyor...\n"
            _wait_for_watched_cleanup_services(needed, ms_container, max_wait=45.0)

        yield "[*] Radarr/Sonarr silme & dışlama kayıtları eşitleniyor...\n"
        radarr_sonarr_sync.reconcile_arr_deletions()
        if feats.get("media_server", "plex") == "plex" and feats.get("enable_downloads", True):
            yield "[*] Plex & Trakt Watchlist eşitleniyor...\n"
            sync_trakt_watchlist()

        res = cleanup_watched_media(
            ignore_min_age=True,
            movie_mode=movie_mode,
            tv_mode=tv_mode,
            movie_keep_min_rating=keep_rating,
        )

        pf_res = {"status": "skipped", "seasons_monitored": 0, "episodes_monitored": 0, "items": []}
        if feats.get("enable_downloads", True) and tv_strategy in ("first_season_progressive", "pilot_progressive"):
            yield "[*] İlerlemeye bağlı sıradaki sezon/bölümler kontrol ediliyor...\n"
            pf_res = advance_tv_series_progress(strategy=tv_strategy, prefetch_buffer=tv_buf)
            for p_item in (pf_res.get("items") or [])[:15]:
                yield f"[+] Sıradaki içerik kuyruğa alındı: {p_item}\n"

        status = res.get("status", "ok")
        summary_line = (
            f"Film: -{res.get('movies_deleted', 0)} (korunan {res.get('movies_protected', 0)}, dışlama +{res.get('movies_excluded', 0)}) · "
            f"Bölüm: -{res.get('episodes_deleted', 0)} · "
            f"Sezon unmonitor: {res.get('seasons_unmonitored', 0)} · "
            f"Dizi dışlama: +{res.get('shows_excluded', 0)}"
        )
        if pf_res.get("seasons_monitored") or pf_res.get("episodes_monitored"):
            summary_line += f" · Yeni açılan: {pf_res.get('seasons_monitored', 0)} sezon, {pf_res.get('episodes_monitored', 0)} bölüm"

        if status == "ok":
            for it in (res.get("items") or [])[:15]:
                yield f"[+] Temizlendi: {it}\n"
            yield f"[✓] İzlenen içerik temizliği tamamlandı ({summary_line}).\n"
            record_maintenance_run("watched_cleanup", "ok", summary_line)
        else:
            reason = res.get("reason") or status
            msg = f"Temizlik atlandı ({reason})."
            yield f"[!] {msg}\n"
            record_maintenance_run("watched_cleanup", status, msg)
    except Exception as exc:
        err_msg = f"Hata: {exc}"
        record_maintenance_run("watched_cleanup", "error", err_msg)
        yield f"[X] İzlenen içerik temizliği hatası: {exc}\n"
    finally:
        if altered_state:
            try:
                if temp_started:
                    still_up = sorted(c for c in temp_started if c in container_runtime.list_running_containers("media_center_"))
                    if still_up:
                        yield f"[-] Geçici başlatılan servisler kapatılıyor: {', '.join(still_up)}...\n"
                        container_runtime.stop_containers(still_up, timeout_sec=10)
                if was_stub and not had_external:
                    yield "[-] Çalışan servisler disk-dostu (stub) moda döndürülüyor...\n"
                    for log in podman_manager.ensure_external_mounts(use_external_disk=False, target_containers=was_stub):
                        yield log
                    for cname in sorted(was_stub):
                        if cname not in container_runtime.list_running_containers("media_center_"):
                            for log in _compose_up_container(cname, force_stub=True):
                                yield log
                if not had_external and not podman_manager.get_containers_using_external_disk():
                    for log in podman_manager.release_external_mounts_with_logs(power_down=True):
                        yield log
            except Exception as cleanup_exc:
                yield f"[!] Eski durum geri yüklenirken uyarı: {cleanup_exc}\n"


def run_watchlist_sync_gen():
    """SSE generator for manual Watchlist, Radarr/Sonarr Import Exclusion, and ImportListSync reconciliation."""
    import features
    import radarr_sonarr_sync

    try:
        yield "[*] Radarr/Sonarr silme kayıtları kontrol ediliyor...\n"
        radarr_sonarr_sync.reconcile_arr_deletions()

        feats = features.get_features()
        if feats.get("media_server", "plex") == "plex":
            yield "[*] Plex ↔ Trakt Watchlist ve dışlamalar eşitleniyor...\n"
            sync_trakt_watchlist()

        yield "[*] Radarr & Sonarr kütüphane senkronizasyonu (sync_all) çalıştırılıyor...\n"
        radarr_sonarr_sync.sync_all()
        radarr_sonarr_sync.trigger_radarr_command("ImportListSync")
        radarr_sonarr_sync.trigger_sonarr_command("ImportListSync")

        try:
            import hub_api
            hub_api._trakt_cache["ts"] = 0
            hub_api._summary_cache["ts"] = 0
        except Exception:
            pass

        st = radarr_sonarr_sync.load_media_sync_state() or {}
        m_excl = len(st.get("excluded_movies") or {})
        s_excl = len(st.get("excluded_series") or {})
        summary = f"Watchlist eşitlendi · Hariç tutulan: {m_excl} film, {s_excl} dizi"
        record_maintenance_run("watchlist_sync", "ok", summary)
        yield f"[✓] {summary}.\n"
    except Exception as exc:
        record_maintenance_run("watchlist_sync", "error", str(exc))
        yield f"[X] Watchlist & dışlama eşitleme hatası: {exc}\n"


def run_music_cleanup_gen():
    """SSE generator for manual Plexamp ratings sync, <2★ cleanup, and music folder hygiene."""
    try:
        yield "[*] Plexamp puan eşitleme & beğenilmeyen (<2★) parça temizliği başlatılıyor...\n"
        music_dir = watcher_instance.target_folders.get("music") if watcher_instance else None
        res = sync_music_ratings_and_recommendations(force_empty_trash=True, music_dir=music_dir)
        hyg = res.get("hygiene") or cleanup_music_hygiene(music_dir)
        if res.get("status") == "ok":
            del_cnt = len(res.get("deleted") or [])
            lb_cnt = int(res.get("lb_synced") or 0)
            aur_cnt = int(res.get("aurral_favorites_synced") or 0)
            fb_cnt = int(res.get("artist_feedback_synced") or 0)
            tmp_rm = int((hyg or {}).get("tmp_removed") or 0)
            dir_rm = int((hyg or {}).get("dirs_removed") or 0)
            summary = f"Silinen <2★: {del_cnt} · LB/Aurral eşitleme: {lb_cnt + aur_cnt + fb_cnt} · Artık temizlik: {tmp_rm + dir_rm}"
            record_maintenance_run("music_cleanup", "ok", summary)
            yield f"[✓] Müzik bakımı tamamlandı ({summary}).\n"
        else:
            reason = res.get("error") or res.get("reason") or res.get("status") or "atlandı"
            record_maintenance_run("music_cleanup", str(res.get("status") or "skipped"), str(reason))
            yield f"[!] Müzik bakımı sonucu: {reason}\n"
    except Exception as exc:
        record_maintenance_run("music_cleanup", "error", str(exc))
        yield f"[X] Müzik temizliği hatası: {exc}\n"


def run_music_discovery_gen():
    """SSE generator for manual Aurral recommendation Flows and playlist download sync."""
    try:
        yield "[*] Aurral müzik öneri listeleri (Discover Flows) tetikleniyor...\n"
        res = run_scheduled_music_discovery(force=True)
        status = res.get("status", "error")
        if status == "ok":
            flows = res.get("triggered_flows") or []
            pls = res.get("synced_playlists") or []
            summary = f"Flow: {len(flows)} · Playlist: {len(pls)}"
            if res.get("note"):
                yield f"[i] {res['note']}\n"
            record_maintenance_run("music_discovery", "ok", summary)
            yield f"[✓] Müzik keşif listeleri güncellendi ({summary}).\n"
        else:
            err = res.get("error") or status
            record_maintenance_run("music_discovery", status, str(err))
            yield f"[!] Müzik keşif tetiklenemedi ({err}).\n"
    except Exception as exc:
        record_maintenance_run("music_discovery", "error", str(exc))
        yield f"[X] Müzik keşif hatası: {exc}\n"


watcher_instance = None

def start_media_watcher(media_dir):
    global watcher_instance
    if watcher_instance is None or not watcher_instance.is_alive():
        watcher_instance = MediaWatcher(media_dir)
        watcher_instance.start()
        print(f"[MediaWatcher] Started copy-completion background watcher for {media_dir} (Movies, Series, Music).")

def stop_media_watcher():
    global watcher_instance
    if watcher_instance and watcher_instance.is_alive():
        watcher_instance.stop()
