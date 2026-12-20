import os
import configparser

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.properties")

VALID_QUALITY_PRESETS = ("compact", "balanced_1080p", "uhd_4k")
DEFAULT_QUALITY_PRESET = "balanced_1080p"

PRESET_PROFILE_NAMES = {
    "compact": "PodMedia - Compact (1080p/720p)",
    "balanced_1080p": "PodMedia - Balanced 1080p",
    "uhd_4k": "PodMedia - 4K UHD (1080p Fallback)",
}

CF_MALWARE_NAME = "No Executables & Malware"
CF_CAM_NAME = "No CAM / Screener / Hardcoded Subs"
CF_FOREIGN_DUB_NAME = "No Foreign Dubs (Keep Original Only)"
CF_NOT_ORIGINAL_NAME = "Not Original Language"
CF_HEVC_NAME = "x265 / HEVC"

# Qualities permitted by 1080p presets (compact & balanced_1080p) and by 4K UHD fallback preset.
# Remux, BR-DISK, CAM/TS/Screener/Workprint, Regional, DVD-R, Raw-HD, Unknown stay disabled.
_ALLOWED_1080P_QUALITIES = {
    "SDTV",
    "DVD",
    "WEBDL-480p",
    "WEBRip-480p",
    "WEB 480p",
    "Bluray-480p",
    "Bluray-576p",
    "HDTV-720p",
    "WEBDL-720p",
    "WEBRip-720p",
    "WEB 720p",
    "Bluray-720p",
    "HDTV-1080p",
    "WEBDL-1080p",
    "WEBRip-1080p",
    "WEB 1080p",
    "Bluray-1080p",
}

_ALLOWED_4K_EXTRAS = {
    "HDTV-2160p",
    "WEBDL-2160p",
    "WEBRip-2160p",
    "WEB 2160p",
    "Bluray-2160p",
}

_WEB_GROUPS = (
    ("WEB 480p", 1000, ("WEBRip-480p", "WEBDL-480p")),
    ("WEB 720p", 1001, ("WEBRip-720p", "WEBDL-720p")),
    ("WEB 1080p", 1002, ("WEBRip-1080p", "WEBDL-1080p")),
    ("WEB 2160p", 1003, ("WEBRip-2160p", "WEBDL-2160p")),
)

_SIZE_CAPS = {
    "sonarr": {0: 35, 480: 35, 576: 35, 720: 60, 1080: 120, 2160: 220},
    "radarr": {0: 45, 480: 45, 576: 45, 720: 80, 1080: 160, 2160: 350},
}

_MIN_SENSIBLE_MAX = {
    "sonarr": {720: 45, 1080: 80, 2160: 150},
    "radarr": {720: 60, 1080: 110, 2160: 200},
}


def normalize_quality_preset(value):
    val = str(value or "").strip().lower()
    return val if val in VALID_QUALITY_PRESETS else DEFAULT_QUALITY_PRESET


def get_configured_quality_presets(config_path=None):
    """Returns {'movie': preset, 'tv': preset} from config.properties, defaulting to 'balanced_1080p'."""
    cfg_p = config_path or CONFIG_FILE
    movie_p = DEFAULT_QUALITY_PRESET
    tv_p = DEFAULT_QUALITY_PRESET
    try:
        cfg = configparser.ConfigParser()
        if os.path.exists(cfg_p):
            cfg.read(cfg_p, encoding="utf-8")
            movie_p = normalize_quality_preset(
                cfg.get("automation", "movie_quality_preset", fallback=DEFAULT_QUALITY_PRESET)
            )
            tv_p = normalize_quality_preset(
                cfg.get("automation", "tv_quality_preset", fallback=DEFAULT_QUALITY_PRESET)
            )
    except Exception:
        pass
    return {"movie": movie_p, "tv": tv_p}


