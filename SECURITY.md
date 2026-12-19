# Security Policy

## Reporting a Vulnerability
If you discover a security vulnerability in PodMedia, please do **not** open a public issue with exploit details. Instead, open a private Security Advisory on GitHub (`https://github.com/semudu/podmedia/security/advisories/new`).

## Security Model & Best Practices
- **Designed for Trusted Local Networks & Private Overlay VPNs:**
  - PodMedia listens on your local machine (`port 3000`) for home LAN management, System Tray control, and local Smart Home automation.
  - **Do NOT expose PodMedia (`:3000`) or unauthenticated container ports directly to the public internet.** For remote access outside your home, use **Tailscale** or a private WireGuard VPN rather than router port forwarding.
- **Secret Hygiene:**
  - PodMedia automatically replaces template keys (`*_secret_api_key_2026`) with unique cryptographically random API keys (`secrets.token_hex`) on first setup.
  - Runtime credentials (`config.properties`, `services/*/.env`, `services/*/config/`) are excluded by `.gitignore` and never bundled in standalone builds.
- **Host Filtering & DNS Rebinding Protection:**
  - `NetworkWatchdog` automatically synchronizes `AllowedHosts` across Radarr, Sonarr, Prowlarr, and Bazarr (`general.allowed_hosts`) to include only `localhost`, `127.0.0.1`, `.local`, your detected LAN IP, and active Tailscale interfaces.
- **External Storage Safety:**
  - Hybrid disk offload and standby/unmount operations only act upon the specific drive explicitly registered by `.podmedia_disk_id` and `disk_config.json`, never arbitrary system or secondary drives.
- **Supported Versions:** Only the latest v1.x release on `main` receives security updates.
