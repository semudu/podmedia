import sys
import os

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RUN_DIR = os.path.join(_PROJECT_ROOT, 'run')

if sys.stdout is None or sys.stderr is None or '--daemon' in sys.argv:
    try:
        os.makedirs(_RUN_DIR, exist_ok=True)
        _log_path = os.path.join(_RUN_DIR, 'app.log')
        if os.path.exists(_log_path) and os.path.getsize(_log_path) > 2 * 1024 * 1024:
            open(_log_path, 'w', encoding='utf-8').close()
        _log_file = open(_log_path, 'a', encoding='utf-8', errors='replace', buffering=1)
    except Exception:
        _log_file = open(os.devnull, 'w')
    sys.stdout = _log_file
    sys.stderr = _log_file

from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import threading
import time
import urllib.parse
import json

import podman_manager
import atexit
from transfer_manager import transfer_manager
from disk_manager import disk_manager

PORT = podman_manager.PORT
is_busy = False
_active_tray = None

MAINTENANCE_STREAM_ACTIONS = frozenset({
    'bazarr-archive-scan',
    'watched-cleanup',
    'watchlist-sync',
    'music-cleanup',
    'music-discovery',
})
_maint_lock = threading.Lock()
_maint_jobs = {}


def get_active_maintenance_actions():
    """Returns sorted list of maintenance actions currently running in background workers."""
    with _maint_lock:
        return sorted(act for act, job in _maint_jobs.items() if not job.get("done"))


def _start_or_attach_maintenance_job(action, target):
    """Runs a maintenance action generator in a dedicated worker thread so SSE disconnects cannot abort it."""
    key = str(action or "").strip()
    with _maint_lock:
        existing = _maint_jobs.get(key)
        if existing and not existing.get("done"):
            return existing
        job = {
            "action": key,
            "lines": [],
            "done": False,
            "cond": threading.Condition(),
        }
        _maint_jobs[key] = job

    def _worker():
        gen = None
        try:
            gen = get_action_generator(action, target)
            for raw_line in gen:
                text_line = str(raw_line or "")
                with job["cond"]:
                    job["lines"].append(text_line)
                    job["cond"].notify_all()
        except Exception as ex:
            print(f"Maintenance worker error ({key}):", ex)
            with job["cond"]:
                job["lines"].append(f"[X] Operation error: {ex}\n")
                job["cond"].notify_all()
        finally:
            if gen is not None:
                try:
                    gen.close()
                except Exception:
                    pass
            with job["cond"]:
                job["done"] = True
                job["cond"].notify_all()

    threading.Thread(target=_worker, daemon=True, name=f"podmedia-maint-{key}").start()
    return job


def _stop_tray_cleanly():
    """Stops pystray cleanly before process exit to avoid orphan taskbar tray icons on Windows."""
    global _active_tray
    if _active_tray is not None:
        try:
            _active_tray.stop()
        except Exception:
            pass
        _active_tray = None


def _schedule_web_self_restart(httpd_server):
    """Restarts ONLY the PodMedia web/tray process cleanly without stopping running containers."""
    def _async_restart_web():
        time.sleep(0.4)
        try:
            httpd_server.server_close()
        except Exception:
            pass
        try:
            import subprocess
            app_script = os.path.abspath(__file__)
            if os.name == 'nt':
                pythonw_exe = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
                if not os.path.exists(pythonw_exe):
                    pythonw_exe = sys.executable
                DETACHED_PROCESS = 0x00000008
                CREATE_NEW_PROCESS_GROUP = 0x00000200
                subprocess.Popen(
                    [pythonw_exe, app_script, '--daemon'],
                    cwd=podman_manager.project_root,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                )
            else:
                kwargs = podman_manager.subproc_kwargs()
                subprocess.Popen([sys.executable, app_script, '--daemon'], **kwargs)
        except Exception as e:
            print("Self-restart error:", e)
        _stop_tray_cleanly()
        os._exit(0)

    threading.Thread(target=_async_restart_web, daemon=True).start()


