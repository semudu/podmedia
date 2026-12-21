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
            "translate_fallback_enabled",
        }
        int_keys = {
            "port", "minimum_score", "minimum_score_movie", "days_to_upgrade_subs",
            "upgrade_frequency", "wanted_search_frequency", "wanted_search_frequency_movie",
            "max_offset_seconds", "quality_max_offset_seconds", "subsync_threshold",
            "subsync_movie_threshold", "concurrent_syncs", "concurrent_jobs",
            "default_score", "gemini_batch_size", "openai_batch_size",
        }
        float_keys = {"quality_max_framerate_deviation", "quality_min_score"}
        arr_keys = {
            "enabled_providers", "allowed_hosts", "blacklisted_providers",
            "movie_library", "movie_library_ids", "series_library", "series_library_ids",
            "excluded_tags", "gemini_keys",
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
                    "provider_resets": [],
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
                    if "/api/providers?action=reset" in full_url and req.get_method() == "POST":
                        baz_state["provider_resets"].append(full_url)
                        return _DummyResp()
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
                    tasks_after_res2 = len(baz_state["tasks"])
                    resets_after_res2 = len(baz_state["provider_resets"])
                    baz_state["settings"]["general"]["enabled_providers"].append("subf2m")
                    baz_state["settings"]["subf2m"] = {"user_agent": ""}
                    baz_state["provider_resets"].clear()
                    res3 = bootstrapper._bootstrap_bazarr(wait_seconds=10)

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
                self.assertEqual(gen_s["minimum_score"], 85)
                self.assertEqual(gen_s["minimum_score_movie"], 72)
                self.assertFalse(gen_s["upgrade_subs"])
                self.assertFalse(gen_s["upgrade_manual"])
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
                self.assertEqual(sub_s["quality_min_score"], 0.1)
                self.assertEqual(sub_s["quality_max_offset_seconds"], 60)
                self.assertFalse(sub_s["use_original_language"])
                self.assertFalse(sub_s["auto_use_original_language"])
                self.assertEqual(sub_s["subsync_threshold"], 96)
                self.assertEqual(sub_s["subsync_movie_threshold"], 96)
                self.assertIn("embeddedsubtitles", sub_s["checker"]["blacklisted_providers"])
                self.assertEqual(tasks_after_res2, 3)
                self.assertEqual(len(baz_state["tasks"]), 6)
                self.assertEqual(resets_after_res2, 1)
                self.assertTrue(res2["online"])
                self.assertEqual(res2["changes"], [])
                self.assertNotIn("subf2m", bootstrapper.DEFAULT_FREE_BAZARR_PROVIDERS)
                self.assertIn("bazarr:providers", res3["changes"])
                self.assertNotIn("subf2m", baz_state["settings"]["general"]["enabled_providers"])
                self.assertEqual(len(baz_state["provider_resets"]), 1)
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

                job_polls = {"count": 0}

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
                    if "/api/system/jobs" in url:
                        job_polls["count"] += 1
                        if job_polls["count"] == 1:
                            return {"data": [{"job_id": 99, "job_name": "Syncing movie.tr.srt", "status": "running"}]}
                        return {"data": [{"job_id": 99, "job_name": "Syncing movie.tr.srt", "status": "completed"}]}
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
                    if expected_job == "upgrade_subtitles":
                        self.assertNotIn(expected_job, triggered_tasks)
                    else:
                        self.assertIn(expected_job, triggered_tasks)
                self.assertGreaterEqual(job_polls["count"], 3)
                self.assertIn("ffsubsync senkronizasyon", logs)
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
                        mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"),
                        mock.patch.object(podman_manager, "get_containers_using_external_disk", return_value=["media_center_plex"]),
                        mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"),
                        mock.patch.object(bazarr_archive, "sync_new_subtitles_to_plex", return_value={"status": "ok", "refreshed_movies": 0, "refreshed_episodes": 0, "switched_streams": 0}),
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

    def test_bazarr_sync_new_subtitles_to_plex_and_replace_opensubtitles(self):
        import sqlite3
        import bazarr_archive
        import features
        import media_watcher
        import podman_manager
        from disk_manager import disk_manager

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_root = bazarr_archive.PROJECT_ROOT
            orig_state = bazarr_archive.STATE_FILE
            try:
                bazarr_archive.PROJECT_ROOT = tmpdir
                bazarr_archive.STATE_FILE = os.path.join(tmpdir, "run", "bazarr_archive_state.json")
                bazarr_archive.save_state({"last_run_ts": 123456, "last_status": "ok", "last_summary": "keep_me"})

                ext_media = os.path.join(tmpdir, "ext_media")
                ace_dir = os.path.join(ext_media, "movies", "Ace in the Hole (1951)")
                os.makedirs(ace_dir, exist_ok=True)
                with open(os.path.join(ace_dir, "Ace.mkv"), "wb") as fp:
                    fp.write(b"mkv")
                with open(os.path.join(ace_dir, "Ace.tr.srt"), "w", encoding="utf-8") as fp:
                    fp.write("1\n00:00:01,000 --> 00:00:02,000\nMerhaba\n")

                db_path = os.path.join(tmpdir, "services", "tools", "bazarr", "config", "db", "bazarr.db")
                os.makedirs(os.path.dirname(db_path), exist_ok=True)
                con = sqlite3.connect(db_path)
                con.execute("CREATE TABLE table_movies (radarrId INTEGER, title TEXT, imdbId TEXT, tmdbId INTEGER, path TEXT)")
                con.execute(
                    "CREATE TABLE table_history_movie (id INTEGER, action INTEGER, language TEXT, provider TEXT, "
                    "radarrId INTEGER, score INTEGER, score_out_of INTEGER, subtitles_path TEXT, timestamp TEXT, video_path TEXT)"
                )
                con.execute("CREATE TABLE table_shows (sonarrSeriesId INTEGER, title TEXT, imdbId TEXT, tvdbId INTEGER, path TEXT)")
                con.execute("CREATE TABLE table_episodes (sonarrEpisodeId INTEGER, sonarrSeriesId INTEGER, season INTEGER, episode INTEGER, title TEXT, path TEXT)")
                con.execute(
                    "CREATE TABLE table_history (id INTEGER, action INTEGER, language TEXT, provider TEXT, "
                    "score INTEGER, score_out_of INTEGER, sonarrEpisodeId INTEGER, sonarrSeriesId INTEGER, "
                    "subtitles_path TEXT, timestamp TEXT, video_path TEXT)"
                )
                con.execute(
                    "INSERT INTO table_movies VALUES (42, 'The Invite', 'tt14173636', 950028, '/movies_external/The Invite (2026)/The Invite (2026) {tmdb-950028} Bluray-1080p.mkv')"
                )
                con.execute(
                    "INSERT INTO table_movies VALUES (99, 'Perfect Sync', 'tt9999999', 999999, '/movies_external/Perfect/Perfect.mkv')"
                )
                con.execute(
                    "INSERT INTO table_history_movie VALUES (1, 1, 'tr', 'subdl', 42, 165, 180, "
                    "'/movies_external/The Invite (2026)/The Invite (2026) {tmdb-950028} Bluray-1080p.tr.srt', "
                    "'2026-12-20 10:21:13.000000', '/movies_external/The Invite (2026)/The Invite (2026) {tmdb-950028} Bluray-1080p.mkv')"
                )
                con.execute(
                    "INSERT INTO table_history_movie VALUES (2, 1, 'tr', 'subdl', 99, 180, 180, "
                    "'/movies_external/Perfect/Perfect.tr.srt', '2026-12-10 08:00:00.000000', '/movies_external/Perfect/Perfect.mkv')"
                )
                con.commit()
                con.close()

                calls = []
                refreshed = set()

                def _mock_plex_http(url, headers=None, method="GET", payload=None, timeout=6):
                    calls.append((method, url))
                    if url.endswith("/library/sections"):
                        return {"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}]}}
                    if "/library/sections/1/all" in url:
                        return {"MediaContainer": {"Metadata": [
                            {
                                "ratingKey": "503",
                                "title": "The Invite",
                                "Guid": [{"id": "imdb://tt14173636"}, {"id": "tmdb://950028"}],
                                "Media": [{"Part": [{"file": "/media_external/movies/The Invite (2026)/The Invite (2026) {tmdb-950028} Bluray-1080p.mkv"}]}],
                            },
                            {
                                "ratingKey": "475",
                                "title": "Ace in the Hole",
                                "Guid": [{"id": "imdb://tt0043338"}, {"id": "tmdb://25364"}],
                                "Media": [{"Part": [{"file": "/media_external/movies/Ace in the Hole (1951)/Ace.mkv"}]}],
                            },
                            {
                                "ratingKey": "463",
                                "title": "Incendies",
                                "Guid": [{"id": "imdb://tt1255953"}, {"id": "tmdb://46738"}],
                                "Media": [{"Part": [{"file": "/media_external/movies/Incendies (2010)/Incendies.mkv"}]}],
                            },
                        ]}}
                    if url.endswith("/refresh") and method == "PUT":
                        rk = url.split("/library/metadata/")[1].split("/")[0]
                        refreshed.add(rk)
                        return {}
                    if url.endswith("/library/metadata/503") and method == "GET":
                        return {"MediaContainer": {"Metadata": [{
                            "ratingKey": "503",
                            "Media": [{"Part": [{"id": 847, "file": "/media_external/movies/The Invite (2026)/The Invite (2026) {tmdb-950028} Bluray-1080p.mkv", "Stream": [
                                {"id": 2450, "streamType": 3, "languageCode": "tur", "selected": True, "key": "/library/streams/2450", "providerTitle": "OpenSubtitles", "forced": None},
                                {"id": 2499, "streamType": 3, "languageCode": "tur", "selected": False, "key": "/library/streams/2499", "providerTitle": None, "forced": None},
                            ]}]}],
                        }]}}
                    if url.endswith("/library/metadata/475") and method == "GET":
                        return {"MediaContainer": {"Metadata": [{
                            "ratingKey": "475",
                            "Media": [{"Part": [{"id": 901, "file": "/media_external/movies/Ace in the Hole (1951)/Ace.mkv", "Stream": []}]}],
                        }]}}
                    if url.endswith("/library/metadata/463") and method == "GET":
                        return {"MediaContainer": {"Metadata": [{
                            "ratingKey": "463",
                            "Media": [{"Part": [{"id": 902, "file": "/media_external/movies/Incendies (2010)/Incendies.mkv", "Stream": [
                                {"id": 2550, "streamType": 3, "languageCode": "tur", "selected": True, "key": "/library/streams/2550", "providerTitle": "OpenSubtitles", "forced": None},
                                {"id": 2599, "streamType": 3, "languageCode": "tur", "selected": False, "key": "/library/streams/2599", "providerTitle": None, "forced": None},
                            ]}]}],
                        }]}}
                    return {}

                with mock.patch.object(features, "get_features", return_value={"media_server": "plex", "enable_bazarr": True}), \
                     mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"), \
                     mock.patch.object(disk_manager, "get_active_disk", return_value={"connected": True, "letter": "E:", "media_path": ext_media}), \
                     mock.patch.object(media_watcher, "_plex_headers", return_value={"X-Plex-Token": "tok123"}), \
                     mock.patch.object(bazarr_archive, "_http_json", side_effect=_mock_plex_http):
                    res = bazarr_archive.sync_new_subtitles_to_plex(since_iso="2026-12-20 00:00:00", refresh_wait=0, full_audit=True)

                self.assertEqual(res["status"], "ok")
                self.assertEqual(res["refreshed_movies"], 2)  # 503 via history + 475 via full_audit disk sidecar
                self.assertEqual(res["switched_streams"], 2)  # 503 + 463 switched off OpenSubtitles
                self.assertEqual(refreshed, {"503", "475"})
                self.assertTrue(any(m == "PUT" and "subtitleStreamID=2499" in u for m, u in calls))
                self.assertTrue(any(m == "PUT" and "subtitleStreamID=2599" in u for m, u in calls))
                st_after = bazarr_archive.load_state()
                self.assertEqual(st_after["last_plex_sub_sync_iso"], "2026-12-20 10:21:13.000000")
                self.assertEqual(st_after["last_run_ts"], 123456)
                self.assertEqual(st_after["last_summary"], "keep_me")

                # Verify unsynced subtitle catch-up skips >96% items and deduplicates across calls
                sync_reqs = []
                with mock.patch.object(
                    bazarr_archive,
                    "_trigger_bazarr_subtitle_sync",
                    side_effect=lambda k, p: sync_reqs.append(p) or 204,
                ):
                    c1 = bazarr_archive._queue_unsynced_subtitles_in_bazarr("bkey1", max_batch=8)
                    c2 = bazarr_archive._queue_unsynced_subtitles_in_bazarr("bkey1", max_batch=8)

                self.assertEqual(len(c1), 1)
                self.assertEqual(sync_reqs[0]["id"], 42)
                self.assertEqual(c2, [])
                self.assertEqual(bazarr_archive.load_state()["synced_attempt_keys"], c1)
            finally:
                bazarr_archive.PROJECT_ROOT = orig_root
                bazarr_archive.STATE_FILE = orig_state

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

    def test_watched_season_rating_cleanup_sync_and_unmonitor(self):
        from datetime import datetime, timezone
        import contextlib
        import io
        import json
        import time
        import media_watcher
        import podman_manager
        import radarr_sonarr_sync
        import features

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_maint = media_watcher.MAINTENANCE_STATE_FILE
            media_watcher.MAINTENANCE_STATE_FILE = os.path.join(tmpdir, "run", "maintenance_state.json")
            try:
                now_ts = int(time.time())
                old_ts = now_ts - 600
                trakt_watched_iso = datetime.fromtimestamp(old_ts - 300, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                trakt_rated_iso = datetime.fromtimestamp(old_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

                # Case A: Continuing show with only Season 1 watched & rated on Plex; Season 2 partially watched & unrated
                sonarr_series_a = [{
                    "id": 55,
                    "tvdbId": 999,
                    "imdbId": "tt0999999",
                    "title": "FROM",
                    "year": 2022,
                    "status": "continuing",
                    "path": "/tv_external/FROM",
                    "seasons": [
                        {"seasonNumber": 1, "monitored": True},
                        {"seasonNumber": 2, "monitored": True},
                    ],
                }]
                sonarr_eps_a = [
                    {"id": 101, "seasonNumber": 1, "episodeNumber": 1, "monitored": True, "episodeFileId": 1001},
                    {"id": 102, "seasonNumber": 1, "episodeNumber": 2, "monitored": True, "episodeFileId": 1002},
                    {"id": 201, "seasonNumber": 2, "episodeNumber": 1, "monitored": True, "episodeFileId": 2001},
                    {"id": 202, "seasonNumber": 2, "episodeNumber": 2, "monitored": True, "episodeFileId": 2002},
                ]
                trakt_posts = []
                arr_calls = []
                excluded_calls = []

                class _FakeResp(io.BytesIO):
                    def __init__(self, obj, status=200):
                        super().__init__(json.dumps(obj).encode("utf-8"))
                        self.status = status
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        self.close()

                def _mock_urlopen_a(req, timeout=8):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    method = req.get_method() if hasattr(req, "get_method") else "GET"
                    if "api.trakt.tv/sync/history" in url and method == "POST":
                        trakt_posts.append(("history", json.loads(req.data.decode("utf-8"))))
                        return _FakeResp({"added": {"episodes": 2}}, status=201)
                    if "api.trakt.tv/sync/ratings" in url and method == "POST":
                        trakt_posts.append(("ratings", json.loads(req.data.decode("utf-8"))))
                        return _FakeResp({"added": {"seasons": 1}}, status=201)
                    if "api.trakt.tv/sync/" in url:
                        return _FakeResp([])
                    if url.endswith("/status/sessions"):
                        return _FakeResp({"MediaContainer": {"Metadata": []}})
                    if url.endswith("/library/sections"):
                        return _FakeResp({"MediaContainer": {"Directory": [{"key": "2", "type": "show"}]}})
                    if "/library/sections/2/all" in url:
                        return _FakeResp({"MediaContainer": {"Metadata": [{
                            "ratingKey": "500",
                            "title": "FROM",
                            "year": 2022,
                            "Guid": [{"id": "tvdb://999"}, {"id": "imdb://tt0999999"}],
                            "leafCount": 4,
                            "viewedLeafCount": 3,
                        }]}})
                    if url.endswith("/library/metadata/500/children"):
                        return _FakeResp({"MediaContainer": {"Metadata": [
                            {"ratingKey": "510", "index": 1, "type": "season", "userRating": 8.0, "lastRatedAt": old_ts},
                            {"ratingKey": "520", "index": 2, "type": "season"},
                        ]}})
                    if url.endswith("/library/metadata/500/allLeaves"):
                        return _FakeResp({"MediaContainer": {"Metadata": [
                            {"ratingKey": "511", "parentIndex": 1, "index": 1, "viewCount": 1, "lastViewedAt": old_ts, "addedAt": old_ts - 1000},
                            {"ratingKey": "512", "parentIndex": 1, "index": 2, "viewCount": 1, "lastViewedAt": old_ts, "addedAt": old_ts - 1000},
                            {"ratingKey": "521", "parentIndex": 2, "index": 1, "viewCount": 1, "lastViewedAt": old_ts, "addedAt": old_ts - 1000},
                            {"ratingKey": "522", "parentIndex": 2, "index": 2, "viewCount": 0, "addedAt": old_ts - 1000},
                        ]}})
                    return _FakeResp({})

                def _mock_arr_a(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    arr_calls.append((method, base_url, endpoint, payload))
                    if base_url.endswith(":8989"):
                        if endpoint == "/api/v3/series":
                            return sonarr_series_a
                        if endpoint.startswith("/api/v3/episode?seriesId="):
                            return sonarr_eps_a
                        return {}
                    return []

                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(features, "get_features", return_value={"media_server": "plex", "enable_downloads": True}))
                    stack.enter_context(mock.patch.object(podman_manager, "get_plex_disk_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(media_watcher, "_get_plex_token", return_value="plextok1"))
                    stack.enter_context(mock.patch.object(media_watcher.urllib.request, "urlopen", side_effect=_mock_urlopen_a))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_trakt_headers", return_value={"Authorization": "Bearer t"}))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "exclude_and_purge_media", side_effect=lambda *a, **kw: excluded_calls.append((a, kw))))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_a))
                    stack.enter_context(mock.patch.object(media_watcher, "schedule_plex_empty_trash"))
                    res_a = media_watcher.cleanup_watched_media("delete_after_rating", ignore_min_age=False)

                self.assertEqual(res_a["status"], "ok")
                self.assertEqual(res_a["episodes_deleted"], 2)
                self.assertEqual(res_a["seasons_unmonitored"], 1)
                self.assertEqual(res_a["shows_excluded"], 0)
                self.assertEqual(excluded_calls, [])
                # Verify Plex Season 1 rating & episodes synced to Trakt
                self.assertTrue(any(k == "history" and p["shows"][0]["seasons"][0]["number"] == 1 for k, p in trakt_posts))
                self.assertTrue(any(k == "ratings" and p["shows"][0]["seasons"][0]["rating"] == 8 for k, p in trakt_posts))
                # Verify Sonarr unmonitored Season 1 (leaving Season 2 monitored) and deleted ONLY Season 1 files
                put_series = [p for m, b, e, p in arr_calls if m == "PUT" and e == "/api/v3/series/55"]
                self.assertEqual(len(put_series), 1)
                s1_state = next(s for s in put_series[0]["seasons"] if s["seasonNumber"] == 1)
                s2_state = next(s for s in put_series[0]["seasons"] if s["seasonNumber"] == 2)
                self.assertFalse(s1_state["monitored"])
                self.assertTrue(s2_state["monitored"])
                ep_mon_calls = [p for m, b, e, p in arr_calls if m == "PUT" and e == "/api/v3/episode/monitor"]
                self.assertEqual(ep_mon_calls[0]["episodeIds"], [101, 102])
                del_eps = sorted(e for m, b, e, p in arr_calls if m == "DELETE")
                self.assertEqual(del_eps, ["/api/v3/episodefile/1001", "/api/v3/episodefile/1002"])

                # Case B: Trakt-originated season rating on Ended show -> Plex sync + cycle deferral vs immediate + exclusion
                plex_writes = []

                def _mock_urlopen_b(req, timeout=8):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    method = req.get_method() if hasattr(req, "get_method") else "GET"
                    if "api.trakt.tv/sync/watched/shows" in url:
                        return _FakeResp([{
                            "show": {"ids": {"tvdb": 777, "imdb": "tt0777777"}},
                            "seasons": [{"number": 1, "episodes": [{"number": 1, "last_watched_at": trakt_watched_iso}]}],
                        }])
                    if "api.trakt.tv/sync/ratings/seasons" in url:
                        return _FakeResp([{
                            "rating": 9,
                            "rated_at": trakt_rated_iso,
                            "season": {"number": 1},
                            "show": {"ids": {"tvdb": 777, "imdb": "tt0777777"}},
                        }])
                    if "api.trakt.tv/sync/" in url:
                        return _FakeResp([])
                    if "/:/scrobble" in url or "/:/rate" in url:
                        plex_writes.append((method, url))
                        return _FakeResp({})
                    if url.endswith("/status/sessions"):
                        return _FakeResp({"MediaContainer": {"Metadata": []}})
                    if url.endswith("/library/sections"):
                        return _FakeResp({"MediaContainer": {"Directory": [{"key": "2", "type": "show"}]}})
                    if "/library/sections/2/all" in url:
                        return _FakeResp({"MediaContainer": {"Metadata": [{
                            "ratingKey": "700",
                            "title": "Des",
                            "year": 2020,
                            "Guid": [{"id": "tvdb://777"}],
                            "leafCount": 1,
                            "viewedLeafCount": 0,
                        }]}})
                    if url.endswith("/library/metadata/700/children"):
                        return _FakeResp({"MediaContainer": {"Metadata": [{"ratingKey": "710", "index": 1, "type": "season"}]}})
                    if url.endswith("/library/metadata/700/allLeaves"):
                        return _FakeResp({"MediaContainer": {"Metadata": [
                            {"ratingKey": "711", "parentIndex": 1, "index": 1, "viewCount": 0, "addedAt": old_ts - 86400},
                        ]}})
                    return _FakeResp({})

                def _make_sonarr_b():
                    return [{
                        "id": 77,
                        "tvdbId": 777,
                        "title": "Des",
                        "year": 2020,
                        "status": "ended",
                        "path": "/tv_external/Des",
                        "seasons": [{"seasonNumber": 1, "monitored": True}],
                    }], [{"id": 701, "seasonNumber": 1, "episodeNumber": 1, "monitored": True, "episodeFileId": 7001}]

                def _mock_arr_b(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    arr_calls_b.append((method, base_url, endpoint, payload))
                    if base_url.endswith(":8989"):
                        if endpoint == "/api/v3/series":
                            return sonarr_series_b
                        if endpoint.startswith("/api/v3/episode?seriesId="):
                            return sonarr_eps_b
                    return []

                with contextlib.ExitStack() as stack:
                    sonarr_series_b, sonarr_eps_b = _make_sonarr_b()
                    arr_calls_b = []
                    excluded_b = []
                    stack.enter_context(mock.patch.object(features, "get_features", return_value={"media_server": "plex", "enable_downloads": True}))
                    stack.enter_context(mock.patch.object(podman_manager, "get_plex_disk_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(media_watcher, "_get_plex_token", return_value="plextok1"))
                    stack.enter_context(mock.patch.object(media_watcher.urllib.request, "urlopen", side_effect=_mock_urlopen_b))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_trakt_headers", return_value={"Authorization": "Bearer t"}))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "exclude_and_purge_media", side_effect=lambda *a, **kw: excluded_b.append((a, kw))))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_b))
                    stack.enter_context(mock.patch.object(media_watcher, "schedule_plex_empty_trash"))

                    res_defer = media_watcher.cleanup_watched_media("delete_after_rating", ignore_min_age=False)
                    self.assertEqual(res_defer["synced_pending_next_cycle"], 1)
                    self.assertEqual(res_defer["episodes_deleted"], 0)
                    self.assertTrue(any("/:/rate" in u and "key=710" in u and "rating=9" in u for _, u in plex_writes))
                    self.assertTrue(any("/:/scrobble" in u and "key=711" in u for _, u in plex_writes))

                    # Next cycle / manual immediate run deletes file & adds whole-show exclusion for ended show
                    sonarr_series_b, sonarr_eps_b = _make_sonarr_b()
                    arr_calls_b.clear()
                    excluded_b.clear()
                    with mock.patch.object(media_watcher.time, "sleep"):
                        res_now = media_watcher.cleanup_watched_media("delete_after_rating", ignore_min_age=True)
                    self.assertEqual(res_now["episodes_deleted"], 1)
                    self.assertEqual(res_now["seasons_unmonitored"], 1)
                    self.assertEqual(res_now["shows_excluded"], 1)
                    self.assertEqual(len(excluded_b), 1)
                    self.assertTrue(any(m == "DELETE" and e == "/api/v3/episodefile/7001" for m, _, e, _ in arr_calls_b))

                    # Case C: Stub mount safety blocks deleting /tv_external/ files even if Plex is external
                    sonarr_series_b, sonarr_eps_b = _make_sonarr_b()
                    arr_calls_b.clear()
                    with mock.patch.object(
                        podman_manager,
                        "get_container_mount_mode",
                        side_effect=lambda c: "stub" if c == "media_center_sonarr" else "external",
                    ), mock.patch.object(media_watcher.time, "sleep"):
                        res_stub = media_watcher.cleanup_watched_media("delete_after_rating", ignore_min_age=True)
                    self.assertEqual(res_stub["episodes_deleted"], 0)
                    self.assertFalse(any(m == "DELETE" for m, _, _, _ in arr_calls_b))
            finally:
                media_watcher.MAINTENANCE_STATE_FILE = orig_maint

    def test_maintenance_status_and_manual_actions(self):
        import app as app_mod
        import bazarr_archive
        import media_watcher
        import podman_manager
        import radarr_sonarr_sync

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_maint = media_watcher.MAINTENANCE_STATE_FILE
            media_watcher.MAINTENANCE_STATE_FILE = os.path.join(tmpdir, "run", "maintenance_state.json")
            try:
                media_watcher.record_maintenance_run("watched_cleanup", "ok", "Film: -1")
                loaded = media_watcher.load_maintenance_state()
                self.assertEqual(loaded["watched_cleanup"]["last_status"], "ok")
                self.assertEqual(loaded["watched_cleanup"]["last_summary"], "Film: -1")

                with mock.patch.object(bazarr_archive, "get_archive_status", return_value={"running": False, "last_run_ts": 100}), \
                     mock.patch.object(radarr_sonarr_sync, "load_media_sync_state", return_value={"excluded_movies": {"1": {}}, "excluded_series": {"2": {}}}):
                    st = media_watcher.get_maintenance_status()

                self.assertIn("watched_media_action", st)
                self.assertEqual(st["exclusions"], {"movies": 1, "series": 1})
                self.assertEqual(st["bazarr_archive"]["last_run_ts"], 100)
                self.assertEqual(st["last_runs"]["watched_cleanup"]["last_summary"], "Film: -1")

                with mock.patch.object(podman_manager, "get_container_states", return_value=({}, {})), \
                     mock.patch.object(media_watcher, "run_watched_cleanup_gen", return_value=iter(["wc\n"])), \
                     mock.patch.object(media_watcher, "run_watchlist_sync_gen", return_value=iter(["wl\n"])), \
                     mock.patch.object(media_watcher, "run_music_cleanup_gen", return_value=iter(["mc\n"])), \
                     mock.patch.object(media_watcher, "run_music_discovery_gen", return_value=iter(["md\n"])):
                    self.assertEqual(list(app_mod.get_action_generator("watched-cleanup", "")), ["wc\n"])
                    self.assertEqual(list(app_mod.get_action_generator("watchlist-sync", "")), ["wl\n"])
                    self.assertEqual(list(app_mod.get_action_generator("music-cleanup", "")), ["mc\n"])
                    self.assertEqual(list(app_mod.get_action_generator("music-discovery", "")), ["md\n"])

                with open(os.path.join(PROJECT_ROOT, "app", "index.html"), encoding="utf-8") as fp:
                    html = fp.read()
                for marker in (
                    'id="admin-maintenance-panel"',
                    'id="maint-row-watched"',
                    'id="maint-row-bazarr"',
                    'id="maint-row-watchlist"',
                    'id="maint-row-music-cleanup"',
                    'id="maint-row-music-discovery"',
                    'id="admin-settings-panel"',
                    'id="admin-advanced-panel"',
                    'id="set-watched-movie-action"',
                    'id="set-movie-keep-rating"',
                    'id="set-watched-tv-action"',
                    'id="set-tv-download-strategy"',
                    'id="set-tv-prefetch-buffer"',
                    'id="set-movie-quality-preset"',
                    'id="set-tv-quality-preset"',
                    'id="btn-apply-quality-existing"',
                    'id="set-stalled-torrent-hours"',
                    'id="set-bazarr-translator-mode"',
                    'id="set-bazarr-translator-source"',
                    'id="set-bazarr-gemini-key"',
                    'id="set-bazarr-gemini-tier"',
                    'id="set-bazarr-openai-url"',
                    'id="wiz-bz-translator"',
                    'v1_extensions.css?v=1.2.6',
                    'v1_extensions.js?v=1.3.5',
                ):
                    self.assertIn(marker, html)
            finally:
                media_watcher.MAINTENANCE_STATE_FILE = orig_maint

    def test_separate_movie_tv_cleanup_and_favorite_protection(self):
        from datetime import datetime, timezone
        import contextlib
        import io
        import json
        import time
        import features
        import media_watcher
        import podman_manager
        import radarr_sonarr_sync

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_maint = media_watcher.MAINTENANCE_STATE_FILE
            media_watcher.MAINTENANCE_STATE_FILE = os.path.join(tmpdir, "run", "maintenance_state.json")
            try:
                old_ts = int(time.time()) - 900

                class _FakeResp(io.BytesIO):
                    def __init__(self, obj, status=200):
                        super().__init__(json.dumps(obj).encode("utf-8"))
                        self.status = status
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        self.close()

                # Part 1: 5★ movie (10/10) protected while 3★ movie (6/10) deleted; TV keep untouched
                arr_calls = []
                excluded_calls = []

                def _mock_urlopen_1(req, timeout=8):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    if url.endswith("/status/sessions"):
                        return _FakeResp({"MediaContainer": {"Metadata": []}})
                    if url.endswith("/library/sections"):
                        return _FakeResp({"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}]}})
                    if "/library/sections/1/all" in url:
                        return _FakeResp({"MediaContainer": {"Metadata": [
                            {"ratingKey": "10", "title": "Favorite Film", "year": 2020, "viewCount": 1, "lastViewedAt": old_ts, "lastRatedAt": old_ts, "userRating": 10.0, "Guid": [{"id": "tmdb://111"}]},
                            {"ratingKey": "11", "title": "Average Film", "year": 2021, "viewCount": 1, "lastViewedAt": old_ts, "lastRatedAt": old_ts, "userRating": 6.0, "Guid": [{"id": "tmdb://222"}]},
                        ]}})
                    if "/library/sections/2/all" in url:
                        return _FakeResp({"MediaContainer": {"Metadata": [
                            {"ratingKey": "20", "title": "Show Kept", "year": 2022, "Guid": [{"id": "tvdb://333"}], "leafCount": 1, "viewedLeafCount": 1},
                        ]}})
                    if url.endswith("/library/metadata/20/children"):
                        return _FakeResp({"MediaContainer": {"Metadata": [{"ratingKey": "21", "index": 1, "userRating": 8.0, "lastRatedAt": old_ts}]}})
                    if url.endswith("/library/metadata/20/allLeaves"):
                        return _FakeResp({"MediaContainer": {"Metadata": [{"ratingKey": "22", "parentIndex": 1, "index": 1, "viewCount": 1, "lastViewedAt": old_ts}]}})
                    return _FakeResp({})

                def _mock_arr_1(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    arr_calls.append((method, base_url, endpoint, payload))
                    if base_url.endswith(":7878") and endpoint == "/api/v3/movie":
                        return [
                            {"id": 1, "tmdbId": 111, "monitored": True, "path": "/movies_external/Fav", "movieFile": {"id": 91}},
                            {"id": 2, "tmdbId": 222, "monitored": True, "path": "/movies_external/Avg", "movieFile": {"id": 92}},
                        ]
                    if base_url.endswith(":8989") and endpoint == "/api/v3/series":
                        return [{"id": 3, "tvdbId": 333, "status": "continuing", "path": "/tv_external/Show Kept", "seasons": [{"seasonNumber": 1, "monitored": True}]}]
                    return []

                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(features, "get_features", return_value={"media_server": "plex", "enable_downloads": True}))
                    stack.enter_context(mock.patch.object(podman_manager, "get_plex_disk_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(media_watcher, "_get_plex_token", return_value="plextok1"))
                    stack.enter_context(mock.patch.object(media_watcher.urllib.request, "urlopen", side_effect=_mock_urlopen_1))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_trakt_headers", return_value=None))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "exclude_and_purge_media", side_effect=lambda *a, **kw: excluded_calls.append((a, kw))))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_1))
                    stack.enter_context(mock.patch.object(media_watcher, "schedule_plex_empty_trash"))
                    res1 = media_watcher.cleanup_watched_media(
                        movie_mode="delete_after_rating",
                        tv_mode="keep",
                        movie_keep_min_rating=10,
                    )

                self.assertEqual(res1["movies_protected"], 1)
                self.assertEqual(res1["movies_deleted"], 1)
                self.assertEqual(res1["episodes_deleted"], 0)
                del_movie_calls = [e for m, b, e, _ in arr_calls if m == "DELETE"]
                self.assertEqual(del_movie_calls, ["/api/v3/moviefile/92"])
                self.assertEqual(len(excluded_calls), 2)

                # Part 2: Movie keep + TV delete_episode_immediate deletes unrated watched episode alone
                arr_calls_2 = []

                def _mock_arr_2(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    arr_calls_2.append((method, base_url, endpoint, payload))
                    if base_url.endswith(":7878") and endpoint == "/api/v3/movie":
                        return [{"id": 2, "tmdbId": 222, "monitored": True, "path": "/movies_external/Avg", "movieFile": {"id": 92}}]
                    if base_url.endswith(":8989"):
                        if endpoint == "/api/v3/series":
                            return [{"id": 3, "tvdbId": 333, "status": "continuing", "path": "/tv_external/Show Kept", "seasons": [{"seasonNumber": 1, "monitored": True}]}]
                        if endpoint.startswith("/api/v3/episode?seriesId="):
                            return [
                                {"id": 301, "seasonNumber": 1, "episodeNumber": 1, "monitored": True, "episodeFileId": 3001},
                                {"id": 302, "seasonNumber": 1, "episodeNumber": 2, "monitored": True, "episodeFileId": 3002},
                            ]
                    return []

                def _mock_urlopen_2(req, timeout=8):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    if "/library/metadata/20/children" in url:
                        return _FakeResp({"MediaContainer": {"Metadata": [{"ratingKey": "21", "index": 1}]}})
                    if "/library/metadata/20/allLeaves" in url:
                        return _FakeResp({"MediaContainer": {"Metadata": [
                            {"ratingKey": "22", "parentIndex": 1, "index": 1, "viewCount": 1, "lastViewedAt": old_ts},
                            {"ratingKey": "23", "parentIndex": 1, "index": 2, "viewCount": 0},
                        ]}})
                    return _mock_urlopen_1(req, timeout=timeout)

                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(features, "get_features", return_value={"media_server": "plex", "enable_downloads": True}))
                    stack.enter_context(mock.patch.object(podman_manager, "get_plex_disk_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"))
                    stack.enter_context(mock.patch.object(media_watcher, "_get_plex_token", return_value="plextok1"))
                    stack.enter_context(mock.patch.object(media_watcher.urllib.request, "urlopen", side_effect=_mock_urlopen_2))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_trakt_headers", return_value=None))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "exclude_and_purge_media"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_2))
                    stack.enter_context(mock.patch.object(media_watcher, "schedule_plex_empty_trash"))
                    res2 = media_watcher.cleanup_watched_media(
                        movie_mode="keep",
                        tv_mode="delete_episode_immediate",
                        movie_keep_min_rating=10,
                    )

                self.assertEqual(res2["movies_deleted"], 0)
                self.assertEqual(res2["episodes_deleted"], 1)
                self.assertEqual(res2["seasons_unmonitored"], 0)
                del_calls_2 = [e for m, b, e, _ in arr_calls_2 if m == "DELETE"]
                self.assertEqual(del_calls_2, ["/api/v3/episodefile/3001"])
            finally:
                media_watcher.MAINTENANCE_STATE_FILE = orig_maint

    def test_progressive_tv_download_strategies_and_sonarr_sync(self):
        import contextlib
        import json
        import features
        import media_watcher
        import radarr_sonarr_sync
        import settings_manager

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_sync_state = radarr_sonarr_sync.STATE_FILE
            orig_cfg = settings_manager.CONFIG_PROPERTIES_PATH
            orig_maint = media_watcher.MAINTENANCE_STATE_FILE
            radarr_sonarr_sync.STATE_FILE = os.path.join(tmpdir, "run", "media_sync_state.json")
            settings_manager.CONFIG_PROPERTIES_PATH = os.path.join(tmpdir, "config.properties")
            media_watcher.MAINTENANCE_STATE_FILE = os.path.join(tmpdir, "run", "maintenance_state.json")
            try:
                # 1. Watchlist show push addOptions.monitor per strategy & _sync_sonarr_import_list_monitor
                for strat, expected_monitor, expected_new in (
                    ("first_season_progressive", "firstSeason", "none"),
                    ("pilot_progressive", "pilot", "none"),
                    ("all", "all", "all"),
                ):
                    pushed = []
                    il_puts = []

                    def _mock_arr_push(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                        if endpoint == "/api/v3/importlist" and method == "GET":
                            return [{"id": 1, "name": "Plex Watchlist", "shouldMonitor": "firstSeason" if expected_monitor != "firstSeason" else "all", "monitorNewItems": "none", "qualityProfileId": 1, "rootFolderPath": "/tv"}]
                        if endpoint.startswith("/api/v3/importlist/") and method == "PUT":
                            il_puts.append(payload)
                            return payload
                        if endpoint.startswith("/api/v3/series/lookup"):
                            return [{"tvdbId": 444, "title": "Severance", "year": 2022, "seasons": []}]
                        if endpoint == "/api/v3/series" and method == "POST":
                            pushed.append(payload)
                            return payload
                        return []

                    with contextlib.ExitStack() as stack:
                        stack.enter_context(mock.patch.object(media_watcher, "_read_tv_download_strategy", return_value=strat))
                        stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                        stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                        stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                        stack.enter_context(mock.patch.object(radarr_sonarr_sync, "reconcile_arr_deletions"))
                        stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_push))
                        media_watcher._push_item_to_radarr_or_sonarr("show", {"title": "Severance", "year": 2022, "ids": {"tvdb": 444}})
                        self.assertTrue(settings_manager._sync_sonarr_import_list_monitor(strat))

                    self.assertEqual(pushed[0]["addOptions"]["monitor"], expected_monitor)
                    self.assertEqual(pushed[0]["monitorNewItems"], expected_new)
                    self.assertEqual(il_puts[0]["shouldMonitor"], expected_monitor)
                    self.assertEqual(il_puts[0]["monitorNewItems"], expected_new)

                # 2. first_season_progressive auto-monitors Season 2 once Season 1 has <=2 eps left & persists once
                sonarr_calls_s1 = []
                series_s1 = {
                    "id": 88,
                    "tvdbId": 444,
                    "title": "Severance",
                    "monitored": True,
                    "seasons": [{"seasonNumber": 1, "monitored": True}, {"seasonNumber": 2, "monitored": False}],
                }
                eps_s1 = [
                    {"id": 1, "seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2022-02-18T05:00:00Z", "monitored": True, "hasFile": True},
                    {"id": 2, "seasonNumber": 1, "episodeNumber": 2, "airDateUtc": "2022-02-25T05:00:00Z", "monitored": True, "hasFile": True},
                    {"id": 3, "seasonNumber": 1, "episodeNumber": 3, "airDateUtc": "2022-03-04T05:00:00Z", "monitored": True, "hasFile": True},
                    {"id": 4, "seasonNumber": 2, "episodeNumber": 1, "airDateUtc": "2025-01-17T05:00:00Z", "monitored": False, "hasFile": False},
                    {"id": 5, "seasonNumber": 2, "episodeNumber": 2, "airDateUtc": "2025-01-24T05:00:00Z", "monitored": False, "hasFile": False},
                    {"id": 6, "seasonNumber": 2, "episodeNumber": 3, "airDateUtc": "2099-01-01T05:00:00Z", "monitored": False, "hasFile": False},
                ]

                def _mock_arr_s1(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    sonarr_calls_s1.append((method, endpoint, payload))
                    if endpoint == "/api/v3/series":
                        return [series_s1]
                    if endpoint.startswith("/api/v3/episode?seriesId="):
                        return eps_s1
                    return {}

                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(features, "get_features", return_value={"media_server": "plex"}))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                    stack.enter_context(mock.patch.object(media_watcher, "_collect_watched_tv_episodes_map", return_value=({444: {(1, 1), (1, 2)}}, {}, True)))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_s1))
                    pf1 = media_watcher.advance_tv_series_progress("first_season_progressive")
                    pf2 = media_watcher.advance_tv_series_progress("first_season_progressive")

                self.assertEqual(pf1["seasons_monitored"], 1)
                self.assertEqual(pf2["seasons_monitored"], 0)
                self.assertTrue(any(m == "PUT" and e == "/api/v3/series/88" and any(s["seasonNumber"] == 2 and s["monitored"] for s in p["seasons"]) for m, e, p in sonarr_calls_s1))
                ep_mon_s1 = [p for m, e, p in sonarr_calls_s1 if m == "PUT" and e == "/api/v3/episode/monitor"]
                self.assertEqual(ep_mon_s1[0]["episodeIds"], [4, 5])  # excludes unaired 2099 ep
                self.assertTrue(any(m == "POST" and e == "/api/v3/command" and p.get("name") == "SeasonSearch" and p.get("seasonNumber") == 2 for m, e, p in sonarr_calls_s1))

                # 3. pilot_progressive monitors ONLY next `buffer=2` aired episodes across season boundary
                sonarr_calls_p = []
                series_p = {"id": 89, "tvdbId": 555, "title": "Pluri", "monitored": True, "seasons": [{"seasonNumber": 1, "monitored": False}, {"seasonNumber": 2, "monitored": False}]}
                eps_p = [
                    {"id": 11, "seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2024-01-01T00:00:00Z", "monitored": True, "hasFile": True},
                    {"id": 12, "seasonNumber": 1, "episodeNumber": 2, "airDateUtc": "2024-01-08T00:00:00Z", "monitored": False, "hasFile": False},
                    {"id": 13, "seasonNumber": 2, "episodeNumber": 1, "airDateUtc": "2024-02-01T00:00:00Z", "monitored": False, "hasFile": False},
                    {"id": 14, "seasonNumber": 2, "episodeNumber": 2, "airDateUtc": "2024-02-08T00:00:00Z", "monitored": False, "hasFile": False},
                ]

                def _mock_arr_p(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    sonarr_calls_p.append((method, endpoint, payload))
                    if endpoint == "/api/v3/series":
                        return [series_p]
                    if endpoint.startswith("/api/v3/episode?seriesId="):
                        return eps_p
                    return {}

                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(features, "get_features", return_value={"media_server": "plex"}))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="arrkey"))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "is_media_excluded", return_value=False))
                    stack.enter_context(mock.patch.object(media_watcher, "_collect_watched_tv_episodes_map", return_value=({555: {(1, 1)}}, {}, True)))
                    stack.enter_context(mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_p))
                    pf_p1 = media_watcher.advance_tv_series_progress("pilot_progressive", prefetch_buffer=2)
                    pf_p2 = media_watcher.advance_tv_series_progress("pilot_progressive", prefetch_buffer=2)

                self.assertEqual(pf_p1["episodes_monitored"], 2)
                self.assertEqual(pf_p2["episodes_monitored"], 0)
                ep_mon_p = [p for m, e, p in sonarr_calls_p if m == "PUT" and e == "/api/v3/episode/monitor"]
                self.assertEqual(ep_mon_p[0]["episodeIds"], [12, 13])
                self.assertTrue(any(m == "POST" and e == "/api/v3/command" and p.get("name") == "EpisodeSearch" and p.get("episodeIds") == [12, 13] for m, e, p in sonarr_calls_p))
            finally:
                radarr_sonarr_sync.STATE_FILE = orig_sync_state
                settings_manager.CONFIG_PROPERTIES_PATH = orig_cfg
                media_watcher.MAINTENANCE_STATE_FILE = orig_maint

    def test_arr_quality_profiles_presets_safe_custom_formats_and_settings(self):
        import re
        import arr_profiles
        import settings_manager

        # 1. Verify regexes never block legitimate titles & handle Multi/Original cleanly
        cfs = {c["key"]: c for c in arr_profiles._desired_custom_formats("sonarr")}

        def _matches_cf(cf, title):
            for spec in cf["specifications"]:
                pat = next(f["value"] for f in spec["fields"] if f["name"] == "value")
                hit = bool(re.search(pat, title))
                if spec.get("negate"):
                    hit = not hit
                if spec.get("required") and not hit:
                    return False
            return True

        self.assertFalse(_matches_cf(cfs["malware"], "Patch Adams 1998 1080p WEB-DL"))
        self.assertFalse(_matches_cf(cfs["malware"], "The Pass 2016 1080p"))
        self.assertFalse(_matches_cf(cfs["malware"], "The Batman 2022 1080p"))
        self.assertTrue(_matches_cf(cfs["malware"], "Movie.2026.setup.exe"))
        self.assertTrue(_matches_cf(cfs["malware"], "Show.rarpass.keygen"))

        self.assertTrue(_matches_cf(cfs["cam"], "Movie.2026.HDCAM.mkv"))
        self.assertTrue(_matches_cf(cfs["cam"], "Show.S01E01.KORSUB.1080p.mkv"))
        self.assertFalse(_matches_cf(cfs["cam"], "Show.S01E01.1080p.WEB-DL.DDP5.1.HDR.H.265.mkv"))

        self.assertTrue(_matches_cf(cfs["foreign_dub"], "Severance.S01.1080p.LostFilm.mkv"))
        self.assertTrue(_matches_cf(cfs["foreign_dub"], "Film.TRUEFRENCH.1080p.mkv"))
        self.assertTrue(_matches_cf(cfs["foreign_dub"], "Show.S01.1080p.DUBBED.mkv"))
        self.assertTrue(_matches_cf(cfs["foreign_dub"], "Movie.2024.GERMAN.DUB.1080p.mkv"))
        self.assertFalse(_matches_cf(cfs["foreign_dub"], "Severance.S01.1080p.MULTI.LostFilm.mkv"))
        self.assertFalse(_matches_cf(cfs["foreign_dub"], "The.Spanish.Princess.S01E01.1080p.WEB-DL"))
        self.assertFalse(_matches_cf(cfs["foreign_dub"], "Russian.Doll.S01E01.1080p.WEB-DL"))
        not_orig_spec = cfs["not_original"]["specifications"][0]
        self.assertEqual(not_orig_spec["implementation"], "LanguageSpecification")
        self.assertTrue(not_orig_spec["negate"])
        self.assertTrue(not_orig_spec["required"])
        self.assertEqual({f["name"]: f["value"] for f in not_orig_spec["fields"]}, {"value": -2, "exceptLanguage": False})

        # 2. Full mock Sonarr & Radarr sync: upgrades legacy CF, creates 3 presets, fixes QualityDefinition, updates ImportList & existing media
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_ap_cfg = arr_profiles.CONFIG_FILE
            orig_sm_cfg = settings_manager.CONFIG_PROPERTIES_PATH
            arr_profiles.CONFIG_FILE = os.path.join(tmpdir, "config.properties")
            settings_manager.CONFIG_PROPERTIES_PATH = arr_profiles.CONFIG_FILE
            try:
                fake_cfs = [
                    {"id": 1, "name": "No Executables & Malware", "includeCustomFormatWhenRenaming": False,
                     "specifications": [{"implementation": "ReleaseTitleSpecification", "negate": False, "required": True,
                                         "fields": [{"name": "value", "value": r"\b(pass|patch|exe)\b"}]}]},
                    {"id": 2, "name": "No Foreign Dubs (Keep Original / EN / TR)", "includeCustomFormatWhenRenaming": False,
                     "specifications": [{"implementation": "LanguageSpecification", "negate": True, "required": True,
                                         "fields": [{"name": "value", "value": -2}]}]},
                ]
                fake_schema = {
                    "cutoff": 1,
                    "language": {"id": -2, "name": "Original"},
                    "items": [
                        {"quality": {"id": 0, "name": "Unknown"}, "items": [], "allowed": False},
                        {"quality": {"id": 25, "name": "CAM"}, "items": [], "allowed": False},
                        {"quality": {"id": 1, "name": "SDTV"}, "items": [], "allowed": False},
                        {"name": "WEB 720p", "id": 1001, "allowed": False, "items": [
                            {"quality": {"id": 14, "name": "WEBRip-720p"}, "items": [], "allowed": False},
                            {"quality": {"id": 5, "name": "WEBDL-720p"}, "items": [], "allowed": False},
                        ]},
                        {"name": "WEB 1080p", "id": 1002, "allowed": False, "items": [
                            {"quality": {"id": 15, "name": "WEBRip-1080p"}, "items": [], "allowed": False},
                            {"quality": {"id": 3, "name": "WEBDL-1080p"}, "items": [], "allowed": False},
                        ]},
                        {"name": "WEB 2160p", "id": 1003, "allowed": False, "items": [
                            {"quality": {"id": 18, "name": "WEBRip-2160p"}, "items": [], "allowed": False},
                            {"quality": {"id": 19, "name": "WEBDL-2160p"}, "items": [], "allowed": False},
                        ]},
                        {"quality": {"id": 20, "name": "Bluray-1080p Remux"}, "items": [], "allowed": False},
                    ],
                    "formatItems": [{"format": 1, "name": "No Executables & Malware", "score": 0},
                                    {"format": 2, "name": "No Foreign Dubs (Keep Original / EN / TR)", "score": 0}],
                }
                fake_profiles = [
                    {"id": 3, "name": "HD-720p", "cutoff": 1, "upgradeAllowed": False, "minFormatScore": 0,
                     "items": arr_profiles._group_web_items_if_needed(fake_schema["items"]),
                     "formatItems": [{"format": 2, "name": "No Foreign Dubs (Keep Original / EN / TR)", "score": -10000}]},
                ]
                fake_qdefs = [
                    {"id": 11, "title": "WEBDL-1080p", "quality": {"id": 3, "name": "WEBDL-1080p", "resolution": 1080},
                     "minSize": 4, "maxSize": 45, "preferredSize": 95},
                    {"id": 17, "title": "Bluray-1080p Remux", "quality": {"id": 20, "name": "Bluray-1080p Remux", "resolution": 1080},
                     "minSize": 35, "maxSize": None, "preferredSize": 95},
                ]
                fake_lists = [{"id": 7, "name": "Plex Watchlist", "qualityProfileId": 3}]
                fake_series = [{"id": 10, "title": "Severance", "qualityProfileId": 3}]
                next_ids = {"cf": 10, "qp": 20}

                def _mock_arr(port, key, ep, method="GET", payload=None, timeout=12):
                    if ep == "/api/v3/customformat" and method == "GET":
                        return fake_cfs
                    if ep.startswith("/api/v3/customformat/") and method == "PUT":
                        cid = int(ep.rsplit("/", 1)[-1])
                        for i, c in enumerate(fake_cfs):
                            if c["id"] == cid:
                                fake_cfs[i] = dict(payload, id=cid)
                        return payload
                    if ep == "/api/v3/customformat" and method == "POST":
                        nid = next_ids["cf"]
                        next_ids["cf"] += 1
                        obj = dict(payload, id=nid)
                        fake_cfs.append(obj)
                        fake_schema["formatItems"].append({"format": nid, "name": payload["name"], "score": 0})
                        return obj
                    if ep == "/api/v3/language":
                        return [{"id": -1, "name": "Any"}, {"id": -2, "name": "Original"}, {"id": 1, "name": "English"}]
                    if ep == "/api/v3/qualityprofile/schema":
                        return fake_schema
                    if ep == "/api/v3/qualityprofile" and method == "GET":
                        return fake_profiles
                    if ep == "/api/v3/qualityprofile" and method == "POST":
                        nid = next_ids["qp"]
                        next_ids["qp"] += 1
                        obj = dict(payload, id=nid)
                        fake_profiles.append(obj)
                        return obj
                    if ep.startswith("/api/v3/qualityprofile/") and method == "PUT":
                        pid = int(ep.rsplit("/", 1)[-1])
                        for i, p in enumerate(fake_profiles):
                            if p["id"] == pid:
                                fake_profiles[i] = dict(payload, id=pid)
                        return payload
                    if ep == "/api/v3/qualitydefinition":
                        return fake_qdefs
                    if ep == "/api/v3/qualitydefinition/update" and method == "PUT":
                        for upd in payload:
                            for i, qd in enumerate(fake_qdefs):
                                if qd["id"] == upd["id"]:
                                    fake_qdefs[i] = upd
                        return payload
                    if ep == "/api/v3/importlist" and method == "GET":
                        return fake_lists
                    if ep.startswith("/api/v3/importlist/") and method == "PUT":
                        fake_lists[0] = payload
                        return payload
                    if ep == "/api/v3/series" and method == "GET":
                        return fake_series
                    if ep == "/api/v3/series/editor" and method == "PUT":
                        for s in fake_series:
                            if s["id"] in payload["seriesIds"]:
                                s["qualityProfileId"] = payload["qualityProfileId"]
                        return {}
                    return {}

                res1 = arr_profiles.sync_arr_profiles("sonarr", 8989, "k1", preset="balanced_1080p", apply_to_existing=False, api_fn=_mock_arr)
                self.assertEqual(res1["active_profile_name"], "PodMedia - Balanced 1080p")
                self.assertEqual(fake_lists[0]["qualityProfileId"], res1["active_profile_id"])
                self.assertEqual(fake_series[0]["qualityProfileId"], 3)  # Untouched without apply_to_existing
                self.assertEqual(fake_qdefs[0]["minSize"], 0.5)
                self.assertLessEqual(fake_qdefs[0]["preferredSize"], fake_qdefs[0]["maxSize"])
                self.assertEqual(fake_qdefs[1]["minSize"], 35)  # Remux left untouched
                legacy_p3 = next(p for p in fake_profiles if p["id"] == 3)
                self.assertEqual(legacy_p3["minFormatScore"], 0)
                self.assertEqual(next(fi for fi in legacy_p3["formatItems"] if fi["format"] == 2)["score"], -10000)
                bal_p = next(p for p in fake_profiles if p["id"] == res1["active_profile_id"])
                self.assertEqual(bal_p["cutoff"], 1002)
                self.assertEqual(bal_p["minFormatScore"], 0)
                for_cf_id = next(c["id"] for c in fake_cfs if c["name"] == arr_profiles.CF_FOREIGN_DUB_NAME)
                orig_cf_id = next(c["id"] for c in fake_cfs if c["name"] == arr_profiles.CF_NOT_ORIGINAL_NAME)
                self.assertEqual(next(fi for fi in bal_p["formatItems"] if fi["format"] == for_cf_id)["score"], -10000)
                self.assertEqual(next(fi for fi in bal_p["formatItems"] if fi["format"] == orig_cf_id)["score"], -10000)
                self.assertEqual(bal_p["language"]["name"], "Original")

                # Second run must be idempotent; apply_to_existing=True updates existing series to uhd_4k
                self.assertEqual(res1["updated_existing"], 0)
                res2 = arr_profiles.sync_arr_profiles("sonarr", 8989, "k1", preset="balanced_1080p", apply_to_existing=False, api_fn=_mock_arr)
                self.assertEqual(res2["changes"], [])
                res3 = arr_profiles.sync_arr_profiles("sonarr", 8989, "k1", preset="uhd_4k", apply_to_existing=True, api_fn=_mock_arr)
                self.assertEqual(res3["updated_existing"], 1)
                self.assertEqual(fake_series[0]["qualityProfileId"], res3["active_profile_id"])

                # Settings persistence + save_quality_presets preserves non-quality settings
                with mock.patch.object(settings_manager, "_sync_arr_quality_profiles_async") as mock_async, \
                     mock.patch.object(settings_manager, "_sync_sonarr_import_list_monitor"), \
                     mock.patch.object(settings_manager.podman_manager, "get_containers_using_external_disk", return_value=[]), \
                     mock.patch.object(settings_manager.podman_manager, "release_external_mounts"):
                    saved = settings_manager.save_settings({
                        "movie_quality_preset": "uhd_4k",
                        "tv_quality_preset": "compact",
                        "disk_wake_policy": "manual",
                        "apply_quality_to_existing": True,
                    })
                mock_async.assert_called_once_with("uhd_4k", "compact", apply_to_existing=True)
                self.assertEqual(saved["settings"]["movie_quality_preset"], "uhd_4k")
                self.assertEqual(saved["settings"]["tv_quality_preset"], "compact")

                settings_manager.save_quality_presets("balanced_1080p", "uhd_4k")
                after_qs = settings_manager.get_settings()
                self.assertEqual(after_qs["movie_quality_preset"], "balanced_1080p")
                self.assertEqual(after_qs["tv_quality_preset"], "uhd_4k")
                self.assertEqual(after_qs["disk_wake_policy"], "manual")
            finally:
                arr_profiles.CONFIG_FILE = orig_ap_cfg
                settings_manager.CONFIG_PROPERTIES_PATH = orig_sm_cfg

    def test_transfer_workflow_checks_space_skips_stub_rescan_and_sleeps_disk_when_video_off(self):
        import shutil
        from collections import namedtuple
        import bazarr_archive
        import features
        import podman_manager
        import providers
        import radarr_sonarr_sync
        from transfer_manager import TransferManager

        DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])

        with tempfile.TemporaryDirectory() as tmpdir:
            src_dir = os.path.join(tmpdir, "local_media")
            dst_dir = os.path.join(tmpdir, "ext_media")
            os.makedirs(os.path.join(src_dir, "movies", "Test Movie (2026)"), exist_ok=True)
            os.makedirs(os.path.join(src_dir, "series", "Test Show", "Season 1"), exist_ok=True)
            os.makedirs(dst_dir, exist_ok=True)

            mov_file = os.path.join(src_dir, "movies", "Test Movie (2026)", "Test.mkv")
            partial_file = os.path.join(src_dir, "series", "Test Show", "Season 1", "Ep02.mkv.!qB")
            with open(mov_file, "wb") as fp:
                fp.write(b"M" * 4096)
            with open(partial_file, "wb") as fp:
                fp.write(b"P" * 1024)

            tm = TransferManager()
            # Case A: insufficient free space fails before moving any file
            with mock.patch.object(shutil, "disk_usage", return_value=DiskUsage(1000, 999, 1024)):
                tm.reset_state()
                tm.state["active"] = True
                tm._worker(src_dir, dst_dir, ("movies", "series"))
            st_err = tm.get_status()
            self.assertEqual(st_err["phase"], "error")
            self.assertFalse(st_err["active"])
            self.assertTrue(os.path.exists(mov_file))

            # Case B: Video mode OFF + Radarr/Sonarr in stub -> moves .mkv, skips .!qB, skips stub rescan, sleeps disk
            sleep_calls = []
            tag_calls = []
            prov_refreshes = []
            arr_cmds = []

            class _FakeProv:
                def refresh_library(self, cat):
                    prov_refreshes.append(cat)
                    return True

            orig_rdir = radarr_sonarr_sync.RADARR_DIR
            orig_sdir = radarr_sonarr_sync.SONARR_DIR
            radarr_sonarr_sync.RADARR_DIR = os.path.join(tmpdir, "missing_r")
            radarr_sonarr_sync.SONARR_DIR = os.path.join(tmpdir, "missing_s")
            try:
                with mock.patch.object(shutil, "disk_usage", return_value=DiskUsage(10**11, 10**9, 9 * 10**10)), \
                     mock.patch.object(podman_manager, "get_plex_disk_mode", return_value="off"), \
                     mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"), \
                     mock.patch.object(podman_manager, "get_containers_using_external_disk", return_value=[]), \
                     mock.patch.object(podman_manager, "release_external_mounts", side_effect=lambda power_down=True: sleep_calls.append(power_down)), \
                     mock.patch.object(radarr_sonarr_sync, "sync_all", return_value={"radarr_updated": 1, "sonarr_updated": 0}), \
                     mock.patch.object(features, "get_features", return_value={"enable_bazarr": True}), \
                     mock.patch.object(bazarr_archive, "sync_archive_tags_in_arr", side_effect=lambda: tag_calls.append(True)), \
                     mock.patch.object(providers, "get_media_server_provider", return_value=_FakeProv()):
                    tm.reset_state()
                    tm.state["active"] = True
                    tm._worker(src_dir, dst_dir, ("movies", "series"))

                st_ok = tm.get_status()
                self.assertEqual(st_ok["phase"], "completed")
                self.assertTrue(st_ok["disk_slept"])
                self.assertEqual(sleep_calls, [True])
                self.assertEqual(tag_calls, [True])
                self.assertEqual(prov_refreshes, [])  # External media server off -> no unnecessary scan
                self.assertTrue(os.path.exists(os.path.join(dst_dir, "movies", "Test Movie (2026)", "Test.mkv")))
                self.assertFalse(os.path.exists(mov_file))
                self.assertTrue(os.path.exists(partial_file))  # Incomplete .!qB untouched

                # Verify sync_radarr skips DownloadedMoviesScan when container is in stub mode
                with mock.patch.object(radarr_sonarr_sync, "reconcile_arr_deletions"), \
                     mock.patch.object(radarr_sonarr_sync, "_get_api_key", return_value="k1"), \
                     mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True), \
                     mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=[
                         [{"id": 1, "title": "Test", "path": "/movies/Test Movie (2026)", "hasFile": True, "movieFileId": 9}],
                         {},
                     ]), \
                     mock.patch.object(podman_manager, "get_container_mount_mode", return_value="stub"), \
                     mock.patch.object(radarr_sonarr_sync, "trigger_radarr_command", side_effect=lambda c: arr_cmds.append(c)):
                    db_dummy = os.path.join(radarr_sonarr_sync.RADARR_DIR, "radarr.db")
                    os.makedirs(radarr_sonarr_sync.RADARR_DIR, exist_ok=True)
                    open(db_dummy, "wb").close()
                    upd = radarr_sonarr_sync.sync_radarr(external_movies_path=os.path.join(dst_dir, "movies"), local_movies_path=os.path.join(src_dir, "movies"))
                self.assertEqual(upd, 1)
                self.assertEqual(arr_cmds, [])

                # Case C: Video mode ON -> keeps disk awake and refreshes both movies & series
                os.makedirs(os.path.dirname(mov_file), exist_ok=True)
                with open(mov_file, "wb") as fp:
                    fp.write(b"X" * 2048)
                sleep_calls.clear()
                prov_refreshes.clear()
                with mock.patch.object(shutil, "disk_usage", return_value=DiskUsage(10**11, 10**9, 9 * 10**10)), \
                     mock.patch.object(podman_manager, "get_plex_disk_mode", return_value="external"), \
                     mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"), \
                     mock.patch.object(podman_manager, "get_containers_using_external_disk", return_value=["media_center_plex"]), \
                     mock.patch.object(podman_manager, "release_external_mounts", side_effect=lambda power_down=True: sleep_calls.append(power_down)), \
                     mock.patch.object(radarr_sonarr_sync, "sync_all", return_value={}), \
                     mock.patch.object(features, "get_features", return_value={"enable_bazarr": False}), \
                     mock.patch.object(providers, "get_media_server_provider", return_value=_FakeProv()):
                    tm.reset_state()
                    tm.state["active"] = True
                    tm._worker(src_dir, dst_dir, ("movies",))

                self.assertFalse(tm.get_status()["disk_slept"])
                self.assertEqual(sleep_calls, [])
                self.assertEqual(prov_refreshes, ["movies", "series"])
            finally:
                radarr_sonarr_sync.RADARR_DIR = orig_rdir
                radarr_sonarr_sync.SONARR_DIR = orig_sdir

    def test_reconcile_modes_keeps_arr_tools_in_stub_and_caches_transient_ps_timeout(self):
        import contextlib
        import subprocess
        import types
        import container_runtime
        import features
        import podman_manager

        container_runtime.clear_running_cache()
        try:
            mount_calls = []
            run_cmds = []

            def _mock_ensure_mounts(use_external_disk=True, target_containers=None):
                mount_calls.append((bool(use_external_disk), set(target_containers or ())))
                return iter([])

            feats_all = {
                "media_server": "plex",
                "enable_downloads": True,
                "enable_bazarr": True,
                "enable_vpn": False,
                "enable_jellyseerr": False,
                "enable_music": True,
                "enabled_modes": ["video", "downloads", "music"],
            }
            import bootstrapper
            import media_watcher

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(features, "get_features", return_value=feats_all))
                stack.enter_context(mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"))
                stack.enter_context(mock.patch.object(podman_manager, "is_plextraktsync_configured", return_value=False))
                stack.enter_context(mock.patch.object(podman_manager, "write_mode_state_file"))
                stack.enter_context(mock.patch.object(podman_manager, "remove_mode_state_file"))
                stack.enter_context(mock.patch.object(podman_manager, "ensure_podman_machine", return_value=iter([])))
                stack.enter_context(mock.patch.object(podman_manager, "ensure_network", return_value=iter([])))
                stack.enter_context(mock.patch.object(container_runtime, "list_running_containers", return_value=set()))
                stack.enter_context(mock.patch.object(podman_manager, "get_container_states", return_value=({}, {})))
                stack.enter_context(mock.patch.object(podman_manager, "ensure_external_mounts", side_effect=_mock_ensure_mounts))
                stack.enter_context(mock.patch.object(podman_manager, "run_command_generator", side_effect=lambda cmd, cwd=None, force_stub=False: run_cmds.append((cmd, cwd, force_stub)) or iter([])))
                stack.enter_context(mock.patch.object(podman_manager, "release_external_mounts_with_logs", return_value=iter([])))
                stack.enter_context(mock.patch.object(bootstrapper, "run_auto_bootstrap"))
                stack.enter_context(mock.patch.object(media_watcher, "trigger_import_list_sync_on_startup"))
                list(podman_manager.reconcile_modes({"video", "downloads"}))

            # Plex and all disk-aware tools (Bazarr, Radarr, Sonarr) share Video mode's external disk binding
            self.assertIn((True, {"media_center_plex", "media_center_bazarr", "media_center_radarr", "media_center_sonarr"}), mount_calls)
            plex_cmd = next(r for r in run_cmds if "plex" in str(r[1]))
            tools_cmd = next(r for r in run_cmds if "tools" in str(r[1]) and "radarr" in str(r[0]) and "bazarr" in str(r[0]))
            self.assertFalse(plex_cmd[2])
            self.assertFalse(tools_cmd[2])

            # When ONLY downloads is active (Video OFF), Bazarr/Radarr/Sonarr all stay in stub mode (0 RPM HDD)
            dl_mounts = []
            dl_cmds = []
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(features, "get_features", return_value=feats_all))
                stack.enter_context(mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"))
                stack.enter_context(mock.patch.object(podman_manager, "is_plextraktsync_configured", return_value=False))
                stack.enter_context(mock.patch.object(podman_manager, "write_mode_state_file"))
                stack.enter_context(mock.patch.object(podman_manager, "remove_mode_state_file"))
                stack.enter_context(mock.patch.object(podman_manager, "ensure_podman_machine", return_value=iter([])))
                stack.enter_context(mock.patch.object(podman_manager, "ensure_network", return_value=iter([])))
                stack.enter_context(mock.patch.object(container_runtime, "list_running_containers", return_value=set()))
                stack.enter_context(mock.patch.object(podman_manager, "get_container_states", return_value=({}, {})))
                stack.enter_context(mock.patch.object(podman_manager, "ensure_external_mounts", side_effect=lambda use_external_disk=True, target_containers=None: dl_mounts.append((bool(use_external_disk), set(target_containers or ()))) or iter([])))
                stack.enter_context(mock.patch.object(podman_manager, "run_command_generator", side_effect=lambda cmd, cwd=None, force_stub=False: dl_cmds.append((cmd, cwd, force_stub)) or iter([])))
                stack.enter_context(mock.patch.object(podman_manager, "release_external_mounts_with_logs", return_value=iter([])))
                stack.enter_context(mock.patch.object(bootstrapper, "run_auto_bootstrap"))
                stack.enter_context(mock.patch.object(media_watcher, "trigger_import_list_sync_on_startup"))
                list(podman_manager.reconcile_modes({"downloads"}))
            self.assertIn((False, {"media_center_bazarr", "media_center_radarr", "media_center_sonarr"}), dl_mounts)
            self.assertTrue(all(r[2] for r in dl_cmds))

            # Transient subprocess timeout falls back to recent running cache instead of flapping UI OFF
            with mock.patch.object(container_runtime, "cli", return_value="podman"), \
                 mock.patch.object(container_runtime.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="media_center_plex\nmedia_center_radarr\n")):
                live = container_runtime.list_running_containers("media_center_")
            self.assertEqual(live, {"media_center_plex", "media_center_radarr"})

            with mock.patch.object(container_runtime, "cli", return_value="podman"), \
                 mock.patch.object(container_runtime.subprocess, "run", side_effect=subprocess.TimeoutExpired("podman", 10)):
                cached = container_runtime.list_running_containers("media_center_")
            self.assertEqual(cached, {"media_center_plex", "media_center_radarr"})

            with mock.patch.object(container_runtime, "cli", return_value="podman"), \
                 mock.patch.object(container_runtime.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="")):
                stopped = container_runtime.list_running_containers("media_center_")
            self.assertEqual(stopped, set())
        finally:
            container_runtime.clear_running_cache()

    def test_drain_stub_to_external_and_arr_stub_delete_guard(self):
        import podman_manager
        import radarr_sonarr_sync

        orig_root = podman_manager.project_root
        orig_rdir = radarr_sonarr_sync.RADARR_DIR
        orig_sdir = radarr_sonarr_sync.SONARR_DIR
        with tempfile.TemporaryDirectory() as tmp:
            try:
                stub_dir = os.path.join(tmp, "media_external_stub")
                stub_show = os.path.join(stub_dir, "series", "ShowA")
                stub_part_show = os.path.join(stub_dir, "series", "ShowPart")
                ext_movies = os.path.join(tmp, "ext", "movies")
                ext_series = os.path.join(tmp, "ext", "series")
                os.makedirs(os.path.join(stub_dir, "movies"), exist_ok=True)
                os.makedirs(stub_show, exist_ok=True)
                os.makedirs(stub_part_show, exist_ok=True)
                os.makedirs(os.path.join(ext_movies, "OtherMovie"), exist_ok=True)
                os.makedirs(os.path.join(ext_series, "OtherShow"), exist_ok=True)

                stranded_ep = os.path.join(stub_show, "ep1.mkv")
                with open(stranded_ep, "wb") as fp:
                    fp.write(b"video-data-123")
                part_ep = os.path.join(stub_part_show, "ep2.mkv.part")
                with open(part_ep, "wb") as fp:
                    fp.write(b"partial")

                podman_manager.project_root = tmp
                moved = podman_manager._drain_stub_to_external({
                    "connected": True,
                    "movies_path": ext_movies,
                    "series_path": ext_series,
                })
                self.assertEqual(moved, 1)
                rescued_ep = os.path.join(ext_series, "ShowA", "ep1.mkv")
                self.assertTrue(os.path.isfile(rescued_ep))
                with open(rescued_ep, "rb") as fp:
                    self.assertEqual(fp.read(), b"video-data-123")
                self.assertFalse(os.path.exists(stub_show))
                self.assertTrue(os.path.isfile(part_ep))

                # Stub guard in sync_sonarr & sync_radarr must never delete/unmonitor external items in stub mode
                rdir = os.path.join(tmp, "radarr")
                sdir = os.path.join(tmp, "sonarr")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                open(os.path.join(rdir, "radarr.db"), "wb").close()
                open(os.path.join(sdir, "sonarr.db"), "wb").close()
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>rkey</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>skey</ApiKey></Config>")

                radarr_sonarr_sync.RADARR_DIR = rdir
                radarr_sonarr_sync.SONARR_DIR = sdir

                mut_calls = []

                def _mock_arr_api(base_url, api_key, endpoint, method="GET", payload=None, timeout=5):
                    if method != "GET":
                        mut_calls.append((method, base_url, endpoint))
                        return {}
                    if endpoint == "/api/v3/series":
                        return [{"id": 1, "title": "Des", "path": "/tv_external/Des", "monitored": True, "statistics": {"episodeFileCount": 3}}]
                    if endpoint == "/api/v3/movie":
                        return [{"id": 2, "title": "FilmX", "path": "/movies_external/FilmX (2024)", "monitored": True, "hasFile": True, "movieFileId": 99}]
                    return []

                with mock.patch.object(podman_manager, "get_container_mount_mode", return_value="stub"), \
                     mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True), \
                     mock.patch.object(radarr_sonarr_sync, "reconcile_arr_deletions"), \
                     mock.patch.object(radarr_sonarr_sync, "exclude_and_purge_media", side_effect=AssertionError("must not exclude in stub")), \
                     mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_api):
                    radarr_sonarr_sync.sync_sonarr(external_series_path=ext_series, local_series_path=os.path.join(tmp, "local_s"))
                    radarr_sonarr_sync.sync_radarr(external_movies_path=ext_movies, local_movies_path=os.path.join(tmp, "local_m"))
                self.assertEqual(mut_calls, [])
            finally:
                podman_manager.project_root = orig_root
                radarr_sonarr_sync.RADARR_DIR = orig_rdir
                radarr_sonarr_sync.SONARR_DIR = orig_sdir

    def test_stalled_torrent_recovery_and_safety_guards(self):
        import contextlib
        import io
        import json
        import types
        import features
        import media_watcher
        import radarr_sonarr_sync
        import settings_manager

        orig_rdir = radarr_sonarr_sync.RADARR_DIR
        orig_sdir = radarr_sonarr_sync.SONARR_DIR
        orig_sm_cfg = settings_manager.CONFIG_PROPERTIES_PATH
        orig_f_cfg = features.CONFIG_FILE
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                rdir = os.path.join(tmpdir, "radarr")
                sdir = os.path.join(tmpdir, "sonarr")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>rkey_stall</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>skey_stall</ApiKey></Config>")
                radarr_sonarr_sync.RADARR_DIR = rdir
                radarr_sonarr_sync.SONARR_DIR = sdir

                now = 1_800_000_000
                fake_torrents = [
                    {
                        "hash": "AABB11", "name": "Amanda 2018", "category": "radarr",
                        "state": "forcedDL", "progress": 0.9445, "dlspeed": 0, "num_seeds": 0,
                        "availability": 0.944, "last_activity": now - 5 * 3600, "added_on": now - 6 * 3600,
                    },
                    {
                        "hash": "CCDD22", "name": "Show S01 Pack", "category": "tv-sonarr",
                        "state": "stalledDL", "progress": 0.03, "dlspeed": 0, "num_seeds": 0,
                        "availability": 0.03, "last_activity": now - 40 * 60, "added_on": now - 45 * 60,
                    },
                    {
                        "hash": "EEFF33", "name": "Healthy Available", "category": "radarr",
                        "state": "stalledDL", "progress": 0.45, "dlspeed": 0, "num_seeds": 0,
                        "availability": 1.0, "last_activity": now - 8 * 3600, "added_on": now - 8 * 3600,
                    },
                    {
                        "hash": "112233", "name": "Actively Downloading", "category": "radarr",
                        "state": "downloading", "progress": 0.50, "dlspeed": 500000, "num_seeds": 0,
                        "availability": 0.50, "last_activity": now - 5 * 3600, "added_on": now - 6 * 3600,
                    },
                    {
                        "hash": "445566", "name": "Paused Item", "category": "radarr",
                        "state": "pausedDL", "progress": 0.20, "dlspeed": 0, "num_seeds": 0,
                        "availability": 0.20, "last_activity": now - 8 * 3600, "added_on": now - 8 * 3600,
                    },
                    {
                        "hash": "778899", "name": "Other Category", "category": "music",
                        "state": "stalledDL", "progress": 0.20, "dlspeed": 0, "num_seeds": 0,
                        "availability": 0.20, "last_activity": now - 8 * 3600, "added_on": now - 8 * 3600,
                    },
                    {
                        "hash": "990011", "name": "Too Recent High Pct", "category": "radarr",
                        "state": "stalledDL", "progress": 0.60, "dlspeed": 0, "num_seeds": 0,
                        "availability": 0.60, "last_activity": now - 2 * 3600, "added_on": now - 2 * 3600,
                    },
                ]

                class _FakeResp(io.BytesIO):
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        self.close()

                api_calls = []

                def _mock_arr_req(base_url, key, endpoint, method="GET", payload=None, timeout=4):
                    api_calls.append((base_url, method, endpoint, payload))
                    if endpoint.startswith("/api/v3/queue?"):
                        if "7878" in base_url:
                            return {"records": [{"id": 101, "downloadId": "aabb11"}]}
                        return {"records": [
                            {"id": 201, "downloadId": "ccdd22"},
                            {"id": 202, "downloadId": "CCDD22"},
                        ]}
                    return {}

                with mock.patch.object(media_watcher.time, "time", return_value=now), \
                     mock.patch.object(media_watcher.urllib.request, "urlopen", side_effect=lambda req, timeout=5: _FakeResp(json.dumps(fake_torrents).encode("utf-8"))), \
                     mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_arr_req):
                    disabled_res = media_watcher.recover_stalled_torrents(stalled_hours=0)
                    self.assertEqual(disabled_res["status"], "disabled")
                    self.assertEqual(api_calls, [])

                    res = media_watcher.recover_stalled_torrents(stalled_hours=3)

                self.assertEqual(res["status"], "ok")
                self.assertEqual(res["checked"], 7)
                self.assertEqual(len(res["recovered"]), 2)
                self.assertEqual([r["name"] for r in res["recovered"]], ["Amanda 2018", "Show S01 Pack"])
                self.assertEqual(res["skipped"], 5)

                del_calls = [c for c in api_calls if c[1] == "DELETE"]
                self.assertEqual(len(del_calls), 2)
                self.assertEqual(
                    del_calls[0],
                    ("http://127.0.0.1:7878", "DELETE", "/api/v3/queue/101?removeFromClient=true&blocklist=true&skipRedownload=false", None),
                )
                self.assertEqual(
                    del_calls[1],
                    ("http://127.0.0.1:8989", "DELETE", "/api/v3/queue/bulk?removeFromClient=true&blocklist=true&skipRedownload=false", {"ids": [201, 202]}),
                )

                # Verify settings persistence + live watcher update
                cfg_path = os.path.join(tmpdir, "config.properties")
                settings_manager.CONFIG_PROPERTIES_PATH = cfg_path
                features.CONFIG_FILE = cfg_path
                dummy_watcher = types.SimpleNamespace(stalled_torrent_hours=3)
                orig_watcher = media_watcher.watcher_instance
                media_watcher.watcher_instance = dummy_watcher
                try:
                    with contextlib.ExitStack() as stack:
                        stack.enter_context(mock.patch.object(settings_manager, "PLEX_ENV_PATH", os.path.join(tmpdir, "plex.env")))
                        stack.enter_context(mock.patch.object(settings_manager, "TRAKT_YML_PATH", os.path.join(tmpdir, "trakt.yml")))
                        stack.enter_context(mock.patch.object(settings_manager, "SLSKD_YML_PATH", os.path.join(tmpdir, "slskd.yml")))
                        stack.enter_context(mock.patch.object(settings_manager, "ARR_CONFIGS", []))
                        stack.enter_context(mock.patch.object(settings_manager, "_sync_sonarr_import_list_monitor"))
                        stack.enter_context(mock.patch.object(settings_manager.podman_manager, "get_containers_using_external_disk", return_value=[]))
                        stack.enter_context(mock.patch.object(settings_manager.podman_manager, "release_external_mounts"))
                        self.assertEqual(settings_manager.get_settings()["stalled_torrent_hours"], 3)
                        saved = settings_manager.save_settings({"stalled_torrent_hours": 6})
                        self.assertEqual(saved["settings"]["stalled_torrent_hours"], 6)
                        self.assertEqual(settings_manager.get_settings()["stalled_torrent_hours"], 6)
                        self.assertEqual(dummy_watcher.stalled_torrent_hours, 6)
                finally:
                    media_watcher.watcher_instance = orig_watcher
            finally:
                radarr_sonarr_sync.RADARR_DIR = orig_rdir
                radarr_sonarr_sync.SONARR_DIR = orig_sdir
                settings_manager.CONFIG_PROPERTIES_PATH = orig_sm_cfg
                features.CONFIG_FILE = orig_f_cfg

    def test_polling_caches_reduce_subprocess_churn(self):
        import json
        import types
        import container_runtime
        import network_watchdog
        import podman_manager

        network_watchdog.clear_network_cache()
        podman_manager.clear_mount_mode_cache()
        container_runtime.clear_running_cache()
        try:
            ts_payload = json.dumps({
                "BackendState": "Running",
                "Self": {"TailscaleIPs": ["100.64.0.10"], "DNSName": "podmedia-host.ts.net."},
            })
            with mock.patch.object(network_watchdog.shutil, "which", return_value="tailscale"), \
                 mock.patch.object(
                     network_watchdog.subprocess,
                     "run",
                     return_value=types.SimpleNamespace(returncode=0, stdout=ts_payload),
                 ) as ts_run:
                st1 = network_watchdog.get_tailscale_status()
                st2 = network_watchdog.get_tailscale_status()
                self.assertEqual(st1["ip"], "100.64.0.10")
                self.assertEqual(st2["dns_name"], "podmedia-host.ts.net")
                self.assertEqual(ts_run.call_count, 1)

                st3 = network_watchdog.get_tailscale_status(force=True)
                self.assertEqual(st3["connected"], True)
                self.assertEqual(ts_run.call_count, 2)

                network_watchdog.clear_network_cache()
                network_watchdog.get_tailscale_status()
                self.assertEqual(ts_run.call_count, 3)

            with mock.patch.object(
                container_runtime,
                "inspect_format",
                side_effect=["media_external_stub", "F:/media"],
            ) as mock_inspect:
                self.assertEqual(podman_manager.get_container_mount_mode("media_center_plex"), "stub")
                self.assertEqual(podman_manager.get_container_mount_mode("media_center_plex"), "stub")
                self.assertEqual(mock_inspect.call_count, 1)
                podman_manager.clear_mount_mode_cache("media_center_plex")
                self.assertEqual(podman_manager.get_container_mount_mode("media_center_plex"), "external")
                self.assertEqual(mock_inspect.call_count, 2)

            with mock.patch.object(container_runtime, "cli", return_value="podman"), \
                 mock.patch.object(
                     container_runtime.subprocess,
                     "run",
                     return_value=types.SimpleNamespace(returncode=0, stdout="media_center_plex\n"),
                 ) as ps_run:
                s1 = container_runtime.list_running_containers("media_center_", max_age=3.0)
                s2 = container_runtime.list_running_containers("media_center_", max_age=3.0)
                self.assertEqual(s1, {"media_center_plex"})
                self.assertEqual(s2, {"media_center_plex"})
                self.assertEqual(ps_run.call_count, 1)

                # Explicit live query (max_age=0.0) always refreshes
                container_runtime.list_running_containers("media_center_")
                self.assertEqual(ps_run.call_count, 2)
        finally:
            network_watchdog.clear_network_cache()
            podman_manager.clear_mount_mode_cache()
            container_runtime.clear_running_cache()

    def test_bazarr_fallback_translator_bootstrap_settings_and_archive_catchup(self):
        import configparser
        import contextlib
        import json
        import urllib.error
        import urllib.parse as up
        import bazarr_archive
        import settings_manager

        orig_b_root = bootstrapper.PROJECT_ROOT
        orig_b_cfg = bootstrapper.CONFIG_FILE
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        orig_r_dir = bootstrapper.radarr_sonarr_sync.RADARR_DIR
        orig_s_dir = bootstrapper.radarr_sonarr_sync.SONARR_DIR
        orig_sm_cfg = settings_manager.CONFIG_PROPERTIES_PATH

        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                cfg_path = os.path.join(tmpdir, "config.properties")
                bootstrapper.PROJECT_ROOT = tmpdir
                bootstrapper.CONFIG_FILE = cfg_path
                features.PROJECT_ROOT = tmpdir
                features.CONFIG_FILE = cfg_path
                settings_manager.CONFIG_PROPERTIES_PATH = cfg_path
                features.save_features({"enable_downloads": True, "enable_bazarr": True, "subtitle_languages": "tr,en"})

                rdir = os.path.join(tmpdir, "radarr")
                sdir = os.path.join(tmpdir, "sonarr")
                bdir = os.path.join(tmpdir, "services", "tools", "bazarr", "config", "config")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                os.makedirs(bdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>rkey_tr</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>skey_tr</ApiKey></Config>")
                with open(os.path.join(bdir, "config.yaml"), "w", encoding="utf-8") as fp:
                    fp.write("auth:\n  apikey: abcdef1234567890abcdef1234567890\n")
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = rdir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = sdir

                baz_state = {
                    "settings": {"general": {"use_radarr": False, "use_sonarr": False, "enabled_providers": []}, "radarr": {}, "sonarr": {}, "translator": {}},
                    "profiles": [],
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
                    if "/api/system/settings" in full_url and req.get_method() == "POST":
                        parsed = up.parse_qs(req.data.decode("utf-8"), keep_blank_values=True)
                        self._apply_bazarr_form(baz_state["settings"], parsed)
                        if "languages-profiles" in parsed:
                            baz_state["profiles"] = json.loads(parsed["languages-profiles"][0])
                    return _DummyResp()

                def _write_baz_cfg(updates):
                    cp = configparser.ConfigParser()
                    cp.read(cfg_path, encoding="utf-8")
                    if not cp.has_section("bazarr"):
                        cp.add_section("bazarr")
                    for k, v in updates.items():
                        cp.set("bazarr", k, str(v))
                    with open(cfg_path, "w", encoding="utf-8") as fp:
                        cp.write(fp)

                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=fake_http), \
                     mock.patch.object(bootstrapper.urllib.request, "urlopen", side_effect=fake_urlopen), \
                     mock.patch.object(bazarr_archive, "is_bazarr_mount_healthy_external", return_value=False), \
                     mock.patch.object(bazarr_archive, "sync_archive_tags_in_arr", return_value={}):

                    # Case A: Google Translate zero-config keeps subtitlecat & is idempotent
                    _write_baz_cfg({"translator_mode": "google_translate", "translator_source_lang": "en"})
                    res_a1 = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    res_a2 = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertIn("bazarr:translator_google_translate", res_a1["changes"])
                    self.assertEqual(res_a2["changes"], [])
                    tr = baz_state["settings"]["translator"]
                    self.assertTrue(tr["translate_fallback_enabled"])
                    self.assertEqual(tr["translator_type"], "google_translate")
                    self.assertEqual(tr["translate_fallback_source_language"], "en")
                    self.assertEqual(tr["default_score"], 70)
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 4)
                    self.assertIn("subtitlecat", baz_state["settings"]["general"]["enabled_providers"])

                    # Case B: Gemini removes low-quality subtitlecat, auto-migrates retired 2.5-flash -> evergreen, & writes multi-key array
                    self.assertEqual(bootstrapper.DEFAULT_GEMINI_MODEL, "gemini-flash-lite-latest")
                    _write_baz_cfg({"translator_mode": "gemini", "gemini_api_key": "k1, k2", "gemini_model": "gemini-2.5-flash", "gemini_tier": "free"})
                    res_b1 = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    res_b2 = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertIn("bazarr:translator_gemini", res_b1["changes"])
                    self.assertEqual(res_b2["changes"], [])
                    tr = baz_state["settings"]["translator"]
                    self.assertTrue(tr["translate_fallback_enabled"])
                    self.assertEqual(tr["translator_type"], "gemini")
                    self.assertEqual(tr["gemini_keys"], ["k1", "k2"])
                    self.assertEqual(tr["gemini_model"], "gemini-flash-lite-latest")
                    self.assertEqual(tr["gemini_batch_size"], 250)
                    self.assertEqual(tr["default_score"], 90)
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 1)
                    self.assertNotIn("subtitlecat", baz_state["settings"]["general"]["enabled_providers"])

                    # Verify Gemini tier + multi-key scaling matrix
                    self.assertEqual(bootstrapper.get_gemini_rate_profile("free", 1), {"tier": "free", "key_count": 1, "concurrent_jobs": 1, "max_batch": 5, "pace_seconds": 15.0, "sequential": True})
                    self.assertEqual(bootstrapper.get_gemini_rate_profile("free", 2), {"tier": "free", "key_count": 2, "concurrent_jobs": 1, "max_batch": 10, "pace_seconds": 8.0, "sequential": True})
                    self.assertEqual(bootstrapper.get_gemini_rate_profile("free", 3), {"tier": "free", "key_count": 3, "concurrent_jobs": 2, "max_batch": 15, "pace_seconds": 5.0, "sequential": True})
                    self.assertEqual(bootstrapper.get_gemini_rate_profile("paid", 1), {"tier": "paid", "key_count": 1, "concurrent_jobs": 3, "max_batch": 30, "pace_seconds": 0.0, "sequential": False})

                    _write_baz_cfg({"translator_mode": "gemini", "gemini_api_key": "k1, k2, k3", "gemini_tier": "free"})
                    bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 2)

                    _write_baz_cfg({"translator_mode": "gemini", "gemini_api_key": "k1", "gemini_tier": "paid"})
                    bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 3)

                    # Custom active Gemini model is preserved untouched
                    _write_baz_cfg({"translator_mode": "gemini", "gemini_api_key": "k1, k2", "gemini_model": "gemini-3.1-flash-lite", "gemini_tier": "free"})
                    bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertEqual(baz_state["settings"]["translator"]["gemini_model"], "gemini-3.1-flash-lite")
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 1)

                    # Case C: OpenAI-compatible sets URL/model/key & removes subtitlecat
                    _write_baz_cfg({
                        "translator_mode": "openai_compatible",
                        "openai_base_url": "https://openrouter.ai/api/v1",
                        "openai_model": "deepseek/deepseek-chat",
                        "openai_api_key": "oai_tok",
                    })
                    res_c1 = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertIn("bazarr:translator_openai_compatible", res_c1["changes"])
                    tr = baz_state["settings"]["translator"]
                    self.assertTrue(tr["translate_fallback_enabled"])
                    self.assertEqual(tr["translator_type"], "openai_compatible")
                    self.assertEqual(tr["openai_base_url"], "https://openrouter.ai/api/v1")
                    self.assertEqual(tr["openai_model"], "deepseek/deepseek-chat")
                    self.assertEqual(tr["openai_api_key"], "oai_tok")
                    self.assertEqual(tr["openai_batch_size"], 12)
                    self.assertEqual(tr["default_score"], 90)
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 2)
                    self.assertNotIn("subtitlecat", baz_state["settings"]["general"]["enabled_providers"])

                    # Case D: Disabling returns translate_fallback_enabled=False cleanly & restores concurrency
                    _write_baz_cfg({"translator_mode": "off"})
                    res_d1 = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                    self.assertIn("bazarr:translator_off", res_d1["changes"])
                    self.assertFalse(baz_state["settings"]["translator"]["translate_fallback_enabled"])
                    self.assertEqual(baz_state["settings"]["general"]["concurrent_jobs"], 4)

                # Settings persistence, secret redaction, key count & tier preservation
                with contextlib.ExitStack() as stack:
                    import threading as _th
                    stack.enter_context(mock.patch.object(settings_manager, "PLEX_ENV_PATH", os.path.join(tmpdir, "plex.env")))
                    stack.enter_context(mock.patch.object(settings_manager, "TRAKT_YML_PATH", os.path.join(tmpdir, "trakt.yml")))
                    stack.enter_context(mock.patch.object(settings_manager, "SLSKD_YML_PATH", os.path.join(tmpdir, "slskd.yml")))
                    stack.enter_context(mock.patch.object(settings_manager, "ARR_CONFIGS", []))
                    stack.enter_context(mock.patch.object(settings_manager, "_sync_sonarr_import_list_monitor"))
                    stack.enter_context(mock.patch.object(settings_manager.podman_manager, "get_containers_using_external_disk", return_value=[]))
                    stack.enter_context(mock.patch.object(settings_manager.podman_manager, "release_external_mounts"))
                    stack.enter_context(mock.patch.object(_th, "Thread", return_value=mock.MagicMock()))
                    saved = settings_manager.save_settings({
                        "bazarr_translator_mode": "gemini",
                        "bazarr_translator_source_lang": "fr",
                        "bazarr_gemini_api_key": "gem_secret_1, gem_secret_2",
                        "bazarr_gemini_model": "gemini-2.5-flash",
                        "bazarr_gemini_tier": "paid",
                        "bazarr_openai_api_key": "oai_secret_1",
                    })
                    got = saved["settings"]
                    self.assertEqual(got["bazarr_translator_mode"], "gemini")
                    self.assertEqual(got["bazarr_translator_source_lang"], "fr")
                    self.assertEqual(got["bazarr_gemini_model"], "gemini-flash-lite-latest")
                    self.assertEqual(got["bazarr_gemini_tier"], "paid")
                    self.assertTrue(got["bazarr_gemini_key_set"])
                    self.assertEqual(got["bazarr_gemini_key_count"], 2)
                    self.assertTrue(got["bazarr_openai_key_set"])
                    dumped = json.dumps(got)
                    self.assertNotIn("gem_secret_1", dumped)
                    self.assertNotIn("oai_secret_1", dumped)

                    saved2 = settings_manager.save_settings({
                        "bazarr_translator_mode": "gemini",
                        "bazarr_gemini_api_key": "",
                        "bazarr_gemini_tier": "free",
                    })
                    self.assertTrue(saved2["settings"]["bazarr_gemini_key_set"])
                    self.assertEqual(saved2["settings"]["bazarr_gemini_key_count"], 2)
                    self.assertEqual(saved2["settings"]["bazarr_gemini_tier"], "free")
                    cp_chk = configparser.ConfigParser()
                    cp_chk.read(cfg_path, encoding="utf-8")
                    self.assertEqual(cp_chk.get("bazarr", "gemini_api_key"), "gem_secret_1, gem_secret_2")

                # Archive catch-up fallback translation queueing (external + embedded + skip existing target + skip 415 bitmap + disabled)
                trans_settings = {"translator": {"translate_fallback_enabled": False, "translate_fallback_source_language": "en"}}
                with mock.patch.object(bazarr_archive, "_http_json", return_value=trans_settings):
                    self.assertEqual(bazarr_archive._queue_fallback_translations_in_bazarr("bkey"), [])

                trans_settings["translator"]["translate_fallback_enabled"] = True

                def _archive_http(url, headers=None, method="GET", payload=None, timeout=10):
                    if "/api/system/settings" in url:
                        return trans_settings
                    if "/api/movies/wanted" in url:
                        return {"data": [
                            {"radarrId": 10, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                            {"radarrId": 11, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                            {"radarrId": 12, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                            {"radarrId": 13, "missing_subtitles": [{"code2": "en", "forced": False, "hi": False}]},
                        ]}
                    if "radarrid[]=10" in url:
                        return {"data": [{"radarrId": 10, "subtitles": [
                            {"code2": "en", "path": "/movies_external/M0/m0.en.srt", "forced": False, "hi": False},
                            {"code2": "tr", "path": "/movies_external/M0/m0.tr.srt", "forced": False, "hi": False},
                        ]}]}
                    if "radarrid[]=11" in url:
                        return {"data": [{"radarrId": 11, "subtitles": [
                            {"code2": "en", "path": "/movies_external/M1/m1.en.srt", "forced": False, "hi": False},
                        ]}]}
                    if "radarrid[]=12" in url:
                        return {"data": [{"radarrId": 12, "subtitles": [
                            {"code2": "en", "path": "", "id": 902, "embedded_track_id": 4, "forced": False, "hi": False},
                        ]}]}
                    if "/api/episodes/wanted" in url:
                        return {"data": [
                            {"sonarrSeriesId": 20, "sonarrEpisodeId": 201, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                        ]}
                    if "seriesid[]=20" in url:
                        return {"data": [{"sonarrEpisodeId": 201, "subtitles": [
                            {"code2": "en", "path": "", "id": 901, "embedded_track_id": 3, "forced": False, "hi": False},
                        ]}]}
                    return {}

                queued_calls = []

                def _mock_sub_sync(key, params):
                    if params.get("id") == 12:
                        raise urllib.error.HTTPError(
                            url="http://127.0.0.1:6767/api/subtitles",
                            code=415,
                            msg="Image-based embedded subtitle",
                            hdrs=None,
                            fp=None,
                        )
                    queued_calls.append(dict(params))
                    return 204

                with mock.patch.object(bazarr_archive, "_http_json", side_effect=_archive_http), \
                     mock.patch.object(bazarr_archive, "_trigger_bazarr_subtitle_sync", side_effect=_mock_sub_sync):
                    res_q = bazarr_archive._queue_fallback_translations_in_bazarr("bkey", max_batch=6)

                self.assertEqual(
                    res_q,
                    [
                        {"type": "movie", "id": 11, "language": "tr", "source": "external"},
                        {"type": "episode", "id": 201, "language": "tr", "source": "embedded"},
                    ],
                )
                self.assertEqual(queued_calls[0]["action"], "translate")
                self.assertEqual(queued_calls[0]["path"], "/movies_external/M1/m1.en.srt")
                self.assertEqual(queued_calls[1]["action"], "translate")
                self.assertEqual(queued_calls[1]["subtitles_id"], 901)

                # Free-tier Gemini sequential pacing + immediate stop on 429 rate-limit job failure
                _write_baz_cfg({"translator_mode": "gemini", "gemini_api_key": "g_only_1", "gemini_tier": "free"})
                gem_settings = {
                    "translator": {
                        "translate_fallback_enabled": True,
                        "translate_fallback_source_language": "en",
                        "translator_type": "gemini",
                        "gemini_keys": ["g_only_1"],
                    }
                }
                job_rows_seq = [
                    [],  # initial max_id before item 1
                    [{"job_id": 101, "status": "completed", "progress_message": ""}],
                    [{"job_id": 101, "status": "completed", "progress_message": ""}],  # before item 2
                    [{"job_id": 102, "status": "failed", "progress_message": "Gemini translation error: All Gemini API keys are currently rate limited."}],
                ]
                gem_triggers = []
                gem_sleeps = []

                def _gem_http(url, headers=None, method="GET", payload=None, timeout=10):
                    if "/api/system/settings" in url:
                        return gem_settings
                    if "/api/system/jobs" in url:
                        return {"data": job_rows_seq.pop(0) if job_rows_seq else []}
                    if "/api/movies/wanted" in url:
                        return {"data": [
                            {"radarrId": 31, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                            {"radarrId": 32, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                            {"radarrId": 33, "missing_subtitles": [{"code2": "tr", "forced": False, "hi": False}]},
                        ]}
                    if "radarrid[]=" in url:
                        rid = int(url.split("radarrid[]=")[1].split("&")[0])
                        return {"data": [{"radarrId": rid, "subtitles": [
                            {"code2": "en", "path": f"/movies_external/M{rid}/m{rid}.en.srt", "forced": False, "hi": False},
                        ]}]}
                    if "/api/episodes/wanted" in url:
                        return {"data": []}
                    return {}

                def _gem_trigger(key, params):
                    gem_triggers.append(params.get("id"))
                    return 204

                gem_meta = {}
                with mock.patch.object(bazarr_archive, "_http_json", side_effect=_gem_http), \
                     mock.patch.object(bazarr_archive, "_trigger_bazarr_subtitle_sync", side_effect=_gem_trigger), \
                     mock.patch.object(bazarr_archive, "_wait_for_bazarr_jobs_queue", return_value=True), \
                     mock.patch("bazarr_archive.time.sleep", side_effect=lambda s: gem_sleeps.append(s)):
                    res_gem = bazarr_archive._queue_fallback_translations_in_bazarr(
                        "bkey", poll_interval=0.01, meta_out=gem_meta
                    )

                self.assertEqual(gem_triggers, [31, 32])  # item 33 stopped immediately after 429 on 32
                self.assertEqual(gem_sleeps, [15.0])  # paced 15s before 2nd item on 1-key free tier
                self.assertEqual(res_gem, [{"type": "movie", "id": 31, "language": "tr", "source": "external"}])
                self.assertTrue(gem_meta["sequential"])
                self.assertTrue(gem_meta["rate_limited"])
                self.assertIn("rate limited", gem_meta["rate_limit_error"].lower())
            finally:
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = orig_r_dir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = orig_s_dir
                settings_manager.CONFIG_PROPERTIES_PATH = orig_sm_cfg

    def test_bazarr_archive_disconnect_timeout_safety_and_maint_decoupling(self):
        import contextlib
        import json
        import sqlite3
        import time
        import urllib.parse as up
        import bazarr_archive
        import container_runtime
        import media_watcher
        import podman_manager
        import radarr_sonarr_sync
        from disk_manager import disk_manager
        from transfer_manager import transfer_manager

        orig_root = bazarr_archive.PROJECT_ROOT
        orig_cfg = bazarr_archive.CONFIG_FILE
        orig_state = bazarr_archive.STATE_FILE
        orig_b_root = bootstrapper.PROJECT_ROOT
        orig_b_cfg = bootstrapper.CONFIG_FILE
        orig_f_root = features.PROJECT_ROOT
        orig_f_cfg = features.CONFIG_FILE
        orig_r_dir = bootstrapper.radarr_sonarr_sync.RADARR_DIR
        orig_s_dir = bootstrapper.radarr_sonarr_sync.SONARR_DIR

        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                bazarr_archive.PROJECT_ROOT = tmpdir
                bazarr_archive.CONFIG_FILE = os.path.join(tmpdir, "config.properties")
                bazarr_archive.STATE_FILE = os.path.join(tmpdir, "run", "bazarr_archive_state.json")
                bootstrapper.PROJECT_ROOT = tmpdir
                bootstrapper.CONFIG_FILE = bazarr_archive.CONFIG_FILE
                features.PROJECT_ROOT = tmpdir
                features.CONFIG_FILE = bazarr_archive.CONFIG_FILE
                features.save_features({"media_server": "plex", "enable_downloads": True, "enable_bazarr": True, "subtitle_languages": "tr,en"})

                rdir = os.path.join(tmpdir, "radarr")
                sdir = os.path.join(tmpdir, "sonarr")
                bdir = os.path.join(tmpdir, "services", "tools", "bazarr", "config", "config")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                os.makedirs(bdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>rkey_safe</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>skey_safe</ApiKey></Config>")
                with open(os.path.join(bdir, "config.yaml"), "w", encoding="utf-8") as fp:
                    fp.write("auth:\n  apikey: abcdef1234567890abcdef1234567890\n")
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = rdir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = sdir

                # A. Early GeneratorExit (SSE disconnect mid-scan) never raises RuntimeError, never excludes archive, never leaks lock
                excl_calls = []
                with contextlib.ExitStack() as stack:
                    for ctx in (
                        mock.patch.object(features, "get_features", return_value={"enable_bazarr": True}),
                        mock.patch.object(transfer_manager, "get_status", return_value={"active": False}),
                        mock.patch.object(container_runtime, "list_running_containers", return_value={"media_center_plex", "media_center_bazarr"}),
                        mock.patch.object(podman_manager, "get_containers_using_external_disk", return_value=["media_center_plex"]),
                        mock.patch.object(disk_manager, "get_active_disk", return_value={"connected": True, "letter": "E:", "media_path": "E:/media"}),
                        mock.patch.object(podman_manager, "ensure_podman_machine", return_value=iter(["pm ok\n"])),
                        mock.patch.object(podman_manager, "ensure_network", return_value=iter([])),
                        mock.patch.object(bazarr_archive, "set_bazarr_archive_excluded", side_effect=lambda exclude=True, trigger_sync=True: excl_calls.append(exclude) or {}),
                    ):
                        stack.enter_context(ctx)
                    gen = bazarr_archive.run_archive_subtitle_scan_gen(force=True, poll_interval=0.01, max_wait=5.0)
                    first_line = next(gen)
                    second_line = next(gen)
                    self.assertIn("Harici arşiv diski", first_line)
                    self.assertEqual(second_line, "pm ok\n")
                    gen.close()  # triggers GeneratorExit while inside try block

                self.assertFalse(bazarr_archive._scan_lock.locked())
                self.assertEqual(excl_calls, [])

                # B. Transient empty podman ps at teardown with Video active at start keeps archive included & never restores stub
                ps_seq = [
                    {"media_center_plex", "media_center_bazarr", "media_center_radarr", "media_center_sonarr"},
                    set(),  # transient ps timeout at teardown
                ]
                run_cmds = []
                excl_b = []
                with contextlib.ExitStack() as stack:
                    for ctx in (
                        mock.patch.object(features, "get_features", return_value={"enable_bazarr": True}),
                        mock.patch.object(transfer_manager, "get_status", return_value={"active": False}),
                        mock.patch.object(container_runtime, "list_running_containers", side_effect=lambda *a, **kw: ps_seq.pop(0) if ps_seq else set()),
                        mock.patch.object(container_runtime, "inspect_format", return_value="e:/media/series"),
                        mock.patch.object(container_runtime, "is_container_path_healthy", return_value=True),
                        mock.patch.object(podman_manager, "get_containers_using_external_disk", side_effect=lambda running_names=None: ["media_center_plex"] if running_names and "media_center_plex" in running_names else []),
                        mock.patch.object(podman_manager, "get_disk_wake_policy", return_value="media_only"),
                        mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True),
                        mock.patch.object(disk_manager, "get_active_disk", return_value={"connected": True, "letter": "E:", "media_path": "E:/media"}),
                        mock.patch.object(podman_manager, "ensure_podman_machine", return_value=iter([])),
                        mock.patch.object(podman_manager, "ensure_network", return_value=iter([])),
                        mock.patch.object(podman_manager, "ensure_external_mounts", return_value=iter([])),
                        mock.patch.object(podman_manager, "run_command_generator", side_effect=lambda cmd, cwd=None, force_stub=None: run_cmds.append((cmd, force_stub)) or iter([])),
                        mock.patch.object(bootstrapper, "_wait_for_http", return_value=True),
                        mock.patch.object(bazarr_archive, "sync_archive_tags_in_arr", return_value={"radarr_tagged": 0, "radarr_untagged": 0, "sonarr_tagged": 0, "sonarr_untagged": 0}),
                        mock.patch.object(bazarr_archive, "set_bazarr_archive_excluded", side_effect=lambda exclude=True, trigger_sync=True: excl_b.append(exclude) or {}),
                        mock.patch.object(bazarr_archive, "_http_json", return_value={"data": []}),
                        mock.patch.object(bazarr_archive, "_trigger_bazarr_task"),
                        mock.patch.object(bazarr_archive, "_wait_for_bazarr_tasks", return_value=True),
                        mock.patch.object(bazarr_archive, "_wait_for_bazarr_jobs_queue", return_value=True),
                        mock.patch.object(bazarr_archive, "_queue_unsynced_subtitles_in_bazarr", return_value=[]),
                        mock.patch.object(bazarr_archive, "_queue_fallback_translations_in_bazarr", return_value=[]),
                    ):
                        stack.enter_context(ctx)
                    logs_b = "".join(bazarr_archive.run_archive_subtitle_scan_gen(force=True, poll_interval=0.01, max_wait=5.0))

                self.assertEqual(excl_b, [False])
                self.assertFalse(any(fs for _, fs in run_cmds))
                self.assertFalse(bazarr_archive._scan_lock.locked())
                self.assertIn("disk açık bırakıldı", logs_b)

                # C. Transient inspect_format timeout ('unknown' mount state) in _bootstrap_bazarr never excludes podmedia-archived
                baz_state = {
                    "settings": {"general": {"use_radarr": False, "use_sonarr": False, "enabled_providers": []}, "radarr": {"excluded_tags": []}, "sonarr": {"excluded_tags": []}, "translator": {}},
                    "profiles": [],
                }

                def _fake_b_http(url, method="GET", headers=None, payload=None, timeout=10, opener=None):
                    if url.endswith("/api/system/settings") and method == "GET":
                        return baz_state["settings"]
                    if url.endswith("/api/system/languages/profiles") and method == "GET":
                        return baz_state["profiles"]
                    return {}

                class _DummyBResp:
                    def close(self):
                        pass

                def _fake_b_open(req, timeout=8):
                    full_url = req.full_url if hasattr(req, "full_url") else str(req)
                    if "/api/system/settings" in full_url and req.get_method() == "POST":
                        parsed = up.parse_qs(req.data.decode("utf-8"), keep_blank_values=True)
                        self._apply_bazarr_form(baz_state["settings"], parsed)
                        if "languages-profiles" in parsed:
                            baz_state["profiles"] = json.loads(parsed["languages-profiles"][0])
                    return _DummyBResp()

                with mock.patch.object(bootstrapper, "_wait_for_http", return_value=True), \
                     mock.patch.object(bootstrapper, "_http_json", side_effect=_fake_b_http), \
                     mock.patch.object(bootstrapper.urllib.request, "urlopen", side_effect=_fake_b_open), \
                     mock.patch.object(container_runtime, "inspect_format", return_value=""):
                    self.assertEqual(bazarr_archive.get_bazarr_mount_state(), "unknown")
                    res_unk = bootstrapper._bootstrap_bazarr(wait_seconds=10, force_sync=True)
                self.assertNotIn("bazarr:archive_stub_exclude", res_unk["changes"])
                self.assertEqual(baz_state["settings"]["radarr"]["excluded_tags"], [])
                self.assertEqual(baz_state["settings"]["sonarr"]["excluded_tags"], [])

                # D. Maintenance worker decouples bazarr-archive-scan from app.is_busy AND action=6 (Translated) triggers Plex sync
                import app as app_mod
                self.assertIn("bazarr-archive-scan", app_mod.MAINTENANCE_STREAM_ACTIONS)
                orig_get_gen = app_mod.get_action_generator
                try:
                    def _slow_gen(action, target):
                        yield "step1\n"
                        time.sleep(0.05)
                        yield "step2\n"

                    app_mod.get_action_generator = _slow_gen
                    with app_mod._maint_lock:
                        app_mod._maint_jobs.pop("bazarr-archive-scan", None)
                    app_mod.is_busy = False
                    job1 = app_mod._start_or_attach_maintenance_job("bazarr-archive-scan", "")
                    job2 = app_mod._start_or_attach_maintenance_job("bazarr-archive-scan", "")
                    self.assertIs(job1, job2)
                    self.assertFalse(app_mod.is_busy)
                    deadline_j = time.time() + 3.0
                    while not job1["done"] and time.time() < deadline_j:
                        time.sleep(0.01)
                    self.assertTrue(job1["done"])
                    self.assertEqual(job1["lines"], ["step1\n", "step2\n"])
                    self.assertFalse(app_mod.is_busy)
                finally:
                    app_mod.get_action_generator = orig_get_gen

                # action=6 (Translated) picks up movie in sync_new_subtitles_to_plex
                db_path = os.path.join(tmpdir, "services", "tools", "bazarr", "config", "db", "bazarr.db")
                os.makedirs(os.path.dirname(db_path), exist_ok=True)
                con = sqlite3.connect(db_path)
                con.execute("CREATE TABLE table_movies (radarrId INTEGER, title TEXT, imdbId TEXT, tmdbId INTEGER, path TEXT)")
                con.execute("CREATE TABLE table_history_movie (id INTEGER, action INTEGER, language TEXT, provider TEXT, radarrId INTEGER, score INTEGER, score_out_of INTEGER, subtitles_path TEXT, timestamp TEXT, video_path TEXT)")
                con.execute("CREATE TABLE table_shows (sonarrSeriesId INTEGER, title TEXT, imdbId TEXT, tvdbId INTEGER, path TEXT)")
                con.execute("CREATE TABLE table_episodes (sonarrEpisodeId INTEGER, sonarrSeriesId INTEGER, season INTEGER, episode INTEGER, title TEXT, path TEXT)")
                con.execute("CREATE TABLE table_history (id INTEGER, action INTEGER, language TEXT, provider TEXT, score INTEGER, score_out_of INTEGER, sonarrEpisodeId INTEGER, sonarrSeriesId INTEGER, subtitles_path TEXT, timestamp TEXT, video_path TEXT)")
                con.execute("INSERT INTO table_movies VALUES (77, 'Translated Film', 'tt7777777', 777777, '/movies_external/Translated Film/Film.mkv')")
                con.execute("INSERT INTO table_history_movie VALUES (1, 6, 'tr', 'gemini', 77, 100, 100, '/movies_external/Translated Film/Film.tr.srt', '2026-12-20 22:00:00.000000', '/movies_external/Translated Film/Film.mkv')")
                con.commit()
                con.close()

                refreshed_tr = []
                def _mock_tr_plex(url, headers=None, method="GET", payload=None, timeout=6):
                    if url.endswith("/library/sections"):
                        return {"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}]}}
                    if "/library/sections/1/all" in url:
                        return {"MediaContainer": {"Metadata": [{"ratingKey": "707", "title": "Translated Film", "Guid": [{"id": "imdb://tt7777777"}], "Media": [{"Part": [{"file": "/media_external/movies/Translated Film/Film.mkv"}]}]}]}}
                    if url.endswith("/refresh") and method == "PUT":
                        refreshed_tr.append(url)
                        return {}
                    return {}

                with mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"), \
                     mock.patch.object(disk_manager, "get_active_disk", return_value={"connected": True, "letter": "E:", "media_path": os.path.join(tmpdir, "ext")}), \
                     mock.patch.object(media_watcher, "_plex_headers", return_value={"X-Plex-Token": "tok"}), \
                     mock.patch.object(bazarr_archive, "_http_json", side_effect=_mock_tr_plex):
                    tr_res = bazarr_archive.sync_new_subtitles_to_plex(since_iso="2026-12-20 00:00:00", refresh_wait=0, full_audit=False)
                self.assertEqual(tr_res["refreshed_movies"], 1)
                self.assertTrue(any("/707/refresh" in u for u in refreshed_tr))
            finally:
                bazarr_archive.PROJECT_ROOT = orig_root
                bazarr_archive.CONFIG_FILE = orig_cfg
                bazarr_archive.STATE_FILE = orig_state
                bootstrapper.PROJECT_ROOT = orig_b_root
                bootstrapper.CONFIG_FILE = orig_b_cfg
                features.PROJECT_ROOT = orig_f_root
                features.CONFIG_FILE = orig_f_cfg
                bootstrapper.radarr_sonarr_sync.RADARR_DIR = orig_r_dir
                bootstrapper.radarr_sonarr_sync.SONARR_DIR = orig_s_dir

    def test_wrong_audio_dub_import_recovery_and_safety_guards(self):
        import contextlib
        import features
        import media_watcher
        import podman_manager
        import radarr_sonarr_sync

        self.assertTrue(media_watcher._is_confirmed_wrong_audio_file("French", {"audioLanguages": ["rus", "ger"]}))
        self.assertTrue(media_watcher._is_confirmed_wrong_audio_file("French", {"audioLanguages": "rus/ger"}))
        self.assertTrue(media_watcher._is_confirmed_wrong_audio_file("Korean", {"audioStreams": [{"language": "eng"}]}))
        self.assertFalse(media_watcher._is_confirmed_wrong_audio_file("French", {"audioLanguages": ["und"]}))
        self.assertFalse(media_watcher._is_confirmed_wrong_audio_file("Persian", {"audioStreams": [{"language": "und"}]}))
        self.assertFalse(media_watcher._is_confirmed_wrong_audio_file("English", {"audioLanguages": ["ita", "eng"]}))
        self.assertFalse(media_watcher._is_confirmed_wrong_audio_file("Unknown", {"audioLanguages": ["ger"]}))
        self.assertFalse(media_watcher._is_confirmed_wrong_audio_file("French", {"audioLanguages": []}))

        orig_rdir = radarr_sonarr_sync.RADARR_DIR
        orig_sdir = radarr_sonarr_sync.SONARR_DIR
        orig_attempts = dict(media_watcher._wrong_audio_attempts)
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                rdir = os.path.join(tmpdir, "radarr")
                sdir = os.path.join(tmpdir, "sonarr")
                os.makedirs(rdir, exist_ok=True)
                os.makedirs(sdir, exist_ok=True)
                with open(os.path.join(rdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>rkey_dub</ApiKey></Config>")
                with open(os.path.join(sdir, "config.xml"), "w", encoding="utf-8") as fp:
                    fp.write("<Config><ApiKey>skey_dub</ApiKey></Config>")
                radarr_sonarr_sync.RADARR_DIR = rdir
                radarr_sonarr_sync.SONARR_DIR = sdir

                # 1. Stub mode skips external items cleanly
                media_watcher._wrong_audio_attempts.clear()
                stub_calls = []

                def _mock_stub_api(base_url, key, ep, method="GET", payload=None, timeout=10):
                    if method != "GET":
                        stub_calls.append((method, ep))
                    if ep == "/api/v3/series":
                        return [{"id": 15, "title": "The Bureau", "path": "/tv_external/The Bureau", "originalLanguage": {"name": "French"}, "statistics": {"episodeFileCount": 10}}]
                    if ep == "/api/v3/movie":
                        return [{"id": 21, "title": "Oldboy", "path": "/movies_external/Oldboy", "hasFile": True, "originalLanguage": {"name": "Korean"}, "movieFile": {"id": 91, "mediaInfo": {"audioStreams": [{"language": "eng"}]}}}]
                    return []

                with contextlib.ExitStack() as stack:
                    for ctx in (
                        mock.patch.object(features, "get_features", return_value={"enable_downloads": True}),
                        mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True),
                        mock.patch.object(podman_manager, "get_container_mount_mode", return_value="stub"),
                        mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_stub_api),
                    ):
                        stack.enter_context(ctx)
                    res_stub = media_watcher.recover_wrong_audio_imports(max_retries_per_item=2)
                self.assertEqual(res_stub["episodes_replaced"], 0)
                self.assertEqual(res_stub["movies_replaced"], 0)
                self.assertEqual(stub_calls, [])

                # 2. External mode blocklists, deletes dubbed S01 & movie 21, preserves S05 ('und') & movie 22 ('und'), enforces retry cap
                media_watcher._wrong_audio_attempts.clear()
                ops = []

                def _mock_ext_api(base_url, key, ep, method="GET", payload=None, timeout=10):
                    if method != "GET":
                        ops.append((method, base_url, ep, payload))
                        return {}
                    if ep == "/api/v3/series":
                        return [{"id": 15, "title": "The Bureau", "path": "/tv_external/The Bureau", "originalLanguage": {"name": "French"}, "statistics": {"episodeFileCount": 3}}]
                    if ep == "/api/v3/episodefile?seriesId=15":
                        return [
                            {"id": 101, "seasonNumber": 1, "mediaInfo": {"audioLanguages": ["rus", "ger"]}},
                            {"id": 102, "seasonNumber": 1, "mediaInfo": {"audioLanguages": ["rus", "ger"]}},
                            {"id": 501, "seasonNumber": 5, "mediaInfo": {"audioLanguages": ["und"]}},
                        ]
                    if ep == "/api/v3/episode?seriesId=15":
                        return [
                            {"id": 1001, "seasonNumber": 1, "episodeFileId": 101},
                            {"id": 1002, "seasonNumber": 1, "episodeFileId": 102},
                            {"id": 5001, "seasonNumber": 5, "episodeFileId": 501},
                        ]
                    if ep == "/api/v3/history/series?seriesId=15&eventType=1":
                        return [
                            {"id": 253, "episodeId": 1001, "downloadId": "HASH1", "sourceTitle": "Le.Bureau.S01.RUS.GER"},
                            {"id": 252, "episodeId": 1002, "downloadId": "HASH1", "sourceTitle": "Le.Bureau.S01.RUS.GER"},
                        ]
                    if ep == "/api/v3/movie":
                        return [
                            {"id": 21, "title": "Oldboy", "path": "/movies_external/Oldboy", "monitored": True, "hasFile": True, "originalLanguage": {"name": "Korean"}, "movieFile": {"id": 91, "mediaInfo": {"audioStreams": [{"language": "eng"}]}}},
                            {"id": 22, "title": "The Salesman", "path": "/movies_external/The Salesman", "monitored": True, "hasFile": True, "originalLanguage": {"name": "Persian"}, "movieFile": {"id": 92, "mediaInfo": {"audioStreams": [{"language": "und"}]}}},
                        ]
                    if ep == "/api/v3/history/movie?movieId=21&eventType=1":
                        return [{"id": 888, "movieId": 21, "sourceTitle": "Oldboy.ENG.DUB"}]
                    return []

                with contextlib.ExitStack() as stack:
                    for ctx in (
                        mock.patch.object(features, "get_features", return_value={"enable_downloads": True}),
                        mock.patch.object(radarr_sonarr_sync, "_is_service_online", return_value=True),
                        mock.patch.object(podman_manager, "get_container_mount_mode", return_value="external"),
                        mock.patch.object(radarr_sonarr_sync, "_api_request", side_effect=_mock_ext_api),
                    ):
                        stack.enter_context(ctx)
                    r1 = media_watcher.recover_wrong_audio_imports(max_retries_per_item=2)
                    r2 = media_watcher.recover_wrong_audio_imports(max_retries_per_item=2)
                    r3 = media_watcher.recover_wrong_audio_imports(max_retries_per_item=2)

                self.assertEqual(r1["episodes_replaced"], 2)
                self.assertEqual(r1["movies_replaced"], 1)
                self.assertEqual(r1["blocklisted"], 2)
                self.assertEqual(r2["episodes_replaced"], 2)
                self.assertEqual(r3["episodes_replaced"], 0)
                self.assertEqual(r3["movies_replaced"], 0)
                endpoints = [(m, e) for m, _, e, _ in ops]
                self.assertIn(("POST", "/api/v3/history/failed/253"), endpoints)
                self.assertIn(("DELETE", "/api/v3/episodefile/101"), endpoints)
                self.assertIn(("DELETE", "/api/v3/episodefile/102"), endpoints)
                self.assertNotIn(("DELETE", "/api/v3/episodefile/501"), endpoints)
                self.assertIn(("PUT", "/api/v3/episode/monitor"), endpoints)
                self.assertIn(("POST", "/api/v3/history/failed/888"), endpoints)
                self.assertIn(("DELETE", "/api/v3/moviefile/91"), endpoints)
                self.assertNotIn(("DELETE", "/api/v3/moviefile/92"), endpoints)
                self.assertTrue(any(e == "/api/v3/command" and p == {"name": "SeasonSearch", "seriesId": 15, "seasonNumber": 1} for _, _, e, p in ops))
                self.assertTrue(any(e == "/api/v3/command" and p == {"name": "MoviesSearch", "movieIds": [21]} for _, _, e, p in ops))
            finally:
                radarr_sonarr_sync.RADARR_DIR = orig_rdir
                radarr_sonarr_sync.SONARR_DIR = orig_sdir
                media_watcher._wrong_audio_attempts.clear()
                media_watcher._wrong_audio_attempts.update(orig_attempts)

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

    def test_bazarr_srt_sanitizer_repairs_malformed_timestamps_and_merged_cues(self):
        import bazarr_archive
        import podman_manager

        # 1. Exact Enter Nowhere defect: em-dash arrow, 3-digit minute 00:058:02,623, missing blank line before cue 683
        broken_enter_nowhere = (
            "24\n"
            "00:58:00,596 --> 00:58:01,423\n"
            "Two!\n"
            "683\n"
            "00:58:02,097 \u2014> 00:058:02,623\n"
            "Three!\n\n"
            "25\n"
            "00:58:02,799 --> 00:58:04,100\n"
            "I have the same necklace!\n"
        )
        fixed, changed = bazarr_archive.sanitize_srt_text(broken_enter_nowhere)
        self.assertTrue(changed)
        expected = (
            "1\n00:58:00,596 --> 00:58:01,423\nTwo!\n\n"
            "2\n00:58:02,097 --> 00:58:02,623\nThree!\n\n"
            "3\n00:58:02,799 --> 00:58:04,100\nI have the same necklace!\n"
        )
        self.assertEqual(fixed, expected)
        # Idempotent on clean SRT
        fixed2, changed2 = bazarr_archive.sanitize_srt_text(fixed)
        self.assertFalse(changed2)
        self.assertEqual(fixed2, fixed)

        # 2. BOM, CRLF, en-dash arrow, dot ms, single-digit parts, overflow 00:59:60,000 -> 01:00:00,000
        weird_srt = (
            "\ufeff1\r\n"
            "0:1:2.5 \u2013> 00:59:60,12\r\n"
            "Line one\r\n"
            "Line two\r\n"
        )
        weird_fixed, weird_changed = bazarr_archive.sanitize_srt_text(weird_srt)
        self.assertTrue(weird_changed)
        self.assertEqual(weird_fixed, "1\n00:01:02,500 --> 01:00:00,120\nLine one\nLine two\n")

        # 3. Non-SRT garbage returns unchanged (False)
        garbage, g_changed = bazarr_archive.sanitize_srt_text("<html>not subtitles</html>")
        self.assertFalse(g_changed)
        self.assertEqual(garbage, "<html>not subtitles</html>")

        # 4. Path mapping & file sanitization
        orig_root = bazarr_archive.PROJECT_ROOT
        orig_media = getattr(podman_manager, "MEDIA_DIR", "./media")
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                bazarr_archive.PROJECT_ROOT = tmpdir
                podman_manager.MEDIA_DIR = "./media"

                ext_disk = {
                    "connected": True,
                    "media_path": os.path.join(tmpdir, "ext"),
                    "movies_path": os.path.join(tmpdir, "ext", "movies"),
                    "series_path": os.path.join(tmpdir, "ext", "series"),
                }
                self.assertEqual(
                    bazarr_archive._map_bazarr_path_to_host("/movies/M1/a.en.srt", active_disk=None),
                    os.path.join(tmpdir, "media", "movies", "M1", "a.en.srt"),
                )
                self.assertEqual(
                    bazarr_archive._map_bazarr_path_to_host("/tv/S1/e.en.srt", active_disk=None),
                    os.path.join(tmpdir, "media", "series", "S1", "e.en.srt"),
                )
                self.assertEqual(
                    bazarr_archive._map_bazarr_path_to_host("/series/S1/e.en.srt", active_disk=None),
                    os.path.join(tmpdir, "media", "series", "S1", "e.en.srt"),
                )
                self.assertEqual(bazarr_archive._map_bazarr_path_to_host("/movies_external/M1/m.en.srt", active_disk=None), "")
                self.assertEqual(
                    bazarr_archive._map_bazarr_path_to_host("/movies_external/M1/m.en.srt", active_disk=ext_disk),
                    os.path.join(tmpdir, "ext", "movies", "M1", "m.en.srt"),
                )
                self.assertEqual(
                    bazarr_archive._map_bazarr_path_to_host("/tv_external/S1/e.en.srt", active_disk=ext_disk),
                    os.path.join(tmpdir, "ext", "series", "S1", "e.en.srt"),
                )
                self.assertEqual(
                    bazarr_archive._map_bazarr_path_to_host("/series_external/S1/e.en.srt", active_disk=ext_disk),
                    os.path.join(tmpdir, "ext", "series", "S1", "e.en.srt"),
                )

                bad_movie_srt = os.path.join(tmpdir, "ext", "movies", "Enter Nowhere (2011)", "sub.en.srt")
                good_ep_srt = os.path.join(tmpdir, "ext", "series", "Show", "ep.en.srt")
                os.makedirs(os.path.dirname(bad_movie_srt), exist_ok=True)
                os.makedirs(os.path.dirname(good_ep_srt), exist_ok=True)
                with open(bad_movie_srt, "w", encoding="utf-8") as fp:
                    fp.write(broken_enter_nowhere)
                with open(good_ep_srt, "w", encoding="utf-8") as fp:
                    fp.write(expected)

                self.assertFalse(bazarr_archive.sanitize_srt_file(good_ep_srt))

                def _mock_wanted_http(url, headers=None, method="GET", payload=None, timeout=10):
                    if "/api/movies/wanted" in url:
                        return {"data": [{"radarrId": 7}]}
                    if "radarrid[]=7" in url:
                        return {"data": [{"radarrId": 7, "subtitles": [{"path": "/movies_external/Enter Nowhere (2011)/sub.en.srt"}]}]}
                    if "/api/episodes/wanted" in url:
                        return {"data": [{"sonarrSeriesId": 8}]}
                    if "seriesid[]=8" in url:
                        return {"data": [{"sonarrEpisodeId": 81, "subtitles": [{"path": "/tv_external/Show/ep.en.srt"}]}]}
                    return {}

                with mock.patch.object(bazarr_archive, "_http_json", side_effect=_mock_wanted_http):
                    rep = bazarr_archive.repair_wanted_source_subtitles_in_bazarr(bazarr_key="bkey", active_disk=ext_disk)

                self.assertEqual(rep["checked"], 2)
                self.assertEqual(rep["repaired"], [bad_movie_srt])
                with open(bad_movie_srt, "r", encoding="utf-8") as fp:
                    self.assertEqual(fp.read(), expected)

                rl_503 = bazarr_archive._detect_rate_limit_failure(
                    [{"job_id": 10, "status": "failed", "progress_message": "Gemini translation error: 503 Server Error: Service Unavailable"}],
                    after_job_id=5,
                )
                self.assertTrue(bool(rl_503))
            finally:
                bazarr_archive.PROJECT_ROOT = orig_root
                podman_manager.MEDIA_DIR = orig_media


if __name__ == "__main__":
    unittest.main()
