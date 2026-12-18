import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PROJECT_ROOT, "app"))

import container_runtime
import features
import bootstrapper
import network_watchdog
from providers import get_media_server_provider, PlexProvider, JellyfinProvider


class TestPodMediaV1Core(unittest.TestCase):
    def test_runtime_detection_returns_valid_engine(self):
        info = container_runtime.get_runtime_info(force=True)
        self.assertIn(info["engine"], ("podman", "docker"))
        self.assertTrue(info["compose_str"])
        cmd = container_runtime.compose_up_cmd(["radarr", "sonarr"], force_recreate=True)
        self.assertIn("up -d --force-recreate radarr sonarr", cmd)

    def test_existing_user_backwards_compatibility(self):
        # Legacy upgrade simulation: Plex Preferences.xml and config.properties without [features]
        # Must default safely to plex + downloads + music + onboarding_completed=True!
        orig_cfg = features.CONFIG_FILE
        orig_root = features.PROJECT_ROOT
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                with open(features.CONFIG_FILE, "w", encoding="utf-8") as f:
                    f.write("[server]\nport = 3000\n")
                plex_dir = os.path.join(tmp, "services", "plex", "config", "Library", "Application Support", "Plex Media Server")
                os.makedirs(plex_dir, exist_ok=True)
                with open(os.path.join(plex_dir, "Preferences.xml"), "w", encoding="utf-8") as f:
                    f.write('<Preferences PlexOnlineToken="test_tok"/>')
                feats = features.get_features()
                self.assertEqual(feats["media_server"], "plex")
                self.assertTrue(feats["enable_downloads"])
                self.assertTrue(feats["enable_music"])
                self.assertTrue(feats["onboarding_completed"])
                self.assertEqual(feats["enabled_modes"], ["video", "downloads", "music"])
            finally:
                features.PROJECT_ROOT = orig_root
                features.CONFIG_FILE = orig_cfg

    def test_fresh_install_defaults_to_free_jellyfin(self):
        orig_cfg = features.CONFIG_FILE
        orig_root = features.PROJECT_ROOT
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                feats = features.get_features()
                self.assertEqual(feats["media_server"], "jellyfin")
                self.assertTrue(feats["enable_downloads"])
                self.assertFalse(feats["enable_music"])
                self.assertFalse(feats["enable_bazarr"])
                self.assertFalse(feats["idle_exit"])
                self.assertFalse(feats["onboarding_completed"])
                self.assertEqual(feats["enabled_modes"], ["video", "downloads"])
            finally:
                features.PROJECT_ROOT = orig_root
                features.CONFIG_FILE = orig_cfg

    def test_save_and_reload_features_isolated(self):
        orig_cfg = features.CONFIG_FILE
        orig_root = features.PROJECT_ROOT
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                saved = features.save_features({
                    "media_server": "jellyfin",
                    "enable_downloads": True,
                    "enable_bazarr": True,
                    "enable_vpn": True,
                    "enable_music": False,
                    "idle_exit": False,
                    "onboarding_completed": True,
                })
                self.assertEqual(saved["media_server"], "jellyfin")
                self.assertTrue(saved["enable_bazarr"])
                self.assertTrue(saved["enable_vpn"])
                self.assertFalse(saved["enable_music"])
                self.assertEqual(saved["enabled_modes"], ["video", "downloads"])
                self.assertEqual(saved["player"]["port"], 8096)

                # Disabling downloads must cascade disable download sub-modules
                saved2 = features.save_features({"enable_downloads": False})
                self.assertFalse(saved2["enable_bazarr"])
                self.assertFalse(saved2["enable_vpn"])
                self.assertEqual(saved2["enabled_modes"], ["video"])
            finally:
                features.PROJECT_ROOT = orig_root
                features.CONFIG_FILE = orig_cfg

    def test_provider_factory(self):
        self.assertIsInstance(get_media_server_provider("plex"), PlexProvider)
        self.assertIsInstance(get_media_server_provider("jellyfin"), JellyfinProvider)
        self.assertEqual(get_media_server_provider("jellyfin").port, 8096)
        self.assertEqual(get_media_server_provider("plex").port, 32400)

    def test_random_api_key_replacement(self):
        orig_root = bootstrapper.PROJECT_ROOT
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bootstrapper.PROJECT_ROOT = tmp
                rdir = os.path.join(tmp, "services", "tools", "radarr", "config")
                os.makedirs(rdir, exist_ok=True)
                xmlp = os.path.join(rdir, "config.xml")
                with open(xmlp, "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>radarr_secret_api_key_2026</ApiKey></Config>")
                changed = bootstrapper.ensure_random_api_keys()
                self.assertEqual(changed, ["radarr"])
                with open(xmlp, "r", encoding="utf-8") as f:
                    txt = f.read()
                self.assertNotIn("radarr_secret_api_key_2026", txt)
            finally:
                bootstrapper.PROJECT_ROOT = orig_root

    def test_network_summary_structure(self):
        summary = network_watchdog.get_network_summary()
        self.assertIn("lan_ip", summary)
        self.assertIn("tailscale", summary)
        self.assertIn("installed", summary["tailscale"])

    def test_coupled_jellyseerr_dependency_rule(self):
        orig_cfg = features.CONFIG_FILE
        orig_root = features.PROJECT_ROOT
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                # Plex ecosystem must NEVER expose/enable Jellyseerr
                saved_plex = features.save_features({
                    "media_server": "plex",
                    "enable_downloads": True,
                    "enable_jellyseerr": True,
                })
                self.assertFalse(saved_plex["enable_jellyseerr"])

                # Jellyfin + Downloads allows Jellyseerr
                saved_jf = features.save_features({
                    "media_server": "jellyfin",
                    "enable_downloads": True,
                    "enable_jellyseerr": True,
                })
                self.assertTrue(saved_jf["enable_jellyseerr"])

                # Disabling Downloads cascades Jellyseerr off even under Jellyfin
                saved_no_dl = features.save_features({"enable_downloads": False})
                self.assertFalse(saved_no_dl["enable_jellyseerr"])
            finally:
                features.PROJECT_ROOT = orig_root
                features.CONFIG_FILE = orig_cfg

    def test_zero_touch_jellyfin_bootstrap_full_and_idempotent(self):
        orig_b_root = bootstrapper.PROJECT_ROOT
        orig_b_cfg = bootstrapper.CONFIG_FILE
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bootstrapper.PROJECT_ROOT = tmp
                bootstrapper.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = bootstrapper.CONFIG_FILE
                features.save_features({
                    "media_server": "jellyfin",
                    "enable_downloads": True,
                    "enable_music": True,
                    "onboarding_completed": True,
                })
                bootstrapper._save_jellyfin_config({"username": "family", "password": "secret123"})

                calls = []
                state = {"wizard_done": False, "keys": [], "vfolders": []}

                def fake_http(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
                    calls.append((method, url, payload))
                    if url.endswith("/System/Info/Public"):
                        return {"StartupWizardCompleted": state["wizard_done"]}
                    if url.endswith("/Startup/Complete") and method == "POST":
                        state["wizard_done"] = True
                        return None
                    if url.endswith("/Users/AuthenticateByName") and method == "POST":
                        self.assertEqual(payload["Username"], "family")
                        self.assertEqual(payload["Pw"], "secret123")
                        return {"AccessToken": "session_tok_1"}
                    if url.endswith("/Auth/Keys") and method == "GET":
                        return {"Items": list(state["keys"])}
                    if "/Auth/Keys?app=PodMedia" in url and method == "POST":
                        state["keys"].append({"AppName": "PodMedia", "AccessToken": "pm_persistent_key_99"})
                        return None
                    if url.endswith("/Library/VirtualFolders") and method == "GET":
                        return list(state["vfolders"])
                    if "/Library/VirtualFolders?" in url and method == "POST":
                        import urllib.parse
                        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                        state["vfolders"].append({
                            "Name": qs["name"][0],
                            "CollectionType": qs["collectionType"][0],
                        })
                        return None
                    return None

                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper.time, "sleep", return_value=None):
                    res1 = bootstrapper._bootstrap_jellyfin(wait_seconds=10)

                self.assertTrue(res1["online"])
                self.assertIn("wizard:completed", res1["changes"])
                self.assertIn("api_key:created", res1["changes"])
                self.assertIn("library:Movies", res1["changes"])
                self.assertIn("library:Series", res1["changes"])
                self.assertIn("library:Music", res1["changes"])
                self.assertEqual(bootstrapper._read_jellyfin_creds()["api_key"], "pm_persistent_key_99")
                # Media directories must be created automatically for fresh clones
                self.assertTrue(os.path.isdir(os.path.join(tmp, "media", "movies")))
                self.assertTrue(os.path.isdir(os.path.join(tmp, "media_external_stub", "series")))

                # Second run must be completely idempotent (zero duplicate mutations)
                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http):
                    res2 = bootstrapper._bootstrap_jellyfin(wait_seconds=10)
                self.assertTrue(res2["online"])
                self.assertEqual(res2["changes"], [])
            finally:
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg

    def test_zero_touch_jellyseerr_bootstrap(self):
        orig_b_root = bootstrapper.PROJECT_ROOT
        orig_b_cfg = bootstrapper.CONFIG_FILE
        orig_r_dir = bootstrapper.radarr_sonarr_sync.RADARR_DIR
        orig_s_dir = bootstrapper.radarr_sonarr_sync.SONARR_DIR
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bootstrapper.PROJECT_ROOT = tmp
                bootstrapper.CONFIG_FILE = os.path.join(tmp, "config.properties")
                bootstrapper._save_jellyfin_config({"username": "family", "password": "secret123"})

                rdir = os.path.join(tmp, "radarr")
                sdir = os.path.join(tmp, "sonarr")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>rkey123</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>skey456</ApiKey></Config>")
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = rdir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = sdir

                def fake_http(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
                    if url.endswith("/api/v1/status"):
                        return {"initialized": False}
                    if url.endswith("/api/v1/auth/jellyfin"):
                        self.assertEqual(payload["hostname"], "media_center_jellyfin")
                        self.assertEqual(payload["username"], "family")
                        return {"id": 1}
                    if "library?sync=true" in url:
                        return [{"id": "lib1", "name": "Movies"}, {"id": "lib2", "name": "Series"}]
                    return {}

                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper, "_arr_api", return_value=[{"id": 4, "name": "HD-1080p"}]):
                    res = bootstrapper._bootstrap_jellyseerr(wait_seconds=10)

                self.assertTrue(res["online"])
                self.assertIn("jellyseerr:jellyfin_auth", res["changes"])
                self.assertIn("jellyseerr:libraries", res["changes"])
                self.assertIn("jellyseerr:radarr", res["changes"])
                self.assertIn("jellyseerr:sonarr", res["changes"])
                self.assertIn("jellyseerr:initialized", res["changes"])
            finally:
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = orig_r_dir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = orig_s_dir

    def test_disk_release_never_touches_unregistered_drives(self):
        import disk_manager as dm_mod
        with tempfile.TemporaryDirectory() as tmp:
            dm = dm_mod.DiskManager(tmp)
            dm._save_disk_info("H:", serial="1234-5678", label="Archive")
            released = []
            with mock.patch.object(dm_mod.os, "name", "nt"), \
                 mock.patch.object(dm, "get_active_disk", return_value={"connected": True, "letter": "H:"}), \
                 mock.patch.object(dm, "list_available_drives", return_value=[
                     {"letter": "E:", "has_marker": False},
                     {"letter": "F:", "has_marker": False},
                     {"letter": "G:", "has_marker": False},
                     {"letter": "H:", "has_marker": True},
                 ]), \
                 mock.patch.object(dm, "safely_release_drive", side_effect=lambda l, power_down=False: released.append((l, power_down)) or True):
                dm.release_all_external_drives(power_down=True)
            self.assertEqual(released, [("H", True)])

            # With no registered disk (fresh install), release must NOT touch E:/F:/G:
            dm2_dir = os.path.join(tmp, "unregistered")
            os.makedirs(dm2_dir, exist_ok=True)
            dm2 = dm_mod.DiskManager(dm2_dir)
            released2 = []
            with mock.patch.object(dm_mod.os, "name", "nt"), \
                 mock.patch.object(dm2, "get_active_disk", return_value=None), \
                 mock.patch.object(dm2, "list_available_drives", return_value=[
                     {"letter": "E:", "has_marker": False},
                     {"letter": "F:", "has_marker": False},
                 ]), \
                 mock.patch.object(dm2, "safely_release_drive", side_effect=lambda l, power_down=False: released2.append(l) or True):
                dm2.release_all_external_drives(power_down=True)
            self.assertEqual(released2, [])

    def test_docker_compose_cmd_includes_compose_file(self):
        with mock.patch.object(container_runtime, "compose_str", return_value="docker compose"):
            cmd = container_runtime.compose_up_cmd(["radarr", "sonarr"])
            self.assertEqual(cmd, 'docker compose -f "podman-compose.yml" up -d radarr sonarr')

    def test_zero_touch_bazarr_bootstrap_providers_and_languages(self):
        orig_b_root = bootstrapper.PROJECT_ROOT
        orig_b_cfg = bootstrapper.CONFIG_FILE
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        orig_r_dir = bootstrapper.radarr_sonarr_sync.RADARR_DIR
        orig_s_dir = bootstrapper.radarr_sonarr_sync.SONARR_DIR
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bootstrapper.PROJECT_ROOT = tmp
                bootstrapper.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = bootstrapper.CONFIG_FILE
                features.save_features({"enable_downloads": True, "enable_bazarr": True, "subtitle_languages": "tr,en"})

                rdir = os.path.join(tmp, "radarr")
                sdir = os.path.join(tmp, "sonarr")
                bdir = os.path.join(tmp, "services", "tools", "bazarr", "config", "config")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                os.makedirs(bdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>rkey_test_123</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>skey_test_456</ApiKey></Config>")
                with open(os.path.join(bdir, "config.yaml"), "w", encoding="utf-8") as f:
                    f.write("auth:\n  apikey: abcdef1234567890abcdef1234567890\n")
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = rdir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = sdir

                baz_state = {
                    "settings": {"general": {"use_radarr": False, "use_sonarr": False, "enabled_providers": []}, "radarr": {}, "sonarr": {}},
                    "profiles": [],
                    "tasks": [],
                }

                def fake_http(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
                    if url.endswith("/api/system/settings") and method == "GET":
                        return baz_state["settings"]
                    if url.endswith("/api/system/languages/profiles") and method == "GET":
                        return baz_state["profiles"]
                    return {}

                class _DummyResp:
                    def close(self):
                        pass

                def fake_urlopen(req, timeout=8):
                    full_url = req.full_url if hasattr(req, "full_url") else str(req)
                    if "/api/system/tasks" in full_url:
                        baz_state["tasks"].append(full_url)
                        return _DummyResp()
                    if "/api/system/settings" in full_url and req.get_method() == "POST":
                        import urllib.parse as up
                        parsed = up.parse_qs(req.data.decode("utf-8"))
                        baz_state["settings"]["general"]["use_radarr"] = parsed.get("settings-general-use_radarr", ["false"])[0] == "true"
                        baz_state["settings"]["general"]["use_sonarr"] = parsed.get("settings-general-use_sonarr", ["false"])[0] == "true"
                        baz_state["settings"]["radarr"]["apikey"] = parsed.get("settings-radarr-apikey", [""])[0]
                        baz_state["settings"]["sonarr"]["apikey"] = parsed.get("settings-sonarr-apikey", [""])[0]
                        if "settings-general-enabled_providers" in parsed:
                            baz_state["settings"]["general"]["enabled_providers"] = parsed["settings-general-enabled_providers"]
                        if "settings-general-allowed_hosts" in parsed:
                            baz_state["settings"]["general"]["allowed_hosts"] = parsed["settings-general-allowed_hosts"]
                        if "languages-profiles" in parsed:
                            import json
                            baz_state["profiles"] = json.loads(parsed["languages-profiles"][0])
                    return _DummyResp()

                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper.urllib.request, "urlopen", side_effect=fake_urlopen):
                    res1 = bootstrapper._bootstrap_bazarr(wait_seconds=10)
                    res2 = bootstrapper._bootstrap_bazarr(wait_seconds=10)

                self.assertTrue(res1["online"])
                self.assertIn("bazarr:radarr", res1["changes"])
                self.assertIn("bazarr:sonarr", res1["changes"])
                self.assertIn("bazarr:providers", res1["changes"])
                self.assertIn("bazarr:allowed_hosts", res1["changes"])
                self.assertIn("bazarr:lang_profile", res1["changes"])
                allowed = baz_state["settings"]["general"].get("allowed_hosts", [])
                self.assertIn("127.0.0.1", allowed)
                self.assertIn("media_center_bazarr", allowed)
                self.assertNotIn("*", allowed)
                self.assertNotIn("*.local", allowed)
                self.assertEqual(baz_state["settings"]["general"]["enabled_providers"], bootstrapper.DEFAULT_FREE_BAZARR_PROVIDERS)
                self.assertEqual(baz_state["profiles"][0]["name"], "PodMedia (TR/EN)")
                self.assertEqual(len(baz_state["tasks"]), 3)
                self.assertTrue(res2["online"])
                self.assertEqual(res2["changes"], [])
            finally:
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = orig_r_dir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = orig_s_dir

    def test_vpn_qbit_host_routing(self):
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.save_features({"enable_downloads": True, "enable_vpn": True})

                posted = []
                def fake_arr(port, key, ep, method="GET", payload=None, timeout=8):
                    if ep == "/api/v3/downloadclient" and method == "GET":
                        return []
                    if ep == "/api/v3/downloadclient/schema":
                        return [{"implementation": "QBittorrent", "fields": [{"name": "host", "value": ""}, {"name": "port", "value": 8080}, {"name": "movieCategory", "value": ""}]}]
                    if ep == "/api/v3/downloadclient" and method == "POST":
                        posted.append(payload)
                        return payload
                    return []

                with mock.patch.object(bootstrapper.radarr_sonarr_sync, "_get_api_key", return_value="k1"), \
                     mock.patch.object(bootstrapper.radarr_sonarr_sync, "_is_service_online", return_value=True), \
                     mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_arr_api", side_effect=fake_arr):
                    bootstrapper._bootstrap_arr_instance("radarr", 7878, os.path.join(tmp, "c.xml"), ["/movies"], "radarr", "movieCategory", wait_seconds=0)

                host_val = next(f["value"] for f in posted[0]["fields"] if f["name"] == "host")
                self.assertEqual(host_val, "media_center_gluetun")

                # Flip VPN off and verify direct qBittorrent host routing
                features.save_features({"enable_vpn": False})
                posted.clear()
                with mock.patch.object(bootstrapper.radarr_sonarr_sync, "_get_api_key", return_value="k1"), \
                     mock.patch.object(bootstrapper.radarr_sonarr_sync, "_is_service_online", return_value=True), \
                     mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_arr_api", side_effect=fake_arr):
                    bootstrapper._bootstrap_arr_instance("radarr", 7878, os.path.join(tmp, "c.xml"), ["/movies"], "radarr", "movieCategory", wait_seconds=0)
                host_val2 = next(f["value"] for f in posted[0]["fields"] if f["name"] == "host")
                self.assertEqual(host_val2, "media_center_qbittorrent")
            finally:
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg

    def test_bazarr_plex_and_jellyfin_auto_wiring(self):
        import json
        import sqlite3
        import urllib.parse as up

        orig_b_root = bootstrapper.PROJECT_ROOT
        orig_b_cfg = bootstrapper.CONFIG_FILE
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        orig_r_dir = bootstrapper.radarr_sonarr_sync.RADARR_DIR
        orig_s_dir = bootstrapper.radarr_sonarr_sync.SONARR_DIR
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bootstrapper.PROJECT_ROOT = tmp
                bootstrapper.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = bootstrapper.CONFIG_FILE
                features.save_features({
                    "media_server": "plex",
                    "enable_downloads": True,
                    "enable_bazarr": True,
                    "subtitle_languages": "tr,en",
                })

                rdir = os.path.join(tmp, "radarr")
                sdir = os.path.join(tmp, "sonarr")
                bdir = os.path.join(tmp, "services", "tools", "bazarr", "config", "config")
                pdir = os.path.join(tmp, "services", "plex", "config", "Library", "Application Support", "Plex Media Server")
                pdb_dir = os.path.join(pdir, "Plug-in Support", "Databases")
                for d in (rdir, sdir, bdir, pdb_dir):
                    os.makedirs(d, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>rkey_test_123</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as f:
                    f.write("<Config><ApiKey>skey_test_456</ApiKey></Config>")
                with open(os.path.join(bdir, "config.yaml"), "w", encoding="utf-8") as f:
                    f.write("auth:\n  apikey: abcdef1234567890abcdef1234567890\n")
                with open(os.path.join(pdir, "Preferences.xml"), "w", encoding="utf-8") as f:
                    f.write(
                        '<Preferences PlexOnlineToken="plex_tok_secret_xyz" '
                        'MachineIdentifier="mach_uuid_001" FriendlyName="HomePodMedia" '
                        'PlexOnlineUsername="testuser" PlexOnlineMail="user@example.invalid"/>'
                    )
                # Create an offline Plex library DB to verify read-only SQLite fallback
                con = sqlite3.connect(os.path.join(pdb_dir, "com.plexapp.plugins.library.db"))
                try:
                    con.execute("CREATE TABLE library_sections (id INTEGER PRIMARY KEY, name TEXT, section_type INTEGER)")
                    con.execute("INSERT INTO library_sections (id, name, section_type) VALUES (1, 'Movies', 1), (2, 'TV Shows', 2), (3, 'Music', 8)")
                    con.commit()
                finally:
                    con.close()

                bootstrapper.radarr_sonarr_sync.RADARR_DIR = rdir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = sdir

                baz_state = {
                    "settings": {
                        "general": {
                            "use_radarr": True,
                            "use_sonarr": True,
                            "use_plex": False,
                            "use_jellyfin": True,
                            "enabled_providers": list(bootstrapper.DEFAULT_FREE_BAZARR_PROVIDERS),
                            "allowed_hosts": ["localhost", "127.0.0.1", ".local", "media_center_bazarr"],
                        },
                        "radarr": {"apikey": "rkey_test_123"},
                        "sonarr": {"apikey": "skey_test_456"},
                        "plex": {},
                        "jellyfin": {},
                    },
                    "profiles": [{"profileId": 1, "name": "PodMedia (TR/EN)", "items": [{"language": "tr"}, {"language": "en"}]}],
                    "apikey_posts": [],
                    "form_posts": [],
                }

                def _apply_form(parsed):
                    baz_state["form_posts"].append(parsed)
                    bool_keys = {
                        "use_plex", "use_jellyfin", "ssl", "server_local", "disable_auto_migration",
                        "update_movie_library", "update_series_library", "set_movie_added", "set_episode_added",
                    }
                    arr_keys = {"movie_library", "movie_library_ids", "series_library", "series_library_ids"}
                    for k, vals in parsed.items():
                        parts = k.split("-")
                        if parts[0] != "settings" or len(parts) != 3:
                            continue
                        sec, fld = parts[1], parts[2]
                        baz_state["settings"].setdefault(sec, {})
                        if fld in arr_keys:
                            baz_state["settings"][sec][fld] = list(vals)
                        elif fld in bool_keys:
                            baz_state["settings"][sec][fld] = vals[0] == "true"
                        elif fld == "port":
                            baz_state["settings"][sec][fld] = int(vals[0])
                        else:
                            baz_state["settings"][sec][fld] = vals[0]

                def fake_http(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
                    if url.endswith("/api/system/settings") and method == "GET":
                        return baz_state["settings"]
                    if url.endswith("/api/system/languages/profiles") and method == "GET":
                        return baz_state["profiles"]
                    if url.endswith("/api/plex/apikey") and method == "POST":
                        baz_state["apikey_posts"].append(payload)
                        baz_state["settings"]["plex"]["apikey"] = "ENC:" + payload["apikey"]
                        baz_state["settings"]["plex"]["apikey_encrypted"] = True
                        baz_state["settings"]["plex"]["auth_method"] = "apikey"
                        return {"success": True}
                    if "/library/sections" in url:
                        raise ConnectionError("Plex offline during unit test")
                    return {}

                class _DummyResp:
                    def close(self):
                        pass

                def fake_urlopen(req, timeout=8):
                    full_url = req.full_url if hasattr(req, "full_url") else str(req)
                    if "/api/system/settings" in full_url and req.get_method() == "POST":
                        _apply_form(up.parse_qs(req.data.decode("utf-8")))
                    return _DummyResp()

                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper.urllib.request, "urlopen", side_effect=fake_urlopen):
                    # Verify offline SQLite fallback directly too
                    discovered = bootstrapper._discover_plex_libraries("plex_tok_secret_xyz")
                    self.assertEqual(discovered, {"movie_names": ["Movies"], "movie_ids": ["1"], "series_names": ["TV Shows"], "series_ids": ["2"]})

                    res1 = bootstrapper._bootstrap_bazarr(wait_seconds=0)
                    res2 = bootstrapper._bootstrap_bazarr(wait_seconds=0, force_sync=False)

                    self.assertTrue(res1["online"])
                    self.assertIn("bazarr:plex", res1["changes"])
                    self.assertEqual(baz_state["apikey_posts"], [{"apikey": "plex_tok_secret_xyz"}])
                    self.assertEqual(len(baz_state["form_posts"]), 1)
                    pf = baz_state["form_posts"][0]
                    self.assertEqual(pf["settings-general-use_plex"], ["true"])
                    self.assertEqual(pf["settings-general-use_jellyfin"], ["false"])
                    self.assertEqual(pf["settings-general-hostname"], ["bazarr:6767"])
                    self.assertEqual(pf["settings-plex-ip"], ["media_center_plex"])
                    self.assertEqual(pf["settings-plex-port"], ["32400"])
                    self.assertEqual(pf["settings-plex-disable_auto_migration"], ["true"])
                    self.assertEqual(pf["settings-plex-update_movie_library"], ["true"])
                    self.assertEqual(pf["settings-plex-update_series_library"], ["true"])
                    self.assertEqual(pf["settings-plex-set_movie_added"], ["false"])
                    self.assertEqual(pf["settings-plex-set_episode_added"], ["false"])
                    self.assertEqual(pf["settings-plex-movie_library"], ["Movies"])
                    self.assertEqual(pf["settings-plex-series_library"], ["TV Shows"])
                    self.assertEqual(pf["settings-plex-movie_library_ids"], ["1"])
                    self.assertEqual(pf["settings-plex-series_library_ids"], ["2"])
                    self.assertNotIn("settings-plex-apikey", pf)
                    self.assertNotIn("settings-plex-apikey_encrypted", pf)
                    self.assertTrue(res2["online"])
                    self.assertEqual(res2["changes"], [])
                    self.assertEqual(len(baz_state["apikey_posts"]), 1)
                    self.assertEqual(len(baz_state["form_posts"]), 1)

                    # Simulate existing OAuth config with stale container hostname -> must update hostname without resetting auth_method
                    baz_state["settings"]["plex"]["auth_method"] = "oauth"
                    baz_state["settings"]["plex"]["token"] = "ENC_OAUTH_TOK"
                    baz_state["settings"]["general"]["hostname"] = "fe3bfdc0e8b3"
                    res_oauth = bootstrapper._bootstrap_bazarr(wait_seconds=0)
                    self.assertIn("bazarr:plex", res_oauth["changes"])
                    self.assertEqual(len(baz_state["apikey_posts"]), 1)  # Did NOT call /api/plex/apikey
                    oauth_post = baz_state["form_posts"][-1]
                    self.assertEqual(oauth_post["settings-general-hostname"], ["bazarr:6767"])
                    self.assertNotIn("settings-plex-auth_method", oauth_post)
                    self.assertEqual(bootstrapper._bootstrap_bazarr(wait_seconds=0)["changes"], [])

                    # Switch to Jellyfin mode
                    features.save_features({"media_server": "jellyfin"})
                    bootstrapper._save_jellyfin_config({"api_key": "jf_key_999"})
                    baz_state["apikey_posts"].clear()
                    baz_state["form_posts"].clear()

                    jf_libs = {"movie_names": ["Movies"], "movie_ids": ["jf_m1"], "series_names": ["Series"], "series_ids": ["jf_s1"]}
                    with mock.patch.object(bootstrapper, "_discover_jellyfin_libraries", return_value=jf_libs):
                        res3 = bootstrapper._bootstrap_bazarr(wait_seconds=0)
                        res4 = bootstrapper._bootstrap_bazarr(wait_seconds=0, force_sync=False)

                    self.assertTrue(res3["online"])
                    self.assertIn("bazarr:jellyfin", res3["changes"])
                    self.assertEqual(len(baz_state["form_posts"]), 1)
                    jf_post = baz_state["form_posts"][0]
                    self.assertEqual(jf_post["settings-general-use_jellyfin"], ["true"])
                    self.assertEqual(jf_post["settings-general-use_plex"], ["false"])
                    self.assertEqual(jf_post["settings-jellyfin-url"], ["http://media_center_jellyfin:8096"])
                    self.assertEqual(jf_post["settings-jellyfin-apikey"], ["jf_key_999"])
                    self.assertEqual(jf_post["settings-jellyfin-movie_library_ids"], ["jf_m1"])
                    self.assertEqual(jf_post["settings-jellyfin-series_library_ids"], ["jf_s1"])
                    self.assertEqual(jf_post["settings-jellyfin-update_movie_library"], ["true"])
                    self.assertEqual(jf_post["settings-jellyfin-update_series_library"], ["true"])
                    self.assertEqual(jf_post["settings-jellyfin-refresh_method"], ["immediate"])
                    self.assertTrue(res4["online"])
                    self.assertEqual(res4["changes"], [])
                    self.assertEqual(len(baz_state["form_posts"]), 1)
            finally:
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = orig_r_dir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = orig_s_dir

    def test_plex_webhook_ip_migration_and_self_healing(self):
        import io
        import json
        import urllib.error
        import urllib.parse as up

        import network_watchdog

        orig_prefs_fn = bootstrapper._read_plex_prefs
        with mock.patch.object(bootstrapper, "_read_plex_prefs", return_value={"token": "tok_test", "machine_id": "mid_1"}):
            # Case 1: explicit old_lan_ip migration
            posted_urls = []
            webhook_store = [{"url": "http://192.168.50.10:32401"}, {"url": "https://hooks.example.com/plex"}]

            class _Resp:
                def __init__(self, body):
                    self._body = body.encode("utf-8")
                def read(self):
                    return self._body
                def close(self):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            def fake_urlopen(req, timeout=8):
                if req.get_method() == "GET":
                    return _Resp(json.dumps(webhook_store))
                parsed = up.parse_qs(req.data.decode("utf-8"))
                posted_urls.append(parsed.get("urls[]", []))
                return _Resp("[]")

            with mock.patch.object(network_watchdog.urllib.request, "urlopen", side_effect=fake_urlopen):
                r1 = network_watchdog.sync_plex_account_webhooks_ip("192.168.50.20", old_lan_ip="192.168.50.10")
            self.assertEqual(r1["updated"], [("192.168.50.10:32401", "192.168.50.20:32401")])
            self.assertEqual(posted_urls[-1], ["http://192.168.50.20:32401", "https://hooks.example.com/plex"])

            # Case 2: self-healing when old_lan_ip=None (only unreachable stale local listener moves; reachable peer untouched)
            posted_urls.clear()
            webhook_store2 = [{"url": "http://192.168.50.10:32401"}, {"url": "http://192.168.50.99:8123"}]

            def fake_urlopen2(req, timeout=8):
                if req.get_method() == "GET":
                    return _Resp(json.dumps(webhook_store2))
                parsed = up.parse_qs(req.data.decode("utf-8"))
                posted_urls.append(parsed.get("urls[]", []))
                return _Resp("[]")

            def fake_port_open(host, port, timeout=0.5):
                if (host, int(port)) == ("192.168.50.20", 32401):
                    return True
                if (host, int(port)) == ("192.168.50.99", 8123):
                    return True  # Another LAN device still alive on 8123 -> must NOT touch!
                return False

            with mock.patch.object(network_watchdog.urllib.request, "urlopen", side_effect=fake_urlopen2), \
                 mock.patch.object(network_watchdog, "_is_tcp_port_open", side_effect=fake_port_open):
                r2 = network_watchdog.sync_plex_account_webhooks_ip("192.168.50.20", old_lan_ip=None)
            self.assertEqual(r2["updated"], [("192.168.50.10:32401", "192.168.50.20:32401")])
            self.assertEqual(posted_urls[-1], ["http://192.168.50.20:32401", "http://192.168.50.99:8123"])
        self.assertIs(bootstrapper._read_plex_prefs, orig_prefs_fn)

    def test_bazarr_plex_webhook_auto_registration(self):
        import io
        import urllib.error
        import urllib.parse as up

        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.save_features({"media_server": "plex"})

                bkey = "abcdef1234567890abcdef1234567890"
                hdrs = {"X-API-KEY": bkey, "Accept": "application/json"}

                # 1. HTTP 403 -> non-Plex-Pass silently skips
                def fake_403(*a, **kw):
                    raise urllib.error.HTTPError(a[0], 403, "Forbidden", {}, io.BytesIO(b""))

                with mock.patch.object(bootstrapper, "_read_plex_prefs", return_value={"token": "t1"}), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_403):
                    self.assertFalse(bootstrapper._ensure_bazarr_plex_webhook(bkey, hdrs, current_hostname="bazarr:6767"))

                # 2. HTTP 422 fallback to <lan_ip>:6767 + stale cleanup + idempotency
                import network_watchdog
                state = {
                    "host": "bazarr:6767",
                    "webhooks": [
                        {"url": f"http://192.168.50.10:6767/api/webhooks/plex?apikey={bkey}&instance=Bazarr"},
                    ],
                    "deleted": [],
                    "created": [],
                }

                def fake_http(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
                    if "/api/plex/webhook/list" in url:
                        return {
                            "data": {
                                "webhooks": list(state["webhooks"]),
                                "plexPassSubscription": {"has_webhooks_feature": True},
                            }
                        }
                    if "/api/plex/webhook/delete" in url:
                        state["deleted"].append(payload["webhook_url"])
                        state["webhooks"] = [w for w in state["webhooks"] if w["url"] != payload["webhook_url"]]
                        return {"data": {"success": True}}
                    if "/api/plex/webhook/create" in url:
                        if state["host"] == "bazarr:6767":
                            raise urllib.error.HTTPError(url, 422, "Validation", {}, io.BytesIO(b""))
                        new_u = f"http://{state['host']}/api/webhooks/plex?apikey={bkey}&instance=Bazarr"
                        state["webhooks"].append({"url": new_u})
                        state["created"].append(new_u)
                        return {"data": {"success": True}}
                    return {}

                class _DummyResp:
                    def close(self):
                        pass

                def fake_urlopen(req, timeout=8):
                    parsed = up.parse_qs(req.data.decode("utf-8"))
                    if "settings-general-hostname" in parsed:
                        state["host"] = parsed["settings-general-hostname"][0]
                    return _DummyResp()

                with mock.patch.object(bootstrapper, "_read_plex_prefs", return_value={"token": "t1"}), \
                     mock.patch.object(network_watchdog, "detect_lan_ip", return_value="192.168.50.20"), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper.urllib.request, "urlopen", side_effect=fake_urlopen):
                    created = bootstrapper._ensure_bazarr_plex_webhook(bkey, hdrs, current_hostname="bazarr:6767")
                    self.assertTrue(created)
                    self.assertEqual(state["deleted"], [f"http://192.168.50.10:6767/api/webhooks/plex?apikey={bkey}&instance=Bazarr"])
                    self.assertEqual(state["host"], "192.168.50.20:6767")
                    self.assertEqual(state["created"], [f"http://192.168.50.20:6767/api/webhooks/plex?apikey={bkey}&instance=Bazarr"])
                    # Idempotent on 2nd run
                    second = bootstrapper._ensure_bazarr_plex_webhook(bkey, hdrs, current_hostname=state["host"])
                    self.assertFalse(second)
            finally:
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg

    def test_arr_connect_notifications_plex_and_jellyfin(self):
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        orig_b_cfg = bootstrapper.CONFIG_FILE
        with tempfile.TemporaryDirectory() as tmp:
            try:
                features.PROJECT_ROOT = tmp
                features.CONFIG_FILE = os.path.join(tmp, "config.properties")
                bootstrapper.CONFIG_FILE = features.CONFIG_FILE
                features.save_features({"media_server": "plex"})
                bootstrapper._save_jellyfin_config({"api_key": "jf_secret_1"})

                notifs = []
                calls = []
                next_id = [10]

                def make_schemas(kind):
                    extra_del = ["onMovieDelete", "onMovieFileDelete", "onMovieFileDeleteForUpgrade"] if kind == "radarr" else ["onSeriesDelete", "onEpisodeFileDelete", "onEpisodeFileDeleteForUpgrade"]
                    base = {"onDownload": False, "onUpgrade": False, "onRename": False}
                    for k in extra_del:
                        base[k] = False
                    return [
                        {
                            "implementation": "PlexServer",
                            **base,
                            "fields": [
                                {"name": "host", "value": ""}, {"name": "port", "value": 32400},
                                {"name": "useSsl", "value": False}, {"name": "authToken", "value": ""},
                                {"name": "updateLibrary", "value": False}, {"name": "mapFrom", "value": ""}, {"name": "mapTo", "value": ""},
                            ],
                        },
                        {
                            "implementation": "MediaBrowser",
                            **base,
                            "fields": [
                                {"name": "host", "value": ""}, {"name": "port", "value": 8096},
                                {"name": "useSsl", "value": False}, {"name": "apiKey", "value": ""},
                                {"name": "notify", "value": False}, {"name": "updateLibrary", "value": False},
                                {"name": "mapFrom", "value": ""}, {"name": "mapTo", "value": ""},
                            ],
                        },
                    ]

                for kind, port, exp_from, exp_to in (("radarr", 7878, "/movies", "/media/movies"), ("sonarr", 8989, "/tv", "/media/series")):
                    notifs.clear()
                    calls.clear()

                    def fake_arr(p, key, ep, method="GET", payload=None, timeout=8, _kind=kind):
                        calls.append((method, ep))
                        if ep == "/api/v3/notification" and method == "GET":
                            # Simulate real Radarr/Sonarr behavior: redact apiKey fields to ******** in GET responses
                            masked_out = []
                            for n in notifs:
                                ncopy = {k: v for k, v in n.items() if k != "fields"}
                                ncopy["fields"] = [
                                    {**f, "value": ("********" if f.get("name") in ("authToken", "apiKey") and f.get("value") else f.get("value")), "privacy": ("apiKey" if f.get("name") in ("authToken", "apiKey") else "normal")}
                                    for f in n.get("fields", [])
                                ]
                                masked_out.append(ncopy)
                            return masked_out
                        if ep == "/api/v3/notification/schema" and method == "GET":
                            return make_schemas(_kind)
                        if ep.startswith("/api/v3/notification?") and method == "POST":
                            item = dict(payload)
                            item["id"] = next_id[0]
                            next_id[0] += 1
                            notifs.append(item)
                            return item
                        if ep.startswith("/api/v3/notification/") and method == "PUT":
                            nid = int(ep.split("/")[-1].split("?")[0])
                            for i, n in enumerate(notifs):
                                if n["id"] == nid:
                                    notifs[i] = dict(payload)
                            return payload
                        if ep.startswith("/api/v3/notification/") and method == "DELETE":
                            nid = int(ep.split("/")[-1])
                            notifs[:] = [n for n in notifs if n["id"] != nid]
                            return {}
                        return {}

                    features.save_features({"media_server": "plex"})
                    with mock.patch.object(bootstrapper, "_read_plex_prefs", return_value={"token": "plex_tok_1"}), \
                         mock.patch.object(bootstrapper, "_arr_api", side_effect=fake_arr):
                        c1 = bootstrapper._sync_arr_media_server_notification(kind, port, "k1")
                        c2 = bootstrapper._sync_arr_media_server_notification(kind, port, "k1")
                    self.assertEqual(c1, ["connect:PodMedia Plex"])
                    self.assertEqual(c2, [])
                    self.assertIn(("POST", "/api/v3/notification?forceSave=true"), calls)
                    fmap = {f["name"]: f["value"] for f in notifs[0]["fields"]}
                    self.assertEqual(fmap["host"], "media_center_plex")
                    self.assertEqual(fmap["mapFrom"], exp_from)
                    self.assertEqual(fmap["mapTo"], exp_to)

                    # Switch to Jellyfin -> deletes PodMedia Plex and creates PodMedia Jellyfin
                    features.save_features({"media_server": "jellyfin"})
                    calls.clear()
                    with mock.patch.object(bootstrapper, "_read_plex_prefs", return_value={"token": "plex_tok_1"}), \
                         mock.patch.object(bootstrapper, "_arr_api", side_effect=fake_arr):
                        c3 = bootstrapper._sync_arr_media_server_notification(kind, port, "k1")
                        c4 = bootstrapper._sync_arr_media_server_notification(kind, port, "k1")
                    self.assertEqual(c3, ["connect:removed:PodMedia Plex", "connect:PodMedia Jellyfin"])
                    self.assertEqual(c4, [])
                    self.assertEqual(len(notifs), 1)
                    self.assertEqual(notifs[0]["name"], "PodMedia Jellyfin")
            finally:
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg
                bootstrapper.CONFIG_FILE = orig_b_cfg

    def test_no_personal_leaks_in_tracked_files(self):
        import re
        import subprocess
        try:
            tracked = subprocess.check_output(["git", "ls-files"], cwd=PROJECT_ROOT, text=True).splitlines()
            untracked = subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard"], cwd=PROJECT_ROOT, text=True).splitlines()
            files = sorted(set(tracked + untracked))
        except Exception:
            files = []
        for rel in files:
            if rel.startswith("tests/") or rel.endswith((".png", ".ico", ".svg")):
                continue
            fpath = os.path.join(PROJECT_ROOT, rel)
            if not os.path.isfile(fpath):
                continue
            with open(fpath, encoding="utf-8", errors="ignore") as fp:
                txt = fp.read()
            self.assertNotIn("D:\\media_center", txt, f"Hardcoded local path leaked in {rel}")
            lan_hits = [ip for ip in re.findall(r"192\.168\.\d+\.\d+", txt) if ip != "192.168.0.0"]
            self.assertEqual(lan_hits, [], f"Personal LAN IP leaked in {rel}: {lan_hits}")


if __name__ == "__main__":
    unittest.main()
