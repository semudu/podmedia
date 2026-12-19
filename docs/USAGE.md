# PodMedia User Guide

[English](USAGE.md) · [Türkçe](USAGE.tr.md) · [Smart Home & REST API](SMART_HOME.md) · [README](../README.md)

A practical day-to-day guide for running **PodMedia**, installing it as a full-screen mobile/desktop web app on iPhone, iPad, Android, or macOS, managing external archive drives, and keeping containers updated safely.

---

## 1. First-Time Launch & Setup

1. Start PodMedia:
   - **Windows:** run `.\scripts\start.bat` (or launch **PodMedia** from the Start Menu / executable).
   - **macOS / Linux:** run `./scripts/start.sh`.
2. Open **`http://localhost:3000`** in your browser and complete the **5-Step Web Setup Wizard**:
   - **Step 1 — System Preflight:** checks Podman or Docker and offers a 1-click start if the engine is stopped.
   - **Step 2 — Media Server:** choose **Jellyfin** *(free, open-source default)* or **Plex** *(optional `PLEX_CLAIM`)*.
   - **Step 3 — Storage & External Disk:** sets your local media directory and optionally registers a USB/external archive drive.
   - **Step 4 — Optional Modules & Accounts:** enable only what you need (Download Automation, Bazarr Subtitles, Gluetun VPN, Jellyseerr, Music/Slskd).
   - **Step 5 — Timezone & Tailscale:** auto-detects your browser timezone (`TZ`), checks Tailscale, and applies configuration cleanly.
3. **Windows + Podman LAN / Mobile Access (One-Time Step):**  
   To open PodMedia (`:3000`), Jellyfin (`:8096`), or Plex (`:32400`) from phones, tablets, or Apple TV / Smart TVs on your home network, right-click `scripts\network\fix_plex_access.bat` and **Run as Administrator** once to configure Windows Firewall and `portproxy` forwarding.

---

## 2. Daily Controls (Home, Admin & System Tray)

PodMedia gives you three coordinated ways to control your media center:

- **Home (`Ana Sayfa`):**
  - Displays adaptive mode cards based on the modules you enabled (**Video & Cinema**, **Download Automation**, **Music Archive**).
  - Shows live container health, quick launch buttons to open your players/tools, top-bar **Start / Stop / Quit** controls, and **Light / Cinema Dark** theme plus **TR / EN** language toggles.
- **Admin (`Yönetim`):**
  - Clean per-service toggle switches and direct port links.
  - Main rows stay clutter-free — a **↑ Update** pill only appears on a service when a verified update is available in the catalog.
  - Expand **Settings** at the bottom of Admin for idle behavior, disk controls, manual update checks, and rollback.
- **System Tray Icon:**
  - Automatically follows your OS light/dark taskbar theme and configured feature set.
  - Offers 1-click mode start/stop, dynamic shortcuts to **Jellyfin** or **Plex Web** (plus **Jellyseerr** when enabled), **External Disk Sleep (`0 RPM`) / Wake**, and clean **Quit** (without leaving orphan tray icons).

---

## 3. Use PodMedia Like a Native Mobile or Desktop App ("Add to Home Screen")

PodMedia includes a pure-black opaque **iOS App Icon** (`180×180` & `512×512`) and **PWA Web Manifest** (`/manifest.webmanifest`), so adding it to your phone or desktop gives you a clean squircle/rounded icon and launches PodMedia full-screen without a browser address bar.

### iPhone / iPad (iOS Safari)
1. Make sure your iPhone/iPad is on the same home Wi-Fi (or connected via **Tailscale**).
2. Open **Safari** and navigate to:
   - On local Wi-Fi: `http://<YOUR_PC_IP>:3000`
   - Over Tailscale (from anywhere): `http://<TAILSCALE_IP>:3000`
3. Tap the **Share** button (`□↑`) at the bottom/top of Safari.
4. Scroll down and tap **Add to Home Screen** (*Ana Ekrana Ekle*).
5. Confirm the name (**PodMedia**) and tap **Add** (*Ekle*).

