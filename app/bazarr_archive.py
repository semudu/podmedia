import os
import re
import json
import time
import sqlite3
import threading
import configparser
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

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
MAX_SCAN_WAIT_SECONDS = 2400  # 40 min safety cap so queued ffsubsync jobs complete cleanly without leaving disk up

_scan_lock = threading.Lock()
_state_lock = threading.RLock()
_plex_sub_sync_lock = threading.Lock()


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
        "last_plex_sub_sync_iso": "",
        "synced_attempt_keys": [],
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
                base["last_plex_sub_sync_iso"] = str(raw.get("last_plex_sub_sync_iso") or "")
                raw_keys = raw.get("synced_attempt_keys")
                if isinstance(raw_keys, list):
                    base["synced_attempt_keys"] = [str(x) for x in raw_keys if str(x).strip()][-500:]
        except Exception:
            pass
        return base


def save_state(state):
    with _state_lock:
        try:
            merged = load_state()
            if isinstance(state, dict):
                for k, v in state.items():
                    if k == "synced_attempt_keys" and isinstance(v, list):
                        merged[k] = [str(x) for x in v if str(x).strip()][-500:]
                    elif k in merged or isinstance(v, (str, int, float, bool)):
                        merged[k] = v
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(merged, fp, indent=2, ensure_ascii=False)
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


def get_bazarr_mount_state():
    """Returns 'external', 'stub', or 'unknown' (when inspect times out or container is missing)."""
    try:
        import container_runtime
        mounts_str = container_runtime.inspect_format("media_center_bazarr", "{{range .Mounts}}{{.Source}} {{end}}")
        if not mounts_str:
            return "unknown"
        return "stub" if "media_external_stub" in mounts_str else "external"
    except Exception:
        return "unknown"


def is_bazarr_mounted_to_external_disk():
    """Returns True if media_center_bazarr currently binds a real external drive rather than stub."""
    return get_bazarr_mount_state() == "external"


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
        urllib.request.urlopen(post_req, timeout=25).close()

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


_RATE_LIMIT_MARKERS = (
    "rate limit",
    "429",
    "quota",
    "resource_exhausted",
    "too many requests",
    "503",
    "service unavailable",
    "overloaded",
)


def _list_bazarr_jobs(bazarr_key):
    """Returns all job entries from Bazarr's jobs_queue."""
    hdrs = {"X-API-KEY": bazarr_key, "Accept": "application/json"}
    return _extract_tasks(_http_json("http://127.0.0.1:6767/api/system/jobs", headers=hdrs, timeout=6))


def _get_active_bazarr_jobs(bazarr_key):
    """Returns currently running or pending jobs from Bazarr's jobs_queue (including ffsubsync)."""
    return [
        j for j in _list_bazarr_jobs(bazarr_key)
        if str(j.get("status") or "").strip().lower() in ("running", "pending")
    ]


def _detect_rate_limit_failure(jobs, after_job_id=0):
    """Returns the error message if a recent Bazarr job failed due to API rate limiting or quota exhaustion."""
    for j in (jobs or []):
        if not isinstance(j, dict):
            continue
        try:
            jid = int(j.get("job_id") or 0)
        except (TypeError, ValueError):
            jid = 0
        if jid <= int(after_job_id or 0):
            continue
        if str(j.get("status") or "").strip().lower() != "failed":
            continue
        msg = str(j.get("progress_message") or "").strip()
        low = msg.lower()
        if any(tok in low for tok in _RATE_LIMIT_MARKERS):
            return msg
    return ""


def _has_target_subtitle(subtitles, target_lang, forced=False, hi=False):
    """Returns True if subtitles already contain a valid external or embedded track matching target_lang."""
    target = str(target_lang or "").strip().lower()
    if not target:
        return False
    for s in (subtitles or []):
        if not isinstance(s, dict):
            continue
        if str(s.get("code2") or "").strip().lower() != target:
            continue
        if bool(s.get("forced")) != bool(forced) or bool(s.get("hi")) != bool(hi):
            continue
        if str(s.get("path") or "").strip() or s.get("embedded_track_id") is not None:
            return True
    return False


def _pick_translation_source_sub(subtitles, src_lang):
    """Selects the best external text or non-bitmap embedded subtitle matching src_lang."""
    candidates = [
        s for s in (subtitles or [])
        if isinstance(s, dict) and str(s.get("code2") or "").strip().lower() == src_lang
    ]
    if not candidates:
        return None
    ext = [
        s for s in candidates
        if str(s.get("path") or "").strip().lower().endswith((".srt", ".ass", ".ssa", ".vtt"))
    ]
    if ext:
        ext.sort(key=lambda s: (bool(s.get("forced")), bool(s.get("hi"))))
        return ("external", ext[0])
    emb = [
        s for s in candidates
        if (not str(s.get("path") or "").strip()) and s.get("id") is not None and s.get("embedded_track_id") is not None
    ]
    if emb:
        emb.sort(key=lambda s: (bool(s.get("forced")), bool(s.get("hi"))))
        return ("embedded", emb[0])
    return None


