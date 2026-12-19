---
name: podmedia
description: Install, diagnose, and control PodMedia (local-first personal media server orchestrator for Windows, macOS, and Linux via Podman or Docker) headlessly via CLI flags and /api/v1 REST endpoints.
---

# PodMedia Agent Skill

Use this skill when the user asks you to install **PodMedia**, diagnose its runtime/ports/disk status, switch between Jellyfin and Plex, start/stop media modes, or spin down a registered external archive drive.

## Safety & Privacy Rules
1. Never print or exfiltrate `config.properties`, `Preferences.xml`, `.env`, or `services/*/config/` tokens/passwords.
2. Always use `python setup.py --doctor --json` and `GET /api/v1/status` to inspect system state safely without reading secrets.
3. Keep `enable_downloads=false` unless the user explicitly asks to enable optional automation modules; never pre-populate unauthorized tracker or copyrighted media sources.

## Installation Workflow
1. Run `python3 setup.py --doctor --json` in the cloned repository to inspect OS, container engine (`podman` / `docker`), free space, and ports.
2. If container runtime is missing or stopped, install/start Podman (`podman machine start` on Windows/macOS; `systemctl --user start podman.socket` on Linux) or Docker.
3. Ask the user concisely only for unstated choices: media server (`jellyfin` recommended free default vs `plex`), optional modules (`downloads`, `bazarr`, `vpn`, `jellyseerr`, `music`), optional external disk, and timezone (`TZ`).
4. Run headless provisioning:
   ```bash
   python3 setup.py --non-interactive --json --server <jellyfin|plex> --modules <none|comma-list> --tz <IANA-TZ>
   ```
5. Launch PodMedia (`scripts/start.bat` on Windows or `./scripts/start.sh` on macOS/Linux) and confirm `GET http://127.0.0.1:3000/api/v1/status` returns `"status": "ok"`.

## Day-to-Day Control API (`/api/v1`)
- Discover schema: `GET http://127.0.0.1:3000/api/v1/schema`
- Status: `GET http://127.0.0.1:3000/api/v1/status`
- Start/stop a mode (`video` | `downloads` | `music`): `POST http://127.0.0.1:3000/api/v1/modes/<mode>/<start|stop>`
- Sleep/wake registered external archive disk: `POST http://127.0.0.1:3000/api/v1/disk/<sleep|wake>`
- Clean shutdown: `POST http://127.0.0.1:3000/api/v1/system/stop`
