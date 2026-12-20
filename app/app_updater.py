import os
import re
import sys
import json
import time
import shutil
import zipfile
import tempfile
import threading
import subprocess
import configparser
import urllib.error
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")
VERSION_FILE = os.path.join(PROJECT_ROOT, "VERSION")
DEFAULT_REPO = "semudu/podmedia"
REMOTE_CACHE_TTL = 21600  # 6 hours
SELF_RESTART_MARKER = "PODMEDIA_SELF_RESTART"

_cache = {"ts": 0.0, "data": None}
_checker_started = False
_checker_lock = threading.Lock()

_SEMVER_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


def _subproc_kwargs():
    try:
        import podman_manager
        return podman_manager.subproc_kwargs()
    except Exception:
        if os.name == "nt":
            return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
        return {}


def clear_cache():
    """Clears cached remote PodMedia application update check result."""
    _cache["ts"] = 0.0
    _cache["data"] = None


def parse_semver(ver):
    """Parses '1.2.3' or 'v1.2.3' into a 3-int tuple, or returns None if invalid."""
    raw = str(ver or "").strip()
    m = _SEMVER_RE.match(raw)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def is_newer_version(candidate, current):
    """Returns True when numeric semver candidate is strictly newer than current."""
    c_t = parse_semver(candidate)
    cur_t = parse_semver(current)
    if c_t is None or cur_t is None:
        return False
    return c_t > cur_t


def _highest_version(*versions):
    best = None
    best_str = "1.0.0"
    for v in versions:
        cleaned = str(v or "").strip().lstrip("vV")
        parsed = parse_semver(cleaned)
        if parsed is not None and (best is None or parsed > best):
            best = parsed
            best_str = cleaned
    return best_str


def get_current_version():
    """Reads PodMedia's local VERSION file cleanly (supports frozen bundles and source checkouts)."""
    candidates = [VERSION_FILE]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "VERSION"))
    for p in candidates:
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as fp:
                    val = fp.read().strip().lstrip("vV")
                if parse_semver(val) is not None:
                    return val
            except Exception:
                pass
    return "1.0.0"


def get_repo():
    """Returns configured GitHub 'owner/repo' string, or empty string if disabled."""
    env_repo = os.environ.get("PODMEDIA_APP_REPO", "").strip()
    if env_repo:
        return "" if env_repo.lower() in ("off", "none", "disabled") else env_repo
    if os.path.exists(CONFIG_FILE):
        try:
            cfg = configparser.ConfigParser()
            cfg.read(CONFIG_FILE, encoding="utf-8")
            val = cfg.get("updates", "app_repo", fallback="").strip()
            if val:
                return "" if val.lower() in ("off", "none", "disabled") else val
        except Exception:
            pass
    return DEFAULT_REPO


def detect_install_mode():
    """Detects how PodMedia is installed: 'frozen', 'git', or 'archive'."""
    if getattr(sys, "frozen", False):
        return "frozen"
    if os.path.exists(os.path.join(PROJECT_ROOT, ".git")) and shutil.which("git"):
        return "git"
    return "archive"


