"""SciFigureAtlas pure-stdlib journal specification registry & tool adapters.

Zero third-party dependencies (stdlib only: json, math, re, pathlib, functools).
Serves as the Single Source of Truth (SSOT) catalog resolver shared across:
- SciFigureAtlas (`scifigure spec` / `scifigure list`)
- OriginSci (`journal_spec` physical layout & typography resolution)
- SciDrawing (`publication_audit`, `external_review`, `deliver`, `pptx_bridge`)
"""

from __future__ import annotations

import copy
from fractions import Fraction
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

MM_PER_INCH = 25.4
_MAX_QUERY_LEN = 160
_MIN_ASPECT_RATIO = 0.05
_MAX_ASPECT_RATIO = 20.0

# Publisher family shorthand queries -> representative flagship journal slug
# Verified strictly against catalog.json publisher_id ownership
PUBLISHER_SHORTHAND_SLUGS: dict[str, str] = {
    "nature_portfolio": "nature-communications",
    "nrj": "nature-materials",
    "aaas": "science",
    "cell_press": "cell",
    "acs": "journal-of-the-american-chemical-society",
    "wiley": "advanced-materials",
    "rsc": "energy-environmental-science",
    "elsevier": "chemical-engineering-journal",
    "ieee": "ieee-transactions-on-pattern-analysis-and-machine-intelligence",
    "ieee_trans": "ieee-transactions-on-pattern-analysis-and-machine-intelligence",
    "ieee_transactions": "ieee-transactions-on-pattern-analysis-and-machine-intelligence",
    "springer": "journal-of-materials-science",
    "aps": "physical-review-letters",
    "aip": "applied-physics-letters",
    "iop": "2d-materials",
    "optica": "optica",
    "plos": "plos-biology",
    "embo": "the-embo-journal",
    "mdpi": "nanomaterials-mdpi",
    "sci_china": "science-china-chemistry",
}

# Reject C0/C1 control characters on RAW input BEFORE whitespace stripping
_RAW_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# Reject path traversal, backslashes, shell metacharacters, single-letter drive prefixes (e.g. `C:`),
# or colons not followed by a space. Ampersands (`&`) are permitted for real journal titles/abbrs.
_UNSAFE_QUERY_RE = re.compile(r"(?:\.\.|[\\;|`$<>]|^[A-Za-z]:|:(?! ))")
_IEEE_CVF_RE = re.compile(r"ieee/cvf", re.I)

# Column / explicit-width suffix patterns parsed from end of query strings (longest first).
# Lazy separator `[\s_\-]+?` ensures negative widths like `science_single_-57mm` capture `sign='-'`
# instead of swallowing the minus sign into the separator.
_DIM_GROUP = r"(?:[\s_\-]+?(?P<sign>-)?(?P<dim>\d+(?:\.\d+)?)(?P<unit>mm|in))?"
_COLUMN_SUFFIX_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"[\s_\-]+(?:1\.5|1_5|15)[\s_\-]*col(?:umn)?s?{_DIM_GROUP}$", re.I), "intermediate"),
    (re.compile(rf"[\s_\-]+(?:intermediate|mid|medium){_DIM_GROUP}$", re.I), "intermediate"),
    (re.compile(rf"[\s_\-]+(?:3|three)[\s_\-]*col(?:umn)?s?{_DIM_GROUP}$", re.I), "3col"),
    (re.compile(rf"[\s_\-]+(?:2|two)[\s_\-]*col(?:umn)?s?{_DIM_GROUP}$", re.I), "2col"),
    (re.compile(rf"[\s_\-]+(?:1|one)[\s_\-]*col(?:umn)?s?{_DIM_GROUP}$", re.I), "single"),
    (re.compile(rf"[\s_\-]+single{_DIM_GROUP}$", re.I), "single"),
    (re.compile(rf"[\s_\-]+(?:double|full|wide){_DIM_GROUP}$", re.I), "double"),
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def _norm_key(raw: str) -> str:
    return _NON_ALNUM_RE.sub("", str(raw or "").strip().lower())


def _is_safe_query_string(raw: Any) -> bool:
    if not isinstance(raw, str):
        return False
    # Check C0/C1 control characters (including \t, \n, \r, \x00, \x80) BEFORE stripping
    if _RAW_CONTROL_RE.search(raw) is not None:
        return False
    s = raw.strip()
    if not s or len(s) > _MAX_QUERY_LEN:
        return False
    if s.lower().startswith("publisher:"):
        rest = s[10:]
        if not rest or rest != rest.lstrip():
            return False
        if _UNSAFE_QUERY_RE.search(rest) is not None or "/" in rest:
            return False
        return True
    if _UNSAFE_QUERY_RE.search(s) is not None:
        return False
    # Permit '/' ONLY inside the literal official conference token "IEEE/CVF"
    if "/" in s and "/" in _IEEE_CVF_RE.sub("", s):
        return False
    return True


def _default_catalog_path() -> Path:
    here = Path(__file__).resolve().parent
    # Never silently fall back to unverified `dist/figures/catalog.json`; resolve only verified bundled SSOT paths.
    candidates = (
        here / "data" / "scifigure_catalog.json",
        here / "scifigure_catalog.json",
        here.parent / "presets" / "scifigure_catalog.json",
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


_OPTIONAL_POSITIVE_WIDTH_KEYS = (
    "intermediate_mm",
    "min_width_mm",
    "intermediate_min_mm",
    "double_min_mm",
    "max_height_mm",
)
_OPTIONAL_POSITIVE_SPEC_NUM_KEYS = (
    "font_min_pt",
    "font_max_pt",
    "official_font_min_pt",
    "stroke_min_pt",
    "stroke_max_pt",
    "official_stroke_min_pt",
    "bw_line_art_stroke_min_pt",
    "dpi_photo",
    "dpi_photo_max",
    "dpi_grayscale",
    "dpi_combo",
    "dpi_combo_max",
    "dpi_line",
    "dpi_line_max",
    "dpi_max",
    "min_photo_width_px",
    "column_count",
)
_VALID_VERIFIED_FIELD_CODES = frozenset({
    "dc", "dcx", "dg", "dl", "dlx", "dp", "dpx", "dx",
    "f", "fr", "fx", "h", "pl", "px", "s", "sbw", "sx",
    "w1", "w15", "w15min", "w2", "w2min", "wmin",
})
_VF_CODE_TO_SPEC_KEYS: dict[str, tuple[str, ...]] = {
    "w1": ("single_mm", "width_bound_mode", "column_count"),
    "w15": ("intermediate_mm", "width_bound_mode", "column_count"),
    "w15min": ("intermediate_min_mm", "width_bound_mode"),
    "w2": ("double_mm", "width_bound_mode", "column_count"),
    "w2min": ("double_min_mm", "width_bound_mode"),
    "wmin": ("min_width_mm", "width_bound_mode"),
    "h": ("max_height_mm", "max_height_mode", "max_height_conditions"),
    "f": ("font_min_pt", "official_font_min_pt", "font_floor_is_official"),
    "fr": ("font_rec_range_pt",),
    "fx": ("font_max_pt",),
    "s": ("stroke_min_pt", "official_stroke_min_pt", "stroke_floor_is_official"),
    "sbw": ("bw_line_art_stroke_min_pt",),
    "sx": ("stroke_max_pt",),
    "pl": ("panel_label_style",),
    "px": ("min_photo_width_px",),
    "dp": ("dpi_photo", "dpi_is_recommended"),
    "dpx": ("dpi_photo_max",),
    "dg": ("dpi_grayscale",),
    "dc": ("dpi_combo", "dpi_is_recommended"),
    "dcx": ("dpi_combo_max",),
    "dl": ("dpi_line", "dpi_is_recommended"),
    "dlx": ("dpi_line_max",),
    "dx": ("dpi_max",),
}
_SPEC_SEMANTIC_DEFAULTS: dict[str, Any] = {
    "width_bound_mode": "max",
    "column_count": 2,
    "font_floor_is_official": False,
    "stroke_floor_is_official": False,
    "dpi_is_recommended": False,
}


def _effective_spec_value(spec: dict[str, Any], key: str) -> Any:
    if key == "max_height_mode":
        if spec.get("max_height_mode") is not None:
            return spec["max_height_mode"]
        if spec.get("max_height_conditions"):
            return "conditional"
        return "fixed" if spec.get("max_height_mm") is not None else "unspecified"
    val = spec.get(key)
    if val is None and key in _SPEC_SEMANTIC_DEFAULTS:
        return _SPEC_SEMANTIC_DEFAULTS[key]
    return val


def _spec_values_equal(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
        return _exact_number(a) == _exact_number(b)
    return a == b


_MAX_PHYSICAL_MM = 10_000.0
_MAX_SPEC_NUM_BOUNDS: dict[str, float] = {
    "single_mm": _MAX_PHYSICAL_MM,
    "double_mm": _MAX_PHYSICAL_MM,
    "intermediate_mm": _MAX_PHYSICAL_MM,
    "min_width_mm": _MAX_PHYSICAL_MM,
    "intermediate_min_mm": _MAX_PHYSICAL_MM,
    "double_min_mm": _MAX_PHYSICAL_MM,
    "max_height_mm": _MAX_PHYSICAL_MM,
    "font_min_pt": 1_000.0,
    "font_max_pt": 1_000.0,
    "official_font_min_pt": 1_000.0,
    "stroke_min_pt": 1_000.0,
    "stroke_max_pt": 1_000.0,
    "official_stroke_min_pt": 1_000.0,
    "bw_line_art_stroke_min_pt": 1_000.0,
    "dpi_photo": 100_000.0,
    "dpi_photo_max": 100_000.0,
    "dpi_grayscale": 100_000.0,
    "dpi_combo": 100_000.0,
    "dpi_combo_max": 100_000.0,
    "dpi_line": 100_000.0,
    "dpi_line_max": 100_000.0,
    "dpi_max": 100_000.0,
    "min_photo_width_px": 1_000_000.0,
    "column_count": 12.0,
}


_INTEGER_SPEC_NUM_KEYS = frozenset({
    "dpi_photo",
    "dpi_photo_max",
    "dpi_grayscale",
    "dpi_combo",
    "dpi_combo_max",
    "dpi_line",
    "dpi_line_max",
    "dpi_max",
    "min_photo_width_px",
    "column_count",
})


def _is_bounded_positive(val: Any, max_val: float) -> bool:
    if not is_finite_positive(val):
        return False
    return _exact_number(val) <= Fraction(str(max_val))


def _is_bounded_positive_int(val: Any, max_val: float) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= int(max_val)


def _exact_number(val: int | float) -> Fraction:
    return Fraction(val) if isinstance(val, int) else Fraction(str(val))


def _validate_spec_block(spec: dict[str, Any], label: str, source: str, *, require_core_widths: bool) -> None:
    for wk in ("single_mm", "double_mm"):
        if require_core_widths or wk in spec:
            if not _is_bounded_positive(spec.get(wk), _MAX_PHYSICAL_MM):
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid {wk}): {source}")
    for ok in (*_OPTIONAL_POSITIVE_WIDTH_KEYS, *_OPTIONAL_POSITIVE_SPEC_NUM_KEYS):
        if ok in spec and spec[ok] is not None:
            if ok in _INTEGER_SPEC_NUM_KEYS:
                if not _is_bounded_positive_int(spec[ok], _MAX_SPEC_NUM_BOUNDS[ok]):
                    raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid integer {ok}): {source}")
            elif not _is_bounded_positive(spec[ok], _MAX_SPEC_NUM_BOUNDS[ok]):
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid {ok}): {source}")
    if "width_bound_mode" in spec and spec["width_bound_mode"] is not None:
        if spec["width_bound_mode"] not in ("max", "min"):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid width_bound_mode): {source}")
    if "max_height_mode" in spec and spec["max_height_mode"] is not None:
        if spec["max_height_mode"] not in ("fixed", "page_depth", "conditional", "unspecified"):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid max_height_mode): {source}")
    if "font_rec_range_pt" in spec and spec["font_rec_range_pt"] is not None:
        fr = spec["font_rec_range_pt"]
        if not isinstance(fr, list) or not (1 <= len(fr) <= 2) or not all(_is_bounded_positive(v, 1_000.0) for v in fr):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid font_rec_range_pt): {source}")
    if "max_height_conditions" in spec and spec["max_height_conditions"] is not None:
        mhc = spec["max_height_conditions"]
        if not isinstance(mhc, dict):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid max_height_conditions): {source}")
        tiers = mhc.get("tiers")
        if not isinstance(tiers, list) or len(tiers) == 0:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} missing/empty max_height_conditions.tiers): {source}")
        for tier in tiers:
            if not isinstance(tier, dict):
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} malformed tier): {source}")
            if not _is_bounded_positive(tier.get("single_mm"), _MAX_PHYSICAL_MM):
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid tier single_mm): {source}")
            if "double_mm" in tier and not _is_bounded_positive(tier["double_mm"], _MAX_PHYSICAL_MM):
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid tier double_mm): {source}")
    for vfk in ("vf", "inh_vf"):
        if vfk in spec:
            vfl = spec[vfk]
            if not isinstance(vfl, list) or not all(isinstance(c, str) and c in _VALID_VERIFIED_FIELD_CODES for c in vfl):
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} invalid {vfk}): {source}")
    if "inh_vf" in spec and len(spec["inh_vf"]) > 0:
        if "vf" not in spec or not set(spec["inh_vf"]).issubset(set(spec["vf"])):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label} inh_vf requires matching vf superset): {source}")


