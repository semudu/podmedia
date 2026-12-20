import os
import re
import json
import time
import socket
import shutil
import threading
import subprocess
import urllib.request
import urllib.parse
import urllib.error

import features

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NETWORK_STATE_FILE = os.path.join(PROJECT_ROOT, "run", "network_state.json")

_ts_cache_lock = threading.Lock()
_ts_cache = {"ts": 0.0, "data": None}


def clear_network_cache():
    """Clears the cached Tailscale status so the next check queries the CLI live."""
    with _ts_cache_lock:
        _ts_cache["ts"] = 0.0
        _ts_cache["data"] = None


def _subproc_kwargs():
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def detect_lan_ip():
    """Returns the active outbound LAN IPv4 address of the host."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_tailscale_status(force=False):
    """Detects whether Tailscale CLI is installed, logged in, and extracts Tailscale IPv4 + MagicDNS name (30s cache)."""
    now = time.time()
    if not force:
        with _ts_cache_lock:
            if _ts_cache["data"] is not None and (now - _ts_cache["ts"]) < 30.0:
                return dict(_ts_cache["data"])

    info = {
        "installed": False,
        "connected": False,
        "ip": "",
        "dns_name": "",
        "backend_state": "",
    }
    ts_bin = shutil.which("tailscale")
    if not ts_bin and os.name == "nt":
        for cand in (
            r"C:\Program Files\Tailscale\tailscale.exe",
            r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        ):
            if os.path.exists(cand):
                ts_bin = cand
                break
    if not ts_bin:
        with _ts_cache_lock:
            _ts_cache["ts"] = time.time()
            _ts_cache["data"] = dict(info)
        return info

    info["installed"] = True
    try:
        res = subprocess.run([ts_bin, "status", "--json"], capture_output=True, text=True, timeout=4, **_subproc_kwargs())
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            info["backend_state"] = data.get("BackendState", "")
            self_node = data.get("Self") or {}
            ips = self_node.get("TailscaleIPs") or []
            for ip in ips:
                if "." in str(ip) and not str(ip).startswith("127."):
                    info["ip"] = str(ip)
                    break
            dns = str(self_node.get("DNSName") or "").rstrip(".")
            info["dns_name"] = dns
            info["connected"] = (info["backend_state"] == "Running" and bool(info["ip"]))
    except Exception:
        pass
    with _ts_cache_lock:
        _ts_cache["ts"] = time.time()
        _ts_cache["data"] = dict(info)
    return info


def get_network_summary(force=False):
    """Returns combined LAN IP, Tailscale status, and whether advertised IPs match current host IPs."""
    lan_ip = detect_lan_ip()
    ts = get_tailscale_status(force=True) if force else get_tailscale_status()
    feats = features.get_features()
    port = 3000
    try:
        import podman_manager
        port = podman_manager.PORT
    except Exception:
        pass

    # Check if Plex/Jellyfin advertised IP already includes current LAN IP
    ip_synced = True
    current_adv = ""
    try:
        import settings_manager
        if feats["media_server"] == "plex":
            env = settings_manager._read_env_file(settings_manager.PLEX_ENV_PATH)
            current_adv = env.get("PLEX_ADVERTISE_IP", "")
        else:
            jf_env = os.path.join(PROJECT_ROOT, "services", "jellyfin", ".env")
            env = settings_manager._read_env_file(jf_env)
            current_adv = env.get("JELLYFIN_PublishedServerUrl", "")
        if lan_ip != "127.0.0.1" and current_adv and lan_ip not in current_adv:
            ip_synced = False
    except Exception:
        pass

    return {
        "lan_ip": lan_ip,
        "lan_url": f"http://{lan_ip}:{port}",
        "tailscale": ts,
        "tailscale_url": f"http://{ts['dns_name'] or ts['ip']}:{port}" if ts["connected"] else "",
        "tailscale_enabled": feats.get("tailscale_enabled", False),
        "ip_synced": ip_synced,
        "advertised_url": current_adv,
    }


def _load_network_state():
    """Loads persisted last-known host LAN/Tailscale IP state from run/network_state.json."""
    if not os.path.exists(NETWORK_STATE_FILE):
        return {}
    try:
        with open(NETWORK_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_network_state(lan_ip, ts_ip=""):
    """Persists the current host LAN and Tailscale IPs so restarts detect offline IP changes."""
    try:
        os.makedirs(os.path.dirname(NETWORK_STATE_FILE), exist_ok=True)
        payload = {
            "last_lan_ip": str(lan_ip or ""),
            "last_ts_ip": str(ts_ip or ""),
            "updated_at": int(time.time()),
        }
        with open(NETWORK_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
    except Exception:
        pass


def _is_tcp_port_open(host, port, timeout=0.5):
    """Returns True if a TCP service is actively accepting connections on host:port."""
    try:
        with socket.create_connection((str(host), int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def _is_same_private_subnet(ip_a, ip_b):
    """Returns True if both addresses are RFC1918 IPv4 in the same /24 subnet."""
    def _parse_private(ip_s):
        parts = str(ip_s or "").strip().split(".")
        if len(parts) != 4:
            return None
        try:
            octets = [int(p) for p in parts]
        except ValueError:
            return None
        if any(o < 0 or o > 255 for o in octets):
            return None
        a, b = octets[0], octets[1]
        is_priv = (a == 10) or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31)
        return octets[:3] if is_priv else None

    sub_a = _parse_private(ip_a)
    sub_b = _parse_private(ip_b)
    return bool(sub_a and sub_b and sub_a == sub_b)


def _rewrite_url_host(url, new_host):
    parsed = urllib.parse.urlsplit(url)
    auth = parsed.username or ""
    if parsed.password is not None:
        auth += f":{parsed.password}"
    userinfo = f"{auth}@" if auth else ""
    port_part = f":{parsed.port}" if parsed.port is not None else ""
    new_netloc = f"{userinfo}{new_host}{port_part}"
    return urllib.parse.urlunsplit((parsed.scheme, new_netloc, parsed.path, parsed.query, parsed.fragment))


def sync_plex_account_webhooks_ip(new_lan_ip, old_lan_ip=None):
    """Updates Plex.tv account webhooks that point to this machine's stale LAN IP."""
    if not new_lan_ip or new_lan_ip == "127.0.0.1":
        return {"updated": [], "skipped": True}

    try:
        import bootstrapper
        plex_prefs = bootstrapper._read_plex_prefs()
    except Exception:
        return {"updated": [], "skipped": True}

    token = plex_prefs.get("token", "")
    if not token:
        return {"updated": [], "skipped": True}

    hdrs = {
        "X-Plex-Token": token,
        "X-Plex-Client-Identifier": plex_prefs.get("machine_id") or "podmedia",
        "Accept": "application/json",
    }
    try:
        req = urllib.request.Request("https://plex.tv/api/v2/user/webhooks", headers=hdrs, method="GET")
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8") or "[]")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"updated": [], "skipped": True}
        return {"updated": [], "skipped": True, "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"updated": [], "skipped": True, "error": str(e)}

    if not isinstance(data, list):
        return {"updated": [], "skipped": True}

    urls = [str(item.get("url") or "").strip() for item in data if isinstance(item, dict) and item.get("url")]
    if not urls:
        return {"updated": []}

    new_urls = []
    updated_pairs = []
    seen = set()
    for u in urls:
        parsed = urllib.parse.urlsplit(u)
        host = parsed.hostname
        should_rewrite = False
        if host and host != new_lan_ip:
            if old_lan_ip and old_lan_ip != new_lan_ip and host == old_lan_ip:
                should_rewrite = True
            elif (
                _is_same_private_subnet(host, new_lan_ip)
                and parsed.port is not None
                and _is_tcp_port_open(new_lan_ip, parsed.port, timeout=0.5)
                and not _is_tcp_port_open(host, parsed.port, timeout=0.5)
            ):
                should_rewrite = True

        candidate = _rewrite_url_host(u, new_lan_ip) if should_rewrite else u
        if should_rewrite:
            old_hp = f"{host}:{parsed.port}" if parsed.port else host
            new_hp = f"{new_lan_ip}:{parsed.port}" if parsed.port else new_lan_ip
            updated_pairs.append((old_hp, new_hp))
        if candidate not in seen:
            seen.add(candidate)
            new_urls.append(candidate)

    if new_urls != urls:
        body = urllib.parse.urlencode([("urls[]", u) for u in new_urls]).encode("utf-8")
        post_hdrs = {**hdrs, "Content-Type": "application/x-www-form-urlencoded"}
        try:
            preq = urllib.request.Request("https://plex.tv/api/v2/user/webhooks", data=body, headers=post_hdrs, method="POST")
            urllib.request.urlopen(preq, timeout=8).close()
        except Exception as e:
            return {"updated": [], "error": str(e)}

    return {"updated": updated_pairs}


def sync_network_configuration(include_tailscale=None, old_lan_ip=None):
    """Synchronizes current LAN IP (and optional Tailscale IP) across Plex/Jellyfin, *arr AllowedHosts, Bazarr, and PlexTraktSync."""
    lan_ip = detect_lan_ip()
    ts = get_tailscale_status(force=True)
    feats = features.get_features()
    if include_tailscale is None:
        include_tailscale = feats.get("tailscale_enabled", False) or ts["connected"]

    if lan_ip == "127.0.0.1":
        return {"status": "skipped", "reason": "no_lan_ip"}

    prev_state = _load_network_state()
    prev_lan_ip = str(old_lan_ip or prev_state.get("last_lan_ip") or "").strip()
    inferred_stale_ips = set()

    changes = []
    try:
        import settings_manager
        from providers import get_media_server_provider

        provider = get_media_server_provider(feats["media_server"])

        # 1. Update AllowedHosts across Radarr / Sonarr / Prowlarr
        cur_hosts = [h.strip() for h in (settings_manager._read_allowed_hosts() or "").split(",") if h.strip()]
        # Replace stale 192.168.x.x LAN IP while preserving custom hostnames & Tailscale IPs
        cleaned_hosts = []
        for h in cur_hosts:
            if re.match(r"^192\.168\.\d+\.\d+$", h):
                if h != lan_ip:
                    inferred_stale_ips.add(h)
            else:
                cleaned_hosts.append(h)
        for must_have in ("localhost", "127.0.0.1", "*.local", lan_ip):
            if must_have not in cleaned_hosts:
                cleaned_hosts.append(must_have)
        if include_tailscale and ts["connected"]:
            if ts["ip"] and ts["ip"] not in cleaned_hosts:
                cleaned_hosts.append(ts["ip"])
            if ts["dns_name"] and ts["dns_name"] not in cleaned_hosts:
                cleaned_hosts.append(ts["dns_name"])
        new_hosts_csv = ",".join(cleaned_hosts)
        if new_hosts_csv != ",".join(cur_hosts):
            settings_manager._write_allowed_hosts(new_hosts_csv)
            changes.append("allowed_hosts")

        # 2. Update Plex or Jellyfin advertise URL & live config
        if feats["media_server"] == "plex":
            env = settings_manager._read_env_file(settings_manager.PLEX_ENV_PATH)
            old_adv = env.get("PLEX_ADVERTISE_IP", f"http://{lan_ip}:32400")
            parts = [p.strip() for p in old_adv.split(",") if p.strip()]
            new_parts = []
            lan_written = False
            for p in parts:
                m_priv = re.match(r"^http://((?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+):32400$", p)
                if m_priv:
                    if m_priv.group(1) != lan_ip:
                        inferred_stale_ips.add(m_priv.group(1))
                    if not lan_written:
                        new_parts.append(f"http://{lan_ip}:32400")
                        lan_written = True
                else:
                    new_parts.append(p)
            if not lan_written:
                new_parts.insert(0, f"http://{lan_ip}:32400")
            if include_tailscale and ts["connected"] and ts["ip"]:
                if not any(ts["ip"] in p or ts["ip"].replace(".", "-") in p for p in new_parts):
                    new_parts.append(f"http://{ts['ip']}:32400")
            new_adv = ",".join(new_parts)
            if new_adv != old_adv:
                settings_manager._write_env_file(settings_manager.PLEX_ENV_PATH, {"PLEX_ADVERTISE_IP": new_adv})
                changes.append("plex_env")
            provider.configure_network(new_adv, env.get("PLEX_HOSTNAME"))
            if settings_manager._sync_trakt_servers_ip(new_adv):
                changes.append("plextraktsync_servers")
        else:
            new_adv = f"http://{lan_ip}:8096"
            if provider.configure_network(new_adv):
                changes.append("jellyfin_env")

        if not prev_lan_ip and len(inferred_stale_ips) == 1:
            prev_lan_ip = next(iter(inferred_stale_ips))

        # 3. Auto-migrate stale LAN IPs in Plex.tv webhooks
        if feats["media_server"] == "plex":
            wh_res = sync_plex_account_webhooks_ip(lan_ip, old_lan_ip=prev_lan_ip or None)
            if wh_res.get("updated"):
                changes.append("plex_webhooks")

        # 4. Sync Bazarr allowed_hosts & webhook hostname whenever network configuration changes
        if feats.get("enable_bazarr") and (changes or (prev_lan_ip and prev_lan_ip != lan_ip)):
            try:
                import bootstrapper
                bz_res = bootstrapper._bootstrap_bazarr(wait_seconds=2, force_sync=True)
                if bz_res.get("changes"):
                    changes.append("bazarr")
            except Exception:
                pass

        if include_tailscale and ts["connected"]:
            features.save_features({"tailscale_enabled": True})

        _save_network_state(lan_ip, ts["ip"] if ts.get("connected") else "")

        if changes:
            print(f"🌐 [NetworkWatchdog] Synchronized host IP ({lan_ip}): {', '.join(changes)}")
        return {"status": "ok", "lan_ip": lan_ip, "tailscale": ts, "changes": changes}
    except Exception as e:
        return {"status": "error", "message": str(e)}


class NetworkWatchdog(threading.Thread):
    """Monitors host LAN IP & Tailscale IP at startup and every 120s, auto-updating
    Plex/Jellyfin/*arr/Bazarr/Plex webhooks if the IP changed (e.g. Wi-Fi <-> Ethernet or DHCP renewal)."""

    def __init__(self, interval=120):
        super().__init__(daemon=True)
        self.interval = interval
        self.running = True
        self._last_lan_ip = detect_lan_ip()
        self._last_ts_ip = get_tailscale_status().get("ip", "")

    def run(self):
        # Perform an initial startup reconciliation against persisted network_state.json
        for _ in range(4):
            if not self.running:
                return
            time.sleep(1)
        try:
            persisted = _load_network_state()
            cur_lan = detect_lan_ip()
            cur_ts = get_tailscale_status().get("ip", "")
            stale_summary = not get_network_summary().get("ip_synced", True)
            if cur_lan != "127.0.0.1" and (
                not os.path.exists(NETWORK_STATE_FILE)
                or cur_lan != persisted.get("last_lan_ip", "")
                or (cur_ts and cur_ts != persisted.get("last_ts_ip", ""))
                or stale_summary
            ):
                sync_network_configuration(old_lan_ip=persisted.get("last_lan_ip") or None)
                self._last_lan_ip = cur_lan
                self._last_ts_ip = cur_ts
        except Exception:
            pass

        while self.running:
            time.sleep(self.interval)
            if not self.running:
                break
            try:
                cur_lan = detect_lan_ip()
                cur_ts = get_tailscale_status().get("ip", "")
                if cur_lan != "127.0.0.1" and (cur_lan != self._last_lan_ip or (cur_ts and cur_ts != self._last_ts_ip)):
                    print(f"🌐 [NetworkWatchdog] IP change detected ({self._last_lan_ip} -> {cur_lan}). Updating service configs...")
                    sync_network_configuration(old_lan_ip=self._last_lan_ip)
                    self._last_lan_ip = cur_lan
                    self._last_ts_ip = cur_ts
            except Exception:
                pass

    def stop(self):
        self.running = False


watchdog_instance = None


def start_network_watchdog():
    global watchdog_instance
    if watchdog_instance is None or not watchdog_instance.is_alive():
        watchdog_instance = NetworkWatchdog()
        watchdog_instance.start()
    return watchdog_instance


def stop_network_watchdog():
    global watchdog_instance
    if watchdog_instance:
        watchdog_instance.stop()
        watchdog_instance = None
