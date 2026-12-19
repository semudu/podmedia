#!/usr/bin/env python3
"""
Checks upstream stable releases for all pinned PodMedia services, optionally verifies
multi-arch manifests and container startup smoke tests, and syncs versions.json +
services/**/compose.yaml defaults.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSIONS_FILE = os.path.join(PROJECT_ROOT, "versions.json")
COMPOSE_FILES = [
    os.path.join(PROJECT_ROOT, "services", "plex", "compose.yaml"),
    os.path.join(PROJECT_ROOT, "services", "jellyfin", "compose.yaml"),
    os.path.join(PROJECT_ROOT, "services", "tools", "compose.yaml"),
    os.path.join(PROJECT_ROOT, "services", "tools", "vpn", "compose.yaml"),
]

_UNSTABLE_TOKENS = (
    "latest",
    "nightly",
    "develop",
    "beta",
    "alpha",
    "-rc",
    "deprecated",
    "preview",
    "pr-",
    "sha-",
    "arm64",
    "amd64",
    "libtorrentv1",
)

_GH_REPOS = {
    "flaresolverr": "FlareSolverr/FlareSolverr",
    "slskd": "slskd/slskd",
    "aurral": "lklynet/aurral",
    "plextraktsync": "Taxel/PlexTraktSync",
}

_DOCKERHUB_REPOS = {
    "plex": "linuxserver/plex",
    "jellyfin": "linuxserver/jellyfin",
    "radarr": "linuxserver/radarr",
    "sonarr": "linuxserver/sonarr",
    "prowlarr": "linuxserver/prowlarr",
    "qbittorrent": "linuxserver/qbittorrent",
    "bazarr": "linuxserver/bazarr",
    "jellyseerr": "fallenbagel/jellyseerr",
    "gluetun": "qmcgaw/gluetun",
}


def _http_get_json(url, timeout=12):
    headers = {"User-Agent": "PodMedia-VersionSync/1.0"}
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {gh_token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_unstable_tag(tag):
    low = str(tag or "").strip().lower()
    if not low:
        return True
    if any(tok in low for tok in _UNSTABLE_TOKENS):
        return True
    # Reject bare major integers like "2" or "v3"
    if re.match(r"^v?\d+$", low):
        return True
    return False


def _parse_ver_tuple(tag):
    """Extracts numeric version parts for monotonic upgrade comparison."""
    nums = [int(x) for x in re.findall(r"\d+", str(tag or ""))]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:6])


def _is_strictly_newer(new_tag, cur_tag):
    nt = str(new_tag or "").strip()
    ct = str(cur_tag or "").strip()
    if not nt or nt == ct:
        return False
    # Never switch from a full semver tag like 2.7.3 to a shorter alias like 2.7
    if ct.startswith(nt + "."):
        return False
    return _parse_ver_tuple(nt) > _parse_ver_tuple(ct)


def _score_tag_candidate(tag, current_tag):
    t = str(tag or "").strip()
    cur = str(current_tag or "").strip()
    score = 0
    if re.match(r"^v?\d+\.\d+\.\d+$", t):
        score += 100
    elif cur.startswith("version-") and t.startswith("version-"):
        score += 90
    elif re.match(r"^v?\d+\.\d+$", t):
        score += 40
    if t.startswith("v") == cur.startswith("v"):
        score += 20
    if "-ls" in t and "-ls" not in cur:
        score -= 50
    return (score, -len(t))


def discover_dockerhub_tag(svc, current_tag):
    dh_repo = _DOCKERHUB_REPOS.get(svc)
    if not dh_repo:
        return None
    url = f"https://hub.docker.com/v2/repositories/{dh_repo}/tags/?page_size=60"
    data = _http_get_json(url)
    results = data.get("results") or []

    latest_digest = None
    for item in results:
        if item.get("name") == "latest":
            latest_digest = item.get("digest")
            break

    candidates = []
    if latest_digest:
        for item in results:
            name = item.get("name", "")
            if item.get("digest") == latest_digest and not _is_unstable_tag(name):
                candidates.append(name)

    if not candidates:
        for item in results:
            name = item.get("name", "")
            if not _is_unstable_tag(name):
                candidates.append(name)

    if not candidates:
        return None
    candidates.sort(key=lambda t: _score_tag_candidate(t, current_tag), reverse=True)
    return candidates[0]


def discover_github_tags(svc, current_tag):
    repo = _GH_REPOS.get(svc)
    if not repo:
        return []
    tag = None
    try:
        rel = _http_get_json(f"https://api.github.com/repos/{repo}/releases/latest")
        if not rel.get("prerelease") and not rel.get("draft"):
            raw_tag = str(rel.get("tag_name") or "").strip()
            if raw_tag and not _is_unstable_tag(raw_tag):
                tag = raw_tag
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    except Exception:
        pass

    if not tag:
        tags = _http_get_json(f"https://api.github.com/repos/{repo}/tags?per_page=15")
        for item in (tags or []):
            name = str(item.get("name") or "").strip()
            if name and not _is_unstable_tag(name):
                tag = name
                break

    if not tag:
        return []

    stripped = tag.lstrip("v")
    with_v = tag if tag.startswith("v") else f"v{tag}"
    ordered = [with_v, stripped] if str(current_tag).startswith("v") else [stripped, with_v]
    seen = []
    for c in ordered:
        if c and c not in seen:
            seen.append(c)
    return seen


def _detect_engine():
    for cli in ("docker", "podman"):
        if shutil.which(cli):
            return cli
    return None


def verify_manifest(cli, image_ref):
    res = subprocess.run([cli, "manifest", "inspect", image_ref], capture_output=True, text=True, timeout=30)
    return res.returncode == 0


def smoke_test_container(cli, svc, image_ref):
    cname = f"podmedia_smoke_{svc}_{os.getpid()}"
    subprocess.run([cli, "rm", "-f", cname], capture_output=True, text=True, timeout=15)

    pull = subprocess.run([cli, "pull", image_ref], capture_output=True, text=True, timeout=240)
    if pull.returncode != 0:
        return False, f"pull failed: {(pull.stderr or pull.stdout).strip()[:200]}"

    try:
        if svc == "gluetun":
            cmd = [cli, "run", "--rm", "--name", cname, "--entrypoint", "/gluetun-entrypoint", image_ref, "version"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return (res.returncode == 0), (res.stderr or res.stdout).strip()[:200]
        if svc == "plextraktsync":
            cmd = [cli, "run", "--rm", "--name", cname, image_ref, "--version"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return (res.returncode == 0), (res.stderr or res.stdout).strip()[:200]

        cmd = [
            cli,
            "run",
            "-d",
            "--name",
            cname,
            "-e",
            "PUID=1000",
            "-e",
            "PGID=1000",
            "-e",
            "TZ=UTC",
            image_ref,
        ]
        start = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if start.returncode != 0:
            return False, f"start failed: {(start.stderr or start.stdout).strip()[:200]}"

        time.sleep(5)
        chk = subprocess.run([cli, "inspect", "--format", "{{.State.Status}}", cname], capture_output=True, text=True, timeout=15)
        status = (chk.stdout or "").strip().lower()
        if status == "running":
            return True, "running"
        logs = subprocess.run([cli, "logs", "--tail", "20", cname], capture_output=True, text=True, timeout=15)
        return False, f"state={status}: {(logs.stderr or logs.stdout).strip()[:200]}"
    finally:
        subprocess.run([cli, "rm", "-f", cname], capture_output=True, text=True, timeout=20)


def sync_compose_files(catalog):
    """Updates ${ENV_VAR:-repo:tag} defaults across services/**/compose.yaml."""
    services = catalog.get("services") or {}
    env_to_img = {
        meta["env_var"]: f"{meta['repo']}:{meta['tag']}"
        for meta in services.values()
        if meta.get("env_var") and meta.get("repo") and meta.get("tag")
    }
    changed_files = []
    pattern = re.compile(r"\$\{([A-Z0-9_]+):-([^}]+)\}")

    for path in COMPOSE_FILES:
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as fp:
            orig = fp.read()

        def _repl(match):
            var = match.group(1)
            if var in env_to_img:
                return f"${{{var}:-{env_to_img[var]}}}"
            return match.group(0)

        updated = pattern.sub(_repl, orig)
        if updated != orig:
            with open(path, "w", encoding="utf-8") as fp:
                fp.write(updated)
            changed_files.append(os.path.relpath(path, PROJECT_ROOT))
    return changed_files


def main():
    parser = argparse.ArgumentParser(description="Verify & sync pinned PodMedia container versions")
    parser.add_argument("--dry-run", action="store_true", help="Report upstream candidates without modifying files")
    parser.add_argument("--smoke-test", action="store_true", help="Pull & run disposable container health check on updates")
    parser.add_argument("--sync-compose", action="store_true", help="Sync versions.json tags into services/**/compose.yaml")
    args = parser.parse_args()

    with open(VERSIONS_FILE, "r", encoding="utf-8") as fp:
        catalog = json.load(fp)

    services = catalog.get("services") or {}
    cli = _detect_engine()
    if args.smoke_test and not cli:
        print("[!] Neither docker nor podman found for --smoke-test", file=sys.stderr)
        return 2

    updates = []
    for svc, meta in services.items():
        repo = meta["repo"]
        cur_tag = meta["tag"]
        try:
            if svc in _GH_REPOS:
                cands = discover_github_tags(svc, cur_tag)
                new_tag = None
                for c in cands:
                    if c == cur_tag:
                        new_tag = c
                        break
                    if cli:
                        if verify_manifest(cli, f"{repo}:{c}"):
                            new_tag = c
                            break
                    else:
                        new_tag = c
                        break
            else:
                new_tag = discover_dockerhub_tag(svc, cur_tag)

            if not new_tag or not _is_strictly_newer(new_tag, cur_tag):
                print(f"[=] {svc:14s}: {cur_tag} (up to date)")
                continue

            img_ref = f"{repo}:{new_tag}"
            if cli and not verify_manifest(cli, img_ref):
                print(f"[!] {svc:14s}: manifest not found for {img_ref}, keeping {cur_tag}")
                continue

            if args.smoke_test and cli:
                ok, detail = smoke_test_container(cli, svc, img_ref)
                if not ok:
                    print(f"[X] {svc:14s}: smoke test FAILED for {img_ref} ({detail}); keeping {cur_tag}")
                    continue

            print(f"[+] {svc:14s}: {cur_tag} -> {new_tag} (verified)")
            updates.append((svc, cur_tag, new_tag))
            if not args.dry_run:
                meta["tag"] = new_tag
        except Exception as exc:
            print(f"[!] {svc:14s}: check skipped ({exc}); keeping {cur_tag}")

    if updates and not args.dry_run:
        catalog["updated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        with open(VERSIONS_FILE, "w", encoding="utf-8") as fp:
            json.dump(catalog, fp, indent=2)
            fp.write("\n")
        print(f"[✓] Updated versions.json ({len(updates)} service(s)).")

    if args.sync_compose and not args.dry_run:
        touched = sync_compose_files(catalog)
        if touched:
            print(f"[✓] Synced compose defaults: {', '.join(touched)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