def _desired_custom_formats(_kind):
    """Returns PodMedia-managed Custom Format definitions with safe release-title regexes."""
    return [
        {
            "key": "malware",
            "match_tokens": ("malware",),
            "name": CF_MALWARE_NAME,
            "includeCustomFormatWhenRenaming": False,
            "specifications": [
                {
                    "name": "Malicious Executable & Spam Patterns",
                    "implementation": "ReleaseTitleSpecification",
                    "negate": False,
                    "required": True,
                    "fields": [
                        {
                            "name": "value",
                            "value": (
                                r"(?i)(\.(exe|scr|msi|vbs|bat|cmd|com|pif|lnk)\b|"
                                r"\b(rarpass|keygen|zipx|password[\._\s-]?txt|"
                                r"codec[\._\s-]?pack|setup[\._\s-]?exe)\b)"
                            ),
                        }
                    ],
                }
            ],
        },
        {
            "key": "cam",
            "match_tokens": ("cam / screener", "cam/screener"),
            "name": CF_CAM_NAME,
            "includeCustomFormatWhenRenaming": False,
            "specifications": [
                {
                    "name": "Low-Quality Cam, Screener & Hardcoded Subs",
                    "implementation": "ReleaseTitleSpecification",
                    "negate": False,
                    "required": True,
                    "fields": [
                        {
                            "name": "value",
                            "value": (
                                r"(?i)\b(HDCAM|HD-CAM|CAMRIP|HDTS|HD-TS|TELESYNC|"
                                r"TELECINE|WORKPRINT|DVDSCR|SCREENER|KORSUB|"
                                r"HC[\._\s-]?SUB|HARDCODED[\._\s-]?SUB)\b"
                            ),
                        }
                    ],
                }
            ],
        },
        {
            "key": "not_original",
            "match_tokens": ("not original language",),
            "name": CF_NOT_ORIGINAL_NAME,
            "includeCustomFormatWhenRenaming": False,
            "specifications": [
                {
                    "name": "Missing Original Audio Language",
                    "implementation": "LanguageSpecification",
                    "negate": True,
                    "required": True,
                    "fields": [
                        {"name": "value", "value": -2},
                        {"name": "exceptLanguage", "value": False},
                    ],
                }
            ],
        },
        {
            "key": "foreign_dub",
            "match_tokens": ("foreign dub",),
            "name": CF_FOREIGN_DUB_NAME,
            "includeCustomFormatWhenRenaming": False,
            "specifications": [
                {
                    "name": "Foreign Dub Release Group / Tag",
                    "implementation": "ReleaseTitleSpecification",
                    "negate": False,
                    "required": True,
                    "fields": [
                        {
                            "name": "value",
                            "value": (
                                r"(?i)\b(DUBBED|FANDUB|DUBBING|LOSTFILM|NEWSTUDIO|BAIBAKO|KUBIK|ALEXFILM|"
                                r"HDREZKA|JASKIER|COLDFILL|COLDFILM|TRUEFRENCH|VFF|VFQ|SUBFRENCH|"
                                r"ITALIAN[\._\s-]DUB|GERMAN[\._\s-]DUB|SPANISH[\._\s-]DUB|"
                                r"RUS[\._\s-]DUB|RUSSIAN[\._\s-]DUB|FRENCH[\._\s-]DUB|"
                                r"TURKISH[\._\s-]DUB|TR[\._\s-]DUB|ENG[\._\s-]DUB|ENGLISH[\._\s-]DUB)\b"
                            ),
                        }
                    ],
                },
                {
                    "name": "Allow Multi / Dual-Audio Releases",
                    "implementation": "ReleaseTitleSpecification",
                    "negate": True,
                    "required": True,
                    "fields": [
                        {
                            "name": "value",
                            "value": r"(?i)\b(MULTI|DUAL[\._\s-]?AUDIO)\b",
                        }
                    ],
                },
            ],
        },
        {
            "key": "hevc",
            "match_tokens": ("x265", "hevc"),
            "name": CF_HEVC_NAME,
            "includeCustomFormatWhenRenaming": False,
            "specifications": [
                {
                    "name": "x265 / HEVC Codec",
                    "implementation": "ReleaseTitleSpecification",
                    "negate": False,
                    "required": True,
                    "fields": [
                        {
                            "name": "value",
                            "value": r"(?i)\b(x265|h[\.\s]?265|HEVC)\b",
                        }
                    ],
                }
            ],
        },
    ]


def _default_api_caller(port, api_key):
    import radarr_sonarr_sync

    base_url = f"http://127.0.0.1:{int(port)}"

    def _call(_port, _key, ep, method="GET", payload=None, timeout=12):
        return radarr_sonarr_sync._api_request(
            base_url, api_key, ep, method=method, payload=payload, timeout=timeout
        )

    return _call


def _spec_signature(specs):
    out = []
    for s in specs or []:
        if not isinstance(s, dict):
            continue
        fvals = tuple(
            (str(f.get("name") or ""), "" if f.get("value") is None else str(f.get("value")))
            for f in (s.get("fields") or [])
            if isinstance(f, dict)
        )
        out.append((
            str(s.get("implementation") or ""),
            bool(s.get("negate")),
            bool(s.get("required")),
            fvals,
        ))
    return tuple(out)