def _queue_fallback_translations_in_bazarr(
    bazarr_key,
    max_batch=None,
    pace_seconds=None,
    deadline=None,
    poll_interval=2.0,
    meta_out=None,
):
    """Queues Bazarr fallback translations for archive movies/episodes missing the target language
    that already have an external or embedded source-language subtitle, respecting Gemini rate limits."""
    if not bazarr_key:
        return []
    hdrs = {"X-API-KEY": bazarr_key, "Accept": "application/json"}
    try:
        sys_settings = _http_json("http://127.0.0.1:6767/api/system/settings", headers=hdrs, timeout=8) or {}
    except Exception:
        return []
    trans_cfg = sys_settings.get("translator") or {}
    if not bool(trans_cfg.get("translate_fallback_enabled")):
        return []
    src_lang = str(trans_cfg.get("translate_fallback_source_language") or "en").strip().lower() or "en"
    trans_type = str(trans_cfg.get("translator_type") or "").strip().lower()

    if trans_type == "gemini":
        try:
            import bootstrapper
            creds = bootstrapper._read_bazarr_creds()
            key_count = max(
                len(trans_cfg.get("gemini_keys") or []),
                len(creds.get("gemini_keys") or []),
                1,
            )
            prof = bootstrapper.get_gemini_rate_profile(
                creds.get("gemini_tier", bootstrapper.DEFAULT_GEMINI_TIER),
                key_count,
            )
        except Exception:
            prof = {"max_batch": 5, "pace_seconds": 15.0, "sequential": True}
    else:
        prof = {"max_batch": 12, "pace_seconds": 0.0, "sequential": False}

    eff_max_batch = int(max_batch) if max_batch is not None else int(prof["max_batch"])
    eff_pace = max(0.0, float(pace_seconds) if pace_seconds is not None else float(prof["pace_seconds"]))
    sequential = bool(prof["sequential"])
    if eff_max_batch <= 0:
        return []

    state = {
        "sequential": sequential,
        "rate_limited": False,
        "rate_limit_error": "",
        "max_batch": eff_max_batch,
        "pace_seconds": eff_pace,
    }
    if isinstance(meta_out, dict):
        meta_out.update(state)

    queued = []

    def _pick_target_lang(missing_list):
        candidates = [
            m for m in (missing_list or [])
            if isinstance(m, dict) and str(m.get("code2") or "").strip().lower() not in ("", src_lang)
        ]
        if not candidates:
            return ""
        candidates.sort(key=lambda m: (bool(m.get("forced")), bool(m.get("hi"))))
        return str(candidates[0].get("code2") or "").strip().lower()

    def _submit_candidate(media_kind, item_id, target_lang, subtitles_list):
        if len(queued) >= eff_max_batch or state["rate_limited"]:
            return "stop"
        if deadline is not None and time.time() >= deadline:
            return "stop"
        if _has_target_subtitle(subtitles_list, target_lang):
            return "skip"
        picked = _pick_translation_source_sub(subtitles_list, src_lang)
        if not picked:
            return "skip"
        kind, sub_obj = picked
        params = {
            "action": "translate",
            "language": target_lang,
            "type": media_kind,
            "id": int(item_id),
            "forced": "False",
            "hi": "False",
        }
        if kind == "external":
            sub_path = str(sub_obj["path"])
            params["path"] = sub_path
            if sub_path.lower().endswith(".srt"):
                try:
                    ext_disk = _get_connected_disk_if_external() if _is_external_bazarr_path(sub_path) else None
                    host_p = _map_bazarr_path_to_host(sub_path, active_disk=ext_disk)
                    sanitize_srt_file(host_p)
                except Exception:
                    pass
        else:
            params["subtitles_id"] = int(sub_obj["id"])

        if sequential and queued and eff_pace > 0:
            sleep_for = min(eff_pace, max(0.0, deadline - time.time())) if deadline is not None else eff_pace
            if sleep_for > 0:
                time.sleep(sleep_for)
            if deadline is not None and time.time() >= deadline:
                return "stop"

        prev_max_id = 0
        if sequential:
            try:
                prev_max_id = max(
                    (int(j.get("job_id") or 0) for j in _list_bazarr_jobs(bazarr_key) if isinstance(j, dict) and j.get("job_id") is not None),
                    default=0,
                )
            except Exception:
                prev_max_id = 0

        try:
            _trigger_bazarr_subtitle_sync(bazarr_key, params)
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code in (429, 503):
                state["rate_limited"] = True
                state["rate_limit_error"] = f"HTTP {code}: {exc}"
                if isinstance(meta_out, dict):
                    meta_out.update(state)
                return "stop"
            return "skip"
        except Exception:
            return "skip"

        if sequential:
            item_dl = min(deadline, time.time() + 180.0) if deadline is not None else (time.time() + 180.0)
            p_wait = min(float(poll_interval or 2.0), 2.0)
            _wait_for_bazarr_jobs_queue(
                bazarr_key,
                item_dl,
                poll_interval=p_wait,
                settle_grace=0.05 if p_wait < 0.5 else 2.0,
            )
            try:
                rl_msg = _detect_rate_limit_failure(_list_bazarr_jobs(bazarr_key), after_job_id=prev_max_id)
            except Exception:
                rl_msg = ""
            if rl_msg:
                state["rate_limited"] = True
                state["rate_limit_error"] = rl_msg
                if isinstance(meta_out, dict):
                    meta_out.update(state)
                return "stop"

        queued.append({"type": media_kind, "id": int(item_id), "language": target_lang, "source": kind})
        return "ok"

    # 1. Wanted Movies
    try:
        m_wanted = _http_json("http://127.0.0.1:6767/api/movies/wanted?length=200", headers=hdrs, timeout=10) or {}
        for row in (m_wanted.get("data") or []):
            if len(queued) >= eff_max_batch or state["rate_limited"]:
                break
            if not isinstance(row, dict):
                continue
            rad_id = row.get("radarrId")
            target_lang = _pick_target_lang(row.get("missing_subtitles"))
            if rad_id is None or not target_lang:
                continue
            try:
                m_det = _http_json(f"http://127.0.0.1:6767/api/movies?radarrid[]={int(rad_id)}", headers=hdrs, timeout=8) or {}
                m_rows = m_det.get("data") or []
                subs_list = (m_rows[0] or {}).get("subtitles") if m_rows else []
                if _submit_candidate("movie", int(rad_id), target_lang, subs_list) == "stop":
                    break
            except Exception:
                continue
    except Exception:
        pass

    # 2. Wanted Episodes
    if len(queued) < eff_max_batch and not state["rate_limited"] and (deadline is None or time.time() < deadline):
        try:
            e_wanted = _http_json("http://127.0.0.1:6767/api/episodes/wanted?length=200", headers=hdrs, timeout=10) or {}
            ep_cache = {}
            for row in (e_wanted.get("data") or []):
                if len(queued) >= eff_max_batch or state["rate_limited"]:
                    break
                if not isinstance(row, dict):
                    continue
                sid = row.get("sonarrSeriesId")
                eid = row.get("sonarrEpisodeId")
                target_lang = _pick_target_lang(row.get("missing_subtitles"))
                if sid is None or eid is None or not target_lang:
                    continue
                try:
                    sid_int = int(sid)
                    eid_int = int(eid)
                    if sid_int not in ep_cache:
                        ep_det = _http_json(
                            f"http://127.0.0.1:6767/api/episodes?seriesid[]={sid_int}",
                            headers=hdrs,
                            timeout=10,
                        ) or {}
                        ep_cache[sid_int] = {
                            int(e.get("sonarrEpisodeId")): (e.get("subtitles") or [])
                            for e in (ep_det.get("data") or [])
                            if isinstance(e, dict) and e.get("sonarrEpisodeId") is not None
                        }
                    if _submit_candidate("episode", eid_int, target_lang, ep_cache.get(sid_int, {}).get(eid_int, [])) == "stop":
                        break
                except Exception:
                    continue
        except Exception:
            pass

    return queued


def _wait_for_bazarr_jobs_queue(bazarr_key, deadline, poll_interval=5.0, settle_grace=4.0):
    """Waits until Bazarr's async jobs_queue (such as queued ffsubsync jobs) finishes."""
    p_int = max(0.01, float(poll_interval))
    effective_grace = max(p_int * 2.0, 0.02) if p_int < 0.5 else max(0.0, float(settle_grace))
    saw_active = False
    start_ts = time.time()

    while time.time() < deadline:
        try:
            active_jobs = _get_active_bazarr_jobs(bazarr_key)
        except Exception:
            active_jobs = []

        if active_jobs:
            saw_active = True
        else:
            if saw_active:
                remaining_settle = max(0.0, deadline - time.time())
                settle_sleep = min(1.5, p_int, remaining_settle)
                if settle_sleep > 0:
                    time.sleep(settle_sleep)
                try:
                    active2 = _get_active_bazarr_jobs(bazarr_key)
                except Exception:
                    active2 = []
                if not active2:
                    return True
                saw_active = True
            elif (time.time() - start_ts) >= effective_grace:
                return True

        remaining = deadline - time.time()
        if remaining <= 0:
            break
        sleep_step = min(1.0, p_int) if not saw_active else p_int
        time.sleep(min(sleep_step, remaining))
    return False