def get_action_generator(action, target):
    """Routes UI & CLI action requests to the declarative mode/container engine in podman_manager."""
    states, groups = podman_manager.get_container_states()

    if action == 'start-all':
        return podman_manager.reconcile_modes(set(podman_manager.VALID_MODES))

    elif action == 'stop-all':
        return podman_manager.stop_all_containers(power_down=None)

    elif action == 'quit-all':
        return podman_manager.stop_all_containers(power_down=True)

    elif action == 'restart-services':
        import settings_manager
        return settings_manager.restart_services_generator(target)

    elif action in ('toggle-group', 'start-group', 'stop-group'):
        mode = podman_manager.normalize_mode(target)
        if mode not in podman_manager.VALID_MODES:
            def bad_gen():
                yield f"[X] Unknown mode: {target}\n"
            return bad_gen()

        active_modes = {m for m, is_on in groups.items() if is_on}
        # Also honor any mode state file currently written (e.g. concurrent autostart calls)
        for m in podman_manager.VALID_MODES:
            if podman_manager.is_mode_state_active(m):
                active_modes.add(m)

        current_on = groups.get(mode, False)
        should_start = (action == 'start-group') or (action == 'toggle-group' and not current_on)

        if should_start:
            active_modes.add(mode)
        else:
            active_modes.discard(mode)

        return podman_manager.reconcile_modes(active_modes)

    elif action == 'toggle-app':
        app = target.lower()
        app_container_map = {
            'plex': 'media_center_plex',
            'jellyfin': 'media_center_jellyfin',
            'plextraktsync': 'media_center_plextraktsync',
            'radarr': 'media_center_radarr',
            'sonarr': 'media_center_sonarr',
            'prowlarr': 'media_center_prowlarr',
            'qbittorrent': 'media_center_qbittorrent',
            'flaresolverr': 'media_center_flaresolverr',
            'bazarr': 'media_center_bazarr',
            'jellyseerr': 'media_center_jellyseerr',
            'gluetun': 'media_center_gluetun',
            'aurral': 'media_center_aurral',
            'slskd': 'media_center_slskd'
        }
        c_name = app_container_map.get(app)
        if c_name and states.get(c_name, False):
            return podman_manager.stop_single_app(app)
        else:
            return podman_manager.start_single_app(app)

    elif action == 'update-image':
        import image_manager
        raw = str(target or '').strip()
        if ':' in raw:
            svc, tag = raw.split(':', 1)
        else:
            svc, tag = raw, 'verified'
        return image_manager.update_service_image_gen(svc, target_tag=tag or 'verified')

    elif action == 'update-all-images':
        import image_manager
        return image_manager.update_all_available_gen(enabled_only=True)

    elif action == 'rollback-image':
        import image_manager
        return image_manager.rollback_service_image_gen(target)

    elif action == 'update-app':
        import app_updater
        return app_updater.apply_app_update_gen()

    elif action == 'bazarr-archive-scan':
        import bazarr_archive
        return bazarr_archive.run_archive_subtitle_scan_gen(force=True)

    elif action == 'watched-cleanup':
        import media_watcher
        return media_watcher.run_watched_cleanup_gen()

    elif action == 'watchlist-sync':
        import media_watcher
        return media_watcher.run_watchlist_sync_gen()

    elif action == 'music-cleanup':
        import media_watcher
        return media_watcher.run_music_cleanup_gen()

    elif action == 'music-discovery':
        import media_watcher
        return media_watcher.run_music_discovery_gen()

    else:
        def empty_gen():
            yield "Invalid action.\n"
        return empty_gen()


class AppHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = (os.name != 'nt')

    def server_bind(self):
        if os.name == 'nt':
            import socket
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        # Silently ignore client socket disconnections (e.g. closing browser tab during SSE)
        pass