def _sync_custom_formats(kind, port, key, api_fn):
    """Creates or upgrades PodMedia Custom Formats in-place so unsafe regexes are healed."""
    changes = []
    cf_ids = {}
    existing = api_fn(port, key, "/api/v3/customformat") or []

    for desired in _desired_custom_formats(kind):
        match = None
        for cur in existing:
            cname = str(cur.get("name") or "").strip().lower()
            if cname == desired["name"].lower() or any(tok in cname for tok in desired["match_tokens"]):
                match = cur
                break

        payload = {
            "name": desired["name"],
            "includeCustomFormatWhenRenaming": desired["includeCustomFormatWhenRenaming"],
            "specifications": desired["specifications"],
        }
        if match and match.get("id"):
            cf_ids[desired["key"]] = match["id"]
            needs_update = (
                match.get("name") != desired["name"]
                or _spec_signature(match.get("specifications")) != _spec_signature(desired["specifications"])
            )
            if needs_update:
                updated_obj = dict(match)
                updated_obj.update(payload)
                api_fn(port, key, f"/api/v3/customformat/{match['id']}", method="PUT", payload=updated_obj)
                changes.append(f"customformat:updated:{desired['key']}")
        else:
            created = api_fn(port, key, "/api/v3/customformat", method="POST", payload=payload)
            if created and created.get("id"):
                cf_ids[desired["key"]] = created["id"]
                existing.append(created)
                changes.append(f"customformat:{desired['key']}")

    return cf_ids, changes


def _clone_item(item):
    out = dict(item)
    if isinstance(item.get("quality"), dict):
        out["quality"] = dict(item["quality"])
    if isinstance(item.get("items"), list):
        out["items"] = [_clone_item(sub) for sub in item["items"]]
    else:
        out["items"] = []
    return out


def _group_web_items_if_needed(items):
    """Groups ungrouped WEBRip-* + WEBDL-* pairs into WEB 480p/720p/1080p/2160p groups while leaving pre-grouped items intact."""
    cloned = [_clone_item(it) for it in (items or [])]
    group_by_member = {}
    existing_group_names = {str(it.get("name") or "") for it in cloned if it.get("items")}
    for gname, gid, members in _WEB_GROUPS:
        if gname not in existing_group_names:
            for m in members:
                group_by_member[m] = (gname, gid, members)

    if not group_by_member:
        return cloned

    member_items = {}
    for it in cloned:
        if not it.get("items"):
            qname = str((it.get("quality") or {}).get("name") or "")
            if qname in group_by_member:
                member_items[qname] = it

    result = []
    emitted_groups = set()
    for it in cloned:
        qname = str((it.get("quality") or {}).get("name") or "") if not it.get("items") else ""
        if qname in group_by_member:
            gname, gid, members = group_by_member[qname]
            sub_list = [member_items[m] for m in members if m in member_items]
            if len(sub_list) == 2:
                if gname not in emitted_groups:
                    emitted_groups.add(gname)
                    result.append({
                        "id": gid,
                        "name": gname,
                        "items": sub_list,
                        "allowed": False,
                    })
                continue
        result.append(it)
    return result


def _item_name(item):
    return str(item.get("name") or (item.get("quality") or {}).get("name") or "")


def _item_id(item):
    if item.get("id") is not None:
        return item.get("id")
    return (item.get("quality") or {}).get("id")


def _desired_scores_for_preset(preset_key, cf_ids):
    hevc_score = 150 if preset_key == "compact" else 25
    scores = {}
    if cf_ids.get("malware"):
        scores[cf_ids["malware"]] = -10000
    if cf_ids.get("cam"):
        scores[cf_ids["cam"]] = -10000
    if cf_ids.get("not_original"):
        scores[cf_ids["not_original"]] = -10000
    if cf_ids.get("foreign_dub"):
        scores[cf_ids["foreign_dub"]] = -10000
    if cf_ids.get("hevc"):
        scores[cf_ids["hevc"]] = hevc_score
    return scores