def _norm_guid_token(val):
    return str(val or "").strip().lower()


def _extract_plex_guids(item):
    out = set()
    for g in (item.get("Guid") or []):
        gid = _norm_guid_token(g.get("id") if isinstance(g, dict) else "")
        if gid:
            out.add(gid)
    top_guid = _norm_guid_token(item.get("guid"))
    if top_guid:
        out.add(top_guid)
    return out


def _prefer_local_external_subtitles_in_plex(rating_keys, hdrs, refresh_wait=1.5):
    """Switches refreshed Plex items off broken on-demand OpenSubtitles tracks onto newly indexed local .srt files."""
    if not rating_keys:
        return 0
    if refresh_wait and float(refresh_wait) > 0:
        time.sleep(float(refresh_wait))

    switched = 0
    seen = []
    for rk in rating_keys:
        rk_str = str(rk or "").strip()
        if rk_str and rk_str not in seen:
            seen.append(rk_str)

    for rk in seen:
        try:
            meta = _http_json(f"http://127.0.0.1:32400/library/metadata/{rk}", headers=hdrs, timeout=6) or {}
            item = ((meta.get("MediaContainer") or {}).get("Metadata") or [None])[0]
            if not isinstance(item, dict):
                continue
            for med in (item.get("Media") or []):
                for part in (med.get("Part") or []):
                    part_id = part.get("id")
                    if not part_id:
                        continue
                    sub_streams = [s for s in (part.get("Stream") or []) if int(s.get("streamType") or 0) == 3]
                    selected_ondemand = [s for s in sub_streams if s.get("selected") and s.get("providerTitle")]
                    if not selected_ondemand:
                        continue
                    local_externals = [
                        s for s in sub_streams
                        if (not s.get("providerTitle"))
                        and str(s.get("key") or "").startswith("/library/streams/")
                        and s.get("id")
                    ]
                    if not local_externals:
                        continue
                    target_stream = None
                    for sel in selected_ondemand:
                        sel_lang = str(sel.get("languageCode") or "").strip().lower()
                        sel_forced = bool(sel.get("forced"))
                        target_stream = next(
                            (
                                loc for loc in local_externals
                                if str(loc.get("languageCode") or "").strip().lower() == sel_lang
                                and bool(loc.get("forced")) == sel_forced
                            ),
                            None,
                        )
                        if target_stream:
                            break
                    if not target_stream:
                        continue
                    stream_id = target_stream["id"]
                    _http_json(
                        f"http://127.0.0.1:32400/library/parts/{part_id}?subtitleStreamID={urllib.parse.quote(str(stream_id))}&allParts=1",
                        headers=hdrs,
                        method="PUT",
                        timeout=6,
                    )
                    switched += 1
        except Exception:
            pass
    return switched


def _map_plex_path_to_host(plex_path, active_disk=None):
    """Maps container-side Plex media paths (/media_external/... or /media/...) to host filesystem paths."""
    import podman_manager

    p = str(plex_path or "").replace("\\", "/").strip()
    if not p:
        return ""
    if p.startswith("/media_external/"):
        if active_disk and active_disk.get("connected") and active_disk.get("media_path"):
            rel = p[len("/media_external/"):].replace("/", os.sep)
            return os.path.join(active_disk["media_path"], rel)
        return ""
    if p.startswith("/media/"):
        rel = p[len("/media/"):].replace("/", os.sep)
        media_cfg = getattr(podman_manager, "MEDIA_DIR", "./media")
        local_base = os.path.abspath(os.path.join(PROJECT_ROOT, media_cfg)) if not os.path.isabs(media_cfg) else media_cfg
        return os.path.join(local_base, rel)
    return ""


_SRT_TS_LINE_RE = re.compile(
    r"^\s*(\d{1,3}):(\d{1,3}):(\d{1,3})(?:[.,:](\d{1,4}))?"
    r"\s*(?:-->|--->|->|==>|\u2014>|\u2013>|\u2014|\u2013)\s*"
    r"(\d{1,3}):(\d{1,3}):(\d{1,3})(?:[.,:](\d{1,4}))?"
    r"((?:\s+\S.*)?)\s*$"
)
_SRT_STRICT_TS_RE = re.compile(
    r"^(\d{2,}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2,}):(\d{2}):(\d{2}),(\d{3})(?:\s+\S.*)?$"
)


def _format_srt_ts(h_s, m_s, s_s, ms_s):
    total_sec = int(h_s) * 3600 + int(m_s) * 60 + int(s_s)
    h, rem = divmod(max(0, total_sec), 3600)
    m, s = divmod(rem, 60)
    ms = str(ms_s or "0").strip().ljust(3, "0")[:3]
    return f"{h:02d}:{m:02d}:{s:02d},{ms}"


def _is_strict_srt_valid(text):
    if not text or text.startswith("\ufeff"):
        return False
    norm = text.replace("\r\n", "\n")
    if "\r" in norm:
        return False
    blocks = re.split(r"\n{2,}", norm.strip())
    if not blocks or blocks == [""]:
        return False
    for blk in blocks:
        lines = blk.split("\n")
        if len(lines) < 2 or not lines[0].strip().isdigit():
            return False
        m = _SRT_STRICT_TS_RE.match(lines[1])
        if not m:
            return False
        _, m1, s1, _, _, m2, s2, _ = m.groups()
        if int(m1) > 59 or int(s1) > 59 or int(m2) > 59 or int(s2) > 59:
            return False
        if any(_SRT_TS_LINE_RE.match(ln) for ln in lines[2:]):
            return False
    return True


def sanitize_srt_text(text):
    """Repairs malformed SRT syntax (bad arrows, 3-digit timestamps, missing blank lines) so strict parsers accept it."""
    if not isinstance(text, str) or not text.strip():
        return text, False
    if _is_strict_srt_valid(text):
        return text, False

    norm = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.split("\n")
    ts_matches = []
    for idx, line in enumerate(lines):
        m = _SRT_TS_LINE_RE.match(line)
        if m:
            ts_matches.append((idx, m))
    if not ts_matches:
        return text, False

    header_starts = []
    for k, (ts_idx, _) in enumerate(ts_matches):
        prev_ts_idx = ts_matches[k - 1][0] if k > 0 else -1
        if ts_idx > 0 and (ts_idx - 1) > prev_ts_idx and lines[ts_idx - 1].strip().isdigit():
            header_starts.append(ts_idx - 1)
        else:
            header_starts.append(ts_idx)

    blocks = []
    for k, (ts_idx, m) in enumerate(ts_matches):
        end_idx = header_starts[k + 1] if (k + 1) < len(header_starts) else len(lines)
        body = list(lines[ts_idx + 1:end_idx])
        while body and not body[0].strip():
            body.pop(0)
        while body and not body[-1].strip():
            body.pop()
        start_ts = _format_srt_ts(m.group(1), m.group(2), m.group(3), m.group(4))
        end_ts = _format_srt_ts(m.group(5), m.group(6), m.group(7), m.group(8))
        trailing = (" " + m.group(9).strip()) if (m.group(9) and m.group(9).strip()) else ""
        cue_lines = [str(k + 1), f"{start_ts} --> {end_ts}{trailing}"] + body
        blocks.append("\n".join(cue_lines))

    repaired = "\n\n".join(blocks) + "\n"
    if _is_strict_srt_valid(repaired) and repaired != text:
        return repaired, True
    return text, False


