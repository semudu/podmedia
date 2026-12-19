# Privacy Policy (Local-First Guarantee)

**PodMedia** is 100% local-first software that runs exclusively on your own hardware.

## Zero Data Collection
- **No Telemetry or Analytics:** PodMedia collects, transmits, and sells **no** usage metrics, crash reports, IP addresses, media titles, or device identifiers to the authors or any third party.
- **No Cloud Accounts:** PodMedia has no central server or cloud account. All configuration (`config.properties`, `disk_config.json`, `run/`, and `services/*/config/`) stays on your local drive.
- **Documentation Site (`docs/index.html`):** Uses zero cookies, zero third-party trackers, and zero analytics scripts.

## Local Integrations You Explicitly Enable
When you configure optional third-party services or containers inside PodMedia, outbound requests are made directly from your machine to the endpoints you configure:
- **Media & Subtitle Services:** Container registries (e.g., `lscr.io`, `ghcr.io`) when pulling images; optional Plex.tv, Trakt.tv, ListenBrainz, OpenSubtitles.com, SubDL, or TMDB/TVDB APIs only when enabled or authenticated by you.
- **Verified Version Catalog Check:** PodMedia periodically reads the static public `versions.json` catalog from its GitHub repository (`raw.githubusercontent.com/semudu/podmedia/main/versions.json`) to notify you when a CI-verified container update is available. This request sends zero user/device identifiers, caches for 6 hours, works completely offline without errors, and never pulls or restarts containers without your explicit click.
- **External Drives:** Drive serial numbers and volume labels are stored solely locally in `disk_config.json` and `.podmedia_disk_id` so PodMedia can identify your registered archive disk reliably across USB reconnects.

## GDPR / KVKK Alignment
Because PodMedia neither collects nor processes personal data externally as a data controller, you retain full physical ownership and control over all local configuration files and logs at all times. Deleting the PodMedia directory (and your `.podmedia_disk_id` marker file) permanently removes all local state.