def _build_profile_from_schema(schema, preset_key, cf_ids, kind, original_lang=None):
    """Builds a complete schema-valid Quality Profile payload for 'compact', 'balanced_1080p', or 'uhd_4k'."""
    preset = normalize_quality_preset(preset_key)
    allowed_set = set(_ALLOWED_1080P_QUALITIES)
    if preset == "uhd_4k":
        allowed_set |= _ALLOWED_4K_EXTRAS

    items = _group_web_items_if_needed(schema.get("items") or [])
    cutoff_targets = (
        ("WEB 2160p", "WEBDL-2160p", "Bluray-2160p")
        if preset == "uhd_4k"
        else ("WEB 1080p", "WEBDL-1080p", "Bluray-1080p")
    )

    cutoff_id = None
    id_lookup = {}
    for it in items:
        name = _item_name(it)
        is_allowed = name in allowed_set
        it["allowed"] = is_allowed
        iid = _item_id(it)
        if name and iid is not None:
            id_lookup[name] = iid
        if it.get("items"):
            for sub in it["items"]:
                sname = _item_name(sub)
                sub_allowed = is_allowed or (sname in allowed_set)
                sub["allowed"] = sub_allowed
                if sub_allowed:
                    it["allowed"] = True
                sid = _item_id(sub)
                if sname and sid is not None:
                    id_lookup[sname] = sid

    for t in cutoff_targets:
        if t in id_lookup:
            cutoff_id = id_lookup[t]
            break
    if cutoff_id is None:
        cutoff_id = schema.get("cutoff") or 1

    cf_scores = _desired_scores_for_preset(preset, cf_ids)
    cf_name_lookup = {
        cf_ids.get("malware"): CF_MALWARE_NAME,
        cf_ids.get("cam"): CF_CAM_NAME,
        cf_ids.get("not_original"): CF_NOT_ORIGINAL_NAME,
        cf_ids.get("foreign_dub"): CF_FOREIGN_DUB_NAME,
        cf_ids.get("hevc"): CF_HEVC_NAME,
    }
    schema_fmts = [dict(f) for f in (schema.get("formatItems") or []) if isinstance(f, dict)]
    seen_cf = set()
    for f in schema_fmts:
        fid = f.get("format")
        seen_cf.add(fid)
        f["score"] = cf_scores.get(fid, 0)
    for fid, sc in cf_scores.items():
        if fid and fid not in seen_cf:
            schema_fmts.append({"format": fid, "name": cf_name_lookup.get(fid, "PodMedia CF"), "score": sc})

    payload = {
        "name": PRESET_PROFILE_NAMES[preset],
        "upgradeAllowed": True,
        "cutoff": cutoff_id,
        "items": items,
        "minFormatScore": 0,
        "cutoffFormatScore": 150 if preset == "compact" else 0,
        "minUpgradeFormatScore": 1,
        "formatItems": schema_fmts,
    }
    if "language" in schema and original_lang:
        payload["language"] = dict(original_lang)
    return payload


def _resolve_original_language(kind, port, key, api_fn):
    try:
        langs = api_fn(port, key, "/api/v3/language") or []
        orig = next((l for l in langs if str(l.get("name") or "").strip().lower() == "original"), None)
        if orig:
            return {"id": orig["id"], "name": orig["name"]}
        any_l = next((l for l in langs if str(l.get("name") or "").strip().lower() == "any"), None)
        if any_l:
            return {"id": any_l["id"], "name": any_l["name"]}
    except Exception:
        pass
    return {"id": -2, "name": "Original"} if kind == "radarr" else None


def sync_quality_definitions(kind, port, key, api_fn=None):
    """Relaxes minimum MB/min thresholds (for x265/HEVC) and caps huge non-Remux maximums sensibly."""
    call = api_fn or _default_api_caller(port, key)
    caps = _SIZE_CAPS.get(kind, _SIZE_CAPS["radarr"])
    mins = _MIN_SENSIBLE_MAX.get(kind, _MIN_SENSIBLE_MAX["radarr"])
    changes = []
    try:
        qdefs = call(port, key, "/api/v3/qualitydefinition") or []
    except Exception:
        return changes

    to_update = []
    for qd in qdefs:
        if not isinstance(qd, dict):
            continue
        qobj = qd.get("quality") or {}
        qname = str(qd.get("title") or qobj.get("name") or "")
        qlow = qname.lower()
        if any(tok in qlow for tok in ("remux", "br-disk", "raw-hd")):
            continue
        res = qobj.get("resolution")
        if res not in caps:
            continue

        cur_min = qd.get("minSize")
        cur_max = qd.get("maxSize")
        cur_pref = qd.get("preferredSize")

        new_min = min(float(cur_min), 0.5) if cur_min is not None else 0.5
        cap = float(caps[res])
        min_floor = mins.get(res)
        if cur_max is None or float(cur_max) > cap:
            new_max = cap
        elif min_floor is not None and float(cur_max) < float(min_floor):
            new_max = cap
        else:
            new_max = float(cur_max)

        new_pref = cur_pref
        if new_pref is not None:
            new_pref = min(float(new_max), max(float(new_min), float(new_pref)))

        if (
            cur_min != new_min
            or cur_max != new_max
            or (cur_pref is not None and cur_pref != new_pref)
        ):
            updated = dict(qd)
            updated["minSize"] = new_min
            updated["maxSize"] = new_max
            if new_pref is not None:
                updated["preferredSize"] = new_pref
            to_update.append(updated)

    if to_update:
        try:
            call(port, key, "/api/v3/qualitydefinition/update", method="PUT", payload=to_update)
            changes.append(f"qualitydefinition:relaxed:{len(to_update)}")
        except Exception:
            for item in to_update:
                try:
                    call(port, key, f"/api/v3/qualitydefinition/{item['id']}", method="PUT", payload=item)
                except Exception:
                    pass
    return changes