def get_local_commit():
    """Returns short HEAD commit hash for git installs, else empty string."""
    if detect_install_mode() != "git":
        return ""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            **_subproc_kwargs(),
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def check_app_update(force=False, timeout=5):
    """Checks upstream GitHub repository for PodMedia app updates (6h read-only cache, zero telemetry)."""
    now = time.time()
    if not force and _cache["data"] is not None and (now - _cache["ts"] < REMOTE_CACHE_TTL):
        return dict(_cache["data"])

    current_version = get_current_version()
    repo = get_repo()
    mode = detect_install_mode()
    can_self_update = mode in ("git", "archive")
    local_commit = get_local_commit()

    result = {
        "current_version": current_version,
        "latest_version": current_version,
        "local_commit": local_commit,
        "remote_commit": local_commit,
        "commits_behind": 0,
        "update_available": False,
        "install_mode": mode,
        "can_self_update": can_self_update,
        "release_url": f"https://github.com/{repo}/releases" if repo else "",
        "release_notes": "",
        "published_at": "",
        "checked_at": int(now),
        "error": "",
    }

    if not repo:
        _cache["ts"] = now
        _cache["data"] = dict(result)
        return result

    remote_ver = ""
    errors = []

    # 1. Primary lightweight unauthenticated check: raw main VERSION file
    try:
        req = urllib.request.Request(
            f"https://raw.githubusercontent.com/{repo}/main/VERSION",
            headers={"User-Agent": f"PodMedia/{current_version}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_v = resp.read().decode("utf-8", errors="ignore").strip().lstrip("vV")
            if parse_semver(raw_v) is not None:
                remote_ver = raw_v
    except Exception as exc:
        errors.append(str(exc))

    # 2. Optional GitHub Release metadata (404 before first GitHub Release is completely normal)
    rel_ver = ""
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases/latest",
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"PodMedia/{current_version}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        if isinstance(rel, dict):
            tag = str(rel.get("tag_name") or "").strip().lstrip("vV")
            if parse_semver(tag) is not None:
                rel_ver = tag
            if rel.get("html_url"):
                result["release_url"] = str(rel["html_url"]).strip()
            result["published_at"] = str(rel.get("published_at") or "").strip()[:10]
            body = str(rel.get("body") or "").strip()
            if body:
                result["release_notes"] = body[:500]
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            errors.append(f"HTTP {exc.code}")
    except Exception as exc:
        errors.append(str(exc))

    # 3. For git installs on explicit refresh, inspect origin/main commits ahead
    commits_behind = 0
    if mode == "git" and force:
        try:
            subprocess.run(
                ["git", "fetch", "--quiet", "origin", "main"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=8,
                **_subproc_kwargs(),
            )
            cnt_res = subprocess.run(
                ["git", "rev-list", "--count", "HEAD..origin/main"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=5,
                **_subproc_kwargs(),
            )
            if cnt_res.returncode == 0 and cnt_res.stdout.strip().isdigit():
                commits_behind = int(cnt_res.stdout.strip())
            sha_res = subprocess.run(
                ["git", "rev-parse", "--short", "origin/main"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=5,
                **_subproc_kwargs(),
            )
            if sha_res.returncode == 0 and sha_res.stdout.strip():
                result["remote_commit"] = sha_res.stdout.strip()
        except Exception:
            pass

    latest_ver = _highest_version(current_version, remote_ver, rel_ver)
    result["latest_version"] = latest_ver
    result["commits_behind"] = commits_behind
    result["update_available"] = bool(is_newer_version(latest_ver, current_version) or commits_behind > 0)

    if not remote_ver and not rel_ver and errors:
        result["error"] = errors[0]

    _cache["ts"] = now
    _cache["data"] = dict(result)
    return result


def start_app_update_checker():
    """Starts background read-only daemon thread checking PodMedia app updates every 6 hours."""
    global _checker_started
    with _checker_lock:
        if _checker_started:
            return
        _checker_started = True

    def _loop():
        time.sleep(25)
        while True:
            try:
                check_app_update(force=False, timeout=6)
            except Exception:
                pass
            time.sleep(REMOTE_CACHE_TTL)

    threading.Thread(target=_loop, daemon=True).start()


def _safe_copy_archive_updates(src_root):
    """Copies only tracked code/docs/compose files from extracted archive without touching user state."""
    safe_dirs = ("app", "scripts", "docs", "skills", "tests")
    safe_root_files = (
        "setup.py",
        "VERSION",
        "versions.json",
        "requirements.txt",
        "config.properties.example",
        "README.md",
        "README.tr.md",
        "AGENTS.md",
        "PRIVACY.md",
        "SECURITY.md",
        "THIRD_PARTY_NOTICES.md",
        "llms.txt",
    )

    for rel_dir in safe_dirs:
        s_dir = os.path.join(src_root, rel_dir)
        d_dir = os.path.join(PROJECT_ROOT, rel_dir)
        if os.path.isdir(s_dir):
            shutil.copytree(s_dir, d_dir, dirs_exist_ok=True)

    for fname in safe_root_files:
        s_file = os.path.join(src_root, fname)
        if os.path.isfile(s_file):
            shutil.copy2(s_file, os.path.join(PROJECT_ROOT, fname))

    # Refresh only compose manifests and *.example templates inside services/
    src_services = os.path.join(src_root, "services")
    if os.path.isdir(src_services):
        for root, _, files in os.walk(src_services):
            rel = os.path.relpath(root, src_root)
            for fname in files:
                if fname == "compose.yaml" or fname.endswith(".example"):
                    dest_dir = os.path.join(PROJECT_ROOT, rel)
                    os.makedirs(dest_dir, exist_ok=True)
                    shutil.copy2(os.path.join(root, fname), os.path.join(dest_dir, fname))


def apply_app_update_gen():
    """Streaming generator that updates PodMedia application files safely and signals self-restart."""
    mode = detect_install_mode()
    repo = get_repo()

    yield f"[*] PodMedia uygulama güncellemesi başlatılıyor (mod: {mode})...\n"

    if mode == "frozen":
        rel_url = f"https://github.com/{repo}/releases/latest" if repo else "https://github.com/semudu/podmedia/releases"
        yield "[!] Taşınabilir (.exe) kurulumda uygulama kendini doğrudan üzerine yazamaz.\n"
        yield f"[i] Lütfen yeni sürümü indirip kurun: {rel_url}\n"
        return

    if not repo and mode == "archive":
        yield "[!] Güncelleme deposu devre dışı.\n"
        return

    if mode == "git":
        try:
            st_res = subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=no"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
                **_subproc_kwargs(),
            )
            if st_res.returncode != 0:
                yield f"[X] Git durum kontrolü başarısız: {st_res.stderr.strip()}\n"
                return
            if st_res.stdout.strip():
                yield "[X] Çalışma dizininde kaydedilmemiş yerel değişiklikler var; veri kaybını önlemek için güncelleme durduruldu.\n"
                return

            yield "[*] Git deposu origin/main ile güncelleniyor...\n"
            f_res = subprocess.run(
                ["git", "fetch", "origin", "main"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=30,
                **_subproc_kwargs(),
            )
            if f_res.returncode != 0:
                yield f"[X] git fetch hatası: {(f_res.stderr or f_res.stdout).strip()}\n"
                return

            p_res = subprocess.run(
                ["git", "pull", "--ff-only", "origin", "main"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=60,
                **_subproc_kwargs(),
            )
            if p_res.returncode != 0:
                yield f"[X] git pull hatası: {(p_res.stderr or p_res.stdout).strip()}\n"
                return
            if p_res.stdout.strip():
                yield f"    {p_res.stdout.strip()}\n"
        except Exception as exc:
            yield f"[X] Git güncelleme hatası: {exc}\n"
            return

    else:
        # Archive install (no .git): download zipball of main branch and extract safely
        zip_url = f"https://github.com/{repo}/archive/refs/heads/main.zip"
        yield f"[*] Kaynak paketi indiriliyor: {zip_url}\n"
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = os.path.join(tmpdir, "podmedia-main.zip")
            try:
                req = urllib.request.Request(zip_url, headers={"User-Agent": f"PodMedia/{get_current_version()}"})
                with urllib.request.urlopen(req, timeout=45) as resp, open(zip_path, "wb") as out_fp:
                    shutil.copyfileobj(resp, out_fp)
            except Exception as exc:
                yield f"[X] Paket indirilemedi: {exc}\n"
                return

            extract_dir = os.path.join(tmpdir, "extract")
            os.makedirs(extract_dir, exist_ok=True)
            try:
                with zipfile.ZipFile(zip_path, "r") as zf:
                    base_abs = os.path.abspath(extract_dir)
                    for member in zf.namelist():
                        dest_abs = os.path.abspath(os.path.join(extract_dir, member))
                        if not (dest_abs == base_abs or dest_abs.startswith(base_abs + os.sep)):
                            raise ValueError(f"Unsafe path in archive: {member}")
                    zf.extractall(extract_dir)
            except Exception as exc:
                yield f"[X] Arşiv doğrulama/açma hatası: {exc}\n"
                return

            # Locate root folder inside zip containing app/app.py & VERSION
            src_root = None
            candidates = [extract_dir] + [os.path.join(extract_dir, d) for d in os.listdir(extract_dir)]
            for cand in candidates:
                if os.path.isfile(os.path.join(cand, "app", "app.py")) and os.path.isfile(os.path.join(cand, "VERSION")):
                    src_root = cand
                    break

            if not src_root:
                yield "[X] İndirilen pakette geçerli PodMedia dosya yapısı bulunamadı.\n"
                return

            yield "[*] Kullanıcı ayarları korunarak uygulama dosyaları güncelleniyor...\n"
            _safe_copy_archive_updates(src_root)

    # Refresh lightweight Python dependencies (non-fatal if offline or no pip)
    req_file = os.path.join(PROJECT_ROOT, "requirements.txt")
    if os.path.isfile(req_file):
        try:
            pip_res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", req_file, "--quiet"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=60,
                **_subproc_kwargs(),
            )
            if pip_res.returncode != 0:
                yield "[!] Bağımlılık kontrolü uyarı ile geçti (mevcut paketlerle devam ediliyor).\n"
        except Exception:
            yield "[!] Bağımlılık kontrolü atlandı.\n"

    clear_cache()
    try:
        import image_manager
        image_manager.clear_status_cache()
        image_manager.clear_remote_cache()
    except Exception:
        pass

    new_ver = get_current_version()
    yield f"[✓] PodMedia v{new_ver} hazır. Web arayüzü yeniden başlatılıyor (çalışan konteynerler etkilenmez)...\n"
    yield f"{SELF_RESTART_MARKER}\n"


def apply_app_update():
    """Synchronous helper running apply_app_update_gen and reporting restart status."""
    lines = []
    restarting = False
    for line in apply_app_update_gen():
        clean = str(line or "").strip()
        if clean == SELF_RESTART_MARKER:
            restarting = True
        else:
            lines.append(line)
    log_text = "".join(lines)
    ok = restarting and ("[X]" not in log_text)
    return {
        "status": "ok" if ok else "error",
        "restarting": restarting,
        "version": get_current_version(),
        "log": log_text,
    }