def sanitize_srt_file(host_path):
    """Repairs a malformed .srt file on disk atomically in UTF-8 without touching valid files."""
    if not host_path or not str(host_path).lower().endswith(".srt") or not os.path.isfile(host_path):
        return False
    try:
        if os.path.getsize(host_path) > 10 * 1024 * 1024:
            return False
        with open(host_path, "rb") as fh:
            raw_bytes = fh.read()
    except Exception:
        return False

    raw_text = None
    for enc in ("utf-8", "cp1254", "latin-1"):
        try:
            raw_text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if raw_text is None:
        return False

    repaired, changed = sanitize_srt_text(raw_text)
    if not changed:
        return False

    tmp_path = f"{host_path}.podmedia.tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(repaired.encode("utf-8"))
        os.replace(tmp_path, host_path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        return False


def _is_external_bazarr_path(bazarr_path):
    p = str(bazarr_path or "").replace("\\", "/").strip()
    return p.startswith(("/movies_external/", "/tv_external/", "/series_external/"))


def _get_connected_disk_if_external():
    try:
        import podman_manager
        from disk_manager import disk_manager
        if podman_manager.get_containers_using_external_disk():
            return disk_manager.get_active_disk()
    except Exception:
        pass
    return None


def _map_bazarr_path_to_host(bazarr_path, active_disk=None):
    """Maps container-side Bazarr paths (/movies_external, /tv_external, /series_external, /movies, /tv, /series) to host paths."""
    import podman_manager

    p = str(bazarr_path or "").replace("\\", "/").strip()
    if not p:
        return ""

    ext_ok = bool(active_disk and active_disk.get("connected"))
    if p.startswith("/movies_external/"):
        if not ext_ok:
            return ""
        base = active_disk.get("movies_path") or (
            os.path.join(active_disk["media_path"], "movies") if active_disk.get("media_path") else ""
        )
        return os.path.join(base, p[len("/movies_external/"):].replace("/", os.sep)) if base else ""

    for ext_pref in ("/tv_external/", "/series_external/"):
        if p.startswith(ext_pref):
            if not ext_ok:
                return ""
            base = active_disk.get("series_path") or (
                os.path.join(active_disk["media_path"], "series") if active_disk.get("media_path") else ""
            )
            return os.path.join(base, p[len(ext_pref):].replace("/", os.sep)) if base else ""

    media_cfg = getattr(podman_manager, "MEDIA_DIR", "./media")
    local_base = os.path.abspath(os.path.join(PROJECT_ROOT, media_cfg)) if not os.path.isabs(media_cfg) else media_cfg
    if p.startswith("/movies/"):
        return os.path.join(local_base, "movies", p[len("/movies/"):].replace("/", os.sep))
    for loc_pref in ("/tv/", "/series/"):
        if p.startswith(loc_pref):
            return os.path.join(local_base, "series", p[len(loc_pref):].replace("/", os.sep))
    return ""


def repair_wanted_source_subtitles_in_bazarr(bazarr_key=None, active_disk=None):
    """Scans Bazarr's wanted movies/episodes and repairs malformed external .srt source files before translation."""
    key = bazarr_key or _read_bazarr_api_key()
    if not key:
        return {"checked": 0, "repaired": []}
    hdrs = {"X-API-KEY": key, "Accept": "application/json"}
    candidate_paths = []
    seen_paths = set()

    def _collect(subs):
        for s in (subs or []):
            if not isinstance(s, dict):
                continue
            sp = str(s.get("path") or "").strip()
            if sp and sp.lower().endswith(".srt") and sp not in seen_paths:
                seen_paths.add(sp)
                candidate_paths.append(sp)

    try:
        m_wanted = _http_json("http://127.0.0.1:6767/api/movies/wanted?length=200", headers=hdrs, timeout=8) or {}
        seen_rad = set()
        for row in (m_wanted.get("data") or []):
            rid = row.get("radarrId") if isinstance(row, dict) else None
            if rid is None or rid in seen_rad:
                continue
            seen_rad.add(rid)
            try:
                det = _http_json(f"http://127.0.0.1:6767/api/movies?radarrid[]={int(rid)}", headers=hdrs, timeout=8) or {}
                for m_item in (det.get("data") or []):
                    _collect(m_item.get("subtitles") if isinstance(m_item, dict) else [])
            except Exception:
                continue
    except Exception:
        pass

    try:
        e_wanted = _http_json("http://127.0.0.1:6767/api/episodes/wanted?length=200", headers=hdrs, timeout=8) or {}
        seen_ser = set()
        for row in (e_wanted.get("data") or []):
            sid = row.get("sonarrSeriesId") if isinstance(row, dict) else None
            if sid is None or sid in seen_ser:
                continue
            seen_ser.add(sid)
            try:
                det = _http_json(f"http://127.0.0.1:6767/api/episodes?seriesid[]={int(sid)}", headers=hdrs, timeout=10) or {}
                for ep_item in (det.get("data") or []):
                    _collect(ep_item.get("subtitles") if isinstance(ep_item, dict) else [])
            except Exception:
                continue
    except Exception:
        pass

    repaired = []
    checked = 0
    for sp in candidate_paths:
        host_p = _map_bazarr_path_to_host(sp, active_disk=active_disk)
        if not host_p:
            continue
        checked += 1
        if sanitize_srt_file(host_p):
            repaired.append(host_p)

    if repaired:
        print(f"🛠️ [BazarrSRT] Repaired {len(repaired)} malformed .srt source file(s).")
    return {"checked": checked, "repaired": repaired}


def _list_disk_sidecars(video_host_path):
    """Returns sidecar subtitle filenames next to video_host_path matching <stem>.<lang>.<ext>."""
    if not video_host_path or not os.path.exists(video_host_path):
        return []
    folder = os.path.dirname(video_host_path)
    stem = os.path.splitext(os.path.basename(video_host_path))[0].lower()
    if not stem or not os.path.isdir(folder):
        return []
    out = []
    try:
        for fn in os.listdir(folder):
            low = fn.lower()
            if low.endswith((".srt", ".ass", ".vtt")) and low.startswith(stem + "."):
                out.append(fn)
    except Exception:
        pass
    return out


def _trigger_bazarr_subtitle_sync(bazarr_key, params, timeout=None):
    qs = urllib.parse.urlencode(params)
    eff_timeout = float(timeout) if timeout is not None else (120.0 if params.get("action") == "translate" else 20.0)
    req = urllib.request.Request(
        f"http://127.0.0.1:6767/api/subtitles?{qs}",
        data=b"",
        headers={"X-API-KEY": bazarr_key, "Accept": "application/json"},
        method="PATCH",
    )
    with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
        return int(getattr(resp, "status", 200))


def _queue_unsynced_subtitles_in_bazarr(bazarr_key, max_batch=8):
    """Queues Bazarr ffsubsync catch-up jobs for downloaded non-embedded subtitles with score <= 96%
    that have not yet had a sync event recorded."""
    if not bazarr_key or max_batch <= 0:
        return []
    db_path = os.path.join(PROJECT_ROOT, "services", "tools", "bazarr", "config", "db", "bazarr.db")
    if not os.path.exists(db_path):
        return []

    encoded_path = urllib.parse.quote(db_path.replace(os.sep, "/"), safe="/:")
    candidates = []
    con = None
    for uri_flags in ("mode=ro", "mode=ro&immutable=1"):
        try:
            con = sqlite3.connect(f"file:{encoded_path}?{uri_flags}", uri=True, timeout=3)
            con.row_factory = sqlite3.Row
            m_rows = con.execute(
                """
                SELECT h.radarrId AS item_id, h.language, h.score, h.score_out_of,
                       h.subtitles_path, h.timestamp
                FROM table_history_movie h
                WHERE h.action IN (1, 2, 3)
                  AND lower(coalesce(h.provider, '')) != 'embeddedsubtitles'
                  AND coalesce(h.subtitles_path, '') != ''
                  AND h.timestamp = (
                      SELECT MAX(h2.timestamp) FROM table_history_movie h2
                      WHERE h2.radarrId = h.radarrId AND h2.language = h.language AND h2.action IN (1, 2, 3)
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM table_history_movie hs
                      WHERE hs.radarrId = h.radarrId AND hs.language = h.language
                        AND hs.action = 5 AND hs.timestamp >= h.timestamp
                  )
                ORDER BY h.timestamp DESC
                """
            ).fetchall()
            for r in m_rows:
                candidates.append(("movie", dict(r), 180.0))

            s_rows = con.execute(
                """
                SELECT h.sonarrEpisodeId AS item_id, h.language, h.score, h.score_out_of,
                       h.subtitles_path, h.timestamp
                FROM table_history h
                WHERE h.action IN (1, 2, 3)
                  AND lower(coalesce(h.provider, '')) != 'embeddedsubtitles'
                  AND coalesce(h.subtitles_path, '') != ''
                  AND h.timestamp = (
                      SELECT MAX(h2.timestamp) FROM table_history h2
                      WHERE h2.sonarrEpisodeId = h.sonarrEpisodeId AND h2.language = h.language AND h2.action IN (1, 2, 3)
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM table_history hs
                      WHERE hs.sonarrEpisodeId = h.sonarrEpisodeId AND hs.language = h.language
                        AND hs.action = 5 AND hs.timestamp >= h.timestamp
                  )
                ORDER BY h.timestamp DESC
                """
            ).fetchall()
            for r in s_rows:
                candidates.append(("episode", dict(r), 360.0))
            break
        except Exception:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
                con = None
    if con is not None:
        try:
            con.close()
        except Exception:
            pass

    if not candidates:
        return []

    st = load_state()
    attempted = list(st.get("synced_attempt_keys") or [])
    attempted_set = set(attempted)
    triggered = []

    for kind, row, default_max in candidates:
        if len(triggered) >= max_batch:
            break
        item_id = row.get("item_id")
        lang = str(row.get("language") or "").strip()
        sub_path = str(row.get("subtitles_path") or "").strip()
        ts = str(row.get("timestamp") or "").strip()
        score = row.get("score")
        if item_id is None or not lang or not sub_path or score is None:
            continue
        try:
            max_sc = float(row.get("score_out_of") or 0) or float(default_max)
            pct = (float(score) / max_sc) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if pct > 96.0:
            continue

        key = f"{kind}:{item_id}:{lang}:{ts}"
        if key in attempted_set:
            continue

        params = {
            "action": "sync",
            "id": int(item_id),
            "type": kind,
            "language": lang,
            "path": sub_path,
            "forced": "False",
            "hi": "False",
            "gss": "True",
            "no_fix_framerate": "False",
        }
        try:
            _trigger_bazarr_subtitle_sync(bazarr_key, params)
            triggered.append(key)
            attempted.append(key)
            attempted_set.add(key)
        except Exception:
            pass

    if triggered:
        save_state({"synced_attempt_keys": attempted[-500:]})
    return triggered


def sync_new_subtitles_to_plex(since_iso=None, refresh_wait=2.5, full_audit=True):
    """Reconciles Bazarr subtitles onto active Plex items (recent Bazarr history + full disk-to-Plex audit)
    and switches off broken on-demand OpenSubtitles tracks to local external .srt files."""
    import features
    import media_watcher
    import podman_manager
    from disk_manager import disk_manager

    if not _plex_sub_sync_lock.acquire(blocking=False):
        return {"status": "busy"}

    try:
        feats = features.get_features()
        if feats.get("media_server") != "plex" or not feats.get("enable_bazarr"):
            return {"status": "skipped", "reason": "disabled"}

        if podman_manager.get_container_mount_mode("media_center_plex") == "stub":
            return {"status": "skipped", "reason": "plex_stub_mode"}

        hdrs = dict(media_watcher._plex_headers() or {})
        hdrs["Accept"] = "application/json"
        if not hdrs.get("X-Plex-Token"):
            return {"status": "skipped", "reason": "plex_token_missing"}

        try:
            sec_resp = _http_json("http://127.0.0.1:32400/library/sections", headers=hdrs, timeout=5) or {}
        except Exception:
            return {"status": "skipped", "reason": "plex_offline"}

        sections = (sec_resp.get("MediaContainer") or {}).get("Directory") or []
        movie_secs = [s.get("key") for s in sections if isinstance(s, dict) and s.get("type") == "movie" and s.get("key")]
        show_secs = [s.get("key") for s in sections if isinstance(s, dict) and s.get("type") == "show" and s.get("key")]

        db_path = os.path.join(PROJECT_ROOT, "services", "tools", "bazarr", "config", "db", "bazarr.db")
        has_db = os.path.exists(db_path)
        if not has_db and not full_audit:
            return {"status": "skipped", "reason": "bazarr_db_missing"}

        st = load_state()
        cutoff_iso = str(since_iso or st.get("last_plex_sub_sync_iso") or "").strip()
        if not cutoff_iso:
            cutoff_iso = (datetime.now() - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S")

        movie_rows = []
        episode_rows = []
        if has_db:
            encoded_path = urllib.parse.quote(db_path.replace(os.sep, "/"), safe="/:")
            con = None
            for uri_flags in ("mode=ro", "mode=ro&immutable=1"):
                try:
                    con = sqlite3.connect(f"file:{encoded_path}?{uri_flags}", uri=True, timeout=3)
                    con.row_factory = sqlite3.Row
                    movie_rows = [
                        dict(r) for r in con.execute(
                            """
                            SELECT m.radarrId, m.title, m.imdbId, m.tmdbId, m.path AS video_path,
                                   MAX(h.timestamp) AS ts
                            FROM table_history_movie h
                            JOIN table_movies m ON m.radarrId = h.radarrId
                            WHERE h.action IN (1, 2, 3, 5, 6) AND h.timestamp > ?
                            GROUP BY m.radarrId
                            ORDER BY ts ASC
                            """,
                            (cutoff_iso,),
                        ).fetchall()
                    ]
                    episode_rows = [
                        dict(r) for r in con.execute(
                            """
                            SELECT s.sonarrSeriesId, s.title AS show_title, s.imdbId, s.tvdbId,
                                   e.sonarrEpisodeId, e.season, e.episode, e.path AS video_path,
                                   MAX(h.timestamp) AS ts
                            FROM table_history h
                            JOIN table_shows s ON s.sonarrSeriesId = h.sonarrSeriesId
                            JOIN table_episodes e ON e.sonarrEpisodeId = h.sonarrEpisodeId
                            WHERE h.action IN (1, 2, 3, 5, 6) AND h.timestamp > ?
                            GROUP BY e.sonarrEpisodeId
                            ORDER BY ts ASC
                            """,
                            (cutoff_iso,),
                        ).fetchall()
                    ]
                    break
                except Exception:
                    if con is not None:
                        try:
                            con.close()
                        except Exception:
                            pass
                        con = None
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

        refreshed_rks = []
        refreshed_set = set()
        switch_candidate_rks = []
        matched_timestamps = []
        refreshed_movies = 0
        refreshed_episodes = 0

        all_movie_items = []
        by_imdb, by_tmdb, by_base, by_title = {}, {}, {}, {}
        if (movie_rows or full_audit) and movie_secs:
            for sec_id in movie_secs:
                try:
                    all_m = _http_json(
                        f"http://127.0.0.1:32400/library/sections/{sec_id}/all?includeGuids=1",
                        headers=hdrs,
                        timeout=10,
                    ) or {}
                    for item in ((all_m.get("MediaContainer") or {}).get("Metadata") or []):
                        rk = str(item.get("ratingKey") or "").strip()
                        if not rk:
                            continue
                        all_movie_items.append(item)
                        for g in _extract_plex_guids(item):
                            if g.startswith("imdb://"):
                                by_imdb.setdefault(g[7:], rk)
                            elif g.startswith("tmdb://"):
                                by_tmdb.setdefault(g[7:], rk)
                        t = str(item.get("title") or "").strip().lower()
                        if t:
                            by_title.setdefault(t, rk)
                        for med in (item.get("Media") or []):
                            for part in (med.get("Part") or []):
                                pf = str(part.get("file") or "").strip()
                                if pf:
                                    by_base.setdefault(os.path.basename(pf).lower(), rk)
                except Exception:
                    pass

            for mr in movie_rows:
                rk = None
                imdb_val = _norm_guid_token(mr.get("imdbId"))
                if imdb_val:
                    imdb_tok = imdb_val if imdb_val.startswith("tt") else f"tt{imdb_val}"
                    rk = by_imdb.get(imdb_tok)
                if not rk and mr.get("tmdbId"):
                    rk = by_tmdb.get(str(mr.get("tmdbId")).strip().lower())
                if not rk and mr.get("video_path"):
                    rk = by_base.get(os.path.basename(str(mr.get("video_path"))).lower())
                if not rk and mr.get("title"):
                    rk = by_title.get(str(mr.get("title")).strip().lower())
                if rk:
                    if rk not in refreshed_set:
                        try:
                            _http_json(f"http://127.0.0.1:32400/library/metadata/{rk}/refresh", headers=hdrs, method="PUT", timeout=8)
                            refreshed_rks.append(rk)
                            refreshed_set.add(rk)
                            refreshed_movies += 1
                        except Exception:
                            pass
                    if mr.get("ts"):
                        matched_timestamps.append(str(mr["ts"]))

        all_show_items = []
        show_by_imdb, show_by_tvdb, show_by_title = {}, {}, {}
        leaves_raw_cache = {}
        leaves_map_cache = {}
        if (episode_rows or full_audit) and show_secs:
            for sec_id in show_secs:
                try:
                    all_s = _http_json(
                        f"http://127.0.0.1:32400/library/sections/{sec_id}/all?includeGuids=1",
                        headers=hdrs,
                        timeout=10,
                    ) or {}
                    for item in ((all_s.get("MediaContainer") or {}).get("Metadata") or []):
                        rk = str(item.get("ratingKey") or "").strip()
                        if not rk:
                            continue
                        all_show_items.append(item)
                        for g in _extract_plex_guids(item):
                            if g.startswith("imdb://"):
                                show_by_imdb.setdefault(g[7:], rk)
                            elif g.startswith("tvdb://"):
                                show_by_tvdb.setdefault(g[7:], rk)
                        t = str(item.get("title") or "").strip().lower()
                        if t:
                            show_by_title.setdefault(t, rk)
                except Exception:
                    pass

            def _get_show_leaves(show_rk):
                if show_rk not in leaves_raw_cache:
                    leaf_list = []
                    ep_by_se, ep_by_base = {}, {}
                    try:
                        leaves = _http_json(
                            f"http://127.0.0.1:32400/library/metadata/{show_rk}/allLeaves",
                            headers=hdrs,
                            timeout=10,
                        ) or {}
                        for leaf in ((leaves.get("MediaContainer") or {}).get("Metadata") or []):
                            ep_rk = str(leaf.get("ratingKey") or "").strip()
                            if not ep_rk:
                                continue
                            leaf_list.append(leaf)
                            p_idx = leaf.get("parentIndex")
                            e_idx = leaf.get("index")
                            if p_idx is not None and e_idx is not None:
                                ep_by_se.setdefault((int(p_idx), int(e_idx)), ep_rk)
                            for med in (leaf.get("Media") or []):
                                for part in (med.get("Part") or []):
                                    pf = str(part.get("file") or "").strip()
                                    if pf:
                                        ep_by_base.setdefault(os.path.basename(pf).lower(), ep_rk)
                    except Exception:
                        pass
                    leaves_raw_cache[show_rk] = leaf_list
                    leaves_map_cache[show_rk] = (ep_by_se, ep_by_base)
                return leaves_raw_cache[show_rk], leaves_map_cache[show_rk]

            for er in episode_rows:
                show_rk = None
                imdb_val = _norm_guid_token(er.get("imdbId"))
                if imdb_val:
                    imdb_tok = imdb_val if imdb_val.startswith("tt") else f"tt{imdb_val}"
                    show_rk = show_by_imdb.get(imdb_tok)
                if not show_rk and er.get("tvdbId"):
                    show_rk = show_by_tvdb.get(str(er.get("tvdbId")).strip().lower())
                if not show_rk and er.get("show_title"):
                    show_rk = show_by_title.get(str(er.get("show_title")).strip().lower())
                if not show_rk:
                    continue

                _, (ep_by_se, ep_by_base) = _get_show_leaves(show_rk)
                ep_rk = None
                if er.get("video_path"):
                    ep_rk = ep_by_base.get(os.path.basename(str(er.get("video_path"))).lower())
                if not ep_rk and er.get("season") is not None and er.get("episode") is not None:
                    ep_rk = ep_by_se.get((int(er["season"]), int(er["episode"])))
                if ep_rk:
                    if ep_rk not in refreshed_set:
                        try:
                            _http_json(f"http://127.0.0.1:32400/library/metadata/{ep_rk}/refresh", headers=hdrs, method="PUT", timeout=8)
                            refreshed_rks.append(ep_rk)
                            refreshed_set.add(ep_rk)
                            refreshed_episodes += 1
                        except Exception:
                            pass
                    if er.get("ts"):
                        matched_timestamps.append(str(er["ts"]))

        if full_audit:
            active_disk = disk_manager.get_active_disk()
            audit_targets = []
            for m_it in all_movie_items:
                mrk = str(m_it.get("ratingKey") or "").strip()
                if mrk and mrk not in refreshed_set:
                    audit_targets.append(("movie", mrk))
            for s_it in all_show_items:
                srk = str(s_it.get("ratingKey") or "").strip()
                if not srk:
                    continue
                leaves_list, _ = _get_show_leaves(srk)
                for lf in leaves_list:
                    erk = str(lf.get("ratingKey") or "").strip()
                    if erk and erk not in refreshed_set:
                        audit_targets.append(("episode", erk))

            for kind, rk in audit_targets:
                if rk in refreshed_set:
                    continue
                try:
                    meta = _http_json(f"http://127.0.0.1:32400/library/metadata/{rk}", headers=hdrs, timeout=6) or {}
                    item = ((meta.get("MediaContainer") or {}).get("Metadata") or [None])[0]
                    if not isinstance(item, dict):
                        continue
                    need_refresh = False
                    need_switch = False
                    for med in (item.get("Media") or []):
                        for part in (med.get("Part") or []):
                            host_path = _map_plex_path_to_host(part.get("file"), active_disk=active_disk)
                            disk_srts = _list_disk_sidecars(host_path)
                            streams = [s for s in (part.get("Stream") or []) if int(s.get("streamType") or 0) == 3]
                            plex_ext = [
                                s for s in streams
                                if (not s.get("providerTitle"))
                                and str(s.get("key") or "").startswith("/library/streams/")
                            ]
                            plex_ondemand_sel = [s for s in streams if s.get("selected") and s.get("providerTitle")]
                            if disk_srts and len(disk_srts) > len(plex_ext):
                                need_refresh = True
                            elif plex_ondemand_sel and plex_ext:
                                need_switch = True
                    if need_refresh:
                        _http_json(f"http://127.0.0.1:32400/library/metadata/{rk}/refresh", headers=hdrs, method="PUT", timeout=8)
                        refreshed_rks.append(rk)
                        refreshed_set.add(rk)
                        if kind == "movie":
                            refreshed_movies += 1
                        else:
                            refreshed_episodes += 1
                    elif need_switch and rk not in switch_candidate_rks:
                        switch_candidate_rks.append(rk)
                except Exception:
                    pass

        switched_streams = _prefer_local_external_subtitles_in_plex(refreshed_rks, hdrs, refresh_wait=refresh_wait)
        clean_switch_cands = [rk for rk in switch_candidate_rks if rk not in refreshed_set]
        if clean_switch_cands:
            switched_streams += _prefer_local_external_subtitles_in_plex(clean_switch_cands, hdrs, refresh_wait=0)

        if matched_timestamps:
            max_ts = max(matched_timestamps)
            if max_ts > str(st.get("last_plex_sub_sync_iso") or ""):
                save_state({"last_plex_sub_sync_iso": max_ts})

        if refreshed_movies or refreshed_episodes or switched_streams:
            print(
                f"🔄 [PlexSubSync] Refreshed {refreshed_movies} movie(s) & {refreshed_episodes} episode(s); "
                f"switched {switched_streams} subtitle stream(s) to local external .srt."
            )
        return {
            "status": "ok",
            "refreshed_movies": refreshed_movies,
            "refreshed_episodes": refreshed_episodes,
            "switched_streams": switched_streams,
        }
    finally:
        _plex_sub_sync_lock.release()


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
    video_was_active = False
    cleanup_done = False
    bazarr_key = ""
    status_label = "error"
    summary_msg = ""
    err_msg = ""

    try:
        aborted_early = False
        try:
            running = container_runtime.list_running_containers("media_center_")
            bazarr_was_running = ("media_center_bazarr" in running)
            active_disk = disk_manager.get_active_disk()
            disk_was_connected = bool(active_disk and active_disk.get("connected"))
            video_ext_containers = [
                c for c in podman_manager.get_containers_using_external_disk(running_names=running)
                if c in ("media_center_plex", "media_center_jellyfin")
            ]
            video_was_active = bool(video_ext_containers)

            yield "[*] Harici arşiv diski Bazarr altyazı bakımı için kontrol ediliyor...\n"
            if not disk_was_connected:
                if disk_manager.wake_all_external_drives():
                    yield "[+] Harici arşiv diski uyandırılıyor...\n"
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
                aborted_early = True

            if not aborted_early:
                for log in podman_manager.ensure_podman_machine():
                    yield log
                for log in podman_manager.ensure_network():
                    yield log

                services_dir = os.path.join(PROJECT_ROOT, "services")
                tools_dir = os.path.join(services_dir, "tools")
                keep_external_arr = bool(video_ext_containers) or (podman_manager.get_disk_wake_policy() == "always")

                # Prepare Radarr/Sonarr (stub when Video mode is off) and auto-heal crashed containers
                for log in _ensure_arr_services_ready(
                    running,
                    tools_dir,
                    temp_started,
                    keep_external_arr=keep_external_arr,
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
                    aborted_early = True

            if not aborted_early:
                bazarr_key = _read_bazarr_api_key()
                if not bazarr_key:
                    err_msg = "Bazarr API anahtarı bulunamadı."
                    yield f"[X] {err_msg}\n"
                    aborted_early = True

            if not aborted_early:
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

                try:
                    rep_res = repair_wanted_source_subtitles_in_bazarr(
                        bazarr_key=bazarr_key,
                        active_disk=disk_manager.get_active_disk(),
                    )
                    if rep_res.get("repaired"):
                        yield f"[*] Bozuk kaynak altyazı dosyaları onarıldı ({len(rep_res['repaired'])} dosya)...\n"
                except Exception:
                    pass

                # Stage 3: Search missing archive subtitles sequentially (skip auto-upgrade to avoid Bazarr overwrite/rate-limit loops)
                stage3_candidates = (
                    "wanted_search_missing_subtitles_movies",
                    "wanted_search_missing_subtitles_series",
                    "search_wanted_subtitles",
                )
                stage3_ids = [tid for tid in stage3_candidates if tid in available_tasks] if available_tasks else [
                    "wanted_search_missing_subtitles_movies",
                    "wanted_search_missing_subtitles_series",
                ]
                if stage3_ids and not timed_out and time.time() < deadline:
                    yield f"[+] Aşama 3/3: Eksik arşiv altyazıları aranıyor/senkronize ediliyor ({', '.join(stage3_ids)})...\n"
                    for tid in stage3_ids:
                        if timed_out or time.time() >= deadline:
                            break
                        trig3, fin3, errs3 = _run_task_stage(
                            bazarr_key,
                            [tid],
                            available_tasks,
                            deadline,
                            poll_interval=poll_interval,
                        )
                        executed_tasks.extend(trig3)
                        for err in errs3:
                            yield f"[!] Görev uyarısı ({err})\n"
                        if not fin3:
                            timed_out = True

                # Wait for Bazarr's async jobs_queue (ffsubsync workers spawned by Stage 3 downloads) before catch-ups
                if not timed_out and time.time() < deadline:
                    try:
                        queued_jobs = _get_active_bazarr_jobs(bazarr_key)
                    except Exception:
                        queued_jobs = []
                    if queued_jobs:
                        yield f"[*] Kuyruktaki Bazarr/ffsubsync senkronizasyon işlerinin bitmesi bekleniyor ({len(queued_jobs)} iş)...\n"
                    if not _wait_for_bazarr_jobs_queue(bazarr_key, deadline, poll_interval=poll_interval):
                        timed_out = True

                # Stage 4 (Fallback Translation catch-up BEFORE slow ffsubsync): translate archive items missing target lang
                if (not timed_out) and ((deadline - time.time()) > 60 or float(max_wait) < 60):
                    tr_meta = {}
                    try:
                        tr_queued = _queue_fallback_translations_in_bazarr(
                            bazarr_key,
                            max_batch=None,
                            deadline=deadline,
                            poll_interval=poll_interval,
                            meta_out=tr_meta,
                        )
                    except Exception:
                        tr_queued = []
                    if tr_queued:
                        yield f"[+] Eksik arşiv altyazıları kaynak dilden çevriliyor ({len(tr_queued)} öğe)...\n"
                        if (not tr_meta.get("sequential")) and (not _wait_for_bazarr_jobs_queue(bazarr_key, deadline, poll_interval=poll_interval)):
                            timed_out = True
                    if tr_meta.get("rate_limited"):
                        yield "[!] Gemini API hız/kota sınırına (429/503) ulaşıldı; kalan çeviriler sonraki taramaya bırakıldı.\n"

                # Stage 5: Catch-up ffsubsync for previously downloaded archive subtitles with score <= 96% that were never synced
                if (not timed_out) and ((deadline - time.time()) > 60 or float(max_wait) < 60):
                    try:
                        catchup = _queue_unsynced_subtitles_in_bazarr(bazarr_key, max_batch=8)
                    except Exception:
                        catchup = []
                    if catchup:
                        yield f"[+] Aşama 4/4: Senkronize edilmemiş arşiv altyazıları hizalanıyor ({len(catchup)} öğe)...\n"
                        if not _wait_for_bazarr_jobs_queue(bazarr_key, deadline, poll_interval=poll_interval):
                            timed_out = True

                if not timed_out and time.time() < deadline and (not available_tasks or "check_health" in available_tasks):
                    try:
                        _trigger_bazarr_task(bazarr_key, "check_health")
                    except Exception:
                        pass

                if "media_center_plex" in container_runtime.list_running_containers("media_center_"):
                    try:
                        sub_sync_res = sync_new_subtitles_to_plex(
                            refresh_wait=min(2.5, max(0.05, float(poll_interval) * 2.0)),
                            full_audit=True,
                        )
                        tot_ref = int(sub_sync_res.get("refreshed_movies", 0)) + int(sub_sync_res.get("refreshed_episodes", 0))
                        switched_cnt = int(sub_sync_res.get("switched_streams", 0))
                        if tot_ref > 0 or switched_cnt > 0:
                            yield f"[*] Plex altyazı listesi güncellendi ({tot_ref} öğe yenilendi, {switched_cnt} yerel altyazı seçildi).\n"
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

        # Normal yielding teardown (outside finally: so GeneratorExit never causes RuntimeError)
        running_now = container_runtime.list_running_containers("media_center_")
        ps_failed_transient = (not running_now) and bazarr_was_running
        cur_other_ext = [
            c for c in podman_manager.get_containers_using_external_disk(running_names=running_now)
            if c != "media_center_bazarr"
        ]
        policy = podman_manager.get_disk_wake_policy()
        keep_external = bool(cur_other_ext) or (ps_failed_transient and video_was_active) or (policy == "always")
        tools_dir = os.path.join(PROJECT_ROOT, "services", "tools")

        if (not keep_external) and (not ps_failed_transient):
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
            if (not bazarr_was_running) and (not ps_failed_transient) and ("media_center_bazarr" in container_runtime.list_running_containers("media_center_")):
                yield "[-] Geçici Bazarr konteyneri kapatılıyor...\n"
                container_runtime.stop_containers(["media_center_bazarr"], timeout_sec=8)
            yield "[i] Başka bir servis harici diski kullandığı için disk açık bırakıldı.\n"

        cleanup_done = True
    finally:
        # Strict non-yielding finally block: safe against GeneratorExit on SSE disconnect
        try:
            if (not cleanup_done) and temp_started:
                try:
                    still_up = sorted(c for c in temp_started if c in container_runtime.list_running_containers("media_center_"))
                    if still_up:
                        container_runtime.stop_containers(still_up, timeout_sec=10)
                except Exception:
                    pass
            try:
                save_state({
                    "last_run_ts": int(time.time()),
                    "last_status": status_label,
                    "last_summary": summary_msg,
                    "last_error": err_msg,
                })
            except Exception:
                pass
        except Exception as cleanup_exc:
            print("Warning cleaning up after Bazarr archive scan:", cleanup_exc)
        finally:
            _scan_lock.release()


def run_scheduled_archive_scan(force=False):
    """Non-blocking wrapper used by MediaWatcher's background scheduler."""
    logs = []
    for line in run_archive_subtitle_scan_gen(force=force):
        logs.append(line)
    return {"logs": "".join(logs), **get_archive_status()}
