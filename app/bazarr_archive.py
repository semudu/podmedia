import os
import re
import json
import time
import threading
import configparser
import urllib.error
import urllib.parse
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")
RUN_DIR = os.path.join(PROJECT_ROOT, "run")
STATE_FILE = os.path.join(RUN_DIR, "bazarr_archive_state.json")

ARCHIVE_TAG = "podmedia-archived"
VALID_SCHEDULES = ("off", "daily", "every_3_days", "weekly")
DEFAULT_SCHEDULE = "weekly"
SCHEDULE_INTERVALS = {
    "daily": 86400,
    "every_3_days": 3 * 86400,
    "weekly": 7 * 86400,
}
MAX_SCAN_WAIT_SECONDS = 1500  # 25 min safety cap so external disk never stays spun up indefinitely

_scan_lock = threading.Lock()
_state_lock = threading.RLock()


def get_archive_schedule():
    """Returns configured Bazarr external-archive scan schedule ('off'|'daily'|'every_3_days'|'weekly')."""
    try:
        cfg = configparser.ConfigParser()
        if os.path.exists(CONFIG_FILE):
            cfg.read(CONFIG_FILE, encoding="utf-8")
            val = cfg.get("automation", "bazarr_archive_schedule", fallback=DEFAULT_SCHEDULE).strip().lower()
            if val in VALID_SCHEDULES:
                return val
    except Exception:
        pass
    return DEFAULT_SCHEDULE


def _default_state():
    return {
        "last_run_ts": 0,
        "last_status": "never",
        "last_summary": "",
        "last_error": "",
    }


def load_state():
    with _state_lock:
        base = _default_state()
        if not os.path.exists(STATE_FILE):
            return base
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                base["last_run_ts"] = float(raw.get("last_run_ts", 0) or 0)
                base["last_status"] = str(raw.get("last_status") or "never")
                base["last_summary"] = str(raw.get("last_summary") or "")
                base["last_error"] = str(raw.get("last_error") or "")
        except Exception:
            pass
        return base


def save_state(state):
    with _state_lock:
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(state, fp, indent=2, ensure_ascii=False)
            os.replace(tmp, STATE_FILE)
        except Exception:
            pass


def is_scan_due(now_ts=None):
    """Returns True when scheduled periodic Bazarr archive scan is due."""
    sched = get_archive_schedule()
    if sched == "off":
        return False
    interval = SCHEDULE_INTERVALS.get(sched, SCHEDULE_INTERVALS[DEFAULT_SCHEDULE])
    st = load_state()
    last_ts = float(st.get("last_run_ts", 0) or 0)
    if last_ts <= 0:
        return True
    cur = time.time() if now_ts is None else float(now_ts)
    return (cur - last_ts) >= interval


def _read_bazarr_api_key():
    cfg_yaml = os.path.join(PROJECT_ROOT, "services", "tools", "bazarr", "config", "config", "config.yaml")
    if not os.path.exists(cfg_yaml):
        return ""
    try:
        with open(cfg_yaml, "r", encoding="utf-8", errors="ignore") as fp:
            txt = fp.read()
        m = re.search(r"apikey:\s*[\"']?([a-fA-F0-9]{16,})[\"']?", txt)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def is_bazarr_mounted_to_external_disk():
    """Returns True if media_center_bazarr currently binds a real external drive rather than stub."""
    try:
        import container_runtime
        mounts_str = container_runtime.inspect_format("media_center_bazarr", "{{range .Mounts}}{{.Source}} {{end}}")
        if not mounts_str:
            return False
        return "media_external_stub" not in mounts_str
    except Exception:
        return False


def is_bazarr_mount_healthy_external():
    """Returns True only when media_center_bazarr binds the real external drive AND can read both external paths."""
    if not is_bazarr_mounted_to_external_disk():
        return False
    try:
        import container_runtime
        return (
            container_runtime.is_container_path_healthy("media_center_bazarr", "/movies_external")
            and container_runtime.is_container_path_healthy("media_center_bazarr", "/series_external")
        )
    except Exception:
        return False


