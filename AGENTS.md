# AGENTS.md — AI Coding & Setup Agent Guide for PodMedia

This file instructs autonomous coding assistants (Antigravity, Claude Code, Codex, Cursor, etc.) how to install, configure, diagnose, and verify **PodMedia** safely without opening a browser or exposing secrets.

## 1. Non-Negotiable Rules for Agents
- **Respect User Secrets:** Never read, print, commit, or transmit user secrets in `config.properties`, `services/*/.env`, `services/*/config/`, `Services/.../Preferences.xml`, or `run/`. Check readiness using `python setup.py --doctor --json` (which redacts all credentials).
- **Legal & Compliance Boundaries:** PodMedia defaults to a personal media server (`--server jellyfin --modules none`). Only enable optional automation modules (`downloads`, `bazarr`, `vpn`, `jellyseerr`, `music`) if the user explicitly asks for them, and never install unauthorized/piracy tracker lists or bypass DRM/CAPTCHA gates.
- **No Unprompted File Churn:** Use `setup.py --non-interactive --json` or `POST /api/onboarding/complete` instead of hand-editing generated compose files or `config.xml`/`config.yaml`.

## 2. Step-by-Step Headless Installation Workflow

### Step A — Clone & Diagnose Environment
```bash
git clone https://github.com/semudu/podmedia.git
cd podmedia
python3 setup.py --doctor --json
```
Check `runtime.installed`, `runtime.machine_running`, `disk.free_gb`, and `windows_portproxy_missing` in the JSON output:
- If `runtime.installed` is `false`: install **Podman** or **Docker** first (e.g. `winget install RedHat.Podman` on Windows, `brew install podman` on macOS, or OS package manager on Linux).
- If `runtime.is_podman` is `true` and `runtime.machine_running` is `false`: run `podman machine start` (Windows/macOS) or `systemctl --user start podman.socket` (Linux).

### Step B — Ask User Only for Missing Preferences & Run Non-Interactive Setup
Gather user choices if not already stated (media server `jellyfin` or `plex`, optional modules, IANA timezone, optional `plex-claim` or VPN credentials), then execute:
```bash
python3 setup.py --non-interactive --json \
  --server jellyfin \
  --jellyfin-user admin \
  --modules bazarr \
  --subtitles tr,en \
  --tz Europe/Istanbul
```
Run `python3 setup.py --non-interactive --help` to list all supported flags (`--plex-claim`, `--external-disk`, `--vpn-provider`, `--vpn-type`, `--wg-key`, `--wg-addr`, `--slskd-user`, `--idle-exit`, `--tailscale`, etc.).

### Step C — Launch & Verify
- **Start daemon:** `.\scripts\start.bat` (Windows) or `./scripts/start.sh` (macOS/Linux)
- **Poll ping:** `curl -sf http://127.0.0.1:3000/api/ping` (returns `0`)
- **Inspect machine schema:** `curl -s http://127.0.0.1:3000/api/v1/schema`
- **Verify status JSON:** `curl -s http://127.0.0.1:3000/api/v1/status`
- **Optionally start primary media server:** `curl -s http://127.0.0.1:3000/api/v1/modes/video/start`
- If on Windows with Podman and `windows_portproxy_missing` is non-empty, remind the user to run `scripts\network\fix_plex_access.bat` once as Administrator for LAN/mobile access.

## 3. Running Tests (Contributors)
```bash
python -m py_compile setup.py app/*.py app/providers/*.py tests/*.py
node --check app/web/v1_extensions.js
python -m unittest discover -s tests -v
```