def validate_catalog_data(data: Any, *, source: str = "<catalog>") -> dict[str, Any]:
    """Validate full SSOT catalog structural integrity so corrupted or truncated files are rejected."""
    if not isinstance(data, dict):
        raise ValueError(f"Invalid SciFigureAtlas catalog JSON (root must be object): {source}")
    pubs = data.get("publishers")
    journals = data.get("journals")
    overrides = data.get("override_presets")
    if not isinstance(pubs, list) or len(pubs) < 12 or not isinstance(journals, list) or len(journals) < 200:
        raise ValueError(
            f"Invalid SciFigureAtlas catalog JSON (expected >=12 publishers and >=200 journals): {source}"
        )
    if not isinstance(overrides, dict):
        raise ValueError(f"Invalid SciFigureAtlas catalog JSON (missing override_presets object): {source}")
    if data.get("total_publishers") != len(pubs) or data.get("total_journals") != len(journals):
        raise ValueError(f"Invalid SciFigureAtlas catalog JSON (publisher/journal count mismatch): {source}")

    def _check_width_ordering(spec: dict[str, Any], label: str) -> None:
        s_mm = _exact_number(spec["single_mm"])
        d_mm = _exact_number(spec["double_mm"])
        if d_mm < s_mm:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label}: double_mm < single_mm): {source}")
        min_w = _exact_number(spec["min_width_mm"]) if spec.get("min_width_mm") is not None else None
        if min_w is not None and s_mm < min_w:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label}: single_mm < min_width_mm): {source}")
        mid_mm = _exact_number(spec["intermediate_mm"]) if spec.get("intermediate_mm") is not None else None
        mid_min = _exact_number(spec["intermediate_min_mm"]) if spec.get("intermediate_min_mm") is not None else None
        eff_mid_min = mid_min if mid_min is not None else min_w
        if mid_mm is not None:
            if eff_mid_min is not None and mid_mm < eff_mid_min:
                raise ValueError(
                    f"Invalid SciFigureAtlas catalog JSON ({label}: intermediate_mm < effective min): {source}"
                )
            if mid_mm > d_mm:
                raise ValueError(
                    f"Invalid SciFigureAtlas catalog JSON ({label}: intermediate_mm > double_mm): {source}"
                )
        dbl_min = _exact_number(spec["double_min_mm"]) if spec.get("double_min_mm") is not None else None
        eff_dbl_min = dbl_min if dbl_min is not None else min_w
        if eff_dbl_min is not None and d_mm < eff_dbl_min:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON ({label}: double_mm < effective min): {source}")

    def _check_conditional_height_consistency(spec: dict[str, Any], label: str) -> None:
        if spec.get("max_height_mode") == "conditional":
            mhc = spec.get("max_height_conditions")
            if not isinstance(mhc, dict) or not isinstance(mhc.get("tiers"), list) or len(mhc["tiers"]) == 0:
                raise ValueError(
                    f"Invalid SciFigureAtlas catalog JSON ({label}: conditional max_height_mode requires non-empty tiers): {source}"
                )

    pubs_by_id: dict[str, dict[str, Any]] = {}
    verified_pubs = 0
    for p in pubs:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not p.get("id"):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (malformed publisher entry): {source}")
        pid = p["id"]
        if pid in pubs_by_id:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (duplicate publisher id {pid!r}): {source}")
        ds = p.get("default_spec")
        if not isinstance(ds, dict):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (publisher missing default_spec): {source}")
        _validate_spec_block(ds, f"publisher {pid!r}", source, require_core_widths=True)
        if "inh_vf" in ds:
            raise ValueError(
                f"Invalid SciFigureAtlas catalog JSON (publisher {pid!r} default_spec cannot declare inh_vf): {source}"
            )
        _check_width_ordering(ds, f"publisher {pid!r}")
        _check_conditional_height_consistency(ds, f"publisher {pid!r}")
        if isinstance(ds.get("vf"), list) and len(ds["vf"]) > 0:
            verified_pubs += 1
        pubs_by_id[pid] = p
    if verified_pubs < 5:
        raise ValueError(f"Unverified SciFigureAtlas catalog JSON (expected >=5 verified publishers): {source}")

    for ov_k, ov_v in overrides.items():
        if not isinstance(ov_k, str) or not ov_k or not isinstance(ov_v, dict):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (malformed override_presets entry): {source}")
        _validate_spec_block(ov_v, f"override {ov_k!r}", source, require_core_widths=False)

    seen_slugs: set[str] = set()
    for j in journals:
        if not isinstance(j, dict) or not all(isinstance(j.get(k), str) and j.get(k) for k in ("slug", "name", "abbr", "publisher_id")):
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (malformed journal entry): {source}")
        slug_low = j["slug"].lower()
        if slug_low in seen_slugs:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (duplicate journal slug {j['slug']!r}): {source}")
        seen_slugs.add(slug_low)
        if j["publisher_id"] not in pubs_by_id:
            raise ValueError(f"Invalid SciFigureAtlas catalog JSON (unknown publisher_id {j['publisher_id']!r}): {source}")
        ov_dict: dict[str, Any] = {}
        if "override_id" in j and j["override_id"] is not None:
            ov_id = j["override_id"]
            if not isinstance(ov_id, str) or not ov_id or ov_id not in overrides:
                raise ValueError(f"Invalid SciFigureAtlas catalog JSON (invalid override_id {ov_id!r}): {source}")
            ov_dict = overrides[ov_id]
        pub_ds = pubs_by_id[j["publisher_id"]]["default_spec"]
        merged = {**pub_ds, **ov_dict}
        merged_inh = set(merged.get("inh_vf") or [])
        if merged_inh:
            merged_vf = set(merged.get("vf") or [])
            pub_vf = set(pub_ds.get("vf") or [])
            if not merged_inh.issubset(merged_vf) or not merged_inh.issubset(pub_vf):
                raise ValueError(
                    f"Invalid SciFigureAtlas catalog JSON (journal {j['slug']!r} inh_vf not subset of merged/publisher vf): {source}"
                )
            for fc in merged_inh:
                for sk in _VF_CODE_TO_SPEC_KEYS[fc]:
                    if not _spec_values_equal(_effective_spec_value(merged, sk), _effective_spec_value(pub_ds, sk)):
                        raise ValueError(
                            f"Invalid SciFigureAtlas catalog JSON (journal {j['slug']!r} inherited field {fc!r} key {sk!r} differs from publisher default): {source}"
                        )
        _check_width_ordering(merged, f"journal {j['slug']!r}")
        _check_conditional_height_consistency(merged, f"journal {j['slug']!r}")
    return data