class AppHandler(BaseHTTPRequestHandler):

    def send_json(self, data, status=200):
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-PodMedia-Key')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode('utf-8'))
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-PodMedia-Key')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.end_headers()

    def _read_json_body(self):
        length = int(self.headers.get('Content-Length', 0))
        raw = self.rfile.read(length) if length > 0 else b'{}'
        return json.loads(raw.decode('utf-8')) if raw else {}

    def _trigger_mode_start_bg(self, mode):
        podman_manager.write_mode_state_file(mode)
        def _bg_start_mode(target_mode=mode):
            global is_busy
            for _ in range(240):
                if not is_busy:
                    break
                time.sleep(0.5)
            is_busy = True
            try:
                for _ in get_action_generator('start-group', target_mode):
                    pass
            except Exception as e:
                print(f"Background {target_mode} start error:", e)
            finally:
                is_busy = False
        threading.Thread(target=_bg_start_mode, daemon=True).start()

    def _trigger_mode_stop_bg(self, mode):
        podman_manager.remove_mode_state_file(mode)
        server_ref = self.server
        def _bg_autostop(target_mode=mode):
            global is_busy
            for _ in range(240):
                if not is_busy:
                    break
                time.sleep(0.5)
            is_busy = True
            should_exit = False
            try:
                for _ in get_action_generator('stop-group', target_mode):
                    pass

                containers_after, groups_after = podman_manager.get_container_states()
                any_container_up = any(containers_after.values())
                any_mode_up = any(groups_after.values())
                any_mode_file = podman_manager.any_mode_state_file_exists()

                if not any_container_up and not any_mode_up and not any_mode_file:
                    should_exit = True
            except Exception as e:
                print(f"Background {target_mode} stop error:", e)
            finally:
                is_busy = False

            import features
            if should_exit and features.get_features().get("idle_exit", True):
                print("[!] All modes & containers stopped (idle_exit=true) — sleeping external disk and shutting down PodMedia...")
                podman_manager.remove_state_file()
                try:
                    server_ref.socket.close()
                except Exception:
                    pass
                try:
                    import media_watcher
                    media_watcher.stop_media_watcher()
                except Exception:
                    pass
                podman_manager.stop_all_containers_sync(power_down=True)
                _stop_tray_cleanly()
                os._exit(0)
            elif should_exit:
                print("[i] All modes & containers stopped (idle_exit=false) — disk asleep, tray/API standing by for remote wake.")

        threading.Thread(target=_bg_autostop, daemon=True).start()

    def _handle_v1_request(self, method, parsed):
        """Clean local-first REST API (/api/v1/*) for scripts, Shortcuts, or smart-home calls (no token friction)."""
        path = parsed.path.rstrip('/')
        import features
        import container_runtime
        import network_watchdog

        if path == '/api/v1/status':
            containers, groups = podman_manager.get_container_states()
            self.send_json({
                "status": "ok",
                "modes": groups,
                "containers": containers,
                "features": features.get_features(),
                "runtime": container_runtime.get_runtime_info()["engine"],
                "external_disk": podman_manager.get_external_disk_info(),
                "is_busy": is_busy,
            })
            return

        if path == '/api/v1/capabilities':
            self.send_json({
                "features": features.get_features(),
                "runtime": container_runtime.get_runtime_info(),
                "network": network_watchdog.get_network_summary(),
            })
            return

        if path == '/api/v1/schema':
            import app_updater
            self.send_json({
                "openapi": "3.0.3",
                "info": {
                    "title": "PodMedia Local Control & Provisioning API",
                    "version": app_updater.get_current_version(),
                    "description": "Zero-telemetry local-first API for controlling media modes, external disk sleep/wake, onboarding, and diagnostics.",
                },
                "paths": {
                    "/api/v1/status": {"get": {"summary": "Runtime, containers, mode states, active features, and external disk state"}},
                    "/api/v1/capabilities": {"get": {"summary": "Active feature flags, container engine details, and network summary"}},
                    "/api/v1/schema": {"get": {"summary": "Machine-readable OpenAPI schema"}},
                    "/api/v1/modes/{mode}/{action}": {"get": {"summary": "Inspect/start/stop a mode (video | downloads | music; action: status | start | stop)"}, "post": {"summary": "Same mode control via POST"}},
                    "/api/v1/disk/sleep": {"get": {"summary": "Safely unmount and spin down registered external archive drive"}, "post": {"summary": "Same disk sleep action via POST"}},
                    "/api/v1/disk/wake": {"get": {"summary": "Wake registered external drive"}, "post": {"summary": "Same disk wake action via POST"}},
                    "/api/v1/disk/transfer": {"get": {"summary": "Transfer completed movies/series from local disk to external drive"}, "post": {"summary": "Same transfer action via POST"}},
                    "/api/v1/system/stop": {"get": {"summary": "Stop all active containers cleanly and sleep external drive"}, "post": {"summary": "Same stop-all action via POST"}},
                    "/api/images/status": {"get": {"summary": "Per-service pinned release baseline vs active/overridden container image versions"}},
                    "/api/images/update": {"post": {"summary": "Safely update a single service image (pulls first, preserves disk/VPN state)"}},
                    "/api/images/rollback": {"post": {"summary": "Roll a service back to PodMedia's pinned release baseline"}},
                    "/api/bazarr/archive-scan/status": {"get": {"summary": "Inspect periodic Bazarr external archive subtitle scan schedule & state"}},
                    "/api/app/update/status": {"get": {"summary": "Check upstream GitHub repository for PodMedia app version updates"}},
                    "/api/app/update/apply": {"post": {"summary": "Apply PodMedia application update and self-restart cleanly without stopping containers"}},
                    "/api/onboarding/preflight": {"get": {"summary": "Non-secret OS/runtime/disk/network diagnostics and attached drive list"}},
                    "/api/onboarding/start-runtime": {"post": {"summary": "Start Podman machine / user socket if offline"}},
                    "/api/onboarding/complete": {"post": {"summary": "Save onboarding choices, initialize configs/keys, and sync network"}},
                },
            })
            return

        # /api/v1/modes/<mode>/<action>
        parts = path.split('/')
        if len(parts) == 6 and parts[1:4] == ['api', 'v1', 'modes']:
            mode = podman_manager.normalize_mode(parts[4])
            action = parts[5].lower()
            feats = features.get_features()
            if mode not in podman_manager.VALID_MODES:
                self.send_json({"status": "error", "message": f"Unknown mode: {mode}"}, 400)
                return
            if action == 'status':
                _, groups = podman_manager.get_container_states()
                is_on = bool(groups.get(mode))
                self.send_json({"mode": mode, "active": is_on, "state": 1 if is_on else 0})
                return
            if action in ('start', 'on'):
                if mode not in feats.get("enabled_modes", []):
                    self.send_json({"status": "error", "message": f"Module '{mode}' is disabled."}, 400)
                    return
                self._trigger_mode_start_bg(mode)
                self.send_json({"status": "starting", "mode": mode})
                return
            if action in ('stop', 'off'):
                self._trigger_mode_stop_bg(mode)
                self.send_json({"status": "stopping", "mode": mode})
                return

        if path == '/api/v1/disk/sleep':
            if podman_manager.get_containers_using_external_disk():
                self.send_json({"status": "error", "message": "Stop Video mode before sleeping external disk."}, 409)
                return
            podman_manager.release_external_mounts(power_down=True)
            self.send_json({"status": "ok", "external_disk": podman_manager.get_external_disk_info()})
            return

        if path == '/api/v1/disk/wake':
            woken = disk_manager.wake_all_external_drives()
            time.sleep(1.5)
            self.send_json({"status": "ok", "woken": bool(woken), "external_disk": podman_manager.get_external_disk_info()})
            return

        if path == '/api/v1/disk/transfer':
            ext_disk = podman_manager.get_external_disk_info()
            if not ext_disk.get("connected"):
                self.send_json({"status": "error", "message": "External disk not connected."}, 400)
                return
            local_media = os.path.abspath(os.path.join(podman_manager.project_root, podman_manager.MEDIA_DIR)) if not os.path.isabs(podman_manager.MEDIA_DIR) else podman_manager.MEDIA_DIR
            target_ext = podman_manager.get_external_media_dir()
            self.send_json(transfer_manager.start_transfer(local_media, target_ext, categories=("movies", "series")))
            return

        if path == '/api/v1/system/stop':
            def _bg_stop_all():
                global is_busy
                is_busy = True
                try:
                    for _ in podman_manager.stop_all_containers(power_down=True):
                        pass
                finally:
                    is_busy = False
            threading.Thread(target=_bg_stop_all, daemon=True).start()
            self.send_json({"status": "stopping_all"})
            return

        self.send_json({"status": "error", "message": "Unknown /api/v1 endpoint"}, 404)

    def do_GET(self):
        global is_busy
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith('/api/v1/'):
            self._handle_v1_request('GET', parsed)
            return

        if path == '/api/ping':
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.end_headers()
                self.wfile.write(b'0')
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass

        elif path.startswith('/web/'):
            web_root = os.path.abspath(os.path.join(os.path.dirname(__file__), 'web'))
            rel = path[len('/web/'):].lstrip('/')
            fpath = os.path.abspath(os.path.join(web_root, rel))
            if fpath.startswith(web_root) and os.path.isfile(fpath):
                ext_map = {
                    '.css': 'text/css; charset=utf-8',
                    '.js': 'application/javascript; charset=utf-8',
                    '.svg': 'image/svg+xml',
                    '.png': 'image/png',
                    '.json': 'application/json',
                }
                ctype = ext_map.get(os.path.splitext(fpath)[1].lower(), 'application/octet-stream')
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', ctype)
                    self.send_header('Cache-Control', 'no-cache')
                    self.end_headers()
                    with open(fpath, 'rb') as f:
                        self.wfile.write(f.read())
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
            else:
                self.send_response(404)
                self.end_headers()

        elif path in (
            '/favicon.svg',
            '/favicon.ico',
            '/manifest.webmanifest',
            '/site.webmanifest',
            '/apple-touch-icon.png',
            '/apple-touch-icon-precomposed.png',
            '/apple-touch-icon-180x180.png',
            '/apple-touch-icon-180x180-precomposed.png',
            '/apple-touch-icon-167x167.png',
            '/apple-touch-icon-152x152.png',
            '/apple-touch-icon-120x120.png',
        ):
            base_dir = os.path.dirname(__file__)
            asset_map = {
                '/favicon.svg': ('favicon.svg', 'image/svg+xml'),
                '/favicon.ico': ('favicon.ico', 'image/x-icon'),
                '/manifest.webmanifest': ('manifest.webmanifest', 'application/manifest+json; charset=utf-8'),
                '/site.webmanifest': ('manifest.webmanifest', 'application/manifest+json; charset=utf-8'),
                '/apple-touch-icon.png': ('apple-touch-icon.png', 'image/png'),
                '/apple-touch-icon-precomposed.png': ('apple-touch-icon.png', 'image/png'),
                '/apple-touch-icon-180x180.png': ('apple-touch-icon.png', 'image/png'),
                '/apple-touch-icon-180x180-precomposed.png': ('apple-touch-icon.png', 'image/png'),
                '/apple-touch-icon-167x167.png': ('apple-touch-icon.png', 'image/png'),
                '/apple-touch-icon-152x152.png': ('apple-touch-icon.png', 'image/png'),
                '/apple-touch-icon-120x120.png': ('apple-touch-icon.png', 'image/png'),
            }
            fname, ctype = asset_map[path]
            fpath = os.path.join(base_dir, fname)
            if not os.path.exists(fpath) and path not in ('/manifest.webmanifest', '/site.webmanifest'):
                fpath = os.path.join(base_dir, 'favicon.svg')
                ctype = 'image/svg+xml'
            if os.path.exists(fpath):
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', ctype)
                    self.send_header('Cache-Control', 'public, max-age=3600, must-revalidate')
                    self.end_headers()
                    with open(fpath, 'rb') as f:
                        self.wfile.write(f.read())
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
            else:
                self.send_response(404)
                self.end_headers()

        elif path == '/' or path == '/index.html':
            html_path = os.path.join(os.path.dirname(__file__), 'index.html')
            if os.path.exists(html_path):
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Cache-Control', 'no-cache')
                    self.end_headers()
                    with open(html_path, 'rb') as f:
                        self.wfile.write(f.read())
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
            else:
                self.send_response(404)
                self.end_headers()

        elif path == '/api/status':
            import features
            import container_runtime
            import network_watchdog
            import app_updater
            feats = features.get_features()
            containers, groups = podman_manager.get_container_states(max_age=2.5)
            if not is_busy:
                for m in podman_manager.VALID_MODES:
                    if groups.get(m):
                        podman_manager.write_mode_state_file(m)
                    else:
                        podman_manager.remove_mode_state_file(m)
            ext_disk = podman_manager.get_external_disk_info()
            transfer_state = transfer_manager.get_status()
            ms_c = podman_manager.get_active_media_server_container()
            plex_disk_mode = podman_manager.get_plex_disk_mode(containers.get(ms_c, False))
            active_maint = get_active_maintenance_actions()
            self.send_json({
                "app_version": app_updater.get_current_version(),
                "containers": containers,
                "groups": groups,
                "features": feats,
                "runtime": container_runtime.get_runtime_info(),
                "network": network_watchdog.get_network_summary(),
                "plex_disk_mode": plex_disk_mode,
                "is_busy": is_busy,
                "maintenance_busy": bool(active_maint),
                "maintenance_actions": active_maint,
                "external_disk": ext_disk,
                "transfer": transfer_state,
                "trakt_configured": podman_manager.is_plextraktsync_configured()
            })

        elif path == '/api/features':
            import features
            self.send_json(features.get_features())

        elif path == '/api/network/status':
            import network_watchdog
            self.send_json(network_watchdog.get_network_summary())

        elif path == '/api/transfer/status':
            transfer_state = transfer_manager.get_status()
            if transfer_state.get("active"):
                self.send_json({"transfer": transfer_state})
            else:
                self.send_json({
                    "transfer": transfer_state,
                    "disk": podman_manager.get_external_disk_info(),
                })

        elif path == '/api/transfer/start':
            ext_disk = podman_manager.get_external_disk_info()
            if not ext_disk.get("connected"):
                self.send_json({"status": "error", "message": "Harici disk bağlı veya tanımlı değil!"})
                return
            local_media = os.path.abspath(os.path.join(podman_manager.project_root, podman_manager.MEDIA_DIR)) if not os.path.isabs(podman_manager.MEDIA_DIR) else podman_manager.MEDIA_DIR
            target_ext = podman_manager.get_external_media_dir()
            res = transfer_manager.start_transfer(local_media, target_ext, categories=("movies", "series"))
            self.send_json(res)

        elif path == '/api/transfer/stop':
            query = urllib.parse.parse_qs(parsed.query)
            mode = query.get('mode', ['immediate'])[0]
            res = transfer_manager.stop_transfer(mode=mode)
            self.send_json(res)

        elif path == '/api/disks/list':
            drives = disk_manager.list_available_drives()
            active = disk_manager.get_active_disk()
            self.send_json({
                "drives": drives,
                "active": active
            })

        elif path == '/api/disks/select':
            query = urllib.parse.parse_qs(parsed.query)
            drive_letter = query.get('drive', [''])[0]
            if drive_letter:
                res = disk_manager.set_target_disk(drive_letter)
                podman_manager.get_external_disk_info()
                self.send_json(res)
            else:
                self.send_json({"status": "error", "message": "Eksik parametre: drive"}, 400)

        elif path == '/api/disks/sleep':
            active_disk_svcs = podman_manager.get_containers_using_external_disk()
            if active_disk_svcs:
                self.send_json({
                    "status": "error",
                    "message": "Diski uyutmadan önce harici diski kullanan Film & Dizi modunu kapatın."
                })
                return
            podman_manager.release_external_mounts(power_down=True)
            self.send_json({
                "status": "ok",
                "message": "Harici disk güvenle uyku moduna (Offline / 0 RPM) alındı.",
                "external_disk": podman_manager.get_external_disk_info()
            })

        elif path == '/api/disks/wake':
            woken = disk_manager.wake_all_external_drives()
            time.sleep(1.5)
            ext_disk = podman_manager.get_external_disk_info()
            self.send_json({
                "status": "ok",
                "woken": bool(woken),
                "external_disk": ext_disk
            })

        elif path == '/api/music/cleanup':
            try:
                import media_watcher
                res = media_watcher.sync_music_ratings_and_recommendations(force_empty_trash=True)
                self.send_json(res)
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/music/discovery/run':
            try:
                import media_watcher
                res = media_watcher.run_scheduled_music_discovery(force=True)
                self.send_json(res)
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/trakt/sync':
            if not podman_manager.is_plextraktsync_configured():
                self.send_json({"status": "error", "message": "PlexTraktSync henüz kurulmamış."})
                return
            try:
                import media_watcher
                ok = media_watcher.sync_trakt_watchlist()
                wi = media_watcher.watcher_instance
                c_kwargs = (
                    {
                        "movie_mode": wi.watched_movie_action,
                        "tv_mode": wi.watched_tv_action,
                        "movie_keep_min_rating": wi.movie_keep_min_rating,
                    }
                    if wi
                    else {}
                )
                threading.Thread(
                    target=media_watcher.cleanup_watched_media,
                    kwargs=c_kwargs,
                    daemon=True,
                ).start()
                import radarr_sonarr_sync
                radarr_sonarr_sync.trigger_radarr_command("ImportListSync")
                radarr_sonarr_sync.trigger_sonarr_command("ImportListSync")
                import hub_api
                hub_api._trakt_cache["ts"] = 0
                hub_api._summary_cache["ts"] = 0
                self.send_json({"status": "ok" if ok else "busy", "synced": bool(ok)})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/hub/summary':
            try:
                import hub_api
                query = urllib.parse.parse_qs(parsed.query)
                force = query.get('force', ['0'])[0] == '1'
                self.send_json(hub_api.get_hub_summary(force=force))
            except Exception as e:
                self.send_json({"error": str(e)}, 500)

        elif path == '/api/settings':
            try:
                import settings_manager
                self.send_json(settings_manager.get_settings())
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/images/status':
            try:
                import image_manager
                query = urllib.parse.parse_qs(parsed.query)
                force = query.get('force', ['0'])[0] == '1'
                check_remote = query.get('check_remote', ['0'])[0] == '1'
                summary = image_manager.get_catalog_summary(force=force, check_remote=check_remote)
                self.send_json({"status": "ok", **summary})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/bazarr/archive-scan/status':
            try:
                import bazarr_archive
                self.send_json({"status": "ok", **bazarr_archive.get_archive_status()})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/maintenance/status':
            try:
                import media_watcher
                self.send_json({"status": "ok", **media_watcher.get_maintenance_status()})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/app/update/status':
            try:
                import app_updater
                query = urllib.parse.parse_qs(parsed.query)
                force = query.get('force', ['0'])[0] == '1'
                self.send_json({"status": "ok", **app_updater.check_app_update(force=force)})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/onboarding/preflight':
            try:
                import bootstrapper
                from disk_manager import disk_manager
                rep = bootstrapper.run_doctor()
                try:
                    rep["available_drives"] = disk_manager.list_available_drives()
                except Exception:
                    rep["available_drives"] = []
                self.send_json(rep)
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path in ('/api/autostart/video', '/api/autostart/plex', '/api/autostart/downloads', '/api/autostart/music'):
            mode = podman_manager.normalize_mode(path.rsplit('/', 1)[-1])
            self.send_json({"status": "starting", "service": mode})
            self._trigger_mode_start_bg(mode)

        elif path in ('/api/autostop/video', '/api/autostop/plex', '/api/autostop/downloads', '/api/autostop/music'):
            mode = podman_manager.normalize_mode(path.rsplit('/', 1)[-1])
            self.send_json({
                "status": f"stopping_{mode}",
                "message": f"{mode} durduruluyor..."
            })
            self._trigger_mode_stop_bg(mode)

        elif path == '/api/system/quit':
            podman_manager.remove_state_file()
            self.send_json({"status": "stopping", "message": "PodMedia kapatılıyor ve harici disk serbest bırakılıyor..."})
            try:
                self.server.socket.close()
            except Exception:
                pass
            def _async_quit():
                time.sleep(0.2)
                try:
                    import media_watcher
                    media_watcher.stop_media_watcher()
                except Exception:
                    pass
                podman_manager.stop_all_containers_sync(power_down=True)
                _stop_tray_cleanly()
                os._exit(0)
            threading.Thread(target=_async_quit, daemon=True).start()

        elif path == '/api/stream':
            query = urllib.parse.parse_qs(parsed.query)
            action = query.get('action', [''])[0]
            target = query.get('target', [''])[0]

            if action in MAINTENANCE_STREAM_ACTIONS:
                if is_busy:
                    try:
                        self.send_response(429)
                        self.end_headers()
                        msg = "data: System is currently processing another operation.\n\n"
                        self.wfile.write(msg.encode('utf-8'))
                    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                        pass
                    return
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Cache-Control', 'no-cache')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()

                    job = _start_or_attach_maintenance_job(action, target)
                    cursor = 0
                    while True:
                        with job["cond"]:
                            while cursor >= len(job["lines"]) and not job["done"]:
                                notified = job["cond"].wait(timeout=10.0)
                                if not notified and cursor >= len(job["lines"]) and not job["done"]:
                                    break
                            batch = list(job["lines"][cursor:])
                            cursor += len(batch)
                            is_done = bool(job["done"])
                            has_more = cursor < len(job["lines"])

                        if batch:
                            for line in batch:
                                formatted = line.replace('\n', '\ndata: ')
                                self.wfile.write(f"data: {formatted}\n\n".encode('utf-8'))
                            self.wfile.flush()
                        elif not is_done:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()

                        if is_done and not has_more:
                            break

                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
                except Exception as e:
                    print("Maintenance SSE streaming error:", e)
                return

            if is_busy:
                try:
                    self.send_response(429)
                    self.end_headers()
                    msg = "data: System is currently processing another operation.\n\n"
                    self.wfile.write(msg.encode('utf-8'))
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass
                return

            is_busy = True
            need_restart = False
            generator = None
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()

                generator = get_action_generator(action, target)
                for line in generator:
                    if str(line).strip() == 'PODMEDIA_SELF_RESTART':
                        need_restart = True
                    formatted = line.replace('\n', '\ndata: ')
                    event_data = f"data: {formatted}\n\n"
                    self.wfile.write(event_data.encode('utf-8'))
                    self.wfile.flush()

                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
            except Exception as e:
                print("SSE Streaming error:", e)
            finally:
                is_busy = False
                if generator is not None:
                    try:
                        generator.close()
                    except Exception:
                        pass
            if need_restart:
                _schedule_web_self_restart(self.server)

        else:
            self.send_json({"status": "running", "info": "PodMedia Server"})

    def do_POST(self):
        global is_busy
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith('/api/v1/'):
            self._handle_v1_request('POST', parsed)
            return
        if path == '/api/settings':
            try:
                payload = self._read_json_body()
                import settings_manager
                self.send_json(settings_manager.save_settings(payload))
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 400)
        elif path == '/api/settings/reset':
            try:
                import settings_manager
                self.send_json(settings_manager.reset_to_defaults())
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)
        elif path == '/api/features':
            try:
                payload = self._read_json_body()
                import features
                updated = features.save_features(payload)
                import hub_api
                hub_api._summary_cache["ts"] = 0
                if _active_tray is not None:
                    try:
                        _active_tray.apply_features(updated)
                    except Exception:
                        pass
                self.send_json({"status": "ok", "features": updated})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 400)
        elif path == '/api/onboarding/start-runtime':
            try:
                import subprocess
                import container_runtime
                rt = container_runtime.get_runtime_info(force=True)
                if rt.get("is_podman") and not container_runtime.is_machine_running():
                    kw = podman_manager.subproc_kwargs()
                    if os.name == 'nt':
                        subprocess.run(["podman", "machine", "start"], capture_output=True, text=True, timeout=60, **kw)
                    elif sys.platform == 'darwin':
                        subprocess.run(["podman", "machine", "start"], capture_output=True, text=True, timeout=60)
                    else:
                        subprocess.run(["systemctl", "--user", "start", "podman.socket"], capture_output=True, text=True, timeout=15)
                container_runtime.clear_runtime_cache()
                rt_after = container_runtime.get_runtime_info(force=True)
                self.send_json({"status": "ok", "runtime": rt_after, "machine_running": container_runtime.is_machine_running()})
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)

        elif path == '/api/onboarding/complete':
            try:
                payload = self._read_json_body()
                import bootstrapper
                res = bootstrapper.apply_onboarding_config(payload)
                import hub_api
                hub_api._summary_cache["ts"] = 0
                self.send_json(res)
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 400)
        elif path == '/api/network/sync':
            try:
                payload = self._read_json_body()
                import network_watchdog
                inc_ts = payload.get("include_tailscale") if isinstance(payload, dict) else None
                self.send_json(network_watchdog.sync_network_configuration(include_tailscale=inc_ts))
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)
        elif path in ('/api/images/update', '/api/images/rollback'):
            if is_busy:
                self.send_json({"status": "error", "message": "System is currently processing another operation."}, 429)
                return
            try:
                payload = self._read_json_body()
                svc = (payload.get("service") or "").strip().lower()
                if not svc:
                    self.send_json({"status": "error", "message": "Missing parameter: service"}, 400)
                    return
                import image_manager
                is_busy = True
                try:
                    if path == '/api/images/rollback':
                        res = image_manager.rollback_service_image(svc)
                    else:
                        tag = (payload.get("tag") or "verified").strip() or "verified"
                        res = image_manager.update_service_image(svc, target_tag=tag)
                finally:
                    is_busy = False
                code = 200 if res.get("status") == "ok" else 400
                self.send_json(res, status=code)
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 400)
        elif path == '/api/app/update/apply':
            if is_busy:
                self.send_json({"status": "error", "message": "System is currently processing another operation."}, 429)
                return
            try:
                import app_updater
                is_busy = True
                try:
                    res = app_updater.apply_app_update()
                finally:
                    is_busy = False
                code = 200 if res.get("status") == "ok" else 400
                self.send_json(res, status=code)
                if res.get("restarting"):
                    _schedule_web_self_restart(self.server)
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 400)
        elif path == '/api/arr/profiles/apply':
            try:
                payload = self._read_json_body()
                import arr_profiles
                import settings_manager
                cur = settings_manager.get_settings()
                movie_preset = arr_profiles.normalize_quality_preset(
                    payload.get("movie_quality_preset", cur.get("movie_quality_preset"))
                )
                tv_preset = arr_profiles.normalize_quality_preset(
                    payload.get("tv_quality_preset", cur.get("tv_quality_preset"))
                )
                settings_manager.save_quality_presets(movie_preset, tv_preset)
                results = settings_manager._sync_arr_quality_profiles(
                    movie_preset,
                    tv_preset,
                    apply_to_existing=True,
                )
                r_res = results.get("radarr")
                s_res = results.get("sonarr")
                self.send_json({
                    "status": "ok",
                    "movie_quality_preset": movie_preset,
                    "tv_quality_preset": tv_preset,
                    "radarr_online": isinstance(r_res, dict) and "error" not in r_res,
                    "sonarr_online": isinstance(s_res, dict) and "error" not in s_res,
                    "movies_updated": int((r_res or {}).get("updated_existing", 0)) if isinstance(r_res, dict) else 0,
                    "series_updated": int((s_res or {}).get("updated_existing", 0)) if isinstance(s_res, dict) else 0,
                    "results": results,
                })
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)
        elif path == '/api/bootstrap/run':
            try:
                import bootstrapper
                self.send_json(bootstrapper.run_auto_bootstrap(async_mode=False))
            except Exception as e:
                self.send_json({"status": "error", "message": str(e)}, 500)
        elif path == '/api/system/restart':
            import settings_manager
            new_port = settings_manager.get_settings().get("server_port", PORT)
            self.send_json({"status": "restarting", "port": new_port})
            _schedule_web_self_restart(self.server)
        else:
            self.send_json({"status": "error", "message": "Not Found"}, 404)

    def log_message(self, format, *args):
        return


