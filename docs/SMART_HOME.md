# Local REST API (`/api/v1`) & Smart Home Automation

PodMedia runs locally on your LAN/VPN and works seamlessly with both local launcher scripts (`scripts/start_*.bat` / `.sh`) and a clean, zero-token REST API under `/api/v1/*`.

> **Tip (`idle_exit`)**:
> - Keep **`Boşta Tamamen Kapan` (`idle_exit = true`)** if you prefer zero background footprint and launch modes via local `scripts/start_*.bat` / `.sh`.
> - Turn **`idle_exit = false`** if you want heavy containers stopped and external disks asleep (`0 RPM`) while the lightweight ~15 MB tray/API listener stays ready to wake modes remotely over your LAN, VPN (e.g. Tailscale), Apple Shortcuts, Home Assistant, or Homebridge.

---

## Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/status` | Active modes, containers, runtime & disk status |
| `GET` | `/api/v1/modes/{video\|downloads\|music}/status` | Returns `{"mode": "...", "active": true/false, "state": 1\|0}` |
| `POST` / `GET` | `/api/v1/modes/{video\|downloads\|music}/start` | Starts the mode |
| `POST` / `GET` | `/api/v1/modes/{video\|downloads\|music}/stop` | Stops the mode (sleeps disk if no disk-using mode remains) |
| `POST` / `GET` | `/api/v1/disk/sleep` | Safely unmounts & powers down external archive drive (`0 RPM`) |
| `POST` / `GET` | `/api/v1/disk/wake` | Wakes external archive drive |
| `POST` / `GET` | `/api/v1/disk/transfer` | Starts local-to-external archive transfer |
| `POST` / `GET` | `/api/v1/system/stop` | Stops all containers & sleeps external drive |

---

## Quick Examples

### Apple Shortcuts / Siri
Add a single **Get Contents of URL** action pointing to:
`http://<YOUR_PC_IP>:3000/api/v1/modes/video/start`

### Home Assistant (`configuration.yaml`)
```yaml
rest_command:
  podmedia_video_on:
    url: "http://<YOUR_PC_IP>:3000/api/v1/modes/video/start"
    method: POST
  podmedia_video_off:
    url: "http://<YOUR_PC_IP>:3000/api/v1/modes/video/stop"
    method: POST
```

### Homebridge (`homebridge-http-switch`)
```json
{
  "accessory": "HTTP-SWITCH",
  "name": "PodMedia Cinema",
  "switchType": "stateful",
  "onUrl": "http://<YOUR_PC_IP>:3000/api/v1/modes/video/start",
  "offUrl": "http://<YOUR_PC_IP>:3000/api/v1/modes/video/stop",
  "statusUrl": "http://<YOUR_PC_IP>:3000/api/v1/modes/video/status",
  "statusPattern": "\"state\":\\s*1"
}
```