@lru_cache(maxsize=8)
def _load_catalog_cached(resolved_path: str, mtime_ns: int) -> dict[str, Any]:
    _ = mtime_ns
    raw = Path(resolved_path).read_text(encoding="utf-8")
    data = json.loads(raw)
    return validate_catalog_data(data, source=resolved_path)


def load_catalog(path: Path | str | None = None) -> dict[str, Any]:
    """Load and return an isolated copy of the SciFigureAtlas catalog JSON."""
    p = Path(path) if path is not None else _default_catalog_path()
    rp = p.resolve()
    if not rp.is_file():
        raise FileNotFoundError(f"SciFigureAtlas catalog not found: {rp}")
    return copy.deepcopy(_load_catalog_cached(str(rp), rp.stat().st_mtime_ns))


@lru_cache(maxsize=8)
def _build_lookup_index(resolved_path: str, mtime_ns: int) -> dict[str, Any]:
    cat = _load_catalog_cached(resolved_path, mtime_ns)
    pubs_by_id = {p["id"]: p for p in cat.get("publishers", [])}
    overrides = cat.get("override_presets", {}) or {}
    journals_by_slug: dict[str, dict[str, Any]] = {}
    exact_map: dict[str, str] = {}
    norm_map: dict[str, str] = {}

    # 1. Exact slugs (always unique, highest priority)
    for j in cat["journals"]:
        slug = j["slug"]
        journals_by_slug[slug] = j
        exact_map[slug.lower()] = slug
        norm_map[_norm_key(slug)] = slug

    # 2. Exact journal names and abbreviations (skip ambiguous duplicates)
    name_owners: dict[str, set[str]] = {}
    name_norm_owners: dict[str, set[str]] = {}
    for j in cat["journals"]:
        slug = j["slug"]
        for field in (j.get("name", ""), j.get("abbr", "")):
            low = str(field).strip().lower()
            nk = _norm_key(field)
            if low:
                name_owners.setdefault(low, set()).add(slug)
            if nk:
                name_norm_owners.setdefault(nk, set()).add(slug)
    for low, owners in name_owners.items():
        if len(owners) == 1 and low not in exact_map:
            exact_map[low] = next(iter(owners))
    for nk, owners in name_norm_owners.items():
        if len(owners) == 1 and nk not in norm_map:
            norm_map[nk] = next(iter(owners))

    # 3. Journal aliases — fail closed on ambiguous aliases shared across multiple journals (e.g. "Frontiers")
    alias_owners: dict[str, set[str]] = {}
    alias_norm_owners: dict[str, set[str]] = {}
    for j in cat["journals"]:
        slug = j["slug"]
        for alias in j.get("aliases") or []:
            low = str(alias).strip().lower()
            nk = _norm_key(alias)
            if low:
                alias_owners.setdefault(low, set()).add(slug)
            if nk:
                alias_norm_owners.setdefault(nk, set()).add(slug)
    for low, owners in alias_owners.items():
        if len(owners) == 1 and low not in exact_map:
            exact_map[low] = next(iter(owners))
    for nk, owners in alias_norm_owners.items():
        if len(owners) == 1 and nk not in norm_map:
            norm_map[nk] = next(iter(owners))

    # 4. Publisher shorthands (lowest priority so real journals like `nature`/`science`/`cell` win)
    for sh, target_slug in PUBLISHER_SHORTHAND_SLUGS.items():
        if target_slug in journals_by_slug:
            exact_map.setdefault(sh.lower(), target_slug)
            norm_map.setdefault(_norm_key(sh), target_slug)

    # 5. Explicit `publisher:<id>` lookup index (strictly publisher-family default specs)
    pub_exact_map: dict[str, str] = {}
    pub_norm_map: dict[str, str] = {}
    for pid, pub in pubs_by_id.items():
        pub_exact_map[pid.lower()] = pid
        pub_norm_map[_norm_key(pid)] = pid
        for alias_tok in (pub.get("short_label", ""), pub.get("name", ""), pub.get("name_zh", "")):
            tok_l = str(alias_tok or "").strip().lower()
            tok_n = _norm_key(alias_tok)
            if tok_l and tok_l not in pub_exact_map:
                pub_exact_map[tok_l] = pid
            if tok_n and tok_n not in pub_norm_map:
                pub_norm_map[tok_n] = pid
    for extra_tok, target_pid in (
        ("ieee", "ieee-cs"),
        ("ieee_cs", "ieee-cs"),
        ("aps", "physics-optics"),
        ("aip", "physics-optics"),
        ("iop", "physics-optics"),
        ("optica", "physics-optics"),
        ("physics_optics", "physics-optics"),
        ("china_flagship", "china-flagship"),
        ("cas", "china-flagship"),
        ("society_oa", "society-oa"),
    ):
        if target_pid in pubs_by_id:
            pub_exact_map.setdefault(extra_tok, target_pid)
            pub_norm_map.setdefault(_norm_key(extra_tok), target_pid)

    return {
        "catalog": cat,
        "pubs_by_id": pubs_by_id,
        "pub_exact_map": pub_exact_map,
        "pub_norm_map": pub_norm_map,
        "overrides": overrides,
        "journals_by_slug": journals_by_slug,
        "exact_map": exact_map,
        "norm_map": norm_map,
    }


def _get_index(catalog_path: Path | str | None = None) -> dict[str, Any]:
    p = Path(catalog_path) if catalog_path is not None else _default_catalog_path()
    rp = p.resolve()
    if not rp.is_file():
        raise FileNotFoundError(f"SciFigureAtlas catalog not found: {rp}")
    return _build_lookup_index(str(rp), rp.stat().st_mtime_ns)


def _parse_journal_query_detail(query: str) -> tuple[str, str | None, float | None, str | None, Fraction | None]:
    if not _is_safe_query_string(query):
        return "", None, None, None, None
    raw = query.strip()
    if raw.lower().startswith("sf_"):
        raw = raw[3:].strip()
        if not raw:
            return "", None, None, None, None
    for pat, col_hint in _COLUMN_SUFFIX_PATTERNS:
        m = pat.search(raw)
        if m:
            base = raw[: m.start()].strip(" _-")
            sign_raw = m.group("sign")
            dim_raw = m.group("dim")
            unit_raw = m.group("unit")
            explicit_mm: float | None = None
            explicit_mm_exact: Fraction | None = None
            unit_low: str | None = None
            if dim_raw is not None and unit_raw is not None:
                if sign_raw == "-":
                    return "", None, None, None, None
                try:
                    val_exact = Fraction(dim_raw)
                except ValueError:
                    return "", None, None, None, None
                if val_exact <= 0:
                    return "", None, None, None, None
                unit_low = unit_raw.lower()
                # Exact rational conversion: 25.4 == 127/5 (zero precision loss at arbitrary decimal length)
                explicit_mm_exact = val_exact * Fraction(127, 5) if unit_low == "in" else val_exact
                explicit_mm = float(explicit_mm_exact)
                if not math.isfinite(explicit_mm):
                    return "", None, None, None, None
            if base:
                return base, col_hint, explicit_mm, unit_low, explicit_mm_exact
    return raw, None, None, None, None


def parse_journal_query(query: str) -> tuple[str, str | None, float | None]:
    """Split a query into `(base_query, raw_column_hint, explicit_width_mm)`.

    Supports optional `sf_` canonical prefix emitted by `to_originsci_spec()`, e.g.
    `'sf_nature_double'`, `'sf_science_2col'`, `'sf_journal-of-the-american-chemical-society_double'`.
    When an explicit physical width suffix like `_999mm` or `_3.26in` is attached, returns it in
    `explicit_width_mm` so `resolve_journal` can validate it instead of silently discarding it.
    """
    base, col_hint, explicit_mm, _, _ = _parse_journal_query_detail(query)
    return base, col_hint, explicit_mm


