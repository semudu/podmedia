<p align="center">
  <img src="docs/assets/podmedia-logo.png" width="440" alt="PodMedia — Personal Media Center Orchestrator">
</p>

# <img src="docs/assets/logo-icon.png" width="32" align="absmiddle" alt="PodMedia"> PodMedia

**PodMedia** is an open-source, 100% local-first **Personal Media Center Orchestrator** for **Windows, macOS, and Linux** — powered by **Podman or Docker**, **Python**, and a crisp 2-tab Web UI (**Home** & **Admin**) with Light-first & Cinema Dark themes, a 5-step Web Onboarding Wizard, and full TR/EN localization.

[English](README.md) · [Türkçe](README.tr.md) · [User Guide](docs/USAGE.md) · [AI Agents Guide](AGENTS.md) · [llms.txt](llms.txt) · [Project Site](https://semudu.github.io/podmedia/)

---

## ✨ Key Highlights

- **Podman & Docker Compose Parity**: Auto-detects `podman` (`podman-compose` / `podman compose`) or `docker` (`docker compose` / `docker-compose`) using unified standard Compose Specification `compose.yaml` manifests (`external: true` network, parameterized `PUID`/`PGID`, SELinux-safe `:z` mounts).
- **Pinned Release Versions & 1-Click Rollback**: Every container image ships pinned to a verified release version with zero surprise background auto-updates — update any individual service on demand from **Admin** or roll back to the PodMedia release baseline in one click.
- **Legal-First Personal Media Server Defaults**:
  - Brand-new installs default strictly to a **Personal Media Server** (**Jellyfin** 100% free & open-source default, or optional **Plex** via `PLEX_CLAIM`), with automation modules disabled until explicitly enabled by you.
- **5-Step Zero-Touch Onboarding Wizard**:
  - Walks through **System Preflight** (runtime start button), **Jellyfin / Plex Claim**, **Storage & External Archive Disk selection**, **Optional Modules & Credentials** (Gluetun VPN, Bazarr subtitles, Slskd/ListenBrainz), and **Auto-Detected Browser Timezone (`TZ`) + Tailscale**.
- **Optional Modular Integrations (Dynamic UI)**:
  - Unused modules are never pulled, never run, and stay hidden from the UI:
    - **Media Library Automation** *(optional)*: Radarr, Sonarr, Prowlarr, qBittorrent (plus FlareSolverr companion), auto-wired together with `{tmdb}`/`{tvdb}` naming and direct Connect library refreshes.
    - **Auto Subtitles** *(optional)*: **Bazarr** auto-wired with multi-language profiles (`tr/en`), built-in free zero-login subtitle providers, **`ffsubsync`** audio/reference alignment (framerate drift fix & 120s offset window), Subzero text cleanup (`common`, `remove_tags`, `OCR_fixes`, `remove_HI`), and optional OpenSubtitles.com / SubDL accounts.
    - **VPN Kill-Switch** *(optional)*: **Gluetun** isolates download traffic through `network_mode: "container:media_center_gluetun"` with zero port conflicts.
    - **Request Portal** *(optional — Jellyfin)*: **Jellyseerr** auto-linked to Jellyfin, libraries, Radarr, and Sonarr.
    - **Music & Lossless Library** *(optional)*: **Aurral** + **Slskd** (ListenBrainz sync & scheduled discovery).
- **External Archive Drive Power Management (`0 RPM`)**:
  - **Windows**: Hybrid storage engine identifies only your registered archive disk via `.podmedia_disk_id` / hardware serial, transfers local media cleanly, and spins down ONLY your registered drive when stopped.
  - **macOS / Linux**: Detects mounted external volumes under `/Volumes`, `/media`, `/run/media`, and `/mnt`.
- **Automatic Network & IP Watchdog**:
  - Persists host state in `run/network_state.json`, detects LAN or Tailscale IP switches (e.g. Wi-Fi → Ethernet) at startup and every 120s, and updates player advertise URLs, `*arr AllowedHosts`, Bazarr, and Plex.tv account webhooks automatically.
- **AI-Agent & Smart Home Native**:
  - Headless `setup.py --non-interactive --json` & `--doctor --json`, OpenAPI schema at `GET /api/v1/schema`, [llms.txt](llms.txt), [AGENTS.md](AGENTS.md), and reusable [PodMedia Agent Skill](skills/podmedia/SKILL.md).

---

## 🚀 Quick Start

### Option A — 1-Line Installer (Windows, macOS & Linux)

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/semudu/podmedia/main/scripts/install.ps1 | iex
```

**macOS & Linux (Bash):**
```bash
curl -fsSL https://raw.githubusercontent.com/semudu/podmedia/main/scripts/install.sh | bash
```

Then open **`http://localhost:3000`** to finish the **5-Step Web Setup Wizard**.
*(Windows + Podman users who want LAN/mobile access on their local network can run `scripts\network\fix_plex_access.bat` once as Administrator to configure Windows firewall & `portproxy` rules.)*

### Option B — Manual / Source Install
```bash
git clone https://github.com/semudu/podmedia.git
cd podmedia
python setup.py
```
- **Windows**: `.\scripts\start.bat` *(or build a standalone bundle via `.\scripts\build_windows_installer.ps1`)*
- **macOS / Linux**: `./scripts/start.sh`

### Option C — Headless CLI for AI Agents & Automation
```bash
python setup.py --doctor --json
python setup.py --non-interactive --server jellyfin --modules bazarr --subtitles tr,en --tz Europe/Istanbul --json
```
See [AGENTS.md](AGENTS.md) and [skills/podmedia/SKILL.md](skills/podmedia/SKILL.md) for the full agent playbook.

---

## 🛠️ Stack Overview

| Application | Module | Default Port |
| :--- | :--- | :--- |
| **Jellyfin** *(or **Plex**)* | Personal Media Server | `8096` *(or `32400`)* |
| **Radarr / Sonarr / Prowlarr** *(Optional)* | Movie, TV & Indexer Automation | `7878` / `8989` / `9696` |
| **qBittorrent / FlareSolverr** *(Optional)* | Download Client & HTTP Helper | `8080` / `8191` |
| **Bazarr** *(Optional)* | Automatic Subtitles & `ffsubsync` Sync | `6767` |
| **Gluetun** *(Optional)* | WireGuard / OpenVPN Kill-Switch | `8080` (shared) |
| **Jellyseerr** *(Optional)* | Family Request Portal (Jellyfin) | `5055` |
| **Aurral / Slskd** *(Optional)* | Music Discovery & Client | `3001` / `5030` |

---

## 📖 Privacy, Security, Legal & Documentation
- **User Guide (Daily Use, iOS/Android App Shortcut, Updates & Troubleshooting)**: [English (USAGE.md)](docs/USAGE.md) · [Türkçe (USAGE.tr.md)](docs/USAGE.tr.md)
- **Local-First & Zero Telemetry**: [Privacy Policy (PRIVACY.md)](PRIVACY.md)
- **LAN / Tailscale Security Practices**: [Security Policy (SECURITY.md)](SECURITY.md)
- **Upstream Licenses & Trademark Notice**: [Third-Party Notices (THIRD_PARTY_NOTICES.md)](THIRD_PARTY_NOTICES.md)
- **REST API & Smart Home Integration**: [Smart Home Guide](docs/SMART_HOME.md)
- **AI Agent Instructions**: [AGENTS.md](AGENTS.md) · [llms.txt](llms.txt)
- **Run Automated Tests**: `python -m unittest discover -s tests -v`

> **Disclaimer**: PodMedia orchestrates locally pulled third-party containers solely for your own personal media libraries and authorized sources. It ships with zero pre-configured indexers, trackers, copyrighted content, or analytics. Plex®, Jellyfin, Docker®, Podman, Tailscale®, Windows®, and macOS® are trademarks of their respective owners ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

## 📄 License
[MIT License](LICENSE)
