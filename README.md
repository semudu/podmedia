# <img src="app/favicon.svg" width="32" align="absmiddle" alt="PodMedia"> PodMedia

**PodMedia** is an open-source, modular, zero-touch **Personal Media Center Orchestrator** built for everyday home PCs + external USB archive drives — powered by **Podman or Docker**, **Python**, and a crisp 2-tab Web UI (**Home** & **Admin**) with Light/Dark themes and TR/EN localization.

Unlike 24/7 Linux NAS stacks, PodMedia is designed for real desktop setups: pick **Jellyfin** *(100% free & open-source default)* or **Plex**, enable only the modules you want, keep your external archive drive completely asleep (`0 RPM` on Windows) when unused, and access or trigger everything remotely over **Tailscale** or the local `/api/v1` REST API.

---

## ✨ Key Highlights

- **Podman & Docker Compose Parity**: Auto-detects `podman` (`podman-compose` / `podman compose`) or `docker` (`docker compose` / `docker-compose`) seamlessly using unified compose manifests.
- **Choose Your Media Server**:
  - **Jellyfin** *(Default — 100% free & open-source, zero-touch setup wizard, automatic Movies/Series/Music libraries, API key provisioning)*
  - **Plex** *(Full support for Plex Watchlist, Plexamp ratings/deletion sync, and PlexTraktSync)*
- **Modular Stack (Dynamic 2-Tab UI)**:
  - Unused modules are never pulled, never run, and stay hidden from the UI:
    - **Downloads Automation** *(optional)*: Radarr, Sonarr, Prowlarr, qBittorrent, FlareSolverr
    - **Auto Subtitles** *(optional)*: **Bazarr** (auto-wired to Radarr & Sonarr, default `tr/en` language profile, and **6 pre-enabled zero-login free providers**: `embeddedsubtitles`, `bsplayer`, `yifysubtitles`, `subf2m`, `subtitlecat`, `subvault`, plus optional OpenSubtitles.com / SubDL in Settings)
    - **VPN Kill-Switch** *(optional)*: **Gluetun** routes `qBittorrent` traffic through `network_mode: "container:media_center_gluetun"` cleanly with zero port conflicts
    - **Request Portal** *(optional — Jellyfin)*: **Jellyseerr** (auto-linked to Jellyfin, libraries, Radarr, and Sonarr)
    - **Music & Lossless FLAC** *(optional)*: **Aurral** + **Slskd** (ListenBrainz sync & scheduled discovery)
- **External Drive Support (OS Notes)**:
  - **Windows**: Full hybrid storage engine — recognizes registered archive drives by `.podmedia_disk_id` / hardware serial, transfers local downloads to external storage with live ETA, mounts safely into Podman WSL2 VM, and puts ONLY the registered drive into `0 RPM` standby when unused.
  - **macOS / Linux**: Runs the full container stack & detects mounted external volumes under `/Volumes`, `/media`, `/run/media`, `/mnt`.
- **Automatic Network Watchdog**:
  - Silently tracks LAN & Tailscale IP changes (e.g., Wi-Fi → Ethernet) and keeps Jellyfin/Plex and `*arr AllowedHosts` synchronized.
- **Local Launchers & Clean REST API (`/api/v1`)**:
  - Control modes via lightweight `scripts/start_*.bat` / `.sh` scripts or `/api/v1/*` ([docs/SMART_HOME.md](docs/SMART_HOME.md)), with flexible `idle_exit` standby vs zero-footprint shutdown.

---

## 🚀 Quick Start (5 Minutes)

### Prerequisites
- **Python 3.9+** ([python.org](https://www.python.org/downloads/))
- **Podman** ([podman.io](https://podman.io)) **or Docker** ([docker.com](https://www.docker.com))

### 1. Clone & Initialize
```bash
git clone https://github.com/semudu/podmedia.git
cd podmedia
python setup.py
```

### 2. Launch PodMedia
- **Windows**: `.\scripts\start.bat` *(or build a clean standalone bundle via `.\scripts\build_windows_installer.ps1`)*
- **macOS / Linux**: `./scripts/start.sh`

### 3. Complete the 3-Step Web Wizard
Open **`http://localhost:3000`** — choose **Jellyfin** or **Plex**, pick your modules, and start streaming with zero manual container wizards.

---

## 🛠️ Stack Overview

| Application | Module | Default Port |
| :--- | :--- | :--- |
| **Jellyfin** *(or **Plex**)* | Media Server & Streaming | `8096` *(or `32400`)* |
| **Radarr / Sonarr / Prowlarr** | Movie, TV & Indexer Automation | `7878` / `8989` / `9696` |
| **qBittorrent / FlareSolverr** | Download Client & Proxy | `8080` / `8191` |
| **Bazarr** *(Optional)* | Automatic Subtitles (Free Providers Pre-Enabled) | `6767` |
| **Gluetun** *(Optional)* | WireGuard / OpenVPN Kill-Switch for qBittorrent | `8080` (shared) |
| **Jellyseerr** *(Optional)* | Family Request Portal (Jellyfin) | `5055` |
| **Aurral / Slskd** *(Optional)* | Music Discovery & FLAC Downloader | `3001` / `5030` |

> **Disclaimer**: PodMedia ships with no pre-configured torrent indexers, trackers, or copyrighted media; users connect only their own legal media libraries and sources.

---

## 📖 Documentation & Testing
- [Smart Home, REST API (`/api/v1`) & Tailscale Guide](docs/SMART_HOME.md)
- Run automated tests locally: `python -m unittest discover -s tests -v`

## 📄 License
[MIT License](LICENSE) — free and open-source for personal home media setups.