def _resolve_raw_column(raw_col: str | None, *, column_count: int, has_intermediate: bool, has_double: bool) -> str:
    if not raw_col:
        return "single"
    tok = raw_col.strip().lower().replace("-", "_")
    if tok in ("single", "1col", "1_col", "one_col"):
        return "single"
    if tok in ("intermediate", "1.5col", "1_5col", "mid", "medium"):
        if has_intermediate:
            return "intermediate"
        return "double" if has_double else "single"
    if tok in ("2col", "two_col"):
        if column_count == 3 and has_intermediate:
            return "intermediate"
        return "double" if has_double else "single"
    if tok in ("3col", "three_col", "double", "full", "wide"):
        return "double" if has_double else "single"
    raise ValueError(f"Unsupported column selector {raw_col!r}; expected single, 1.5col, intermediate, 2col, double, or 3col")


def _parse_panel_tag_case(panel_label_style: str) -> str:
    """Parse canonical panel tag case from `panel_label_style` without lowercasing away `(A, B, C)`."""
    raw = str(panel_label_style or "").strip()
    low = raw.lower()
    # Parenthesized individual letters like "(a), (b), (c)" or "(A), (B), (C)"
    if "(a)" in raw:
        return "paren_lower"
    if "(A)" in raw:
        return "paren_upper"
    # Unparenthesized uppercase vs lowercase ("Bold uppercase (A, B, C)", "10 pt bold uppercase (A, B, C)")
    if "uppercase" in low and "lowercase" not in low:
        return "upper_bold"
    if "lowercase" in low:
        return "lower_bold"
    if "(A, B" in raw and "(a, b" not in raw:
        return "upper_bold"
    return "lower_bold"


def _parse_panel_tag_case_policy(panel_label_style: str) -> str:
    """Return strict case policy or `'either_bold'` when official guidelines explicitly allow either case."""
    raw = str(panel_label_style or "").strip()
    low = raw.lower()
    if ("lowercase" in low and "uppercase" in low) or ("(a, b" in raw and "(A, B" in raw):
        return "either_bold"
    return _parse_panel_tag_case(raw)


