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

    @staticmethod
    def _apply_bazarr_form(settings_dict, parsed):
        """Simulates Bazarr save_settings() into an in-memory settings dictionary for unit tests."""
        bool_keys = {
            "use_radarr", "use_sonarr", "use_plex", "use_jellyfin", "ssl", "server_local",
            "disable_auto_migration", "update_movie_library", "update_series_library",
            "set_movie_added", "set_episode_added", "upgrade_subs", "upgrade_manual",
            "adaptive_searching", "utf8_encode", "use_embedded_subs", "embedded_subs_show_desired",
            "parse_embedded_audio_track", "ignore_pgs_subs", "ignore_vobsub_subs", "use_subsync",
            "no_fix_framerate", "gss", "force_audio", "use_original_language",
            "auto_use_original_language", "use_subsync_threshold", "use_subsync_movie_threshold",
        }
        int_keys = {
            "port", "minimum_score", "minimum_score_movie", "days_to_upgrade_subs",
            "upgrade_frequency", "wanted_search_frequency", "wanted_search_frequency_movie",
            "max_offset_seconds", "quality_max_offset_seconds", "subsync_threshold",
            "subsync_movie_threshold", "concurrent_syncs",
        }
        float_keys = {"quality_max_framerate_deviation"}
        arr_keys = {
            "enabled_providers", "allowed_hosts", "blacklisted_providers",
            "movie_library", "movie_library_ids", "series_library", "series_library_ids",
            "excluded_tags",
        }
        for k, vals in parsed.items():
            parts = k.split("-")
            if parts[0] == "subzero" and len(parts) == 2:
                gen = settings_dict.setdefault("general", {})
                mods = list(gen.get("subzero_mods") or [])
                if vals[0] == "true" and parts[1] not in mods:
                    mods.append(parts[1])
                gen["subzero_mods"] = mods
                continue
            if parts[0] != "settings" or len(parts) not in (3, 4):
                continue
            target = settings_dict.setdefault(parts[1], {})
            if len(parts) == 4:
                target = target.setdefault(parts[2], {})
            fld = parts[-1]
            if fld in arr_keys:
                target[fld] = list(vals)
            elif fld in bool_keys:
                target[fld] = vals[0] == "true"
            elif fld in int_keys:
                target[fld] = int(vals[0])
            elif fld in float_keys:
                target[fld] = float(vals[0])
            else:
                target[fld] = vals[0]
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
                self.assertFalse(feats["enable_downloads"])
                self.assertFalse(feats["enable_music"])
                self.assertFalse(feats["enable_bazarr"])
                self.assertFalse(feats["idle_exit"])
                self.assertFalse(feats["onboarding_completed"])
                self.assertEqual(feats["enabled_modes"], ["video"])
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
            self.assertEqual(cmd, 'docker compose -f "compose.yaml" up -d radarr sonarr')

        with tempfile.TemporaryDirectory() as tmp:
            legacy_path = os.path.join(tmp, "podman-compose.yml")
            with open(legacy_path, "w", encoding="utf-8") as fp:
                fp.write("services: {}\n")
            self.assertEqual(container_runtime.resolve_compose_file(tmp), "podman-compose.yml")
            modern_path = os.path.join(tmp, "compose.yaml")
            with open(modern_path, "w", encoding="utf-8") as fp:
                fp.write("services: {}\n")
            self.assertEqual(container_runtime.resolve_compose_file(tmp), "compose.yaml")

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
                        import json, urllib.parse as up
                        parsed = up.parse_qs(req.data.decode("utf-8"))
                        self._apply_bazarr_form(baz_state["settings"], parsed)
                        if "languages-profiles" in parsed:
                            baz_state["profiles"] = json.loads(parsed["languages-profiles"][0])
                    return _DummyResp()

                import bazarr_archive
                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper.urllib.request, "urlopen", side_effect=fake_urlopen), \
                     mock.patch.object(bazarr_archive, "is_bazarr_mount_healthy_external", return_value=False), \
                     mock.patch.object(bazarr_archive, "sync_archive_tags_in_arr", return_value={}):
                    res1 = bootstrapper._bootstrap_bazarr(wait_seconds=10)
                    res2 = bootstrapper._bootstrap_bazarr(wait_seconds=10)

                self.assertTrue(res1["online"])
                self.assertIn("bazarr:radarr", res1["changes"])
                self.assertIn("bazarr:sonarr", res1["changes"])
                self.assertIn("bazarr:providers", res1["changes"])
                self.assertIn("bazarr:allowed_hosts", res1["changes"])
                self.assertIn("bazarr:lang_profile", res1["changes"])
                self.assertIn("bazarr:quality_subsync", res1["changes"])
                allowed = baz_state["settings"]["general"].get("allowed_hosts", [])
                self.assertIn("127.0.0.1", allowed)
                self.assertIn("media_center_bazarr", allowed)
                self.assertIn("bazarr", allowed)
                self.assertNotIn("*", allowed)
                self.assertNotIn("*.local", allowed)
                self.assertEqual(baz_state["settings"]["general"]["enabled_providers"], bootstrapper.DEFAULT_FREE_BAZARR_PROVIDERS)
                self.assertEqual(baz_state["profiles"][0]["name"], "PodMedia (TR/EN)")
                gen_s = baz_state["settings"]["general"]
                sub_s = baz_state["settings"]["subsync"]
                self.assertEqual(gen_s["minimum_score"], 70)
                self.assertEqual(gen_s["minimum_score_movie"], 60)
                self.assertEqual(gen_s["days_to_upgrade_subs"], 14)
                self.assertTrue(gen_s["ignore_pgs_subs"])
                self.assertTrue(gen_s["ignore_vobsub_subs"])
                self.assertTrue(gen_s["parse_embedded_audio_track"])
                for mod in ("common", "remove_tags", "OCR_fixes", "remove_HI"):
                    self.assertIn(mod, gen_s["subzero_mods"])
                self.assertTrue(sub_s["use_subsync"])
                self.assertFalse(sub_s["no_fix_framerate"])
                self.assertTrue(sub_s["gss"])
                self.assertEqual(sub_s["max_offset_seconds"], 120)
                self.assertEqual(sub_s["quality_max_offset_seconds"], 120)
                self.assertTrue(sub_s["use_original_language"])
                self.assertTrue(sub_s["auto_use_original_language"])
                self.assertEqual(sub_s["subsync_threshold"], 96)
                self.assertEqual(sub_s["subsync_movie_threshold"], 90)
                self.assertIn("embeddedsubtitles", sub_s["checker"]["blacklisted_providers"])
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
                    self._apply_bazarr_form(baz_state["settings"], parsed)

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

    def test_initialize_workspace_and_onboarding_config(self):
        import configparser
        import shutil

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

                for src_rel in (
                    "config.properties.example",
                    os.path.join("services", "plex", ".env.example"),
                    os.path.join("services", "jellyfin", ".env.example"),
                    os.path.join("services", "tools", "vpn", ".env.example"),
                    os.path.join("services", "tools", "slskd", "slskd.yml.example"),
                    os.path.join("services", "tools", "radarr", "config.xml.example"),
                    os.path.join("services", "tools", "sonarr", "config.xml.example"),
                    os.path.join("services", "tools", "prowlarr", "config.xml.example"),
                ):
                    src_f = os.path.join(PROJECT_ROOT, src_rel)
                    dst_f = os.path.join(tmp, src_rel)
                    os.makedirs(os.path.dirname(dst_f), exist_ok=True)
                    shutil.copyfile(src_f, dst_f)

                with mock.patch.object(network_watchdog, "sync_network_configuration", return_value={"status": "ok", "changes": []}):
                    res = bootstrapper.apply_onboarding_config({
                        "media_server": "plex",
                        "plex_claim": "claim-testtoken1234",
                        "enable_downloads": True,
                        "enable_bazarr": True,
                        "enable_vpn": True,
                        "enable_music": True,
                        "timezone": "Europe/Istanbul",
                        "subtitle_languages": "tr,en",
                        "vpn_provider": "protonvpn",
                        "vpn_type": "wireguard",
                        "wg_private_key": "wg_priv_dummy_key",
                        "wg_addresses": "10.2.0.2/32",
                        "slskd_username": "family_music",
                        "slskd_password": "music_pass_1",
                        "bazarr_opensubtitles_user": "os_u",
                        "bazarr_opensubtitles_pass": "os_p",
                        "bazarr_subdl_key": "subdl_k",
                    })
                    res_again = bootstrapper.initialize_workspace(tmp)

                self.assertEqual(res["status"], "ok")
                self.assertTrue(res["features"]["onboarding_completed"])
                self.assertEqual(res["features"]["media_server"], "plex")
                self.assertTrue(res["features"]["enable_vpn"])
                self.assertTrue(res["features"]["enable_bazarr"])
                self.assertEqual(res_again["copied"], [])
                self.assertEqual(res_again["keys_generated"], [])

                with open(os.path.join(tmp, "services", "plex", ".env"), encoding="utf-8") as fp:
                    plex_env = fp.read()
                self.assertIn("PLEX_CLAIM=claim-testtoken1234", plex_env)
                self.assertIn("TZ=Europe/Istanbul", plex_env)

                with open(os.path.join(tmp, "services", "tools", "vpn", ".env"), encoding="utf-8") as fp:
                    vpn_env = fp.read()
                self.assertIn("VPN_SERVICE_PROVIDER=protonvpn", vpn_env)
                self.assertIn("WIREGUARD_PRIVATE_KEY=wg_priv_dummy_key", vpn_env)

                with open(os.path.join(tmp, "services", "tools", "slskd", "config", "slskd.yml"), encoding="utf-8") as fp:
                    slsk_yml = fp.read()
                self.assertIn('"family_music"', slsk_yml)
                self.assertIn('"music_pass_1"', slsk_yml)
                self.assertNotIn("slskd_secret_api_key_2026", slsk_yml)

                cfg = configparser.ConfigParser()
                cfg.read(bootstrapper.CONFIG_FILE, encoding="utf-8")
                self.assertEqual(cfg.get("bazarr", "subdl_api_key"), "subdl_k")
            finally:
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg

    def test_doctor_report_structure_and_no_secrets(self):
        import json

        rep = bootstrapper.run_doctor()
        for key in ("os", "python_version", "workspace_ready", "runtime", "features", "network", "disk", "ports_open"):
            self.assertIn(key, rep)
        dumped = json.dumps(rep).lower()
        for forbidden in ("plexonlinetoken", "opensubtitles_pass", "subdl_api_key", "wg_private_key", "wireguard_private_key"):
            self.assertNotIn(forbidden, dumped)

    def test_compose_files_follow_docker_and_podman_spec(self):
        compose_paths = [
            os.path.join("services", "plex", "compose.yaml"),
            os.path.join("services", "jellyfin", "compose.yaml"),
            os.path.join("services", "tools", "compose.yaml"),
            os.path.join("services", "tools", "vpn", "compose.yaml"),
        ]
        for rel in compose_paths:
            fpath = os.path.join(PROJECT_ROOT, rel)
            self.assertTrue(os.path.isfile(fpath), f"Missing standard compose file: {rel}")
            with open(fpath, encoding="utf-8") as fp:
                txt = fp.read()
            self.assertNotIn('version:', txt, f"Obsolete compose version key in {rel}")
            self.assertIn("external: true", txt, f"Missing external: true under networks in {rel}")
            self.assertNotIn("PUID=1000", txt, f"Hardcoded PUID=1000 in {rel}")
            self.assertNotIn("PGID=1000", txt, f"Hardcoded PGID=1000 in {rel}")
            self.assertNotIn(":latest", txt, f"Unpinned :latest tag found in {rel}")
            self.assertIn("_IMAGE:-", txt, f"Missing parameterized pinned image var in {rel}")

    def test_no_auto_updater_option(self):
        import settings_manager

        self.assertFalse(os.path.exists(os.path.join(PROJECT_ROOT, "app", "auto_updater.py")))
        with open(os.path.join(PROJECT_ROOT, "config.properties.example"), encoding="utf-8") as fp:
            self.assertNotIn("auto_update_enabled", fp.read())
        with mock.patch.object(settings_manager, "CONFIG_PROPERTIES_PATH", os.path.join(PROJECT_ROOT, "nonexistent_cfg.properties")), \
             mock.patch.object(settings_manager, "PLEX_ENV_PATH", os.path.join(PROJECT_ROOT, "nonexistent.env")):
            s = settings_manager.get_settings()
            self.assertNotIn("auto_update_enabled", s)

    def test_image_manager_pinning_override_and_rollback(self):
        import types
        import image_manager
        import podman_manager
        import container_runtime

        orig_im_root = image_manager.PROJECT_ROOT
        orig_im_cfg = image_manager.CONFIG_FILE
        orig_f_cfg = features.CONFIG_FILE
        orig_pm_root = podman_manager.project_root
        with tempfile.TemporaryDirectory() as tmp:
            try:
                image_manager.PROJECT_ROOT = tmp
                image_manager.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.CONFIG_FILE = image_manager.CONFIG_FILE
                podman_manager.project_root = tmp
                features.save_features({"media_server": "jellyfin", "enable_downloads": True, "enable_vpn": True})

                ref, tag, is_ov = image_manager.get_effective_image("bazarr")
                self.assertEqual(tag, image_manager.PINNED_IMAGES["bazarr"][1])
                self.assertFalse(is_ov)

                with self.assertRaises(ValueError):
                    image_manager.set_image_override("bazarr", "bad tag/!!")

                image_manager.set_image_override("bazarr", "latest")
                ref2, tag2, is_ov2 = image_manager.get_effective_image("bazarr")
                self.assertEqual(ref2, "lscr.io/linuxserver/bazarr:latest")
                self.assertTrue(is_ov2)
                self.assertEqual(image_manager.get_compose_image_env()["BAZARR_IMAGE"], "lscr.io/linuxserver/bazarr:latest")

                image_manager.clear_image_override("bazarr")
                _, tag3, is_ov3 = image_manager.get_effective_image("bazarr")
                self.assertEqual(tag3, image_manager.PINNED_IMAGES["bazarr"][1])
                self.assertFalse(is_ov3)

                # Pull failure leaves existing container and config untouched
                with mock.patch.object(image_manager.subprocess, "run", return_value=types.SimpleNamespace(returncode=1, stdout="", stderr="pull denied")), \
                     mock.patch.object(container_runtime, "stop_containers") as stop_m:
                    res = image_manager.update_service_image("bazarr", target_tag="latest")
                self.assertEqual(res["status"], "error")
                stop_m.assert_not_called()
                self.assertEqual(image_manager.get_image_overrides(), {})

                # Pull success saves override, stops cleanly, preserves stub mode, and gluetun re-links qbittorrent
                run_cmds = []
                stopped = []
                removed = []
                with mock.patch.object(image_manager.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="pulled", stderr="")), \
                     mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_gluetun", "media_center_qbittorrent"}), \
                     mock.patch.object(container_runtime, "inspect_format", side_effect=lambda cname, fmt: "docker.io/qmcgaw/gluetun:v3.41.3"), \
                     mock.patch.object(podman_manager, "get_container_mount_mode", return_value="stub"), \
                     mock.patch.object(container_runtime, "stop_containers", side_effect=lambda names, timeout_sec=10: stopped.extend(names) or True), \
                     mock.patch.object(container_runtime, "remove_container", side_effect=lambda cname, force=True: removed.append(cname) or True), \
                     mock.patch.object(podman_manager, "ensure_network", return_value=iter(["net ok\n"])), \
                     mock.patch.object(podman_manager, "run_command_generator", side_effect=lambda cmd, cwd=None, force_stub=False: (run_cmds.append((cmd, cwd, force_stub)), iter(["started\n"]))[1]):
                    res_ok = image_manager.update_service_image("gluetun", target_tag="latest")

                self.assertEqual(res_ok["status"], "ok")
                self.assertEqual(image_manager.get_image_overrides().get("gluetun"), "latest")
                self.assertIn("media_center_gluetun", stopped)
                self.assertIn("media_center_qbittorrent", stopped)
                self.assertEqual(len(run_cmds), 2)
                self.assertTrue(run_cmds[0][2])  # preserved force_stub=True for gluetun
                self.assertIn("qbittorrent", run_cmds[1][0])

                # Legacy / never-updated containers must NOT trigger false rollback or custom flag
                with mock.patch.object(container_runtime, "list_container_states_and_images", return_value={
                    "media_center_plex": {"image": "lscr.io/linuxserver/plex:latest", "running": True},
                }):
                    st_map = image_manager.get_all_image_status(force=True)
                self.assertEqual(len(st_map), len(image_manager.PINNED_IMAGES))
                self.assertTrue(st_map["plex"]["is_running"])
                self.assertFalse(st_map["plex"]["is_overridden"])
                self.assertFalse(st_map["plex"]["can_rollback"])
                self.assertEqual(st_map["plex"]["running_tag"], "latest")
                self.assertTrue(st_map["gluetun"]["is_overridden"])
                self.assertTrue(st_map["gluetun"]["can_rollback"])

                # Rollback removes override and reverts to pinned baseline
                with mock.patch.object(image_manager.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="pulled", stderr="")), \
                     mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_gluetun"}), \
                     mock.patch.object(container_runtime, "inspect_format", return_value="docker.io/qmcgaw/gluetun:latest"), \
                     mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"), \
                     mock.patch.object(container_runtime, "stop_containers", return_value=True), \
                     mock.patch.object(container_runtime, "remove_container", return_value=True), \
                     mock.patch.object(podman_manager, "ensure_network", return_value=iter([])), \
                     mock.patch.object(podman_manager, "run_command_generator", return_value=iter(["ok\n"])):
                    rb = image_manager.rollback_service_image("gluetun")
                self.assertEqual(rb["status"], "ok")
                self.assertNotIn("gluetun", image_manager.get_image_overrides())
            finally:
                image_manager.clear_status_cache()
                image_manager.clear_remote_cache()
                image_manager.PROJECT_ROOT = orig_im_root
                image_manager.CONFIG_FILE = orig_im_cfg
                features.CONFIG_FILE = orig_f_cfg
                podman_manager.project_root = orig_pm_root

    def test_verified_version_catalog_ci_and_remote_update_rollback(self):
        import io
        import json
        import types
        import image_manager
        import podman_manager
        import container_runtime

        vpath = os.path.join(PROJECT_ROOT, "versions.json")
        self.assertTrue(os.path.isfile(vpath))
        self.assertTrue(os.path.isfile(os.path.join(PROJECT_ROOT, "scripts", "sync_verified_versions.py")))
        self.assertTrue(os.path.isfile(os.path.join(PROJECT_ROOT, ".github", "workflows", "update-versions.yml")))

        with open(vpath, encoding="utf-8") as fp:
            catalog = json.load(fp)
        svcs = catalog.get("services") or {}
        self.assertEqual(set(svcs.keys()), set(image_manager.PINNED_IMAGES.keys()))

        # Ensure versions.json stays in exact sync with all 4 compose.yaml files
        compose_all = ""
        for rel in (
            os.path.join("services", "plex", "compose.yaml"),
            os.path.join("services", "jellyfin", "compose.yaml"),
            os.path.join("services", "tools", "compose.yaml"),
            os.path.join("services", "tools", "vpn", "compose.yaml"),
        ):
            with open(os.path.join(PROJECT_ROOT, rel), encoding="utf-8") as fp:
                compose_all += fp.read() + "\n"
        for svc, meta in svcs.items():
            self.assertEqual(meta["repo"], image_manager.PINNED_IMAGES[svc][0])
            self.assertEqual(meta["tag"], image_manager.PINNED_IMAGES[svc][1])
            expected_expr = f"${{{meta['env_var']}:-{meta['repo']}:{meta['tag']}}}"
            self.assertIn(expected_expr, compose_all, f"compose default mismatch for {svc}")

        orig_im_root = image_manager.PROJECT_ROOT
        orig_im_cfg = image_manager.CONFIG_FILE
        orig_f_cfg = features.CONFIG_FILE
        orig_pm_root = podman_manager.project_root
        with tempfile.TemporaryDirectory() as tmp:
            try:
                image_manager.PROJECT_ROOT = tmp
                image_manager.CONFIG_FILE = os.path.join(tmp, "config.properties")
                features.CONFIG_FILE = image_manager.CONFIG_FILE
                podman_manager.project_root = tmp
                image_manager.clear_status_cache()
                image_manager.clear_remote_cache()

                with open(os.path.join(tmp, "versions.json"), "w", encoding="utf-8") as fp:
                    json.dump(catalog, fp)

                remote_payload = {
                    "schema_version": 1,
                    "updated_at": "2026-12-26",
                    "services": {
                        "bazarr": {"repo": "lscr.io/linuxserver/bazarr", "tag": "1.6.4", "env_var": "BAZARR_IMAGE"},
                        # Untrusted repository hijacking attempt must be rejected
                        "radarr": {"repo": "evil.io/radarr", "tag": "9.9.9", "env_var": "RADARR_IMAGE"},
                        # Unpinned :latest in remote must be rejected
                        "sonarr": {"repo": "lscr.io/linuxserver/sonarr", "tag": "latest", "env_var": "SONARR_IMAGE"},
                    },
                }

                def _mock_urlopen(req, timeout=5):
                    return io.BytesIO(json.dumps(remote_payload).encode("utf-8"))

                with mock.patch.object(image_manager.urllib.request, "urlopen", side_effect=_mock_urlopen), \
                     mock.patch.object(container_runtime, "list_container_states_and_images", return_value={}):
                    summary = image_manager.get_catalog_summary(force=True, check_remote=True)

                imgs = summary["images"]
                self.assertEqual(summary["catalog_updated_at"], "2026-12-26")
                self.assertEqual(summary["available_updates"], ["bazarr"])
                self.assertTrue(imgs["bazarr"]["update_available"])
                self.assertEqual(imgs["bazarr"]["verified_tag"], "1.6.4")
                self.assertFalse(imgs["bazarr"]["can_rollback"])
                self.assertFalse(imgs["radarr"]["update_available"])
                self.assertFalse(imgs["sonarr"]["update_available"])

                # Offline failure degrades gracefully without raising
                image_manager.clear_remote_cache()
                with mock.patch.object(image_manager.urllib.request, "urlopen", side_effect=OSError("offline")):
                    self.assertIsNone(image_manager.fetch_remote_catalog(force=True))

                # Update to verified version saves previous tag and allows 1-click rollback
                with mock.patch.object(image_manager.urllib.request, "urlopen", side_effect=_mock_urlopen), \
                     mock.patch.object(image_manager.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="ok", stderr="")), \
                     mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_bazarr"}), \
                     mock.patch.object(container_runtime, "inspect_format", return_value="lscr.io/linuxserver/bazarr:1.6.3"), \
                     mock.patch.object(container_runtime, "list_container_states_and_images", return_value={"media_center_bazarr": {"image": "lscr.io/linuxserver/bazarr:1.6.4", "running": True}}), \
                     mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"), \
                     mock.patch.object(container_runtime, "stop_containers", return_value=True), \
                     mock.patch.object(container_runtime, "remove_container", return_value=True), \
                     mock.patch.object(podman_manager, "ensure_network", return_value=iter([])), \
                     mock.patch.object(podman_manager, "run_command_generator", return_value=iter(["ok\n"])):
                    up_res = image_manager.update_service_image("bazarr", target_tag="verified")
                self.assertEqual(up_res["status"], "ok")
                self.assertEqual(image_manager.get_image_overrides().get("bazarr"), "1.6.4")
                self.assertEqual(image_manager.get_previous_tags().get("bazarr"), "1.6.3")
                with mock.patch.object(image_manager.urllib.request, "urlopen", side_effect=_mock_urlopen), \
                     mock.patch.object(container_runtime, "list_container_states_and_images", return_value={}):
                    after_up = image_manager.get_all_image_status(force=True)
                self.assertTrue(after_up["bazarr"]["can_rollback"])

                with mock.patch.object(image_manager.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="ok", stderr="")), \
                     mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_bazarr"}), \
                     mock.patch.object(container_runtime, "inspect_format", return_value="lscr.io/linuxserver/bazarr:1.6.4"), \
                     mock.patch.object(container_runtime, "list_container_states_and_images", return_value={"media_center_bazarr": {"image": "lscr.io/linuxserver/bazarr:1.6.3", "running": True}}), \
                     mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"), \
                     mock.patch.object(container_runtime, "stop_containers", return_value=True), \
                     mock.patch.object(container_runtime, "remove_container", return_value=True), \
                     mock.patch.object(podman_manager, "ensure_network", return_value=iter([])), \
                     mock.patch.object(podman_manager, "run_command_generator", return_value=iter(["ok\n"])):
                    rb_res = image_manager.rollback_service_image("bazarr")
                self.assertEqual(rb_res["status"], "ok")
                self.assertNotIn("bazarr", image_manager.get_image_overrides())
                self.assertNotIn("bazarr", image_manager.get_previous_tags())
                with mock.patch.object(container_runtime, "list_container_states_and_images", return_value={}):
                    after_rb = image_manager.get_all_image_status(force=True)
                self.assertFalse(after_rb["bazarr"]["can_rollback"])
            finally:
                image_manager.clear_status_cache()
                image_manager.clear_remote_cache()
                image_manager.PROJECT_ROOT = orig_im_root
                image_manager.CONFIG_FILE = orig_im_cfg
                features.CONFIG_FILE = orig_f_cfg
                podman_manager.project_root = orig_pm_root

    def test_tray_initial_state_respects_jellyfin_features(self):
        import tray
        jf_feats = {
            "media_server": "jellyfin",
            "enable_downloads": False,
            "enable_music": False,
            "enable_bazarr": False,
            "enable_vpn": False,
            "enable_jellyseerr": False,
            "enabled_modes": ["video"],
        }
        with mock.patch.object(tray.features, "get_features", return_value=jf_feats), \
             mock.patch.object(tray.podman_manager, "is_plextraktsync_configured", return_value=False):
            app = tray.PodMediaTrayApp(3000)
        self.assertEqual(app._media_server(), "jellyfin")
        self.assertFalse(app._is_feat("enable_downloads"))
        self.assertFalse(app._is_feat("enable_music"))
        self.assertFalse(app._multi_mode_enabled())

    def test_tray_language_syncs_live_with_ui_feature(self):
        import features
        import tray

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cfg = features.CONFIG_FILE
            features.CONFIG_FILE = os.path.join(tmpdir, "config.properties")
            try:
                saved = features.save_features({"ui_language": "en"})
                self.assertEqual(saved["ui_language"], "en")
                self.assertEqual(features.get_features()["ui_language"], "en")
            finally:
                features.CONFIG_FILE = orig_cfg

        en_feats = {
            "media_server": "plex",
            "ui_language": "en",
            "enable_downloads": False,
            "enable_music": False,
            "enabled_modes": ["video"],
        }

        class _StubMenuItem:
            def __init__(self, text, action=None, **kwargs):
                self._text = text
                self.action = action
                self.kwargs = kwargs

            @property
            def text(self):
                return self._text(self) if callable(self._text) else self._text

        class _StubMenu:
            SEPARATOR = object()

            def __init__(self, *items):
                self.items = items

        class _StubPystray:
            Menu = _StubMenu
            MenuItem = _StubMenuItem

        pystray_ctx = (
            mock.patch.object(tray, "pystray", _StubPystray)
            if tray.pystray is None
            else mock.patch.object(tray, "pystray", tray.pystray)
        )
        with pystray_ctx, \
             mock.patch.object(tray, "_detect_tray_lang", return_value="tr"), \
             mock.patch.object(tray.features, "get_features", return_value=en_feats), \
             mock.patch.object(tray.podman_manager, "is_plextraktsync_configured", return_value=False):
            tray_app = tray.PodMediaTrayApp(3000)
            self.assertEqual(tray_app.lang, "en")

            menu = tray_app.build_menu()
            tray_app.icon = mock.MagicMock()

            texts_en = [getattr(item, "text", "") for item in menu.items]
            self.assertIn("Open PodMedia (:3000)", texts_en)
            self.assertIn("Video & Cinema", texts_en)
            self.assertIn("Quit PodMedia", texts_en)

            tray_app.apply_features({"media_server": "plex", "ui_language": "tr", "enabled_modes": ["video"]})
            self.assertEqual(tray_app.lang, "tr")
            tray_app.icon.update_menu.assert_called()

            texts_tr = [getattr(item, "text", "") for item in menu.items]
            self.assertIn("PodMedia Panelini Aç (:3000)", texts_tr)
            self.assertIn("Film & Dizi (Sinema)", texts_tr)
            self.assertIn("PodMedia'yı Kapat", texts_tr)

            tray_app.apply_features({"media_server": "plex", "ui_language": "en", "enabled_modes": ["video"]})
            self.assertEqual(tray_app.lang, "en")
            texts_en_again = [getattr(item, "text", "") for item in menu.items]
            self.assertIn("Video & Cinema", texts_en_again)
            self.assertIn("Quit PodMedia", texts_en_again)

    def test_app_updater_version_check_and_git_update(self):
        import io
        import json
        import types
        import app_updater

        self.assertTrue(os.path.isfile(os.path.join(PROJECT_ROOT, "VERSION")))
        self.assertEqual(app_updater.parse_semver("v1.2.3"), (1, 2, 3))
        self.assertTrue(app_updater.is_newer_version("1.1.0", "1.0.0"))
        self.assertFalse(app_updater.is_newer_version("1.0.0", "1.0.0"))

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_root = app_updater.PROJECT_ROOT
            orig_cfg = app_updater.CONFIG_FILE
            orig_vf = app_updater.VERSION_FILE
            try:
                app_updater.PROJECT_ROOT = tmpdir
                app_updater.CONFIG_FILE = os.path.join(tmpdir, "config.properties")
                app_updater.VERSION_FILE = os.path.join(tmpdir, "VERSION")
                with open(app_updater.VERSION_FILE, "w", encoding="utf-8") as fp:
                    fp.write("1.0.0\n")
                app_updater.clear_cache()

                def _mock_urlopen(req, timeout=5):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    if url.endswith("/VERSION"):
                        return io.BytesIO(b"1.2.0\n")
                    rel_payload = {
                        "tag_name": "v1.2.0",
                        "html_url": "https://github.com/semudu/podmedia/releases/tag/v1.2.0",
                        "published_at": "2026-12-20T09:00:00Z",
                        "body": "Updates section & CI fixes",
                    }
                    return io.BytesIO(json.dumps(rel_payload).encode("utf-8"))

                with mock.patch.object(app_updater, "detect_install_mode", return_value="git"), \
                     mock.patch.object(app_updater, "get_local_commit", return_value="abc1234"), \
                     mock.patch.object(app_updater.urllib.request, "urlopen", side_effect=_mock_urlopen):
                    res = app_updater.check_app_update(force=True)

                self.assertEqual(res["current_version"], "1.0.0")
                self.assertEqual(res["latest_version"], "1.2.0")
                self.assertTrue(res["update_available"])
                self.assertTrue(res["can_self_update"])
                self.assertEqual(res["install_mode"], "git")
                self.assertEqual(res["release_notes"], "Updates section & CI fixes")

                # Offline resilience without raising
                app_updater.clear_cache()
                with mock.patch.object(app_updater, "detect_install_mode", return_value="archive"), \
                     mock.patch.object(app_updater.urllib.request, "urlopen", side_effect=OSError("offline")):
                    off = app_updater.check_app_update(force=True)
                self.assertFalse(off["update_available"])
                self.assertTrue(bool(off["error"]))

                # Dirty working tree protection blocks overwriting uncommitted tracked files
                with mock.patch.object(app_updater, "detect_install_mode", return_value="git"), \
                     mock.patch.object(
                         app_updater.subprocess,
                         "run",
                         return_value=types.SimpleNamespace(returncode=0, stdout=" M app/app.py\n", stderr=""),
                     ):
                    dirty_res = app_updater.apply_app_update()
                self.assertEqual(dirty_res["status"], "error")
                self.assertFalse(dirty_res["restarting"])

                # Clean git fast-forward pull emits SELF_RESTART_MARKER
                def _clean_git_run(cmd, **kwargs):
                    if cmd[:2] == ["git", "status"]:
                        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                    if cmd[:2] == ["git", "fetch"]:
                        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                    if cmd[:2] == ["git", "pull"]:
                        with open(app_updater.VERSION_FILE, "w", encoding="utf-8") as fp:
                            fp.write("1.2.0\n")
                        return types.SimpleNamespace(returncode=0, stdout="Updating abc1234..def5678\n", stderr="")
                    return types.SimpleNamespace(returncode=0, stdout="", stderr="")

                with mock.patch.object(app_updater, "detect_install_mode", return_value="git"), \
                     mock.patch.object(app_updater.subprocess, "run", side_effect=_clean_git_run):
                    ok_res = app_updater.apply_app_update()
                self.assertEqual(ok_res["status"], "ok")
                self.assertTrue(ok_res["restarting"])
                self.assertEqual(ok_res["version"], "1.2.0")
            finally:
                app_updater.clear_cache()
                app_updater.PROJECT_ROOT = orig_root
                app_updater.CONFIG_FILE = orig_cfg
                app_updater.VERSION_FILE = orig_vf

    def test_bazarr_archive_tagging_and_scheduled_sleep_cycle(self):
        import contextlib
        import bazarr_archive
        import bootstrapper
        import container_runtime
        import features
        import podman_manager
        import radarr_sonarr_sync
        from disk_manager import disk_manager
        from transfer_manager import transfer_manager

        self.assertTrue(podman_manager.mode_needs_external_disk("video"))
        self.assertFalse(podman_manager.mode_needs_external_disk("downloads"))
        self.assertFalse(podman_manager.mode_needs_external_disk("music"))

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_root = bazarr_archive.PROJECT_ROOT
            orig_cfg = bazarr_archive.CONFIG_FILE
            orig_state = bazarr_archive.STATE_FILE
            orig_rdir = radarr_sonarr_sync.RADARR_DIR
            orig_sdir = radarr_sonarr_sync.SONARR_DIR
            try:
                bazarr_archive.PROJECT_ROOT = tmpdir
                bazarr_archive.CONFIG_FILE = os.path.join(tmpdir, "config.properties")
                bazarr_archive.STATE_FILE = os.path.join(tmpdir, "run", "bazarr_archive_state.json")
                rdir = os.path.join(tmpdir, "radarr_cfg")
                sdir = os.path.join(tmpdir, "sonarr_cfg")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>rkey123</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>skey456</ApiKey></Config>")
                radarr_sonarr_sync.RADARR_DIR = rdir
                radarr_sonarr_sync.SONARR_DIR = sdir

                with open(bazarr_archive.CONFIG_FILE, "w", encoding="utf-8") as fp:
                    fp.write("[automation]\nbazarr_archive_schedule = daily\n")
                self.assertEqual(bazarr_archive.get_archive_schedule(), "daily")
                self.assertTrue(bazarr_archive.is_scan_due(now_ts=1000))

                # 1. Verify Radarr/Sonarr batch tagging & local SSD untagging
                api_calls = []

                def _mock_arr_req(base_url, api_key, endpoint, method="GET", payload=None, timeout=4):
                    api_calls.append((base_url, method, endpoint, payload))
                    if endpoint == "/api/v3/system/status":
                        return {"version": "7.0"}
                    if endpoint == "/api/v3/tag" and method == "GET":
                        return [{"id": 9, "label": "anime"}] if "8989" in base_url else [{"id": 4, "label": "podmedia-archived"}]
                    if endpoint == "/api/v3/tag" and method == "POST":
                        return {"id": 12, "label": payload["label"]}
                    if endpoint == "/api/v3/movie":
                        return [
                            {"id": 101, "path": "/movies_external/Dune (2021)", "tags": []},
                            {"id": 102, "path": "/movies/NewFilm (2026)", "tags": [4]},
                        ]
                    if endpoint == "/api/v3/series":
                        return [
                            {"id": 201, "path": "/series_external/Lost", "tags": []},
                            {"id": 202, "path": "/series/LocalShow", "tags": [12]},
                        ]
                    return {}

                with mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="k123"), \
                     mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True), \
                     mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_req):
                    res = bazarr_archive.sync_archive_tags_in_arr()

                self.assertEqual(res, {"radarr_tagged": 1, "radarr_untagged": 1, "sonarr_tagged": 1, "sonarr_untagged": 1})
                self.assertTrue(any(c[2] == "/api/v3/movie/editor" and c[3]["applyTags"] == "add" and c[3]["movieIds"] == [101] for c in api_calls))
                self.assertTrue(any(c[2] == "/api/v3/series/editor" and c[3]["applyTags"] == "remove" and c[3]["seriesIds"] == [202] for c in api_calls))

                # 2. Verify excluded_tags preserves custom tags ('anime')
                self.assertEqual(bazarr_archive._compute_excluded_tags(["anime"], exclude=True), ["anime", "podmedia-archived"])
                self.assertEqual(bazarr_archive._compute_excluded_tags(["anime", "podmedia-archived"], exclude=False), ["anime"])

                # 3. Verify wake -> stale-mount heal -> Radarr recovery -> 3-stage Bazarr 1.6.3 tasks -> stub -> disk sleep
                bazarr_cfg = os.path.join(tmpdir, "services", "tools", "bazarr", "config", "config", "config.yaml")
                os.makedirs(os.path.dirname(bazarr_cfg), exist_ok=True)
                with open(bazarr_cfg, "w", encoding="utf-8") as fp:
                    fp.write("auth:\n  apikey: abcdef0123456789abcdef0123456789\n")

                run_cmds = []
                released = []
                excluded_history = []
                wake_calls = []
                triggered_tasks = []
                task_active_polls = {}
                bazarr_state = {"src": "e:/media/series", "healthy": False}
                arr_mounts = {"media_center_radarr": "external", "media_center_sonarr": "stub"}
                radarr_online_state = {"ok": False}

                all_bazarr_jobs = [
                    "update_movies",
                    "update_series",
                    "check_health",
                    "movies_full_scan_subtitles",
                    "series_full_scan_subtitles",
                    "wanted_search_missing_subtitles_movies",
                    "wanted_search_missing_subtitles_series",
                    "upgrade_subtitles",
                ]

                def _mock_inspect(cname, fmt=""):
                    if cname == "media_center_bazarr":
                        return bazarr_state["src"]
                    return ""

                def _mock_path_healthy(cname, cpath, timeout=4):
                    if cname == "media_center_bazarr":
                        return bool(bazarr_state["healthy"])
                    return True

                def _mock_mount_mode(cname):
                    return arr_mounts.get(cname, "stub")

                def _mock_arr_online(base_url, api_key):
                    if "7878" in base_url:
                        return radarr_online_state["ok"]
                    return True

                def _mock_run_cmd(cmd, cwd=None, force_stub=None):
                    cmd_str = " ".join(cmd) if isinstance(cmd, (list, tuple)) else str(cmd)
                    run_cmds.append((cmd_str, force_stub))
                    if "bazarr" in cmd_str:
                        if force_stub:
                            bazarr_state["src"] = "/media_external_stub/series"
                            bazarr_state["healthy"] = False
                        else:
                            bazarr_state["src"] = "e:/media/series"
                            bazarr_state["healthy"] = True
                    if "radarr" in cmd_str:
                        arr_mounts["media_center_radarr"] = "stub" if force_stub else "external"
                        radarr_online_state["ok"] = True
                    if "sonarr" in cmd_str:
                        arr_mounts["media_center_sonarr"] = "stub" if force_stub else "external"
                    return iter(["ok\n"])

                def _mock_http_json(url, headers=None, method="GET", payload=None, timeout=6):
                    if "/api/system/tasks" in url:
                        rows = []
                        for jid in all_bazarr_jobs:
                            rem = task_active_polls.get(jid, 0)
                            is_running = rem > 0
                            if is_running:
                                task_active_polls[jid] = rem - 1
                            rows.append({
                                "job_id": jid,
                                "job_running": is_running,
                                "next_run_in": "in 59 minutes" if jid in triggered_tasks else "in 5 hours",
                            })
                        return {"data": rows}
                    return {}

                def _mock_trigger(key, tid):
                    triggered_tasks.append(tid)
                    task_active_polls[tid] = 1

                def _mock_set_excl(exclude=True, trigger_sync=True):
                    excluded_history.append(exclude)
                    return {"changed": True, "excluded": exclude}

                with contextlib.ExitStack() as stack:
                    for ctx in (
                        mock.patch.object(features, "get_features", return_value={"enable_bazarr": True}),
                        mock.patch.object(transfer_manager, "get_status", return_value={"active": False}),
                        mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_radarr", "media_center_sonarr", "media_center_bazarr"}),
                        mock.patch.object(container_runtime, "inspect_format", side_effect=_mock_inspect),
                        mock.patch.object(container_runtime, "is_container_path_healthy", side_effect=_mock_path_healthy),
                        mock.patch.object(podman_manager, "get_container_mount_mode", side_effect=_mock_mount_mode),
                        mock.patch.object(podman_manager, "get_containers_using_external_disk", return_value=[]),
                        mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"),
                        mock.patch.object(radarr_sonarr_sync, "_is_service_online", side_effect=_mock_arr_online),
                        mock.patch.object(disk_manager, "get_active_disk", side_effect=[
                            {"connected": False},
                            {"connected": True, "letter": "E:", "media_path": "E:/media"},
                        ]),
                        mock.patch.object(disk_manager, "wake_all_external_drives", side_effect=lambda: wake_calls.append(True) or True),
                        mock.patch.object(podman_manager, "ensure_podman_machine", return_value=iter([])),
                        mock.patch.object(podman_manager, "ensure_network", return_value=iter([])),
                        mock.patch.object(podman_manager, "ensure_external_mounts", return_value=iter([])),
                        mock.patch.object(podman_manager, "run_command_generator", side_effect=_mock_run_cmd),
                        mock.patch.object(container_runtime, "remove_container", return_value=True),
                        mock.patch.object(bootstrapper, "_wait_for_http", return_value=True),
                        mock.patch.object(bazarr_archive, "sync_archive_tags_in_arr", return_value={"radarr_tagged": 2, "radarr_untagged": 0, "sonarr_tagged": 1, "sonarr_untagged": 0}),
                        mock.patch.object(bazarr_archive, "set_bazarr_archive_excluded", side_effect=_mock_set_excl),
                        mock.patch.object(bazarr_archive, "_http_json", side_effect=_mock_http_json),
                        mock.patch.object(bazarr_archive, "_trigger_bazarr_task", side_effect=_mock_trigger),
                        mock.patch.object(podman_manager, "release_external_mounts_with_logs", side_effect=lambda power_down=True: released.append(power_down) or iter(["[✓] disk slept\n"])),
                    ):
                        stack.enter_context(ctx)
                    logs = "".join(bazarr_archive.run_archive_subtitle_scan_gen(force=True, poll_interval=0.01, max_wait=5.0))

                self.assertEqual(len(wake_calls), 1)
                self.assertEqual(excluded_history, [False, True])
                self.assertEqual(released, [True])
                self.assertEqual(arr_mounts["media_center_radarr"], "stub")
                self.assertTrue(radarr_online_state["ok"])
                self.assertEqual(run_cmds[-1][1], True)  # Bazarr restored to stub mount
                for expected_job in all_bazarr_jobs:
                    self.assertIn(expected_job, triggered_tasks)
                self.assertIn("Arşiv bakımı tamamlandı", logs)
                self.assertEqual(bazarr_archive.load_state()["last_status"], "ok")
                self.assertFalse(bazarr_archive.is_scan_due())

                # 4. When Video mode (Plex) is already using external disk, NEVER sleep the disk
                released2 = []
                excluded2 = []
                bazarr_state["src"] = "/media_external_stub/series"
                bazarr_state["healthy"] = False
                with contextlib.ExitStack() as stack:
                    for ctx in (
                        mock.patch.object(features, "get_features", return_value={"enable_bazarr": True}),
                        mock.patch.object(transfer_manager, "get_status", return_value={"active": False}),
                        mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_plex", "media_center_bazarr", "media_center_radarr", "media_center_sonarr"}),
                        mock.patch.object(container_runtime, "inspect_format", side_effect=_mock_inspect),
                        mock.patch.object(container_runtime, "is_container_path_healthy", side_effect=_mock_path_healthy),
                        mock.patch.object(podman_manager, "get_containers_using_external_disk", return_value=["media_center_plex"]),
                        mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"),
                        mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True),
                        mock.patch.object(disk_manager, "get_active_disk", return_value={"connected": True, "letter": "E:", "media_path": "E:/media"}),
                        mock.patch.object(podman_manager, "ensure_podman_machine", return_value=iter([])),
                        mock.patch.object(podman_manager, "ensure_network", return_value=iter([])),
                        mock.patch.object(podman_manager, "ensure_external_mounts", return_value=iter([])),
                        mock.patch.object(podman_manager, "run_command_generator", side_effect=_mock_run_cmd),
                        mock.patch.object(container_runtime, "remove_container", return_value=True),
                        mock.patch.object(container_runtime, "stop_containers"),
                        mock.patch.object(bootstrapper, "_wait_for_http", return_value=True),
                        mock.patch.object(bazarr_archive, "sync_archive_tags_in_arr", return_value={"radarr_tagged": 0, "radarr_untagged": 0, "sonarr_tagged": 0, "sonarr_untagged": 0}),
                        mock.patch.object(bazarr_archive, "set_bazarr_archive_excluded", side_effect=lambda exclude=True, trigger_sync=True: excluded2.append(exclude) or {"changed": True}),
                        mock.patch.object(bazarr_archive, "_http_json", side_effect=_mock_http_json),
                        mock.patch.object(bazarr_archive, "_trigger_bazarr_task", side_effect=_mock_trigger),
                        mock.patch.object(podman_manager, "release_external_mounts_with_logs", side_effect=lambda power_down=True: released2.append(power_down) or iter([])),
                    ):
                        stack.enter_context(ctx)
                    logs2 = "".join(bazarr_archive.run_archive_subtitle_scan_gen(force=True, poll_interval=0.01, max_wait=5.0))
                self.assertEqual(released2, [])
                self.assertEqual(excluded2, [False])
                self.assertIn("disk açık bırakıldı", logs2)
            finally:
                bazarr_archive.PROJECT_ROOT = orig_root
                bazarr_archive.CONFIG_FILE = orig_cfg
                bazarr_archive.STATE_FILE = orig_state
                radarr_sonarr_sync.RADARR_DIR = orig_rdir
                radarr_sonarr_sync.SONARR_DIR = orig_sdir

    def test_brand_logo_assets_present(self):
        assets = [
            os.path.join("app", "web", "logo-mark-light.png"),
            os.path.join("app", "web", "logo-mark-dark.png"),
            os.path.join("app", "web", "logo-icon.png"),
            os.path.join("app", "web", "app-icon-512.png"),
            os.path.join("app", "apple-touch-icon.png"),
            os.path.join("app", "manifest.webmanifest"),
            os.path.join("app", "favicon.ico"),
            os.path.join("app", "favicon.svg"),
            os.path.join("docs", "assets", "logo-icon.png"),
            os.path.join("docs", "assets", "logo-mark-light.png"),
            os.path.join("docs", "assets", "logo-mark-dark.png"),
            os.path.join("docs", "assets", "apple-touch-icon.png"),
            os.path.join("docs", "assets", "podmedia-logo.png"),
            os.path.join("docs", "assets", "og-card.png"),
        ]
        for rel in assets:
            fpath = os.path.join(PROJECT_ROOT, rel)
            self.assertTrue(os.path.isfile(fpath), f"Missing brand asset: {rel}")
            self.assertGreater(os.path.getsize(fpath), 0, f"Empty brand asset: {rel}")

        try:
            from PIL import Image
        except ImportError:
            Image = None
        if Image is not None:
            for rel, expected_size in [
                (os.path.join("app", "apple-touch-icon.png"), (180, 180)),
                (os.path.join("app", "web", "app-icon-512.png"), (512, 512)),
            ]:
                with Image.open(os.path.join(PROJECT_ROOT, rel)) as im:
                    self.assertEqual(im.size, expected_size, f"{rel} unexpected dimensions")
                    self.assertEqual(im.mode, "RGB", f"{rel} must be opaque RGB (no alpha/rounding)")
                    w, h = im.size
                    for corner in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
                        self.assertEqual(im.getpixel(corner), (0, 0, 0), f"{rel} corner {corner} not pure black")

    def test_agent_seo_and_compliance_assets_present(self):
        required = [
            "VERSION",
            "versions.json",
            "llms.txt",
            "AGENTS.md",
            "PRIVACY.md",
            "SECURITY.md",
            "THIRD_PARTY_NOTICES.md",
            "README.md",
            "README.tr.md",
            os.path.join("skills", "podmedia", "SKILL.md"),
            os.path.join("docs", "index.html"),
            os.path.join("docs", "USAGE.md"),
            os.path.join("docs", "USAGE.tr.md"),
            os.path.join("docs", "llms.txt"),
            os.path.join("docs", "robots.txt"),
            os.path.join("docs", "sitemap.xml"),
            os.path.join("scripts", "install.ps1"),
            os.path.join("scripts", "install.sh"),
        ]
        for rel in required:
            self.assertTrue(os.path.isfile(os.path.join(PROJECT_ROOT, rel)), f"Missing required release asset: {rel}")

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
