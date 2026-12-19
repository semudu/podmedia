# Third-Party Notices & Trademark Disclaimer

## PodMedia License
PodMedia's orchestration code, web interface, setup engine, and documentation in this repository are licensed under the **MIT License** ([LICENSE](LICENSE)).

## Container Compose Definitions (No Binary Redistribution)
PodMedia does **not** bundle, modify, or redistribute third-party media server or automation container binaries. Instead, PodMedia generates and invokes container compose manifests (`services/*/compose.yaml`) so your local **Podman** or **Docker** engine pulls official upstream images directly from their respective maintainers under each upstream project's own open-source or proprietary license:

| Component | Upstream Project / Image | Upstream License | Role in PodMedia |
| :--- | :--- | :--- | :--- |
| **Jellyfin** | `lscr.io/linuxserver/jellyfin` | GPLv2 / upstream Jellyfin terms | Default open-source personal media server |
| **Plex Media Server** | `lscr.io/linuxserver/plex` | Proprietary (Plex Inc.) | Optional media server backend |
| **PlexTraktSync** | `ghcr.io/taxel/plextraktsync` | MIT | Optional two-way Plex/Trakt watch history sync |
| **Jellyseerr** | `fallenbagel/jellyseerr` | MIT | Optional Jellyfin media request portal |
| **Radarr / Sonarr / Prowlarr / Bazarr** | `lscr.io/linuxserver/*` | GPLv3 | Optional library management & subtitle automation |
| **qBittorrent** | `lscr.io/linuxserver/qbittorrent` | GPLv2+ | Optional download client |
| **FlareSolverr** | `ghcr.io/flaresolverr/flaresolverr` | MIT | Optional HTTP challenge solver companion for Prowlarr |
| **Gluetun** | `qmcgaw/gluetun` | MIT | Optional WireGuard/OpenVPN kill-switch sidecar |
| **Aurral** | `ghcr.io/lklynet/aurral` | Upstream repository license | Optional music discovery companion |
| **Slskd** | `ghcr.io/slskd/slskd` | AGPLv3 | Optional Soulseek client |

Users are solely responsible for complying with the license terms of any optional upstream container image they choose to pull and run, as well as applicable copyright and telecommunications laws in their jurisdiction. PodMedia ships with no pre-configured trackers, indexers, copyrighted media, or third-party credentials.

## Trademark Disclaimer
All product names, logos, and brands are property of their respective owners:
- **Plex®** and **Plexamp®** are registered trademarks of Plex, Inc.
- **Jellyfin** is a trademark of the Jellyfin contributors.
- **Docker®** is a registered trademark of Docker Inc.
- **Podman** is a trademark of the Podman / Red Hat container ecosystem.
- **Tailscale®** is a registered trademark of Tailscale Inc.
- **Windows®** is a registered trademark of Microsoft Corporation; **macOS®** is a registered trademark of Apple Inc.; **Linux®** is the registered trademark of Linus Torvalds.

PodMedia is an independent community open-source project and is not affiliated with, sponsored by, or endorsed by any of the above entities.