def _parse_explicit_panel_tag_pt(panel_label_style: str) -> float | None:
    """Extract an explicit numeric pt requirement from `panel_label_style` (e.g. `10 pt`, `8 pt`, `12 pt`), or None."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*pt\b", str(panel_label_style or ""), re.I)
    return float(m.group(1)) if m else None


def list_publishers(catalog_path: Path | str | None = None) -> list[dict[str, Any]]:
    """List the 12 publisher families available for explicit `publisher:<id>[_<col>]` fallback."""
    idx = _get_index(catalog_path)
    out: list[dict[str, Any]] = []
    for pub in idx["catalog"].get("publishers", []):
        spec = pub.get("default_spec") or {}
        out.append(
            {
                "id": pub["id"],
                "name": pub["name"],
                "name_zh": pub.get("name_zh", pub["name"]),
                "short_label": pub.get("short_label", pub["id"]),
                "single_mm": spec.get("single_mm"),
                "intermediate_mm": spec.get("intermediate_mm"),
                "double_mm": spec.get("double_mm"),
                "evidence_status": pub.get("evidence_status", "publisher_default"),
                "official_url": pub.get("official_url", ""),
                "journal_count": int(pub.get("journal_count") or 0),
            }
        )
    return out


def resolve_journal(
    query: str,
    *,
    column: str | None = None,
    catalog_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Resolve any journal name, abbreviation, unambiguous alias, slug, column-suffixed preset,
    or explicit publisher-family fallback (`publisher:<id>[_<col>]`, e.g. `publisher:elsevier_double`).

    Returns ``None`` when ``query`` is unsafe, ambiguous, unknown, or carries an explicit width
    suffix (`_999mm`, `_3.26in`, `_99.5mm`, `_57.5mm`) that disagrees with the target specification.
    """
    if not _is_safe_query_string(query):
        return None
    raw = query.strip()

    idx = _get_index(catalog_path)
    exact_map: dict[str, str] = idx["exact_map"]
    norm_map: dict[str, str] = idx["norm_map"]
    pub_exact_map: dict[str, str] = idx["pub_exact_map"]
    pub_norm_map: dict[str, str] = idx["pub_norm_map"]

    def _lookup_slug(key: str) -> str | None:
        hit = exact_map.get(key.lower())
        if hit is not None:
            return hit
        # Never strip ':' or '/' via fuzzy normalization (prevents "C: ell" -> "cell" or "na/ture" -> "nature")
        if ":" in key or "/" in key:
            return None
        return norm_map.get(_norm_key(key))

    def _lookup_pub_id(key: str) -> str | None:
        hit = pub_exact_map.get(key.lower())
        if hit is not None:
            return hit
        if ":" in key or "/" in key:
            return None
        return pub_norm_map.get(_norm_key(key))

    is_publisher_fallback = raw.lower().startswith("publisher:")
    slug: str | None = None
    pub_fallback_id: str | None = None
    col_hint: str | None = None
    explicit_mm: float | None = None
    explicit_unit: str | None = None
    explicit_mm_exact: Fraction | None = None

    if is_publisher_fallback:
        pub_raw = raw[10:]
        pub_fallback_id = _lookup_pub_id(pub_raw)
        if pub_fallback_id is None:
            base, col_hint, explicit_mm, explicit_unit, explicit_mm_exact = _parse_journal_query_detail(pub_raw)
            if base:
                pub_fallback_id = _lookup_pub_id(base)
        if pub_fallback_id is None:
            return None
        pub = idx["pubs_by_id"][pub_fallback_id]
        j: dict[str, Any] = {
            "slug": f"pub_{pub['id']}",
            "name": f"{pub['name']} (Publisher Default)",
            "abbr": str(pub.get("short_label") or pub["id"]),
            "publisher_id": pub["id"],
            "discipline": "Publisher Default",
            "verified_date": pub.get("verified_date"),
        }
        slug = j["slug"]
        merged: dict[str, Any] = dict(pub["default_spec"])
    else:
        # Try exact unwrapped match first (handles titles like "Nature", "Science", "PLOS ONE")
        lookup_raw = raw[3:].strip() if raw.lower().startswith("sf_") else raw
        if not raw.lower().startswith("sf_"):
            slug = _lookup_slug(lookup_raw)

        if slug is None:
            base, col_hint, explicit_mm, explicit_unit, explicit_mm_exact = _parse_journal_query_detail(raw)
            if base:
                slug = _lookup_slug(base)
        if slug is None:
            return None

        j = idx["journals_by_slug"][slug]
        pub = idx["pubs_by_id"][j["publisher_id"]]
        ov = idx["overrides"].get(j.get("override_id") or "", {}) if j.get("override_id") else {}
        merged = {**pub["default_spec"], **ov}

    single_mm = float(merged["single_mm"])
    intermediate_mm = float(merged["intermediate_mm"]) if merged.get("intermediate_mm") is not None else None
    intermediate_min_mm = float(merged["intermediate_min_mm"]) if merged.get("intermediate_min_mm") is not None else None
    double_mm = float(merged["double_mm"])
    double_min_mm = float(merged["double_min_mm"]) if merged.get("double_min_mm") is not None else None
    min_width_mm_raw = float(merged["min_width_mm"]) if merged.get("min_width_mm") is not None else None
    width_bound_mode = str(merged.get("width_bound_mode") or "max")
    column_count = int(merged.get("column_count") or 2)
    # Honor explicit intermediate_mm even when it equals single_mm (e.g. PLOS ONE 132 mm)
    has_intermediate = intermediate_mm is not None
    has_double = abs(double_mm - single_mm) >= 2.0

    def _width_for_mode(col_mode: str) -> float:
        if col_mode == "intermediate" and intermediate_mm is not None:
            return intermediate_mm
        if col_mode == "double":
            return double_mm
        return single_mm

    eff_col_mode = _resolve_raw_column(
        column if column is not None else col_hint,
        column_count=column_count,
        has_intermediate=has_intermediate,
        has_double=has_double,
    )
    target_width_mm = _width_for_mode(eff_col_mode)

    # Reject contradictory or out-of-bounds explicit physical widths using exact rational Fraction arithmetic
    # (zero rounding loss even for 28+ digit inch literals like `nature_single_3.503937007874015748031496063in`).
    if explicit_mm_exact is not None:
        if explicit_mm_exact <= 0:
            return None

        def _matches_width(expected_mm: float) -> bool:
            expected_exact = Fraction(str(expected_mm))
            max_slack = Fraction(3, 25) if explicit_unit == "in" else Fraction(1, 100)
            if width_bound_mode == "min":
                # Hard lower bound: exact zero tolerance below floor; permit inward rounding up to max_slack
                if explicit_mm_exact < expected_exact:
                    return False
                return (explicit_mm_exact - expected_exact) <= max_slack
            # Hard upper bound (`max`): exact zero tolerance above ceiling; permit inward rounding up to max_slack
            if explicit_mm_exact > expected_exact:
                return False
            return (expected_exact - explicit_mm_exact) <= max_slack

        if col_hint is not None:
            hint_col_mode = _resolve_raw_column(
                col_hint,
                column_count=column_count,
                has_intermediate=has_intermediate,
                has_double=has_double,
            )
            if not _matches_width(_width_for_mode(hint_col_mode)):
                return None
        if not _matches_width(target_width_mm):
            return None

    # Compute column-accurate min/max width bounds preserving width_bound_mode ("min" vs "max")
    if width_bound_mode == "min":
        eff_min_width_mm: float | None = target_width_mm
        eff_max_width_mm: float | None = None
    else:
        eff_max_width_mm = target_width_mm
        if eff_col_mode == "double" and double_min_mm is not None:
            eff_min_width_mm = double_min_mm
        elif eff_col_mode == "intermediate" and intermediate_min_mm is not None:
            eff_min_width_mm = intermediate_min_mm
        else:
            eff_min_width_mm = min_width_mm_raw

    # Height semantics: keep fixed vs conditional vs unspecified strictly distinct (isolated from cache)
    raw_max_h = float(merged["max_height_mm"]) if merged.get("max_height_mm") is not None else None
    max_height_conditions = copy.deepcopy(merged.get("max_height_conditions"))
    max_height_mode = str(
        merged.get("max_height_mode")
        or ("conditional" if max_height_conditions else ("fixed" if raw_max_h is not None else "unspecified"))
    )
    max_height_advisory_mm: float | None = None
    if max_height_mode == "conditional" and isinstance(max_height_conditions, dict):
        tiers = [t for t in (max_height_conditions.get("tiers") or []) if isinstance(t, dict)]
        if tiers:
            # Conservative advisory ceiling from the longest-caption tier (e.g., <300 words: 130 / 185 mm)
            vals = [
                float(t["single_mm"] if eff_col_mode == "single" else t.get("double_mm", t["single_mm"]))
                for t in tiers
                if t.get("single_mm") is not None
            ]
            if vals:
                max_height_advisory_mm = min(vals)

    font_min_pt = float(merged.get("font_min_pt") or 6.0)
    font_rec = merged.get("font_rec_range_pt") or [font_min_pt, max(font_min_pt + 1.0, 7.0)]
    font_rec_min = float(font_rec[0])
    font_rec_max = float(font_rec[1]) if len(font_rec) > 1 else max(font_rec_min + 1.0, 7.0)
    font_max_pt = float(merged["font_max_pt"]) if merged.get("font_max_pt") is not None else None
    stroke_min_pt = float(merged.get("stroke_min_pt") or 0.5)
    stroke_max_pt = float(merged["stroke_max_pt"]) if merged.get("stroke_max_pt") is not None else None
    bw_line_art_stroke_min_pt = (
        float(merged["bw_line_art_stroke_min_pt"])
        if merged.get("bw_line_art_stroke_min_pt") is not None
        else None
    )

    dpi_photo = int(merged.get("dpi_photo") or 300)
    dpi_photo_max = int(merged["dpi_photo_max"]) if merged.get("dpi_photo_max") is not None else None
    dpi_grayscale = int(merged["dpi_grayscale"]) if merged.get("dpi_grayscale") is not None else None
    dpi_combo = int(merged.get("dpi_combo") or max(dpi_photo, 600))
    dpi_combo_max = int(merged["dpi_combo_max"]) if merged.get("dpi_combo_max") is not None else None
    dpi_line = int(merged.get("dpi_line") or max(dpi_combo, 1000))
    dpi_line_max = int(merged["dpi_line_max"]) if merged.get("dpi_line_max") is not None else None
    dpi_max = int(merged["dpi_max"]) if merged.get("dpi_max") is not None else None
    dpi_is_recommended = bool(merged.get("dpi_is_recommended", False))
    min_photo_width_px = int(merged["min_photo_width_px"]) if merged.get("min_photo_width_px") is not None else None

    panel_label_style = str(merged.get("panel_label_style") or "8 pt bold lowercase (a, b, c)")
    panel_tag_case = _parse_panel_tag_case(panel_label_style)
    panel_tag_case_policy = _parse_panel_tag_case_policy(panel_label_style)
    panel_label_font_pt = _parse_explicit_panel_tag_pt(panel_label_style)
    default_panel_pt = max(font_rec_max + 1.0, 8.0)
    if font_max_pt is not None:
        default_panel_pt = min(default_panel_pt, font_max_pt)
    panel_tag_pt = panel_label_font_pt if panel_label_font_pt is not None else default_panel_pt

    evidence_status = str(
        j.get("evidence_status")
        or merged.get("evidence_status")
        or pub.get("evidence_status")
        or "manual_unfetched"
    )
    publisher_official_url = str(pub.get("official_url") or "")
    official_url = str(j.get("official_url") or merged.get("official_url") or publisher_official_url)
    vf = [str(f) for f in (merged.get("vf") or [])]
    inh_vf = [str(f) for f in (merged.get("inh_vf") or [])]
    inherited_verified_fields = sorted(set(inh_vf))
    direct_verified_fields = sorted(set(vf) - set(inh_vf))
    verified_fields = sorted(set(vf) | set(inh_vf))
    direct_ev_src = str(merged.get("ev_src") or official_url or "")
    inherited_evidence_source_url = publisher_official_url if inherited_verified_fields and publisher_official_url else None
    evidence_source_url = merged.get("ev_src") or inherited_evidence_source_url
    verified_field_sources: dict[str, str] = {}
    for f_code in direct_verified_fields:
        if direct_ev_src:
            verified_field_sources[f_code] = direct_ev_src
    for f_code in inherited_verified_fields:
        if inherited_evidence_source_url:
            verified_field_sources[f_code] = inherited_evidence_source_url
    empirical_raw = copy.deepcopy(j.get("empirical"))
    empirical_caveat = str(idx["catalog"].get("empirical_caveat") or "") if empirical_raw else None

    fallback_disclaimer = (
        f"Publisher-family default ({pub['name']}); reference only, not individually verified for a specific unlisted journal."
        if is_publisher_fallback
        else None
    )

    return {
        "slug": slug,
        "name": j["name"],
        "abbr": j["abbr"],
        "spec_scope": "publisher_family_fallback" if is_publisher_fallback else "journal",
        "is_publisher_fallback": is_publisher_fallback,
        "fallback_disclaimer": fallback_disclaimer,
        "publisher_id": pub["id"],
        "publisher_name": pub["name"],
        "publisher_name_zh": pub.get("name_zh", pub["name"]),
        "discipline": j.get("discipline", "Multidisciplinary"),
        "column_mode": eff_col_mode,
        "column_count": column_count,
        "width_mm": target_width_mm,
        "min_width_mm": eff_min_width_mm,
        "max_width_mm": eff_max_width_mm,
        "single_mm": single_mm,
        "intermediate_mm": intermediate_mm,
        "intermediate_min_mm": intermediate_min_mm,
        "double_mm": double_mm,
        "double_min_mm": double_min_mm,
        "width_bound_mode": width_bound_mode,
        "max_height_mm": raw_max_h,
        "max_height_mode": max_height_mode,
        "max_height_conditions": max_height_conditions,
        "max_height_advisory_mm": max_height_advisory_mm,
        "font_family": str(merged.get("font_family") or "Arial / Helvetica"),
        "font_min_pt": font_min_pt,
        "font_rec_range_pt": [font_rec_min, font_rec_max],
        "font_max_pt": font_max_pt,
        "font_floor_is_official": bool(merged.get("font_floor_is_official", False)),
        "official_font_min_pt": merged.get("official_font_min_pt"),
        "stroke_min_pt": stroke_min_pt,
        "stroke_max_pt": stroke_max_pt,
        "bw_line_art_stroke_min_pt": bw_line_art_stroke_min_pt,
        "stroke_floor_is_official": bool(merged.get("stroke_floor_is_official", False)),
        "official_stroke_min_pt": merged.get("official_stroke_min_pt"),
        "panel_label_style": panel_label_style,
        "panel_tag_case": panel_tag_case,
        "panel_tag_case_policy": panel_tag_case_policy,
        "panel_label_font_pt": panel_label_font_pt,
        "panel_tag_pt": panel_tag_pt,
        "dpi_photo": dpi_photo,
        "dpi_photo_max": dpi_photo_max,
        "dpi_grayscale": dpi_grayscale,
        "dpi_combo": dpi_combo,
        "dpi_combo_max": dpi_combo_max,
        "dpi_line": dpi_line,
        "dpi_line_max": dpi_line_max,
        "dpi_max": dpi_max,
        "dpi_is_recommended": dpi_is_recommended,
        "min_photo_width_px": min_photo_width_px,
        "color_mode": str(merged.get("color_mode") or "RGB"),
        "formats": list(merged.get("formats") or ["PDF", "EPS", "TIFF"]),
        "official_url": official_url,
        "publisher_official_url": publisher_official_url,
        "verified_date": str(j.get("verified_date") or pub.get("verified_date") or idx["catalog"].get("verified_date", "")),
        "evidence_status": evidence_status,
        "verified_fields": verified_fields,
        "direct_verified_fields": direct_verified_fields,
        "inherited_verified_fields": inherited_verified_fields,
        "evidence_source_url": evidence_source_url,
        "inherited_evidence_source_url": inherited_evidence_source_url,
        "verified_field_sources": verified_field_sources,
        "empirical": empirical_raw,
        "empirical_caveat": empirical_caveat,
        "oa_c2": j.get("oa_c2"),
        "nature_index": bool(j.get("ni", False)),
        "ccf_rank": j.get("ccf"),
        "notes": str(merged.get("notes") or ""),
        "notes_zh": str(merged.get("notes_zh") or ""),
        "catalog_release_id": str(idx["catalog"].get("release_id") or ""),
        "schema_version": str(idx["catalog"].get("schema_version") or "0.1.0"),
    }