def get_archive_status():
    """Returns combined schedule, mount mode, running flag, and last scan state."""
    sched = get_archive_schedule()
    st = load_state()
    return {
        "schedule": sched,
        "interval_seconds": SCHEDULE_INTERVALS.get(sched, 0),
        "is_due": is_scan_due(),
        "mounted_to_external": is_bazarr_mount_healthy_external(),
        "running": _scan_lock.locked(),
        **st,
    }


def _http_json(url, headers=None, method="GET", payload=None, timeout=6):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_hdrs = dict(headers or {})
    if data is not None and "Content-Type" not in req_hdrs:
        req_hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
        return json.loads(raw) if raw.strip() else {}


def _ensure_arr_tag(base_url, api_key, label=ARCHIVE_TAG):
    import radarr_sonarr_sync
    tags = radarr_sonarr_sync._api_request(base_url, api_key, "/api/v3/tag") or []
    for t in tags:
        if isinstance(t, dict) and str(t.get("label") or "").strip().lower() == label.lower():
            return t.get("id")
    created = radarr_sonarr_sync._api_request(
        base_url,
        api_key,
        "/api/v3/tag",
        method="POST",
        payload={"label": label},
    ) or {}
    return created.get("id")


def sync_archive_tags_in_arr():
    """Tags external-disk items with 'podmedia-archived' in Radarr/Sonarr and removes it from local SSD items."""
    import radarr_sonarr_sync

    summary = {"radarr_tagged": 0, "radarr_untagged": 0, "sonarr_tagged": 0, "sonarr_untagged": 0}

    # 1. Radarr
    rkey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml"))
    rurl = "http://127.0.0.1:7878"
    if rkey and radarr_sonarr_sync._is_service_online(rurl, rkey):
        try:
            tag_id = _ensure_arr_tag(rurl, rkey, ARCHIVE_TAG)
            if tag_id is not None:
                movies = radarr_sonarr_sync._api_request(rurl, rkey, "/api/v3/movie", timeout=10) or []
                to_add, to_remove = [], []
                for m in movies:
                    if not isinstance(m, dict) or m.get("id") is None:
                        continue
                    p = str(m.get("path") or "").strip()
                    tags = list(m.get("tags") or [])
                    is_ext = (p == "/movies_external" or p.startswith("/movies_external/"))
                    is_loc = (p == "/movies" or p.startswith("/movies/"))
                    if is_ext and tag_id not in tags:
                        to_add.append(m["id"])
                    elif is_loc and tag_id in tags:
                        to_remove.append(m["id"])
                if to_add:
                    radarr_sonarr_sync._api_request(
                        rurl,
                        rkey,
                        "/api/v3/movie/editor",
                        method="PUT",
                        payload={"movieIds": to_add, "tags": [tag_id], "applyTags": "add"},
                        timeout=15,
                    )
                    summary["radarr_tagged"] = len(to_add)
                if to_remove:
                    radarr_sonarr_sync._api_request(
                        rurl,
                        rkey,
                        "/api/v3/movie/editor",
                        method="PUT",
                        payload={"movieIds": to_remove, "tags": [tag_id], "applyTags": "remove"},
                        timeout=15,
                    )
                    summary["radarr_untagged"] = len(to_remove)
        except Exception:
            pass

    # 2. Sonarr
    skey = radarr_sonarr_sync._get_api_key(os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml"))
    surl = "http://127.0.0.1:8989"
    if skey and radarr_sonarr_sync._is_service_online(surl, skey):
        try:
            tag_id = _ensure_arr_tag(surl, skey, ARCHIVE_TAG)
            if tag_id is not None:
                series_list = radarr_sonarr_sync._api_request(surl, skey, "/api/v3/series", timeout=10) or []
                to_add, to_remove = [], []
                for s in series_list:
                    if not isinstance(s, dict) or s.get("id") is None:
                        continue
                    p = str(s.get("path") or "").strip()
                    tags = list(s.get("tags") or [])
                    is_ext = (
                        p == "/series_external"
                        or p.startswith("/series_external/")
                        or p == "/tv_external"
                        or p.startswith("/tv_external/")
                    )
                    is_loc = (
                        p == "/series"
                        or p.startswith("/series/")
                        or p == "/tv"
                        or p.startswith("/tv/")
                    )
                    if is_ext and tag_id not in tags:
                        to_add.append(s["id"])
                    elif is_loc and tag_id in tags:
                        to_remove.append(s["id"])
                if to_add:
                    radarr_sonarr_sync._api_request(
                        surl,
                        skey,
                        "/api/v3/series/editor",
                        method="PUT",
                        payload={"seriesIds": to_add, "tags": [tag_id], "applyTags": "add"},
                        timeout=15,
                    )
                    summary["sonarr_tagged"] = len(to_add)
                if to_remove:
                    radarr_sonarr_sync._api_request(
                        surl,
                        skey,
                        "/api/v3/series/editor",
                        method="PUT",
                        payload={"seriesIds": to_remove, "tags": [tag_id], "applyTags": "remove"},
                        timeout=15,
                    )
                    summary["sonarr_untagged"] = len(to_remove)
        except Exception:
            pass

    return summary


def _compute_excluded_tags(existing_tags, exclude=True):
    cleaned = [str(t).strip() for t in (existing_tags or []) if str(t).strip()]
    if exclude:
        if not any(t.lower() == ARCHIVE_TAG for t in cleaned):
            cleaned.append(ARCHIVE_TAG)
        return cleaned
    return [t for t in cleaned if t.lower() != ARCHIVE_TAG]


def set_bazarr_archive_excluded(exclude=True, trigger_sync=True):
    """Adds or removes 'podmedia-archived' from Bazarr's Radarr & Sonarr excluded_tags while preserving custom tags."""
    bazarr_key = _read_bazarr_api_key()
    if not bazarr_key:
        return {"changed": False, "excluded": bool(exclude), "radarr_tags": [], "sonarr_tags": []}

    hdrs = {"X-API-KEY": bazarr_key, "Accept": "application/json"}
    settings = _http_json("http://127.0.0.1:6767/api/system/settings", headers=hdrs, timeout=6) or {}
    rad_cur = [str(t).strip() for t in ((settings.get("radarr") or {}).get("excluded_tags") or []) if str(t).strip()]
    son_cur = [str(t).strip() for t in ((settings.get("sonarr") or {}).get("excluded_tags") or []) if str(t).strip()]

    rad_next = _compute_excluded_tags(rad_cur, exclude=exclude)
    son_next = _compute_excluded_tags(son_cur, exclude=exclude)
    changed = (rad_next != rad_cur) or (son_next != son_cur)

    if changed:
        form_pairs = []
        for tag_val in (rad_next or [""]):
            form_pairs.append(("settings-radarr-excluded_tags", tag_val))
        for tag_val in (son_next or [""]):
            form_pairs.append(("settings-sonarr-excluded_tags", tag_val))

        encoded = urllib.parse.urlencode(form_pairs).encode("utf-8")
        post_req = urllib.request.Request(
            "http://127.0.0.1:6767/api/system/settings",
            data=encoded,
            headers={"X-API-KEY": bazarr_key, "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        urllib.request.urlopen(post_req, timeout=8).close()

        if trigger_sync:
            for tid in ("update_movies", "update_series"):
                try:
                    treq = urllib.request.Request(
                        f"http://127.0.0.1:6767/api/system/tasks?taskid={tid}",
                        data=b"",
                        headers={"X-API-KEY": bazarr_key},
                        method="POST",
                    )
                    urllib.request.urlopen(treq, timeout=5).close()
                except Exception:
                    pass

    return {
        "changed": changed,
        "excluded": bool(exclude),
        "radarr_tags": rad_next,
        "sonarr_tags": son_next,
    }


def _extract_tasks(payload):
    if isinstance(payload, dict):
        items = payload.get("data")
        if isinstance(items, list):
            return [x for x in items if isinstance(x, dict)]
        return []
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    return []


def _task_id(task):
    """Extracts task identifier across Bazarr 1.6.x ('job_id') and legacy ('task_id'/'taskid'/'id') schemas."""
    if not isinstance(task, dict):
        return ""
    return str(task.get("job_id") or task.get("task_id") or task.get("taskid") or task.get("id") or "").strip()


def _task_running(task):
    """Extracts running flag across Bazarr 1.6.x ('job_running') and legacy ('running') schemas."""
    if not isinstance(task, dict):
        return False
    if "job_running" in task:
        return bool(task.get("job_running"))
    return bool(task.get("running"))


def _read_tasks_snapshot(bazarr_key):
    hdrs = {"X-API-KEY": bazarr_key, "Accept": "application/json"}
    tasks = _extract_tasks(_http_json("http://127.0.0.1:6767/api/system/tasks", headers=hdrs, timeout=6))
    next_runs = {}
    for t in tasks:
        tid = _task_id(t)
        if tid:
            next_runs[tid] = str(t.get("next_run_in") or t.get("next_run_time") or "")
    return tasks, next_runs


def _trigger_bazarr_task(bazarr_key, task_id):
    req = urllib.request.Request(
        f"http://127.0.0.1:6767/api/system/tasks?taskid={urllib.parse.quote(task_id)}",
        data=b"",
        headers={"X-API-KEY": bazarr_key},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=8).close()


def _wait_for_bazarr_tasks(bazarr_key, task_ids, deadline, poll_interval=5.0, baseline_next_run=None, startup_grace=6.0):
    target_set = {str(t).strip() for t in (task_ids or []) if str(t).strip()}
    if not target_set:
        return True
    p_int = max(0.01, float(poll_interval))
    effective_grace = max(p_int * 2.0, 0.02) if p_int < 0.5 else max(0.0, float(startup_grace))
    baseline = dict(baseline_next_run or {})
    saw_running = False
    start_ts = time.time()

    while time.time() < deadline:
        try:
            tasks, current_runs = _read_tasks_snapshot(bazarr_key)
            active = {_task_id(t) for t in tasks if _task_running(t)} & target_set
            if active:
                saw_running = True
            else:
                if saw_running:
                    remaining_settle = max(0.0, deadline - time.time())
                    settle_sleep = min(1.5, p_int, remaining_settle)
                    if settle_sleep > 0:
                        time.sleep(settle_sleep)
                    try:
                        tasks2, _ = _read_tasks_snapshot(bazarr_key)
                        active2 = {_task_id(t) for t in tasks2 if _task_running(t)} & target_set
                    except Exception:
                        active2 = set()
                    if not active2:
                        return True
                    saw_running = True
                elif baseline and all(
                    (tid in current_runs and tid in baseline and current_runs[tid] != baseline[tid])
                    for tid in target_set
                ):
                    return True
                elif (time.time() - start_ts) >= effective_grace:
                    return True
        except Exception:
            pass

        remaining = deadline - time.time()
        if remaining <= 0:
            break
        sleep_step = min(1.0, p_int) if not saw_running else p_int
        time.sleep(min(sleep_step, remaining))
    return False


def _run_task_stage(bazarr_key, candidate_ids, available_tasks, deadline, poll_interval=5.0):
    run_ids = [tid for tid in candidate_ids if tid in available_tasks] if available_tasks else list(candidate_ids)
    if not run_ids or time.time() >= deadline:
        return [], True, []
    baseline = {}
    try:
        _, baseline = _read_tasks_snapshot(bazarr_key)
    except Exception:
        baseline = {}
    triggered = []
    errors = []
    for tid in run_ids:
        try:
            _trigger_bazarr_task(bazarr_key, tid)
            triggered.append(tid)
        except Exception as exc:
            errors.append(f"{tid}: {exc}")
    if not triggered:
        return [], True, errors
    finished = _wait_for_bazarr_tasks(
        bazarr_key,
        triggered,
        deadline,
        poll_interval=poll_interval,
        baseline_next_run=baseline,
    )
    return triggered, finished, errors


def _wait_for_arr_online(base_url, api_key, max_wait=30.0, poll_interval=1.0):
    import radarr_sonarr_sync
    if not api_key:
        return True
    step = min(1.5, max(0.01, float(poll_interval)))
    end_ts = time.time() + max(0.05, float(max_wait))
    while time.time() < end_ts:
        if radarr_sonarr_sync._is_service_online(base_url, api_key):
            return True
        remaining = end_ts - time.time()
        if remaining <= 0:
            break
        time.sleep(min(step, remaining))
    return bool(radarr_sonarr_sync._is_service_online(base_url, api_key))


def _ensure_arr_services_ready(running, tools_dir, temp_started, keep_external_arr=False, poll_interval=1.0):
    """Starts stopped Radarr/Sonarr temporarily in stub mode, enforces stub mode when idle,
    and automatically restarts any crashed/unresponsive Radarr/Sonarr container."""
    import container_runtime
    import podman_manager
    import radarr_sonarr_sync

    svc_defs = (
        ("radarr", "media_center_radarr", "http://127.0.0.1:7878", os.path.join(radarr_sonarr_sync.RADARR_DIR, "config.xml")),
        ("sonarr", "media_center_sonarr", "http://127.0.0.1:8989", os.path.join(radarr_sonarr_sync.SONARR_DIR, "config.xml")),
    )
    desired_stub = not bool(keep_external_arr)

    for svc, cname, base_url, cfg_xml in svc_defs:
        key = radarr_sonarr_sync._get_api_key(cfg_xml)
        was_running = cname in running
        started_here = False

        if not was_running:
            temp_started.add(cname)
            yield f"[+] Geçici arşiv listesi senkronizasyonu için {svc} başlatılıyor...\n"
            for log in podman_manager.run_command_generator(
                container_runtime.compose_up_cmd(svc, cwd=tools_dir),
                cwd=tools_dir,
                force_stub=True,
            ):
                yield log
            started_here = True
        elif desired_stub and podman_manager.get_container_mount_mode(cname) == "external":
            yield f"[i] {svc.capitalize()} disk-dostu (stub) moda geçiriliyor...\n"
            container_runtime.remove_container(cname, force=True)
            for log in podman_manager.run_command_generator(
                container_runtime.compose_up_cmd(svc, cwd=tools_dir),
                cwd=tools_dir,
                force_stub=True,
            ):
                yield log
            started_here = True

        if started_here and key:
            _wait_for_arr_online(base_url, key, max_wait=25.0, poll_interval=poll_interval)

        if key and not radarr_sonarr_sync._is_service_online(base_url, key):
            yield f"[!] {svc.capitalize()} yanıt vermiyor; yeniden başlatılıyor...\n"
            container_runtime.remove_container(cname, force=True)
            for log in podman_manager.run_command_generator(
                container_runtime.compose_up_cmd(svc, cwd=tools_dir),
                cwd=tools_dir,
                force_stub=desired_stub,
            ):
                yield log
            if not _wait_for_arr_online(base_url, key, max_wait=35.0, poll_interval=poll_interval):
                yield f"[!] {svc.capitalize()} beklenen sürede çevrimiçi olmadı.\n"


def run_archive_subtitle_scan_gen(force=False, poll_interval=5.0, max_wait=MAX_SCAN_WAIT_SECONDS):
    """Wakes external archive disk temporarily if needed, runs full Bazarr archive subtitle scan/upgrade,
    and cleanly restores Bazarr stub + 0 RPM external disk sleep afterwards."""
    import bootstrapper
    import container_runtime
    import features
    import podman_manager
    from disk_manager import disk_manager
    from transfer_manager import transfer_manager

    feats = features.get_features()
    if not feats.get("enable_bazarr"):
        yield "[i] Bazarr modülü etkin değil; arşiv taraması atlandı.\n"
        return

    if transfer_manager.get_status().get("active"):
        yield "[!] Aktif dosya aktarımı sürüyor; Bazarr arşiv taraması ertelendi.\n"
        return

    if not force and not is_scan_due():
        return

    if not _scan_lock.acquire(blocking=False):
        yield "[i] Bazarr arşiv altyazı taraması zaten çalışıyor.\n"
        return

    temp_started = set()
    bazarr_was_running = False
    disk_was_connected = False
    bazarr_key = ""
    status_label = "error"
    summary_msg = ""
    err_msg = ""

    try:
        running = container_runtime.list_running_containers("media_center_")
        bazarr_was_running = ("media_center_bazarr" in running)
        active_disk = disk_manager.get_active_disk()
        disk_was_connected = bool(active_disk and active_disk.get("connected"))
        video_ext_containers = [
            c for c in podman_manager.get_containers_using_external_disk(running_names=running)
            if c in ("media_center_plex", "media_center_jellyfin")
        ]

        yield "[*] Harici arşiv diski Bazarr altyazı bakımı için kontrol ediliyor...\n"
        if not disk_was_connected:
            if os.name == "nt":
                yield "[+] Harici arşiv diski uyandırılıyor...\n"
                disk_manager.wake_all_external_drives()
                wake_step = min(1.0, max(0.01, float(poll_interval)))
                wake_deadline = time.time() + 8.0
                while time.time() < wake_deadline:
                    active_disk = disk_manager.get_active_disk()
                    if active_disk and active_disk.get("connected") and active_disk.get("letter"):
                        break
                    time.sleep(min(wake_step, max(0.01, wake_deadline - time.time())))
                else:
                    active_disk = disk_manager.get_active_disk()

        if not (active_disk and active_disk.get("connected") and active_disk.get("letter")):
            status_label = "skipped"
            summary_msg = "Harici arşiv diski takılı değil; tarama atlandı."
            yield f"[!] {summary_msg}\n"
            return

        for log in podman_manager.ensure_podman_machine():
            yield log
        for log in podman_manager.ensure_network():
            yield log

        services_dir = os.path.join(PROJECT_ROOT, "services")
        tools_dir = os.path.join(services_dir, "tools")

        # Prepare Radarr/Sonarr (stub when Video mode is off) and auto-heal crashed containers
        for log in _ensure_arr_services_ready(
            running,
            tools_dir,
            temp_started,
            keep_external_arr=bool(video_ext_containers),
            poll_interval=poll_interval,
        ):
            yield log

        # Bind Bazarr to the real external disk in the VM without keeping stale DrvFs mounts
        for log in podman_manager.ensure_external_mounts(use_external_disk=True, target_containers={"media_center_bazarr"}):
            yield log

        need_bazarr_recreate = (
            (not bazarr_was_running)
            or (not disk_was_connected)
            or (not is_bazarr_mount_healthy_external())
        )
        if need_bazarr_recreate:
            if bazarr_was_running:
                yield "[i] Bazarr harici arşiv diskiyle yeniden bağlanıyor...\n"
                container_runtime.remove_container("media_center_bazarr", force=True)
            else:
                yield "[+] Bazarr harici arşiv diskiyle başlatılıyor...\n"
            for log in podman_manager.run_command_generator(
                container_runtime.compose_up_cmd("bazarr", cwd=tools_dir),
                cwd=tools_dir,
                force_stub=False,
            ):
                yield log

        bootstrapper._wait_for_http("http://127.0.0.1:6767/", max_wait=45)
        if not is_bazarr_mount_healthy_external():
            err_msg = "Bazarr harici arşiv klasörlerine (/movies_external, /series_external) erişemiyor."
            yield f"[X] {err_msg}\n"
            return

        bazarr_key = _read_bazarr_api_key()
        if not bazarr_key:
            err_msg = "Bazarr API anahtarı bulunamadı."
            yield f"[X] {err_msg}\n"
            return

        yield "[*] Radarr/Sonarr arşiv etiketleri eşitleniyor (podmedia-archived)...\n"
        arr_res = sync_archive_tags_in_arr()
        yield "[*] Bazarr arşiv kapsamı geçici olarak açılıyor...\n"
        set_bazarr_archive_excluded(exclude=False, trigger_sync=False)

        available_tasks = set()
        try:
            task_rows, _ = _read_tasks_snapshot(bazarr_key)
            available_tasks = {tid for tid in (_task_id(t) for t in task_rows) if tid}
        except Exception:
            available_tasks = set()

        deadline = time.time() + max(10.0, float(max_wait))
        executed_tasks = []
        timed_out = False

        # Stage 1: Sync Radarr/Sonarr libraries & refresh health status
        stage1_ids = [tid for tid in ("update_movies", "update_series", "check_health") if (not available_tasks or tid in available_tasks)]
        if stage1_ids:
            yield f"[*] Aşama 1/3: Radarr/Sonarr kütüphanesi & sağlık kontrolü ({', '.join(stage1_ids)})...\n"
            trig1, fin1, errs1 = _run_task_stage(
                bazarr_key,
                stage1_ids,
                available_tasks,
                min(deadline, time.time() + 180.0),
                poll_interval=poll_interval,
            )
            executed_tasks.extend(trig1)
            for err in errs1:
                yield f"[!] Görev uyarısı ({err})\n"
            if not fin1:
                timed_out = True

        # Stage 2: Index existing subtitles on external disk before searching for missing ones
        stage2_candidates = ("movies_full_scan_subtitles", "series_full_scan_subtitles")
        stage2_ids = [tid for tid in stage2_candidates if (not available_tasks or tid in available_tasks)]
        if stage2_ids and not timed_out and time.time() < deadline:
            yield f"[*] Aşama 2/3: Harici diskteki mevcut altyazılar indeksleniyor ({', '.join(stage2_ids)})...\n"
            trig2, fin2, errs2 = _run_task_stage(
                bazarr_key,
                stage2_ids,
                available_tasks,
                min(deadline, time.time() + 300.0),
                poll_interval=poll_interval,
            )
            executed_tasks.extend(trig2)
            for err in errs2:
                yield f"[!] Görev uyarısı ({err})\n"
            if not fin2:
                timed_out = True

        # Stage 3: Search missing archive subtitles & upgrade existing ones
        stage3_candidates = (
            "wanted_search_missing_subtitles_movies",
            "wanted_search_missing_subtitles_series",
            "search_wanted_subtitles",
            "upgrade_subtitles",
        )
        stage3_ids = [tid for tid in stage3_candidates if tid in available_tasks] if available_tasks else [
            "wanted_search_missing_subtitles_movies",
            "wanted_search_missing_subtitles_series",
        ]
        if stage3_ids and not timed_out and time.time() < deadline:
            yield f"[+] Aşama 3/3: Eksik & yükseltilebilir arşiv altyazıları aranıyor/senkronize ediliyor ({', '.join(stage3_ids)})...\n"
            trig3, fin3, errs3 = _run_task_stage(
                bazarr_key,
                stage3_ids,
                available_tasks,
                deadline,
                poll_interval=poll_interval,
            )
            executed_tasks.extend(trig3)
            for err in errs3:
                yield f"[!] Görev uyarısı ({err})\n"
            if not fin3:
                timed_out = True

        if not timed_out and time.time() < deadline and (not available_tasks or "check_health" in available_tasks):
            try:
                _trigger_bazarr_task(bazarr_key, "check_health")
            except Exception:
                pass

        if timed_out:
            yield "[!] Bazarr taraması zaman sınırına ulaştı; güvenli kapanış uygulanıyor.\n"

        status_label = "ok"
        summary_msg = (
            f"Arşiv bakımı tamamlandı ({len(executed_tasks)} görev · Radarr +{arr_res['radarr_tagged']}, Sonarr +{arr_res['sonarr_tagged']})."
        )
        yield f"[✓] {summary_msg}\n"

    except Exception as exc:
        err_msg = str(exc)
        status_label = "error"
        yield f"[X] Bazarr arşiv bakımı hatası: {err_msg}\n"
    finally:
        try:
            running_now = container_runtime.list_running_containers("media_center_")
            cur_other_ext = [
                c for c in podman_manager.get_containers_using_external_disk(running_names=running_now)
                if c != "media_center_bazarr"
            ]
            policy = podman_manager.get_disk_wake_policy()
            tools_dir = os.path.join(PROJECT_ROOT, "services", "tools")

            if not cur_other_ext:
                try:
                    set_bazarr_archive_excluded(exclude=True, trigger_sync=True)
                    if bazarr_key:
                        sync_wait = min(8.0, max(float(poll_interval) * 2.0, 0.05))
                        _wait_for_bazarr_tasks(
                            bazarr_key,
                            ("update_movies", "update_series"),
                            time.time() + sync_wait,
                            poll_interval=poll_interval,
                            startup_grace=min(2.0, sync_wait),
                        )
                except Exception:
                    pass

                if bazarr_was_running:
                    yield "[-] Bazarr disk-dostu (stub) moda döndürülüyor...\n"
                    container_runtime.remove_container("media_center_bazarr", force=True)
                    for log in podman_manager.run_command_generator(
                        container_runtime.compose_up_cmd("bazarr", cwd=tools_dir),
                        cwd=tools_dir,
                        force_stub=True,
                    ):
                        yield log
                elif "media_center_bazarr" in container_runtime.list_running_containers("media_center_"):
                    yield "[-] Geçici Bazarr konteyneri kapatılıyor...\n"
                    container_runtime.stop_containers(["media_center_bazarr"], timeout_sec=8)

                if temp_started:
                    still_up = sorted(c for c in temp_started if c in container_runtime.list_running_containers("media_center_"))
                    if still_up:
                        yield f"[-] Geçici servisler kapatılıyor: {', '.join(still_up)}...\n"
                        container_runtime.stop_containers(still_up, timeout_sec=10)

                should_sleep = (not disk_was_connected) or (policy == "media_only")
                if should_sleep and (not podman_manager.get_containers_using_external_disk()) and (not transfer_manager.get_status().get("active")):
                    for log in podman_manager.release_external_mounts_with_logs(power_down=True):
                        yield log
                else:
                    yield "[i] Harici disk mevcut ayar/durum nedeniyle açık bırakıldı.\n"
            else:
                if temp_started:
                    still_up = sorted(c for c in temp_started if c in container_runtime.list_running_containers("media_center_"))
                    if still_up:
                        yield f"[-] Geçici servisler kapatılıyor: {', '.join(still_up)}...\n"
                        container_runtime.stop_containers(still_up, timeout_sec=10)
                if (not bazarr_was_running) and ("media_center_bazarr" in container_runtime.list_running_containers("media_center_")):
                    yield "[-] Geçici Bazarr konteyneri kapatılıyor...\n"
                    container_runtime.stop_containers(["media_center_bazarr"], timeout_sec=8)
                yield "[i] Başka bir servis harici diski kullandığı için disk açık bırakıldı.\n"
        except Exception as cleanup_exc:
            print("Warning restoring stub after Bazarr archive scan:", cleanup_exc)

        save_state({
            "last_run_ts": int(time.time()),
            "last_status": status_label,
            "last_summary": summary_msg,
            "last_error": err_msg,
        })
        _scan_lock.release()


def run_scheduled_archive_scan(force=False):
    """Non-blocking wrapper used by MediaWatcher's background scheduler."""
    logs = []
    for line in run_archive_subtitle_scan_gen(force=force):
        logs.append(line)
    return {"logs": "".join(logs), **get_archive_status()}