> **iOS Icon Cache Refresh Tip:** If you previously pinned an older version of PodMedia to your Home Screen, iOS caches the old icon aggressively. Delete the old Home Screen shortcut, reload `http://<YOUR_PC_IP>:3000` once in Safari, and repeat **Share → Add to Home Screen**.

### Instant Mobile Wake Tip (`idle_exit = false`)
If you frequently start movies or spin up services from your iPhone, Apple TV, or Shortcuts:
- Open **Admin → Settings** and **disable** *Close completely when idle* (`Boşta Tamamen Kapan` / `idle_exit = false`).
- All heavy containers remain stopped and your external archive drive stays powered down (`0 RPM`), while PodMedia keeps a lightweight ~15 MB listener ready on port `3000` so you can wake everything from your phone in one tap.
- *(If you prefer zero background process when idle, leave `idle_exit = true` and start PodMedia from your PC when needed.)*

### Android (Chrome / Edge / Brave)
1. Open `http://<YOUR_PC_IP>:3000` (or `http://<TAILSCALE_IP>:3000`) in Chrome.
2. Tap the **`⋮`** menu in the top-right corner and select **Add to Home screen** / **Install app**.

### macOS (Safari 17+)
1. Open `http://localhost:3000` (or `http://<YOUR_PC_IP>:3000`) in Safari.
2. From the top menu bar choose **File → Add to Dock…** and confirm **PodMedia**.

---

## 4. External Archive Drive Power Management (`0 RPM` Sleep & Transfer)

When an external USB archive disk is configured:
- PodMedia writes a `.podmedia_disk_id` signature file and tracks your drive's hardware serial/ID on Windows so **unregistered drives are never touched or unmounted**.
- Clicking **Transfer** (or syncing via Home/Tray) moves finished files cleanly from your fast local staging directory onto the external archive disk.
- When all disk-using modes are stopped (or **Disk Sleep** is triggered from Home, Tray, or `/api/v1/disk/sleep`), PodMedia safely dismounts the drive so it spins down to `0 RPM`, reducing noise, heat, and wear.

---

## 5. Verified Container Updates & 1-Click Rollback

PodMedia **never auto-updates containers silently in the background**, keeping your media stack stable:
- Every service runs on a verified release tag defined in [`versions.json`](../versions.json).
- PodMedia checks the verified catalog periodically in the background (read-only HTTPS fetch of `versions.json`, zero telemetry).
- When a newer tested version is published:
  - A compact **`↑ Update`** badge appears next to that service in **Admin** (plus a top summary action to update available services).
  - Open **Admin → Settings** anytime to view exact pinned tags, manually run **Check Verified Versions**, or **Roll back** any service to its previous known-good version in one click.

---

## 6. Automatic Network Sync & Tailscale Remote Access

- At startup and every 120 seconds, PodMedia's network watchdog checks active LAN and Tailscale IP addresses (`run/network_state.json`).
- Switching between **Wi-Fi and Ethernet** or receiving a new DHCP address automatically updates player connection strings, `*arr` `AllowedHosts`, Bazarr URLs, and Plex webhooks without manual editing.
- With **Tailscale** installed on your server PC and phone, use `http://<TAILSCALE_IP>:3000` from outside your home to turn modes on/off, sleep your drive, or browse Jellyfin/Plex remotely.

---

## 7. Quick Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| Phone or Apple TV cannot reach `:3000` or Plex/Jellyfin on Windows | Confirm your Windows Wi-Fi/Ethernet profile is set to **Private**, then run `scripts\network\fix_plex_access.bat` once as **Administrator**. |
| Containers won't start (`Podman machine not running`) | Run `podman machine start` (Windows/macOS) or start Docker Desktop, or click the preflight **Start** button in PodMedia. |
| Want a redacted diagnostic snapshot | Run `python setup.py --doctor --json` (safe to share; strips all credentials). |
| Need Home Assistant / Siri Shortcuts / Homebridge examples | See the [Smart Home & `/api/v1` REST API Guide](SMART_HOME.md) or `GET http://127.0.0.1:3000/api/v1/schema`. |