def search_journals(
    query: str = "",
    *,
    publisher_id: str | None = None,
    limit: int = 20,
    catalog_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Search journals across the 253-journal catalog by name, abbr, alias, slug, or publisher."""
    lim = int(limit)
    if lim <= 0:
        return []
    idx = _get_index(catalog_path)
    cat = idx["catalog"]
    q_low = str(query or "").strip().lower()
    q_norm = _norm_key(query)
    scored: list[tuple[int, float, dict[str, Any]]] = []

    for j in cat["journals"]:
        if publisher_id and j["publisher_id"] != publisher_id:
            continue
        if not q_low:
            oa = float(j.get("oa_c2") or 0.0)
            scored.append((0, -oa, j))
            continue

        slug_l = j["slug"].lower()
        abbr_l = j["abbr"].lower()
        name_l = j["name"].lower()
        aliases_l = [str(a).lower() for a in (j.get("aliases") or [])]

        rank: int | None = None
        if q_low in (slug_l, abbr_l) or q_low in aliases_l or (q_norm and q_norm in (_norm_key(slug_l), _norm_key(abbr_l))):
            rank = 0
        elif q_low == name_l or (q_norm and q_norm == _norm_key(name_l)):
            rank = 1
        elif abbr_l.startswith(q_low) or name_l.startswith(q_low) or any(a.startswith(q_low) for a in aliases_l):
            rank = 2
        elif q_low in name_l or q_low in slug_l or q_low in abbr_l or any(q_low in a for a in aliases_l):
            rank = 3
        if rank is not None:
            oa = float(j.get("oa_c2") or 0.0)
            scored.append((rank, -oa, j))

    scored.sort(key=lambda item: (item[0], item[1], item[2]["name"]))
    out: list[dict[str, Any]] = []
    for _, _, j in scored[:lim]:
        res = resolve_journal(j["slug"], catalog_path=catalog_path)
        if res is not None:
            out.append(res)
    return out


def _round_not_exceeding(val: float, decimals: int, ceiling: float | None) -> float:
    """Round to ``decimals`` places, strictly flooring via exact Fraction whenever rounding exceeds ``ceiling``."""
    p10 = 10**decimals
    val_ex = Fraction(str(val))
    r_ex = Fraction(round(val_ex * p10), p10)
    if ceiling is not None:
        ceil_ex = Fraction(str(ceiling))
        if r_ex > ceil_ex:
            r_ex = Fraction(math.floor(ceil_ex * p10), p10)
    return float(r_ex)


def _round_within_bounds_with_precision(
    val: float,
    decimals: int,
    *,
    lo: float | None = None,
    hi: float | None = None,
    scale_to_mm: float = 1.0,
    max_decimals: int = 8,
) -> tuple[float, int]:
    """Round ``val`` while strictly guaranteeing ``lo <= r * scale_to_mm <= hi`` (using exact Fraction checks).

    Automatically widens decimal precision up to ``max_decimals`` when a tight interval contains
    no grid point at ``decimals``; raises ``ValueError`` if no representable decimal point fits
    inside ``[lo, hi]`` (e.g. a zero-width mm interval whose inch conversion is non-terminating).
    """
    lo_ex = Fraction(str(lo)) if lo is not None else None
    hi_ex = Fraction(str(hi)) if hi is not None else None
    if lo_ex is not None and hi_ex is not None and lo_ex > hi_ex:
        raise ValueError(f"Impossible width bounds: min {lo} mm > max {hi} mm")
    scale_ex = Fraction(127, 5) if abs(scale_to_mm - MM_PER_INCH) < 1e-9 else Fraction(str(scale_to_mm))
    val_ex = Fraction(str(val))

    def _in_bounds(cand_ex: Fraction) -> bool:
        mm_ex = cand_ex * scale_ex
        if lo_ex is not None and mm_ex < lo_ex:
            return False
        if hi_ex is not None and mm_ex > hi_ex:
            return False
        return True

    for d in range(decimals, max_decimals + 1):
        p10 = 10**d
        scaled_val = val_ex * p10
        cands: list[Fraction] = [
            Fraction(round(scaled_val), p10),
            Fraction(math.floor(scaled_val), p10),
            Fraction(math.ceil(scaled_val), p10),
        ]
        if hi_ex is not None:
            hi_scaled = (hi_ex / scale_ex) * p10
            cands.append(Fraction(math.floor(hi_scaled), p10))
        if lo_ex is not None:
            lo_scaled = (lo_ex / scale_ex) * p10
            cands.append(Fraction(math.ceil(lo_scaled), p10))
        valid = [c for c in dict.fromkeys(cands) if c > 0 and _in_bounds(c)]
        if valid:
            best = min(valid, key=lambda c: abs(c - val_ex))
            return float(best), d
    raise ValueError(
        f"Cannot represent value {val!r} within exact bounds [{lo}, {hi}] mm "
        f"(scale={scale_to_mm}) up to {max_decimals} decimal places"
    )


def _round_within_bounds(
    val: float,
    decimals: int,
    *,
    lo: float | None = None,
    hi: float | None = None,
    scale_to_mm: float = 1.0,
) -> float:
    r, _ = _round_within_bounds_with_precision(val, decimals, lo=lo, hi=hi, scale_to_mm=scale_to_mm)
    return r


def to_originsci_spec(resolved: dict[str, Any], *, spec_id: str | None = None) -> dict[str, Any]:
    """Convert a resolved SciFigureAtlas journal spec into an OriginSci `journal_specs.json`-compatible dict.

    Emits a collision-free `sf_<slug>_<column_tag>` `spec_id` by default so dynamic specs never
    collide with built-in legacy keys (`nature_single_89mm`, `science_double_184mm`, etc.) during
    save/reload round-trips.
    """
    w_mm = float(resolved["width_mm"])
    min_w_bound = float(resolved["min_width_mm"]) if resolved.get("min_width_mm") is not None else None
    max_w_bound = float(resolved["max_width_mm"]) if resolved.get("max_width_mm") is not None else None
    w_mm_out = _round_within_bounds(w_mm, 2, lo=min_w_bound, hi=max_w_bound, scale_to_mm=1.0)
    col_mode = str(resolved.get("column_mode") or "single")
    col_count = int(resolved.get("column_count") or 2)
    default_aspect = 4.0 / 3.0 if col_mode == "single" else 1.5
    raw_h_mm = w_mm / default_aspect
    max_h = resolved.get("max_height_mm")
    if max_h is None and resolved.get("max_height_advisory_mm") is not None:
        max_h = resolved["max_height_advisory_mm"]
    h_ceiling = float(max_h) if (max_h is not None and float(max_h) > 0) else None
    if h_ceiling is not None:
        h_raw_capped = min(max(36.0, raw_h_mm), h_ceiling) if h_ceiling >= 36.0 else min(raw_h_mm, h_ceiling)
        h_mm = _round_not_exceeding(h_raw_capped, 2, h_ceiling)
    else:
        h_mm = round(max(36.0, raw_h_mm), 2)

    page_w_in = _round_within_bounds(
        w_mm / MM_PER_INCH,
        3,
        lo=min_w_bound,
        hi=max_w_bound,
        scale_to_mm=MM_PER_INCH,
    )
    page_h_in = _round_within_bounds(
        h_mm / MM_PER_INCH,
        3,
        lo=None,
        hi=h_ceiling,
        scale_to_mm=MM_PER_INCH,
    )

    # Exact OriginSci frame margin ratios (derived from journal_specs.json calibration)
    box_left = round(page_w_in * 0.2066, 3)
    box_top = round(page_h_in * 0.1218, 3)
    box_w = round(page_w_in * 0.6153, 3)
    box_h = round(page_h_in * 0.6153, 3)
    sq_side = box_h
    sq_left = round((page_w_in - sq_side) * 0.5, 3)

    f_min = float(resolved["font_min_pt"])
    rec_lo, rec_hi = resolved["font_rec_range_pt"]
    f_max = resolved.get("font_max_pt")
    bump = 0.5 if col_mode == "double" else 0.0

    tick_pt = round(max(f_min, min(float(rec_hi), max(6.5, float(rec_lo) + 1.0)) + bump), 1)
    axis_pt = round(max(tick_pt + 1.0, float(rec_hi) + 0.5 + bump), 1)
    if f_max is not None:
        axis_pt = round(min(axis_pt, float(f_max)), 1)
        tick_pt = round(min(tick_pt, axis_pt), 1)
    legend_pt = round(max(f_min, tick_pt - 0.5), 1)
    callout_pt = legend_pt
    inset_tick_pt = round(max(f_min, tick_pt - 1.5), 1)
    inset_title_pt = round(max(f_min, tick_pt - 1.0), 1)

    # Respect explicit official panel label font size (e.g. Nature/Comms Chem 8 pt, Science 10 pt, Genome Research 12 pt)
    explicit_panel_pt = resolved.get("panel_label_font_pt")
    if explicit_panel_pt is not None:
        panel_tag_pt = round(float(explicit_panel_pt), 1)
    else:
        derived_panel = round(max(axis_pt + 0.5, float(resolved.get("panel_tag_pt") or 8.5)), 1)
        if f_max is not None:
            derived_panel = round(min(derived_panel, float(f_max)), 1)
        panel_tag_pt = max(f_min, derived_panel)

    s_min = float(resolved["stroke_min_pt"])
    s_max = resolved.get("stroke_max_pt")
    box_lw = round(max(s_min, 0.85 if col_mode == "double" else 0.75), 2)
    curve_lw = round(max(box_lw + 0.25, 1.2 if col_mode == "double" else 1.1), 2)
    if s_max is not None and float(s_max) >= s_min:
        box_lw = round(min(box_lw, float(s_max)), 2)
        curve_lw = round(min(curve_lw, float(s_max)), 2)
    guide_lw = round(max(s_min, round(box_lw * 0.85, 2)), 2)
    inset_box_lw = round(max(s_min, round(box_lw * 0.75, 2)), 2)
    bar_border_lw = round(max(s_min, round(box_lw * 0.8, 2)), 2)

    mk_pt = 4.0 if col_mode == "double" else (3.0 if w_mm < 70.0 else 3.5)
    inset_mk_pt = round(max(2.0, mk_pt * 0.7), 1)

    if col_mode == "intermediate":
        col_tag = "2col" if col_count == 3 else "1.5col"
    elif col_mode == "double":
        col_tag = "3col" if col_count == 3 else "double"
    else:
        col_tag = "single"
    is_pub_fallback = bool(resolved.get("is_publisher_fallback", False))
    eff_id = spec_id or (
        f"publisher:{resolved['publisher_id']}_{col_tag}"
        if is_pub_fallback
        else f"sf_{resolved['slug']}_{col_tag}"
    )

    dpi_photo = int(resolved["dpi_photo"])
    dpi_combo = int(resolved["dpi_combo"])
    dpi_line = int(resolved["dpi_line"])
    dpi_is_rec = bool(resolved.get("dpi_is_recommended", False))

    return {
        "spec_id": eff_id,
        "journal": resolved["name"],
        "journal_slug": resolved["slug"],
        "journal_abbr": resolved["abbr"],
        "publisher_id": resolved["publisher_id"],
        "spec_scope": resolved.get("spec_scope", "publisher_family_fallback" if is_pub_fallback else "journal"),
        "is_publisher_fallback": is_pub_fallback,
        "fallback_disclaimer": resolved.get("fallback_disclaimer"),
        "column_mode": col_mode,
        "column_count": col_count,
        "preserve_theme_typography": False,
        "width_mm": w_mm_out,
        "min_width_mm": resolved.get("min_width_mm"),
        "max_width_mm": resolved.get("max_width_mm"),
        "width_bound_mode": resolved.get("width_bound_mode", "max"),
        "height_mm": h_mm,
        "max_height_mm": resolved.get("max_height_mm"),
        "max_height_mode": resolved.get("max_height_mode", "unspecified"),
        "max_height_conditions": copy.deepcopy(resolved.get("max_height_conditions")),
        "max_height_advisory_mm": resolved.get("max_height_advisory_mm"),
        "page_rect_w_in": page_w_in,
        "page_rect_h_in": page_h_in,
        "box_rect_left_in": box_left,
        "box_rect_top_in": box_top,
        "box_rect_w_in": box_w,
        "box_rect_h_in": box_h,
        "page_sq_w_in": page_w_in,
        "page_sq_h_in": page_h_in,
        "box_sq_left_in": sq_left,
        "box_sq_top_in": box_top,
        "box_sq_side_in": sq_side,
        "axis_title_pt": axis_pt,
        "tick_label_pt": tick_pt,
        "legend_pt": legend_pt,
        "callout_pt": callout_pt,
        "inset_tick_pt": inset_tick_pt,
        "inset_title_pt": inset_title_pt,
        "panel_tag_pt": panel_tag_pt,
        "panel_label_font_pt": explicit_panel_pt,
        "box_lw_pt": box_lw,
        "curve_lw_pt": curve_lw,
        "guide_lw_pt": guide_lw,
        "inset_box_lw_pt": inset_box_lw,
        "bar_border_lw_pt": bar_border_lw,
        "marker_size_pt": mk_pt,
        "inset_marker_size_pt": inset_mk_pt,
        "panel_label_style": resolved["panel_label_style"],
        "panel_tag_case": resolved["panel_tag_case"],
        "panel_tag_case_policy": resolved.get("panel_tag_case_policy", resolved["panel_tag_case"]),
        "dpi_line_art": max(600, min(dpi_line, 1200)),
        "dpi_halftone": max(300, dpi_photo),
        "dpi_combo": max(300, dpi_combo),
        "dpi_grayscale": resolved.get("dpi_grayscale"),
        "dpi_photo_max": resolved.get("dpi_photo_max"),
        "dpi_combo_max": resolved.get("dpi_combo_max"),
        "dpi_line_max": resolved.get("dpi_line_max"),
        "dpi_max": resolved.get("dpi_max"),
        "dpi_is_recommended": dpi_is_rec,
        "min_photo_width_px": resolved.get("min_photo_width_px"),
        "font_family": resolved["font_family"],
        "font_min_pt": f_min,
        "font_max_pt": f_max,
        "font_floor_is_official": bool(resolved.get("font_floor_is_official", False)),
        "official_font_min_pt": resolved.get("official_font_min_pt"),
        "stroke_min_pt": s_min,
        "stroke_max_pt": s_max,
        "stroke_floor_is_official": bool(resolved.get("stroke_floor_is_official", False)),
        "official_stroke_min_pt": resolved.get("official_stroke_min_pt"),
        "bw_line_art_stroke_min_pt": resolved.get("bw_line_art_stroke_min_pt"),
        "color_mode": resolved["color_mode"],
        "official_url": resolved["official_url"],
        "publisher_official_url": resolved.get("publisher_official_url", ""),
        "evidence_status": resolved["evidence_status"],
        "verified_fields": list(resolved.get("verified_fields") or []),
        "direct_verified_fields": list(resolved.get("direct_verified_fields") or []),
        "inherited_verified_fields": list(resolved.get("inherited_verified_fields") or []),
        "evidence_source_url": resolved.get("evidence_source_url"),
        "inherited_evidence_source_url": resolved.get("inherited_evidence_source_url"),
        "verified_field_sources": copy.deepcopy(resolved.get("verified_field_sources") or {}),
        "empirical": copy.deepcopy(resolved.get("empirical")),
        "empirical_caveat": resolved.get("empirical_caveat"),
        "source_catalog": "scifigure_catalog",
    }


def to_scidrawing_preset(resolved: dict[str, Any]) -> dict[str, Any]:
    """Convert a resolved SciFigureAtlas journal spec into a SciDrawing `JOURNAL_PRESETS`-compatible dict.

    Strictly preserves `width_bound_mode="min"` (never turning minimum upload widths into ceilings),
    `min_width_mm` lower bounds, `max_height_mode="conditional"` vs `None` (unspecified),
    `dpi_is_recommended` (recommended vs mandatory hard floor), SciDrawing's 6.0 pt audit floor
    (while keeping `catalog_font_min_pt` and `official_font_min_pt` for full provenance),
    and `panel_tag_case` / `panel_tag_case_policy` / `panel_label_font_pt`.
    """
    min_w_raw = float(resolved["min_width_mm"]) if resolved.get("min_width_mm") is not None else None
    max_w_raw = float(resolved["max_width_mm"]) if resolved.get("max_width_mm") is not None else None
    w_mm = _round_within_bounds(float(resolved["width_mm"]), 2, lo=min_w_raw, hi=max_w_raw, scale_to_mm=1.0)
    max_w = _round_within_bounds(max_w_raw, 2, lo=min_w_raw, hi=max_w_raw, scale_to_mm=1.0) if max_w_raw is not None else None
    min_w = _round_within_bounds(min_w_raw, 2, lo=min_w_raw, hi=max_w_raw, scale_to_mm=1.0) if min_w_raw is not None else None
    max_h_raw = float(resolved["max_height_mm"]) if resolved.get("max_height_mm") is not None else None
    max_h = _round_not_exceeding(max_h_raw, 2, max_h_raw) if max_h_raw is not None else None
    catalog_f_min = float(resolved["font_min_pt"])
    # Honor SciDrawing's 6.0 pt publication readability floor (`REVIEW.md`) while keeping exact catalog/official floor metadata
    audit_f_min = max(6.0, catalog_f_min)
    rec_lo, rec_hi = resolved["font_rec_range_pt"]
    rec_font = round(max(audit_f_min, min(float(rec_hi), max(7.0, float(rec_lo)))), 1)
    if resolved.get("font_max_pt") is not None:
        rec_font = round(min(rec_font, max(audit_f_min, float(resolved["font_max_pt"]))), 1)

    dpi_photo = int(resolved["dpi_photo"])
    dpi_combo = int(resolved["dpi_combo"])
    dpi_line = int(resolved["dpi_line"])
    dpi_is_rec = bool(resolved.get("dpi_is_recommended", False))
    hard_min_dpi = 300 if dpi_is_rec else dpi_photo
    rec_dpi = dpi_photo if (dpi_is_rec and dpi_photo > hard_min_dpi) else None
    if dpi_is_rec and dpi_photo > 300:
        # Advisory-only high-DPI guidelines (e.g. MDPI recommends >=600 DPI for photo/combo/line)
        hard_min_dpi_combo = 300
        rec_dpi_combo: int | None = dpi_combo
        hard_min_dpi_line = 300
        rec_dpi_line: int | None = dpi_line
    else:
        hard_min_dpi_combo = dpi_combo
        rec_dpi_combo = None
        hard_min_dpi_line = dpi_line
        rec_dpi_line = None

    return {
        "target_width_mm": w_mm,
        "max_width_mm": max_w,
        "min_width_mm": min_w,
        "width_bound_mode": resolved.get("width_bound_mode", "max"),
        "max_height_mm": max_h,
        "max_height_mode": resolved.get("max_height_mode", "unspecified"),
        "max_height_conditions": copy.deepcopy(resolved.get("max_height_conditions")),
        "max_height_advisory_mm": resolved.get("max_height_advisory_mm"),
        "min_dpi": hard_min_dpi,
        "rec_dpi": rec_dpi,
        "dpi_is_recommended": dpi_is_rec,
        "dpi_grayscale": resolved.get("dpi_grayscale"),
        "dpi_photo_max": resolved.get("dpi_photo_max"),
        "dpi_combo_max": resolved.get("dpi_combo_max"),
        "dpi_line_max": resolved.get("dpi_line_max"),
        "dpi_max": resolved.get("dpi_max"),
        "min_dpi_combo": hard_min_dpi_combo,
        "rec_dpi_combo": rec_dpi_combo,
        "min_dpi_line_art": hard_min_dpi_line,
        "rec_dpi_line_art": rec_dpi_line,
        "min_photo_width_px": resolved.get("min_photo_width_px"),
        "min_font_pt": audit_f_min,
        "catalog_font_min_pt": catalog_f_min,
        "rec_font_pt": rec_font,
        "max_font_pt": resolved.get("font_max_pt"),
        "font_floor_is_official": bool(resolved.get("font_floor_is_official", False)),
        "official_font_min_pt": resolved.get("official_font_min_pt"),
        "min_stroke_pt": float(resolved["stroke_min_pt"]),
        "max_stroke_pt": resolved.get("stroke_max_pt"),
        "stroke_floor_is_official": bool(resolved.get("stroke_floor_is_official", False)),
        "official_stroke_min_pt": resolved.get("official_stroke_min_pt"),
        "bw_line_art_stroke_min_pt": resolved.get("bw_line_art_stroke_min_pt"),
        "color_mode": resolved["color_mode"],
        "font_family": resolved["font_family"],
        "panel_label_style": resolved["panel_label_style"],
        "panel_tag_case": resolved["panel_tag_case"],
        "panel_tag_case_policy": resolved.get("panel_tag_case_policy", resolved["panel_tag_case"]),
        "panel_label_font_pt": resolved.get("panel_label_font_pt"),
        "panel_tag_pt": resolved.get("panel_tag_pt"),
        "column_mode": resolved["column_mode"],
        "column_count": int(resolved["column_count"]),
        "journal_slug": resolved["slug"],
        "journal_name": resolved["name"],
        "journal_abbr": resolved["abbr"],
        "publisher_id": resolved["publisher_id"],
        "official_url": resolved["official_url"],
        "publisher_official_url": resolved.get("publisher_official_url", ""),
        "evidence_status": resolved["evidence_status"],
        "verified_fields": list(resolved.get("verified_fields") or []),
        "direct_verified_fields": list(resolved.get("direct_verified_fields") or []),
        "inherited_verified_fields": list(resolved.get("inherited_verified_fields") or []),
        "evidence_source_url": resolved.get("evidence_source_url"),
        "inherited_evidence_source_url": resolved.get("inherited_evidence_source_url"),
        "verified_field_sources": copy.deepcopy(resolved.get("verified_field_sources") or {}),
        "empirical": copy.deepcopy(resolved.get("empirical")),
        "empirical_caveat": resolved.get("empirical_caveat"),
        "source_catalog": "scifigure_catalog",
    }


def export_mplstyle_from_resolved(resolved: dict[str, Any], *, aspect_ratio: float = 4.0 / 3.0) -> str:
    """Compile a resolved catalog journal spec directly into a ready-to-use Matplotlib `.mplstyle`."""
    if not is_valid_aspect_ratio(aspect_ratio):
        raise ValueError(
            f"aspect_ratio must be a finite number in [{_MIN_ASPECT_RATIO}, {_MAX_ASPECT_RATIO}], got {aspect_ratio!r}"
        )
    ar = float(aspect_ratio)
    w_mm = float(resolved["width_mm"])
    min_w_bound = float(resolved["min_width_mm"]) if resolved.get("min_width_mm") is not None else None
    max_w_bound = float(resolved["max_width_mm"]) if resolved.get("max_width_mm") is not None else None
    h_mm = w_mm / ar
    max_h = resolved.get("max_height_mm")
    if max_h is None and resolved.get("max_height_advisory_mm") is not None:
        max_h = resolved["max_height_advisory_mm"]
    h_ceiling = float(max_h) if (max_h is not None and float(max_h) > 0) else None
    if h_ceiling is not None:
        h_mm = min(h_mm, h_ceiling)
    w_in, w_dec = _round_within_bounds_with_precision(
        w_mm / MM_PER_INCH, 4, lo=min_w_bound, hi=max_w_bound, scale_to_mm=MM_PER_INCH
    )
    h_in, h_dec = _round_within_bounds_with_precision(
        h_mm / MM_PER_INCH, 4, lo=None, hi=h_ceiling, scale_to_mm=MM_PER_INCH
    )
    if h_in <= 0.0:
        raise ValueError(f"Computed figure height collapsed to {h_in} in for aspect_ratio={aspect_ratio!r}")

    f_min = float(resolved["font_min_pt"])
    rec_lo, rec_hi = resolved["font_rec_range_pt"]
    tick_pt = round(max(f_min, min(float(rec_hi), max(6.0, float(rec_lo)))), 2)
    title_pt = round(max(tick_pt + 0.5, float(rec_hi)), 2)
    if resolved.get("font_max_pt") is not None:
        title_pt = min(title_pt, float(resolved["font_max_pt"]))
        tick_pt = min(tick_pt, title_pt)
    legend_pt = round(max(f_min, tick_pt - 0.5), 2)

    s_min = float(resolved["stroke_min_pt"])
    s_max = resolved.get("stroke_max_pt")
    spine_pt = max(s_min, 0.75)
    curve_pt = max(spine_pt + 0.25, 1.1)
    if s_max is not None and float(s_max) >= s_min:
        spine_pt = min(spine_pt, float(s_max))
        curve_pt = min(curve_pt, float(s_max))
    tick_w_pt = max(s_min, round(spine_pt * 0.85, 3))

    primary_font = str(resolved["font_family"]).split("/")[0].strip() or "Arial"
    sans_chain = ", ".join(dict.fromkeys([primary_font, "Arial", "Helvetica", "DejaVu Sans", "Liberation Sans"]))
    savefig_dpi = max(300, min(int(resolved["dpi_combo"]), 600))

    lines = [
        f"# SciFigureAtlas · {resolved['name']} ({resolved['abbr']}) [{resolved['column_mode']}]",
        f"# Official: {resolved['official_url']} ({resolved['verified_date']})",
        f"# Width: {w_mm:.1f} mm ({w_in:.{w_dec}f} in) | Font >= {f_min:g} pt | Stroke >= {s_min:g} pt",
        f"figure.figsize: {w_in:.{w_dec}f}, {h_in:.{h_dec}f}",
        f"figure.dpi: {int(resolved['dpi_photo'])}",
        f"savefig.dpi: {savefig_dpi}",
        "pdf.fonttype: 42",
        "ps.fonttype: 42",
        "svg.fonttype: none",
        "font.family: sans-serif",
        f"font.sans-serif: {sans_chain}",
        f"font.size: {tick_pt:.2f}",
        f"axes.labelsize: {title_pt:.2f}",
        f"axes.titlesize: {title_pt:.2f}",
        f"xtick.labelsize: {tick_pt:.2f}",
        f"ytick.labelsize: {tick_pt:.2f}",
        f"legend.fontsize: {legend_pt:.2f}",
        f"axes.linewidth: {spine_pt:.3f}",
        f"xtick.major.width: {tick_w_pt:.3f}",
        f"ytick.major.width: {tick_w_pt:.3f}",
        f"lines.linewidth: {curve_pt:.3f}",
        "axes.spines.top: False",
        "axes.spines.right: False",
        "legend.frameon: False",
    ]
    return "\n".join(lines) + "\n"


def is_finite_positive(val: Any) -> bool:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    try:
        fv = float(val)
    except (OverflowError, ValueError, TypeError):
        return False
    return math.isfinite(fv) and fv > 0.0


def is_valid_aspect_ratio(val: Any) -> bool:
    return is_finite_positive(val) and _MIN_ASPECT_RATIO <= float(val) <= _MAX_ASPECT_RATIO