def is_port_in_use(port):
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect_ex(('127.0.0.1', port)) == 0
    except Exception:
        return False


def _parse_start_modes_from_argv():
    modes = []
    if '--start-video' in sys.argv or '--start-plex' in sys.argv:
        modes.append('video')
    if '--start-downloads' in sys.argv:
        modes.append('downloads')
    if '--start-music' in sys.argv:
        modes.append('music')
    return modes


def _parse_stop_mode_from_argv():
    for flag, mode in (
        ('--stop-video', 'video'),
        ('--stop-plex', 'video'),
        ('--stop-downloads', 'downloads'),
        ('--stop-music', 'music'),
    ):
        if flag in sys.argv:
            return mode
    return None


def run():
    global is_busy
    if '--stop' in sys.argv:
        podman_manager.stop_all_containers_sync(power_down=True)
        os._exit(0)

    stop_mode = _parse_stop_mode_from_argv()
    if stop_mode:
        import urllib.request
        podman_manager.remove_mode_state_file(stop_mode)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/autostop/{stop_mode}", timeout=4.0).close()
        except Exception:
            for _ in get_action_generator('stop-group', stop_mode):
                pass
            containers_after, groups_after = podman_manager.get_container_states()
            if not any(containers_after.values()) and not any(groups_after.values()) and not podman_manager.any_mode_state_file_exists():
                podman_manager.stop_all_containers_sync(power_down=True)
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/system/quit", timeout=1.5).close()
                except Exception:
                    pass
        os._exit(0)

    try:
        import bootstrapper
        bootstrapper.initialize_workspace()
    except Exception:
        pass

    start_modes = _parse_start_modes_from_argv()
    is_daemon = ('--daemon' in sys.argv)

    # On Windows, if invoked without --daemon (e.g. from scripts/*.bat or Homebridge),
    # detach immediately with closed stdio handles so callers never hang on open pipes.
    if os.name == 'nt' and not is_daemon:
        import urllib.request
        import subprocess
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ping", timeout=0.6)
            if start_modes:
                for m in start_modes:
                    podman_manager.write_mode_state_file(m)
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/autostart/{m}", timeout=1.0).close()
                    except Exception:
                        pass
            else:
                try:
                    import webbrowser
                    webbrowser.open(f"http://localhost:{PORT}")
                except Exception:
                    pass
            os._exit(0)
        except Exception:
            pass

        podman_manager.write_state_file()
        for m in start_modes:
            podman_manager.write_mode_state_file(m)
        pythonw_exe = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
        if not os.path.exists(pythonw_exe):
            pythonw_exe = sys.executable
        cmd = [pythonw_exe, os.path.abspath(__file__), '--daemon']
        for m in start_modes:
            cmd.append(f'--start-{m}')
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        subprocess.Popen(
            cmd,
            cwd=podman_manager.project_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        )
        os._exit(0)

    server_address = ('0.0.0.0', PORT)
    try:
        httpd = AppHTTPServer(server_address, AppHandler)
    except OSError:
        print(f"[i] PodMedia is already running on http://localhost:{PORT}")
        if start_modes:
            import urllib.request
            for m in start_modes:
                podman_manager.write_mode_state_file(m)
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/autostart/{m}", timeout=1.0).close()
                except Exception:
                    pass
        else:
            try:
                import webbrowser
                webbrowser.open(f"http://localhost:{PORT}")
            except Exception:
                pass
        os._exit(0)

    atexit.register(podman_manager.stop_all_containers_sync)
    podman_manager.write_state_file()
    for m in start_modes:
        podman_manager.write_mode_state_file(m)

    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()

    def _startup_init():
        global is_busy
        if not start_modes:
            return
        is_busy = True
        try:
            for _ in podman_manager.reconcile_modes(set(start_modes)):
                pass
        except Exception as e:
            print("Startup initialization error:", e)
        finally:
            is_busy = False

    threading.Thread(target=_startup_init, daemon=True).start()

    import media_watcher
    media_dir = os.path.abspath(os.path.join(podman_manager.project_root, podman_manager.MEDIA_DIR)) if not os.path.isabs(podman_manager.MEDIA_DIR) else podman_manager.MEDIA_DIR
    media_watcher.start_media_watcher(media_dir)

    import network_watchdog
    network_watchdog.start_network_watchdog()

    import image_manager
    image_manager.start_catalog_checker()

    import app_updater
    app_updater.start_app_update_checker()

    print("==================================================")
    print(f" PodMedia running at http://localhost:{PORT}")
    print("==================================================")

    try:
        import tray
        global _active_tray
        _active_tray = tray.PodMediaTrayApp(PORT, on_quit_callback=lambda: httpd.shutdown())
        _active_tray.run()
    except Exception as e:
        print("Running in headless console mode (System Tray disabled):", e)
        server_thread.join()


if __name__ == '__main__':
    run()
