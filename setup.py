import os
import sys
import json
import argparse
import subprocess
import shutil
import configparser
import platform

BANNER = """
==================================================
  🍿 PodMedia Setup & Initialization Engine
==================================================
"""


def check_command(cmd):
    """Checks if a CLI command is available on system PATH."""
    return shutil.which(cmd) is not None


def copy_template_if_missing(src_example, dest_target, description):
    """Utility to copy a template file to target path if target does not exist."""
    if not os.path.exists(dest_target):
        if os.path.exists(src_example):
            os.makedirs(os.path.dirname(dest_target), exist_ok=True)
            shutil.copyfile(src_example, dest_target)
            print(f" [✓] Initialized {description} from template.")
        else:
            print(f" [!] Template missing for {description} ({src_example}).")
    else:
        print(f" [✓] Verified local config for {description}.")


def _generate_launcher_scripts(base_dir, active_engine, server_port, quiet=False):
    """Generates OS-specific launcher/stopper scripts and Windows scheduled tasks."""
    scripts_dir = os.path.join(base_dir, "scripts")
    os.makedirs(scripts_dir, exist_ok=True)
    all_modes = ("video", "downloads", "music")
    system_os = platform.system()

    def _log(msg):
        if not quiet:
            print(msg)

    def _subproc_kwargs():
        kwargs = {}
        if os.name == 'nt':
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        return kwargs

    if system_os == "Windows":
        pythonw_exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(pythonw_exe):
            pythonw_exe = sys.executable
        app_py_path = os.path.join(base_dir, "app", "app.py")

        try:
            tasks = [
                ("PodMedia_Start", f'"{pythonw_exe}" "{app_py_path}"'),
                ("PodMedia_StartVideo", f'"{pythonw_exe}" "{app_py_path}" --start-video'),
                ("PodMedia_StopVideo", f'"{pythonw_exe}" "{app_py_path}" --stop-video'),
                ("PodMedia_StartDownloads", f'"{pythonw_exe}" "{app_py_path}" --start-downloads'),
                ("PodMedia_StopDownloads", f'"{pythonw_exe}" "{app_py_path}" --stop-downloads'),
                ("PodMedia_StartMusic", f'"{pythonw_exe}" "{app_py_path}" --start-music'),
                ("PodMedia_StopMusic", f'"{pythonw_exe}" "{app_py_path}" --stop-music'),
                ("PodMedia_Stop", f'"{pythonw_exe}" "{app_py_path}" --stop'),
            ]
            for tn, tr in tasks:
                subprocess.run(
                    ["schtasks", "/Create", "/TN", tn, "/TR", tr, "/SC", "ONCE", "/ST", "00:00", "/F"],
                    capture_output=True, text=True, **_subproc_kwargs()
                )
            for old_tn in ("PodMedia_StartPlex", "PodMedia_StopPlex"):
                subprocess.run(["schtasks", "/Delete", "/TN", old_tn, "/F"], capture_output=True, text=True, **_subproc_kwargs())
            _log(" [✓] Registered Windows Scheduled Tasks: " + ", ".join(f"'{t[0]}'" for t in tasks))
        except Exception as e:
            _log(f" [!] Note: Scheduled task registration skipped: {e}")

        def write_bat(filename, content):
            p = os.path.join(scripts_dir, filename)
            with open(p, "w", encoding="utf-8") as f:
                f.write(content)
            _log(f" [✓] Created Windows script: 'scripts/{filename}'")

        root_header = (
            "@echo off\n"
            "for %%I in (\"%~dp0..\") do set \"ROOT=%%~fI\"\n"
            "set \"RUN_DIR=%ROOT%\\run\"\n"
            "if not exist \"%RUN_DIR%\" mkdir \"%RUN_DIR%\" >nul 2>&1\n"
        )

        write_bat("start.bat", (
            root_header
            + "if not exist \"%RUN_DIR%\\podmedia.running\" echo {\"status\":\"starting\"} > \"%RUN_DIR%\\podmedia.running\"\n"
            + f"\"%SystemRoot%\\System32\\curl.exe\" -s -o nul -f --connect-timeout 1 http://127.0.0.1:{server_port}/api/ping >nul 2>&1\n"
            + "if not errorlevel 1 (\n"
            + f"    start \"\" http://localhost:{server_port}\n"
            + "    exit /b 0\n"
            + ")\n"
            + f"set \"PYW={pythonw_exe}\"\n"
            + "if not exist \"%PYW%\" set \"PYW=pythonw.exe\"\n"
            + "set \"IS_SVC=0\"\n"
            + "if /I \"%USERNAME%\"==\"SYSTEM\" set \"IS_SVC=1\"\n"
            + "if /I \"%USERNAME%\"==\"%COMPUTERNAME%$\" set \"IS_SVC=1\"\n"
            + "if \"%IS_SVC%\"==\"1\" (\n"
            + "    \"%SystemRoot%\\System32\\schtasks.exe\" /End /TN \"PodMedia_Start\" >nul 2>&1\n"
            + "    \"%SystemRoot%\\System32\\schtasks.exe\" /Run /TN \"PodMedia_Start\" >nul 2>&1\n"
            + "    if not errorlevel 1 exit /b 0\n"
            + ")\n"
            + "start \"\" \"%PYW%\" \"%ROOT%\\app\\app.py\"\n"
            + "exit /b 0\n"
        ))

        task_cap = {"video": "Video", "downloads": "Downloads", "music": "Music"}
        for mode in all_modes:
            cap = task_cap[mode]
            other_modes = [m for m in all_modes if m != mode]
            other_checks = " ".join([f"if not exist \"%RUN_DIR%\\{m}.running\"" for m in other_modes])

            write_bat(f"start_{mode}.bat", (
                root_header
                + "if not exist \"%RUN_DIR%\\podmedia.running\" echo {\"status\":\"starting\"} > \"%RUN_DIR%\\podmedia.running\"\n"
                + f"if not exist \"%RUN_DIR%\\{mode}.running\" echo {{\"status\":\"starting\"}} > \"%RUN_DIR%\\{mode}.running\"\n"
                + f"\"%SystemRoot%\\System32\\curl.exe\" -s -o nul -f --connect-timeout 1 http://127.0.0.1:{server_port}/api/autostart/{mode} >nul 2>&1\n"
                + "if not errorlevel 1 (\n    exit /b 0\n)\n"
                + f"set \"PYW={pythonw_exe}\"\n"
                + "if not exist \"%PYW%\" set \"PYW=pythonw.exe\"\n"
                + "set \"IS_SVC=0\"\n"
                + "if /I \"%USERNAME%\"==\"SYSTEM\" set \"IS_SVC=1\"\n"
                + "if /I \"%USERNAME%\"==\"%COMPUTERNAME%$\" set \"IS_SVC=1\"\n"
                + "if \"%IS_SVC%\"==\"1\" (\n"
                + f"    \"%SystemRoot%\\System32\\schtasks.exe\" /End /TN \"PodMedia_Start{cap}\" >nul 2>&1\n"
                + f"    \"%SystemRoot%\\System32\\schtasks.exe\" /Run /TN \"PodMedia_Start{cap}\" >nul 2>&1\n"
                + "    if not errorlevel 1 exit /b 0\n"
                + ")\n"
                + f"start \"\" \"%PYW%\" \"%ROOT%\\app\\app.py\" --start-{mode}\n"
                + "exit /b 0\n"
            ))

            write_bat(f"stop_{mode}.bat", (
                root_header
                + f"if exist \"%RUN_DIR%\\{mode}.running\" del /f /q \"%RUN_DIR%\\{mode}.running\" >nul 2>&1\n"
                + f"{other_checks} (\n"
                + "    if exist \"%RUN_DIR%\\podmedia.running\" del /f /q \"%RUN_DIR%\\podmedia.running\" >nul 2>&1\n"
                + ")\n"
                + f"\"%SystemRoot%\\System32\\curl.exe\" -s -o nul -f --connect-timeout 2 --max-time 5 http://127.0.0.1:{server_port}/api/autostop/{mode} >nul 2>&1\n"
                + "if not errorlevel 1 (\n    exit /b 0\n)\n"
                + f"set \"PYW={pythonw_exe}\"\n"
                + "if not exist \"%PYW%\" set \"PYW=pythonw.exe\"\n"
                + "set \"IS_SVC=0\"\n"
                + "if /I \"%USERNAME%\"==\"SYSTEM\" set \"IS_SVC=1\"\n"
                + "if /I \"%USERNAME%\"==\"%COMPUTERNAME%$\" set \"IS_SVC=1\"\n"
                + "if \"%IS_SVC%\"==\"1\" (\n"
                + f"    \"%SystemRoot%\\System32\\schtasks.exe\" /End /TN \"PodMedia_Stop{cap}\" >nul 2>&1\n"
                + f"    \"%SystemRoot%\\System32\\schtasks.exe\" /Run /TN \"PodMedia_Stop{cap}\" >nul 2>&1\n"
                + "    if not errorlevel 1 exit /b 0\n"
                + ")\n"
                + f"start \"\" \"%PYW%\" \"%ROOT%\\app\\app.py\" --stop-{mode}\n"
                + "exit /b 0\n"
            ))

        write_bat("status.bat", (
            root_header
            + f"\"%SystemRoot%\\System32\\curl.exe\" -s -o nul -f --connect-timeout 1 http://127.0.0.1:{server_port}/api/ping >nul 2>&1\n"
            + "if errorlevel 1 (\n"
            + "    if exist \"%RUN_DIR%\\podmedia.running\" del /f /q \"%RUN_DIR%\\podmedia.running\" >nul 2>&1\n"
            + "    if exist \"%RUN_DIR%\\video.running\" del /f /q \"%RUN_DIR%\\video.running\" >nul 2>&1\n"
            + "    if exist \"%RUN_DIR%\\downloads.running\" del /f /q \"%RUN_DIR%\\downloads.running\" >nul 2>&1\n"
            + "    if exist \"%RUN_DIR%\\music.running\" del /f /q \"%RUN_DIR%\\music.running\" >nul 2>&1\n"
            + "    echo 1\n    exit /b 1\n)\n"
            + "if \"%~1\"==\"\" (\n    echo 0\n    exit /b 0\n)\n"
            + "if exist \"%RUN_DIR%\\%~1.running\" (\n    echo 0\n    exit /b 0\n) else (\n    echo 1\n    exit /b 1\n)\n"
        ))

        wsl_unmount_block = ""
        if active_engine == "podman":
            wsl_unmount_block = (
                "for %%l in (e f g h d) do (\n"
                "    if exist \"%%l:\\.podmedia_disk_id\" \"%SystemRoot%\\System32\\wsl.exe\" -d podman-machine-default -u root umount -l /mnt/%%l >nul 2>&1\n"
                ")\n"
            )

        write_bat("stop.bat", (
            root_header
            + "title PodMedia - Stopping...\n\n"
            + "if exist \"%RUN_DIR%\\podmedia.running\" del /f /q \"%RUN_DIR%\\podmedia.running\" >nul 2>&1\n"
            + "if exist \"%RUN_DIR%\\video.running\" del /f /q \"%RUN_DIR%\\video.running\" >nul 2>&1\n"
            + "if exist \"%RUN_DIR%\\downloads.running\" del /f /q \"%RUN_DIR%\\downloads.running\" >nul 2>&1\n"
            + "if exist \"%RUN_DIR%\\music.running\" del /f /q \"%RUN_DIR%\\music.running\" >nul 2>&1\n"
            + f"\"%SystemRoot%\\System32\\curl.exe\" -s -o nul -f --connect-timeout 2 --max-time 5 http://127.0.0.1:{server_port}/api/system/quit >nul 2>&1\n"
            + "if not errorlevel 1 (\n    echo [OK] PodMedia shutdown initiated.\n    exit /b 0\n)\n\n"
            + f"for /f \"tokens=*\" %%i in ('{active_engine} ps -q --filter \"name=media_center_\"') do (\n    {active_engine} stop %%i >nul 2>&1\n)\n"
            + wsl_unmount_block
            + "\"%SystemRoot%\\System32\\schtasks.exe\" /Run /TN \"PodMedia_Stop\" >nul 2>&1\n"
            + f"\"{sys.executable}\" -c \"import sys; sys.path.append(r'%ROOT%\\app'); from disk_manager import disk_manager; disk_manager.release_all_external_drives()\" >nul 2>&1\n"
            + f"for /f \"tokens=5\" %%a in ('\"%SystemRoot%\\System32\\netstat.exe\" -aon ^| \"%SystemRoot%\\System32\\findstr.exe\" :{server_port} ^| \"%SystemRoot%\\System32\\findstr.exe\" LISTENING') do (\n    \"%SystemRoot%\\System32\\taskkill.exe\" /F /PID %%a >nul 2>&1\n)\n"
            + "\"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\" -NoProfile -Command \"Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*app\\app.py*' -or $_.CommandLine -like '*app/app.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }\" >nul 2>&1\n"
            + "exit /b 0\n"
        ))
        return "scripts\\start.bat"

    python_exe = sys.executable or "python3"

    def write_sh(filename, content):
        s_path = os.path.join(scripts_dir, filename)
        with open(s_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        try:
            os.chmod(s_path, 0o755)
        except Exception:
            pass
        _log(f" [✓] Created Unix script: 'scripts/{filename}' (chmod +x)")
        return s_path

    sh_header = (
        "#!/usr/bin/env bash\n"
        "ROOT_DIR=\"$(cd \"$(dirname \"${BASH_SOURCE[0]}\")/..\" && pwd)\"\n"
        "RUN_DIR=\"$ROOT_DIR/run\"\n"
        "mkdir -p \"$RUN_DIR\"\n"
    )

    write_sh("start.sh", (
        sh_header
        + "[ ! -f \"$RUN_DIR/podmedia.running\" ] && echo '{\"status\":\"starting\"}' > \"$RUN_DIR/podmedia.running\"\n"
        + f"if curl -s -o /dev/null -f --connect-timeout 1 http://127.0.0.1:{server_port}/api/ping >/dev/null 2>&1; then\n    exit 0\nfi\n"
        + f"nohup \"{python_exe}\" \"$ROOT_DIR/app/app.py\" >/dev/null 2>&1 &\n"
        + "exit 0\n"
    ))

    for mode in all_modes:
        other_modes = [m for m in all_modes if m != mode]
        other_cond = " && ".join([f"[ ! -f \"$RUN_DIR/{m}.running\" ]" for m in other_modes])

        write_sh(f"start_{mode}.sh", (
            sh_header
            + "[ ! -f \"$RUN_DIR/podmedia.running\" ] && echo '{\"status\":\"starting\"}' > \"$RUN_DIR/podmedia.running\"\n"
            + f"[ ! -f \"$RUN_DIR/{mode}.running\" ] && echo '{{\"status\":\"starting\"}}' > \"$RUN_DIR/{mode}.running\"\n"
            + f"if curl -s -o /dev/null -f --connect-timeout 1 http://127.0.0.1:{server_port}/api/autostart/{mode} >/dev/null 2>&1; then\n    exit 0\nfi\n"
            + f"nohup \"{python_exe}\" \"$ROOT_DIR/app/app.py\" --start-{mode} >/dev/null 2>&1 &\n"
            + "exit 0\n"
        ))

        write_sh(f"stop_{mode}.sh", (
            sh_header
            + f"rm -f \"$RUN_DIR/{mode}.running\"\n"
            + f"if {other_cond}; then\n    rm -f \"$RUN_DIR/podmedia.running\"\nfi\n"
            + f"if curl -s -o /dev/null -f --connect-timeout 2 --max-time 5 http://127.0.0.1:{server_port}/api/autostop/{mode} >/dev/null 2>&1; then\n    exit 0\nfi\n"
            + f"nohup \"{python_exe}\" \"$ROOT_DIR/app/app.py\" --stop-{mode} >/dev/null 2>&1 &\n"
            + "exit 0\n"
        ))

    write_sh("status.sh", (
        sh_header
        + f"if ! curl -s -o /dev/null -f --connect-timeout 1 http://127.0.0.1:{server_port}/api/ping >/dev/null 2>&1; then\n"
        + "    rm -f \"$RUN_DIR/podmedia.running\" \"$RUN_DIR/video.running\" \"$RUN_DIR/downloads.running\" \"$RUN_DIR/music.running\"\n"
        + "    echo 1\n    exit 1\nfi\n"
        + "if [ -z \"$1\" ]; then\n    echo 0\n    exit 0\nfi\n"
        + "if [ -f \"$RUN_DIR/$1.running\" ]; then\n    echo 0\n    exit 0\nelse\n    echo 1\n    exit 1\nfi\n"
    ))

    write_sh("stop.sh", (
        sh_header
        + "# PodMedia Stop Script\n"
        + "rm -f \"$RUN_DIR/podmedia.running\" \"$RUN_DIR/video.running\" \"$RUN_DIR/downloads.running\" \"$RUN_DIR/music.running\"\n\n"
        + f"if curl -s -o /dev/null -f --connect-timeout 2 --max-time 5 http://127.0.0.1:{server_port}/api/system/quit >/dev/null 2>&1; then\n"
        + "    echo \"[OK] PodMedia shutdown initiated.\"\n    exit 0\nfi\n\n"
        + f"{active_engine} ps -q --filter \"name=media_center_\" | while read -r c; do\n    [ -n \"$c\" ] && {active_engine} stop \"$c\" >/dev/null 2>&1\ndone\n"
        + f"\"{python_exe}\" -c \"import sys; sys.path.append('$ROOT_DIR/app'); from disk_manager import disk_manager; disk_manager.release_all_external_drives()\" >/dev/null 2>&1 || true\n"
        + "pkill -f \"app/app.py\" >/dev/null 2>&1 || true\n"
        + "exit 0\n"
    ))
    return "./scripts/start.sh"


def _build_cli_parser():
    parser = argparse.ArgumentParser(description="PodMedia Setup, Headless Onboarding & Diagnostics CLI")
    parser.add_argument("--doctor", action="store_true", help="Inspect OS, container engine, ports, disk, and network status without modifying files")
    parser.add_argument("--non-interactive", action="store_true", help="Configure workspace and onboarding non-interactively (ideal for automation & AI agents)")
    parser.add_argument("--json", action="store_true", help="Emit clean machine-readable JSON output")
    parser.add_argument("--server", choices=["jellyfin", "plex"], default="jellyfin", help="Media server backend (default: jellyfin)")
    parser.add_argument("--jellyfin-user", default="admin", help="Jellyfin admin username (when --server jellyfin)")
    parser.add_argument("--jellyfin-pass", default="podmedia", help="Jellyfin admin password (when --server jellyfin)")
    parser.add_argument("--plex-claim", default="", help="Optional Plex claim-xxxx token for automated initial claim")
    parser.add_argument("--modules", default="none", help="Comma-separated optional modules: downloads,bazarr,vpn,jellyseerr,music or 'none'")
    parser.add_argument("--subtitles", default="tr,en", help="Comma-separated ISO subtitle language codes for Bazarr (default: tr,en)")
    parser.add_argument("--bazarr-translator", choices=["off", "google_translate", "gemini", "openai_compatible"], default="off", help="Optional automatic fallback subtitle translator in Bazarr")
    parser.add_argument("--bazarr-source-lang", default="en", help="Source subtitle ISO language code for fallback translation (default: en)")
    parser.add_argument("--bazarr-gemini-key", default="", help="Optional Google AI Studio Gemini API key for Bazarr fallback translation")
    parser.add_argument("--bazarr-gemini-model", default="gemini-flash-lite-latest", help="Gemini model for Bazarr fallback translation (default: gemini-flash-lite-latest)")
    parser.add_argument("--tz", default="UTC", help="IANA timezone string, e.g. Europe/Istanbul")
    parser.add_argument("--media-dir", default="./media", help="Local media directory path")
    parser.add_argument("--downloads-dir", default="./downloads", help="Staging downloads directory path")
    parser.add_argument("--external-disk", default="", help="Optional external archive drive letter (Windows) or mount path (macOS/Linux)")
    parser.add_argument("--disk-policy", choices=["media_only", "always", "manual"], default="media_only", help="External drive wake policy")
    parser.add_argument("--vpn-provider", default="", help="Optional Gluetun VPN provider (e.g. mullvad, protonvpn)")
    parser.add_argument("--vpn-type", default="", help="VPN protocol: wireguard or openvpn")
    parser.add_argument("--wg-key", default="", help="WireGuard private key (when --vpn-type wireguard)")
    parser.add_argument("--wg-addr", default="", help="WireGuard interface CIDR address")
    parser.add_argument("--vpn-countries", default="", help="Optional VPN server country filter")
    parser.add_argument("--openvpn-user", default="", help="OpenVPN username")
    parser.add_argument("--openvpn-pass", default="", help="OpenVPN password")
    parser.add_argument("--slskd-user", default="", help="Optional Soulseek (Slskd) username")
    parser.add_argument("--slskd-pass", default="", help="Optional Soulseek (Slskd) password")
    parser.add_argument("--listenbrainz-token", default="", help="Optional ListenBrainz token")
    parser.add_argument("--idle-exit", action="store_true", help="Exit PodMedia completely when all modes stop")
    parser.add_argument("--runtime", choices=["auto", "podman", "docker"], default="auto", help="Preferred container engine")
    parser.add_argument("--tailscale", action="store_true", help="Enable Tailscale LAN/overlay sync")
    return parser


def run_setup(args=None):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    app_dir = os.path.join(base_dir, "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import bootstrapper

    if args and args.doctor:
        rep = bootstrapper.run_doctor()
        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            print(json.dumps(rep, indent=2))
        return

    if args and args.non_interactive:
        mods = {m.strip().lower() for m in str(args.modules or "").split(",") if m.strip() and m.strip().lower() != "none"}
        enable_downloads = ("downloads" in mods) or bool(mods & {"bazarr", "vpn", "jellyseerr"})
        payload = {
            "media_server": args.server,
            "enable_downloads": enable_downloads,
            "enable_music": "music" in mods,
            "enable_bazarr": "bazarr" in mods,
            "enable_vpn": "vpn" in mods,
            "enable_jellyseerr": "jellyseerr" in mods and args.server == "jellyfin",
            "subtitle_languages": args.subtitles,
            "bazarr_translator_mode": args.bazarr_translator,
            "bazarr_translator_source_lang": args.bazarr_source_lang,
            "bazarr_gemini_api_key": args.bazarr_gemini_key,
            "bazarr_gemini_model": args.bazarr_gemini_model,
            "timezone": args.tz,
            "media_dir": args.media_dir,
            "downloads_dir": args.downloads_dir,
            "external_disk_letter": args.external_disk,
            "disk_wake_policy": args.disk_policy,
            "jellyfin_username": args.jellyfin_user,
            "jellyfin_password": args.jellyfin_pass,
            "plex_claim": args.plex_claim,
            "vpn_provider": args.vpn_provider,
            "vpn_type": args.vpn_type,
            "wg_private_key": args.wg_key,
            "wg_addresses": args.wg_addr,
            "vpn_countries": args.vpn_countries,
            "openvpn_user": args.openvpn_user,
            "openvpn_password": args.openvpn_pass,
            "slskd_username": args.slskd_user,
            "slskd_password": args.slskd_pass,
            "listenbrainz_token": args.listenbrainz_token,
            "idle_exit": bool(args.idle_exit),
            "runtime": args.runtime,
            "tailscale_enabled": bool(args.tailscale),
        }
        import contextlib
        import io
        if args.json:
            with contextlib.redirect_stdout(io.StringIO()):
                res = bootstrapper.apply_onboarding_config(payload)
        else:
            res = bootstrapper.apply_onboarding_config(payload)
        active_engine = "podman" if check_command("podman") else ("docker" if check_command("docker") else "podman")
        cfg = configparser.ConfigParser()
        cfg.read(os.path.join(base_dir, "config.properties"), encoding="utf-8")
        server_port = cfg.getint("server", "port", fallback=3000)
        launcher = _generate_launcher_scripts(base_dir, active_engine, server_port, quiet=args.json)
        out = {
            "status": "ok",
            "url": f"http://localhost:{server_port}",
            "launcher": launcher,
            "features": res.get("features"),
            "next_steps": [
                f"Launch PodMedia: {launcher}",
                f"Start primary mode via API: curl -s http://127.0.0.1:{server_port}/api/v1/modes/video/start",
            ],
        }
        if args.json:
            print(json.dumps(out, indent=2))
        else:
            print("[OK] PodMedia configured non-interactively:", json.dumps(out, indent=2))
        return

    print(BANNER)
    scripts_dir = os.path.join(base_dir, "scripts")
    run_dir = os.path.join(base_dir, "run")

    # 1. Dependency Checks & Installation (Podman OR Docker)
    print("[1/5] Checking Dependencies...")
    has_podman = check_command("podman")
    has_docker = check_command("docker")
    if not has_podman and not has_docker:
        print(" [X] ERROR: Neither 'podman' nor 'docker' CLI is installed or in PATH.")
        print("     Please install Podman (https://podman.io) or Docker (https://docker.com).")
        sys.exit(1)
    active_engine = "podman" if has_podman else "docker"
    print(f" [✓] Container runtime detected: {active_engine.upper()} (podman={has_podman}, docker={has_docker})")

    req_file = os.path.join(base_dir, "requirements.txt")
    if os.path.exists(req_file):
        try:
            print(" [i] Installing/Verifying Python requirements (pystray, Pillow, watchdog)...")
            subprocess.run([sys.executable, "-m", "pip", "install", "-r", req_file], check=True, capture_output=True)
            if active_engine == "podman" and not check_command("podman-compose"):
                subprocess.run([sys.executable, "-m", "pip", "install", "podman-compose>=1.0.6"], check=True, capture_output=True)
            print(" [✓] Python dependencies verified.")
        except Exception as e:
            print(" [!] Note: pip install completed with notice:", e)

    # 2. Config & Environment Initialization
    print("\n[2/5] Initializing Personalized Service Configurations...")

    config_file = os.path.join(base_dir, "config.properties")
    example_config = os.path.join(base_dir, "config.properties.example")
    copy_template_if_missing(example_config, config_file, "Root Server Properties (config.properties)")

    cfg = configparser.ConfigParser()
    cfg.read(config_file)
    server_port = cfg.getint("server", "port", fallback=3000)
    raw_media_dir = cfg.get("paths", "media_dir", fallback="./media")
    raw_downloads_dir = cfg.get("paths", "downloads_dir", fallback="./downloads")

    media_dir = os.path.abspath(os.path.join(base_dir, raw_media_dir)) if not os.path.isabs(raw_media_dir) else raw_media_dir
    downloads_dir = os.path.abspath(os.path.join(base_dir, raw_downloads_dir)) if not os.path.isabs(raw_downloads_dir) else raw_downloads_dir

    copy_template_if_missing(
        os.path.join(base_dir, "services", "plex", ".env.example"),
        os.path.join(base_dir, "services", "plex", ".env"),
        "Plex Local Environment (services/plex/.env)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "jellyfin", ".env.example"),
        os.path.join(base_dir, "services", "jellyfin", ".env"),
        "Jellyfin Local Environment (services/jellyfin/.env)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "vpn", ".env.example"),
        os.path.join(base_dir, "services", "tools", "vpn", ".env"),
        "Gluetun VPN Environment (services/tools/vpn/.env)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "slskd", "slskd.yml.example"),
        os.path.join(base_dir, "services", "tools", "slskd", "config", "slskd.yml"),
        "Slskd Downloader (services/tools/slskd/config/slskd.yml)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "qbittorrent", "qBittorrent.conf.example"),
        os.path.join(base_dir, "services", "tools", "qbittorrent", "config", "qBittorrent", "qBittorrent.conf"),
        "qBittorrent Client (services/tools/qbittorrent/config/qBittorrent/qBittorrent.conf)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "sonarr", "config.xml.example"),
        os.path.join(base_dir, "services", "tools", "sonarr", "config", "config.xml"),
        "Sonarr Series Management (services/tools/sonarr/config/config.xml)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "radarr", "config.xml.example"),
        os.path.join(base_dir, "services", "tools", "radarr", "config", "config.xml"),
        "Radarr Movies Management (services/tools/radarr/config/config.xml)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "prowlarr", "config.xml.example"),
        os.path.join(base_dir, "services", "tools", "prowlarr", "config", "config.xml"),
        "Prowlarr Indexers Management (services/tools/prowlarr/config/config.xml)"
    )
    copy_template_if_missing(
        os.path.join(base_dir, "services", "tools", "plextraktsync", "config.yml.example"),
        os.path.join(base_dir, "services", "tools", "plextraktsync", "config", "config.yml"),
        "PlexTraktSync (services/tools/plextraktsync/config/config.yml)"
    )

    # 3. Dynamic Directory Creation Based on config.properties
    print("\n[3/5] Creating Dynamic Directory & Pipeline Structure...")
    print(f" [i] Active Media Directory    : {media_dir}")
    print(f" [i] Active Downloads Directory: {downloads_dir}")

    directories = [
        scripts_dir,
        run_dir,
        os.path.join(downloads_dir, "music", "incomplete"),
        os.path.join(downloads_dir, "music", "complete"),
        os.path.join(downloads_dir, "series"),
        os.path.join(downloads_dir, "movies"),
        os.path.join(media_dir, "movies"),
        os.path.join(media_dir, "series"),
        os.path.join(media_dir, "music"),
        os.path.join(base_dir, "services", "jellyfin", "config"),
        os.path.join(base_dir, "services", "tools", "bazarr", "config"),
        os.path.join(base_dir, "services", "tools", "jellyseerr", "config"),
        os.path.join(base_dir, "services", "tools", "vpn", "config"),
        os.path.join(base_dir, "services", "tools", "slskd", "config"),
        os.path.join(base_dir, "services", "tools", "qbittorrent", "config", "qBittorrent"),
        os.path.join(base_dir, "services", "tools", "sonarr", "config"),
        os.path.join(base_dir, "services", "tools", "radarr", "config"),
        os.path.join(base_dir, "services", "tools", "prowlarr", "config"),
        os.path.join(base_dir, "services", "tools", "aurral", "config"),
        os.path.join(base_dir, "services", "tools", "plextraktsync", "config"),
    ]

    for d in directories:
        os.makedirs(d, exist_ok=True)
        print(f" [✓] Verified directory: {d}")

    # Clean up legacy root-level generated scripts & state files from older layouts
    legacy_root_files = [
        "start.bat", "stop.bat", "status.bat",
        "start_plex.bat", "stop_plex.bat",
        "start_video.bat", "stop_video.bat",
        "start_downloads.bat", "stop_downloads.bat",
        "start_music.bat", "stop_music.bat",
        "start.sh", "stop.sh", "status.sh",
        "start_plex.sh", "stop_plex.sh",
        "start_video.sh", "stop_video.sh",
        "start_downloads.sh", "stop_downloads.sh",
        "start_music.sh", "stop_music.sh",
        "podmedia.running", "plex.running", "video.running", "downloads.running", "music.running",
    ]
    for lf in legacy_root_files:
        lp = os.path.join(base_dir, lf)
        if os.path.exists(lp):
            try:
                os.remove(lp)
                print(f" [i] Cleaned legacy root file: {lf}")
            except Exception:
                pass

    def subproc_kwargs():
        kwargs = {}
        if os.name == 'nt':
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        return kwargs

    # Auto-replace placeholder API keys & YOUR_LAN_IP on fresh installs
    try:
        sys.path.insert(0, os.path.join(base_dir, "app"))
        import bootstrapper
        import network_watchdog
        gen = bootstrapper.ensure_random_api_keys()
        if gen:
            print(f" [✓] Generated unique random API keys for: {', '.join(gen)}")
        lan_ip = network_watchdog.detect_lan_ip()
        if lan_ip and lan_ip != "127.0.0.1":
            for env_p in (
                os.path.join(base_dir, "services", "plex", ".env"),
                os.path.join(base_dir, "services", "jellyfin", ".env"),
            ):
                if os.path.exists(env_p):
                    with open(env_p, "r", encoding="utf-8") as ef:
                        et = ef.read()
                    if "YOUR_LAN_IP" in et:
                        with open(env_p, "w", encoding="utf-8") as ef:
                            ef.write(et.replace("YOUR_LAN_IP", lan_ip))
                        print(f" [✓] Auto-detected LAN IP ({lan_ip}) in {os.path.relpath(env_p, base_dir)}")
        sync_res = network_watchdog.sync_network_configuration()
        if sync_res.get("changes"):
            print(f" [✓] Synchronized network configuration: {', '.join(sync_res['changes'])}")
    except Exception:
        pass

    # 4. Container Runtime Health / VM Check
    print("\n[4/5] Checking Container Runtime Health...")
    system_os = platform.system()
    res = subprocess.run([active_engine, "info"], capture_output=True, text=True, **subproc_kwargs())
    if res.returncode != 0:
        if active_engine == "podman":
            if system_os == "Linux":
                print(" [!] Podman is not ready. Attempting to start user podman.socket...")
                subprocess.run(["systemctl", "--user", "start", "podman.socket"], capture_output=True, text=True)
            else:
                print(" [!] Podman machine is offline. Attempting start...")
                subprocess.run(["podman", "machine", "start"], **subproc_kwargs())
        else:
            print(" [!] Docker daemon is offline. Please start Docker Desktop or Docker Engine.")
    else:
        print(f" [✓] {active_engine.capitalize()} is active and running.")

    # 5. OS-Specific Launcher & Stopper Script Generation (under scripts/, state under run/)
    print("\n[5/5] Generating OS-Specific Launcher & Stopper Scripts (scripts/ & run/)...")
    _generate_launcher_scripts(base_dir, active_engine, server_port, quiet=False)
    if system_os == "Windows":
        launch_msg = (
            "Run 'scripts\\start.bat' to launch PodMedia.\n"
            " Run 'scripts\\start_video.bat' / 'scripts\\stop_video.bat' to control Video mode.\n"
            " Run 'scripts\\start_downloads.bat' / 'scripts\\stop_downloads.bat' to control Downloads mode.\n"
            " Run 'scripts\\start_music.bat' / 'scripts\\stop_music.bat' to control Music mode.\n"
            " Run 'scripts\\stop.bat' to stop PodMedia & sleep external drives."
        )
    else:
        launch_msg = (
            "Run './scripts/start.sh' to launch PodMedia.\n"
            " Run './scripts/start_video.sh' / './scripts/stop_video.sh' to control Video mode.\n"
            " Run './scripts/start_downloads.sh' / './scripts/stop_downloads.sh' to control Downloads mode.\n"
            " Run './scripts/start_music.sh' / './scripts/stop_music.sh' to control Music mode.\n"
            " Run './scripts/stop.sh' to stop PodMedia & release external drives."
        )

    print("\n==================================================")
    print(" 🎉 PodMedia Setup Completed Successfully!")
    print(f" {launch_msg}")
    print("==================================================")


if __name__ == "__main__":
    cli_args = _build_cli_parser().parse_args()
    run_setup(cli_args)