def _items_signature(items):
    sig = []
    for it in items or []:
        subs = tuple((_item_name(s), bool(s.get("allowed"))) for s in (it.get("items") or []))
        sig.append((_item_name(it), _item_id(it), bool(it.get("allowed")), subs))
    return tuple(sig)


def _format_scores_signature(format_items):
    return tuple(sorted((int(f.get("format") or 0), int(f.get("score") or 0)) for f in (format_items or [])))


def sync_arr_profiles(kind, port, api_key, preset=None, apply_to_existing=False, api_fn=None):
    """Idempotently configures PodMedia Custom Formats, Quality Profiles, Quality Definitions, and Import Lists."""
    call = api_fn or _default_api_caller(port, api_key)
    presets_cfg = get_configured_quality_presets()
    active_preset = normalize_quality_preset(
        preset if preset is not None else (presets_cfg["movie"] if kind == "radarr" else presets_cfg["tv"])
    )
    active_profile_name = PRESET_PROFILE_NAMES[active_preset]

    changes = []
    cf_ids, cf_changes = _sync_custom_formats(kind, port, api_key, call)
    changes.extend(cf_changes)

    schema = call(port, api_key, "/api/v3/qualityprofile/schema") or {}
    existing_profiles = call(port, api_key, "/api/v3/qualityprofile") or []
    original_lang = _resolve_original_language(kind, port, api_key, call) if "language" in schema else None

    managed_profile_ids = {}
    for pkey in VALID_QUALITY_PRESETS:
        desired = _build_profile_from_schema(schema, pkey, cf_ids, kind, original_lang=original_lang)
        pname = desired["name"]
        cur = next((p for p in existing_profiles if str(p.get("name") or "").strip().lower() == pname.lower()), None)
        if cur and cur.get("id"):
            managed_profile_ids[pkey] = cur["id"]
            needs_put = (
                bool(cur.get("upgradeAllowed")) != bool(desired["upgradeAllowed"])
                or cur.get("cutoff") != desired["cutoff"]
                or int(cur.get("minFormatScore") or 0) != int(desired["minFormatScore"])
                or int(cur.get("cutoffFormatScore") or 0) != int(desired["cutoffFormatScore"])
                or _items_signature(cur.get("items")) != _items_signature(desired["items"])
                or _format_scores_signature(cur.get("formatItems")) != _format_scores_signature(desired["formatItems"])
                or ("language" in desired and (cur.get("language") or {}).get("id") != desired["language"].get("id"))
            )
            if needs_put:
                upd = dict(cur)
                upd.update(desired)
                upd["id"] = cur["id"]
                call(port, api_key, f"/api/v3/qualityprofile/{cur['id']}", method="PUT", payload=upd)
                changes.append(f"profile:updated:{pkey}")
        else:
            created = call(port, api_key, "/api/v3/qualityprofile", method="POST", payload=desired)
            if created and created.get("id"):
                managed_profile_ids[pkey] = created["id"]
                existing_profiles.append(created)
                changes.append(f"profile:{pkey}")

    # Enforce hard -10000 dub/non-original language blocks even on legacy non-PodMedia profiles
    hard_block_cfs = {}
    if cf_ids.get("foreign_dub"):
        hard_block_cfs[cf_ids["foreign_dub"]] = CF_FOREIGN_DUB_NAME
    if cf_ids.get("not_original"):
        hard_block_cfs[cf_ids["not_original"]] = CF_NOT_ORIGINAL_NAME
    managed_names_lower = {v.lower() for v in PRESET_PROFILE_NAMES.values()}
    if hard_block_cfs:
        for prof in existing_profiles:
            pname = str(prof.get("name") or "").strip().lower()
            if pname in managed_names_lower or not prof.get("id"):
                continue
            fmt_items = list(prof.get("formatItems") or [])
            changed_legacy = False
            seen_ids = set()
            for fi in fmt_items:
                fid = fi.get("format")
                seen_ids.add(fid)
                if fid in hard_block_cfs and int(fi.get("score") or 0) != -10000:
                    fi["score"] = -10000
                    changed_legacy = True
            for fid, fname in hard_block_cfs.items():
                if fid not in seen_ids:
                    fmt_items.append({"format": fid, "name": fname, "score": -10000})
                    changed_legacy = True
            if int(prof.get("minFormatScore") or 0) < 0:
                prof["minFormatScore"] = 0
                changed_legacy = True
            if changed_legacy:
                prof["formatItems"] = fmt_items
                call(port, api_key, f"/api/v3/qualityprofile/{prof['id']}", method="PUT", payload=prof)
                changes.append(f"profile:enforced_orig_lang:{prof['id']}")

    changes.extend(sync_quality_definitions(kind, port, api_key, api_fn=call))

    active_id = managed_profile_ids.get(active_preset)
    if active_id:
        try:
            lists = call(port, api_key, "/api/v3/importlist") or []
            for lst in lists:
                if not isinstance(lst, dict) or not lst.get("id"):
                    continue
                if lst.get("qualityProfileId") != active_id:
                    lst["qualityProfileId"] = active_id
                    call(port, api_key, f"/api/v3/importlist/{lst['id']}", method="PUT", payload=lst)
                    changes.append(f"importlist:profile={active_profile_name}")
        except Exception:
            pass

        updated_existing = 0
        if apply_to_existing:
            try:
                if kind == "radarr":
                    movies = call(port, api_key, "/api/v3/movie", timeout=15) or []
                    m_ids = [m["id"] for m in movies if m.get("id") and m.get("qualityProfileId") != active_id]
                    if m_ids:
                        call(
                            port,
                            api_key,
                            "/api/v3/movie/editor",
                            method="PUT",
                            payload={"movieIds": m_ids, "qualityProfileId": active_id},
                            timeout=15,
                        )
                        updated_existing = len(m_ids)
                        changes.append(f"movies:profile_updated:{updated_existing}")
                else:
                    series = call(port, api_key, "/api/v3/series", timeout=15) or []
                    s_ids = [s["id"] for s in series if s.get("id") and s.get("qualityProfileId") != active_id]
                    if s_ids:
                        call(
                            port,
                            api_key,
                            "/api/v3/series/editor",
                            method="PUT",
                            payload={"seriesIds": s_ids, "qualityProfileId": active_id},
                            timeout=15,
                        )
                        updated_existing = len(s_ids)
                        changes.append(f"series:profile_updated:{updated_existing}")
            except Exception:
                pass
    else:
        updated_existing = 0

    return {
        "active_preset": active_preset,
        "active_profile_id": active_id,
        "active_profile_name": active_profile_name,
        "updated_existing": updated_existing,
        "changes": changes,
    }


def get_preferred_profile_id(kind, port, api_key, preset=None, api_fn=None):
    """Returns the qualityProfileId matching PodMedia's configured preset (or best fallback)."""
    call = api_fn or _default_api_caller(port, api_key)
    presets_cfg = get_configured_quality_presets()
    target_preset = normalize_quality_preset(
        preset if preset is not None else (presets_cfg["movie"] if kind == "radarr" else presets_cfg["tv"])
    )
    target_name = PRESET_PROFILE_NAMES[target_preset].lower()
    try:
        profs = call(port, api_key, "/api/v3/qualityprofile") or []
    except Exception:
        return None
    for p in profs:
        if str(p.get("name") or "").strip().lower() == target_name and p.get("id"):
            return p["id"]
    for pkey in VALID_QUALITY_PRESETS:
        pname = PRESET_PROFILE_NAMES[pkey].lower()
        for p in profs:
            if str(p.get("name") or "").strip().lower() == pname and p.get("id"):
                return p["id"]
    return profs[0].get("id") if profs else None
