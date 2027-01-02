"""
origin_theme.py - Pure-Python OriginPro-native visual theme, semantic color engine,
axis tick-decision matrix, and Microsoft RIFF (.pal) palette binary generator.

Zero dependency on matplotlib or Origin COM runtime.
Default global preset: presets/style_publication_minimal.json (with backward-compatible
loading for style_academic_acs_nature.json and custom JSON presets).
"""
from __future__ import annotations

import base64
import copy
import json
import math
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PRESET_DIR = SCRIPT_DIR.parent / "presets"

DEFAULT_STYLE_PRESET = "style_publication_minimal"
LEGACY_ACS_STYLE_PRESET = "style_academic_acs_nature"

DISCIPLINE_STYLES = (
    "style_electrochem",
    "style_spectroscopy",
    "style_mechanics",
    "style_photonics",
    "style_ecology",
    "style_pharmacology",
    "style_geoscience",
    "style_machine_learning",
    "style_biomedicine",
    "style_ai_classification",
    "style_environment",
    "style_chemical_engineering",
    "style_semiconductor",
)

BUILTIN_STYLE_ALIASES: Dict[str, str] = {
    **{name: name for name in DISCIPLINE_STYLES},
    "style_publication_minimal": "style_publication_minimal",
    "publication_minimal": "style_publication_minimal",
    "minimal": "style_publication_minimal",
    "times": "style_publication_minimal",
    "tnr": "style_publication_minimal",
    "style_arial_clean": "style_arial_clean",
    "arial_clean": "style_arial_clean",
    "style_arial": "style_arial_clean",
    "arial": "style_arial_clean",
    "style_academic_acs_nature": "style_academic_acs_nature",
    "academic_acs_nature": "style_academic_acs_nature",
    "acs_nature": "style_academic_acs_nature",
    "style_acs_single_column": "style_acs_single_column",
    "acs_single_column": "style_acs_single_column",
}

# Standard paired blue/red & neutral semantic palette
SEMANTIC_PALETTE: Dict[str, str] = {
    "ice": "#C5DBF5",
    "blue": "#3E86DE",
    "indigo": "#6579BE",
    "pink": "#E8A3AF",
    "rose": "#D84B5C",
    "wine": "#A02333",
    "slate": "#D8DEE9",
    "ink": "#111111",
    "charcoal": "#222222",
}

SEQUENTIAL_BLUE_RED_STOPS: List[str] = [
    "#2B6CB0",
    "#3E86DE",
    "#6579BE",
    "#D97B8D",
    "#D84B5C",
    "#A02333",
]

# Deep blue-to-red ramp for >= 8 high-rate discharge curve clusters
DEEP_BLUE_TO_RED_STOPS: List[str] = [
    "#08306B",
    "#2171B5",
    "#4292C6",
    "#6579BE",
    "#D97B8D",
    "#D84B5C",
    "#A02333",
]

PSEUDOCOLOR_ZERO_WHITE_STOPS: List[str] = [
    "#F7FAFE",
    "#CFE2FA",
    "#5A98DC",
    "#6579BE",
    "#D84B5C",
    "#A02333",
]

DIVERGING_BLUE_WHITE_RED_STOPS: List[str] = [
    "#2B6CB0",
    "#9EC5F0",
    "#FFFFFF",
    "#F0A3B0",
    "#D84B5C",
    "#A02333",
]

SANDWICH_STACK_ORDERED: List[str] = [
    "#A8C4E8",
    "#C2D8F2",
    "#6579BE",
    "#3E86DE",
    "#E88B9C",
    "#D84B5C",
    "#A02333",
]

_SANDWICH_BY_COUNT: Dict[int, List[str]] = {
    1: ["#3E86DE"],
    2: ["#A8C4E8", "#D84B5C"],
    3: ["#A8C4E8", "#3E86DE", "#D84B5C"],
    4: ["#A8C4E8", "#3E86DE", "#D84B5C", "#A02333"],
    5: ["#A8C4E8", "#6579BE", "#3E86DE", "#D84B5C", "#A02333"],
    6: ["#A8C4E8", "#7BA8E0", "#6579BE", "#3E86DE", "#D84B5C", "#A02333"],
    7: list(SANDWICH_STACK_ORDERED),
}

_PAIRED_INTERLEAVED: List[str] = [
    "#2B6CB0",
    "#D84B5C",
    "#6579BE",
    "#A02333",
    "#3E86DE",
    "#8C3B5E",
]

# Colorblind-safe categorical palette (Okabe-Ito, high-contrast on white ordered first)
OKABE_ITO_COLORS: List[str] = [
    "#0072B2",
    "#D55E00",
    "#009E73",
    "#CC79A7",
    "#E69F00",
    "#56B4E9",
    "#222222",
    "#F0E442",
]

# Multi-cluster categorical palette for omics / ML / single-cell (Paul Tol Muted, 10 colors)
TOL_MUTED_COLORS: List[str] = [
    "#332288",
    "#88CCEE",
    "#44AA99",
    "#117733",
    "#999933",
    "#DDCC77",
    "#CC6677",
    "#882255",
    "#AA4499",
    "#6699CC",
]

# Perceptually uniform continuous scientific colormaps (8 stops each)
VIRIDIS_STOPS: List[str] = [
    "#440154",
    "#46327E",
    "#365C8D",
    "#277F8E",
    "#1FA187",
    "#4AC16D",
    "#A0DA39",
    "#FDE725",
]

CIVIDIS_STOPS: List[str] = [
    "#00204D",
    "#1F3B6D",
    "#46546C",
    "#686B70",
    "#8B8675",
    "#B1A471",
    "#D8C45C",
    "#FFEA46",
]

BATLOW_STOPS: List[str] = [
    "#011959",
    "#124260",
    "#30675D",
    "#5E7B50",
    "#9A8944",
    "#D8984C",
    "#F8B480",
    "#FACCFA",
]

# Perceptual diverging Crameri vik (#001260 -> #EAEDE9 -> #601200)
VIK_STOPS: List[str] = [
    "#001260",
    "#134B8A",
    "#71A7C4",
    "#EAEDE9",
    "#D29773",
    "#9C3B1A",
    "#601200",
]

# Perceptually uniform sequential magma
MAGMA_STOPS: List[str] = [
    "#000004",
    "#1D1147",
    "#51127C",
    "#832681",
    "#B73779",
    "#E75263",
    "#FC8961",
    "#FCFDBF",
]

_HEX_RE = re.compile(r"^#?(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})$")
_SAMPLE_PREFIX_RE = re.compile(
    r"^[A-F]\s*:\s+(?=(?:Sample|Pristine|Control|Discharged|CF|\d+\s*C\b))"
)

VALID_COLOR_SCHEMES = (
    "paired_semantic",
    "sandwich_stack",
    "sequential_blue_red",
    "deep_blue_to_red",
    "pseudocolor_zero_white",
    "diverging_blue_white_red",
    "okabe_ito",
    "tol_muted",
    "viridis",
    "cividis",
    "batlow",
    "vik",
    "magma",
)

VALID_JOURNAL_SPECS = (
    "presentation_4_3",
    "nature_single_89mm",
    "nature_double_183mm",
    "science_single_55mm",
    "science_double_184mm",
    "cell_single_85mm",
    "cell_double_174mm",
    "acs_single_3.25in",
    "ieee_single_3.5in",
)

_JOURNAL_SPEC_ALIASES: Dict[str, str] = {
    "default": "presentation_4_3",
    "presentation": "presentation_4_3",
    "nature_single": "nature_single_89mm",
    "nature_double": "nature_double_183mm",
    "science_single": "science_single_55mm",
    "science_double": "science_double_184mm",
    "cell_single": "cell_single_85mm",
    "cell_double": "cell_double_174mm",
    "acs_single": "acs_single_3.25in",
    "ieee_single": "ieee_single_3.5in",
}

VALID_AXIS_KINDS = (
    "intensity_arbitrary",
    "categorical",
    "quantitative",
    "dual_y_left",
    "dual_y_right",
    "inset",
)

VALID_AXIS_SCALES = ("linear", "log10")
VALID_TICK_DIRECTIONS = ("in", "out", "both", "none")
VALID_LEGEND_LAYOUTS = ("auto", "vertical", "horizontal")

_TICK_DIRECTION_ALIASES: Dict[str, str] = {
    "in": "in",
    "inward": "in",
    "inside": "in",
    "out": "out",
    "outward": "out",
    "outside": "out",
    "both": "both",
    "inout": "both",
    "in_out": "both",
    "none": "none",
    "off": "none",
    "hide": "none",
}

_ORIGIN_INDEXED_24_THEME: Dict[int, str] = {
    1: "#000000",
    2: "#FF0000",
    3: "#00FF00",
    4: "#0000FF",
    5: "#00FFFF",
    6: "#FF00FF",
    7: "#FFFF00",
    8: "#808000",
    9: "#000080",
    10: "#800080",
    11: "#800000",
    12: "#008000",
    13: "#008080",
    14: "#0000A0",
    15: "#FF8000",
    16: "#8000FF",
    17: "#FF0080",
    18: "#FFFFFF",
    19: "#C0C0C0",
    20: "#808080",
    21: "#FFFF80",
    22: "#80FFFF",
    23: "#FF80FF",
    24: "#404040",
}


def normalize_tick_direction(raw: Any, default: str = "in") -> str:
    """Normalize tick direction token into one of `('in', 'out', 'both', 'none')`."""
    if raw is None:
        return default
    tok = str(raw).strip().lower()
    if not tok:
        return default
    if tok in _TICK_DIRECTION_ALIASES:
        return _TICK_DIRECTION_ALIASES[tok]
    raise ValueError(
        f"ERR_CONFIG_VALIDATION: Unsupported tick_direction {raw!r}; expected one of {VALID_TICK_DIRECTIONS}."
    )


def resolve_origin_tick_bitmask(tick_direction: Any = "in", *, show_minor: bool = True) -> int:
    """
    Convert normalized tick direction + minor-tick flag to Origin LabTalk `layer.x.ticks` bitmask:
      - `1` = Major In, `2` = Major Out, `4` = Minor In, `8` = Minor Out
      - `'in'` -> `5` (or `1`), `'out'` -> `10` (or `2`), `'both'` -> `15` (or `3`), `'none'` -> `0`
    """
    d = normalize_tick_direction(tick_direction, default="in")
    if d == "none":
        return 0
    if d == "out":
        return 10 if show_minor else 2
    if d == "both":
        return 15 if show_minor else 3
    return 5 if show_minor else 1


def decode_origin_tick_bitmask(mask: Any) -> Tuple[str, bool]:
    """Decode Origin LabTalk `layer.*.ticks` integer bitmask into `(tick_direction, has_minor_ticks)`."""
    try:
        iv = int(round(float(mask)))
    except (TypeError, ValueError):
        return ("in", True)
    if iv <= 0:
        return ("none", False)
    maj_in = bool(iv & 1)
    maj_out = bool(iv & 2)
    min_in = bool(iv & 4)
    min_out = bool(iv & 8)
    has_minor = min_in or min_out
    if (maj_in and maj_out) or (min_in and min_out and not maj_in and not maj_out):
        return ("both", has_minor)
    if maj_out or (min_out and not maj_in):
        return ("out", has_minor)
    return ("in", has_minor)


class GradientLabelColors(NamedTuple):
    """
    Supports 3-tuple unpacking `(top_hex, bottom_hex, label_hex)`, attribute access,
    and dict-key lookup (`res["top_hex"]`, `res["bottom_hex"]`, `res["label_hex"]`).
    """

    top_hex: str
    bottom_hex: str
    label_hex: str

    def __getitem__(self, key: int | slice | str) -> Any:
        if isinstance(key, str):
            alias_map = {
                "top": self.top_hex,
                "top_hex": self.top_hex,
                "top_color": self.top_hex,
                "bottom": self.bottom_hex,
                "bottom_hex": self.bottom_hex,
                "bottom_color": self.bottom_hex,
                "label": self.label_hex,
                "label_hex": self.label_hex,
                "label_color": self.label_hex,
            }
            if key in alias_map:
                return alias_map[key]
            raise KeyError(f"Unknown GradientLabelColors key: {key!r}")
        return tuple.__getitem__(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def to_dict(self) -> Dict[str, str]:
        return {
            "top_hex": self.top_hex,
            "bottom_hex": self.bottom_hex,
            "label_hex": self.label_hex,
        }


def parse_hex_rgb(hex_color: str) -> Tuple[int, int, int]:
    """Parse '#RRGGBB' or '#RGB' (or named semantic key) into (r, g, b) in [0, 255]."""
    if not isinstance(hex_color, str):
        raise TypeError(f"Expected hex color string, got {type(hex_color).__name__}")
    token = hex_color.strip()
    lower_key = token.lower()
    if lower_key in SEMANTIC_PALETTE:
        token = SEMANTIC_PALETTE[lower_key]
    if not _HEX_RE.match(token):
        raise ValueError(f"Invalid hex color or semantic color name: {hex_color!r}")
    raw = token.lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


def rgb_to_hex(r: int | float, g: int | float, b: int | float) -> str:
    """Clamp RGB channels to [0, 255] and format as uppercase '#RRGGBB'."""
    ri = max(0, min(255, int(round(r))))
    gi = max(0, min(255, int(round(g))))
    bi = max(0, min(255, int(round(b))))
    return f"#{ri:02X}{gi:02X}{bi:02X}"


def normalize_hex(hex_color: str) -> str:
    """Normalize a hex string or semantic palette token to uppercase '#RRGGBB'."""
    return rgb_to_hex(*parse_hex_rgb(hex_color))


def mix_hex(color_a: str, color_b: str, weight_b: float = 0.45) -> str:
    """Linearly mix `color_a` toward `color_b` by `weight_b` in [0.0, 1.0]."""
    t = max(0.0, min(1.0, float(weight_b)))
    ra, ga, ba = parse_hex_rgb(color_a)
    rb, gb, bb = parse_hex_rgb(color_b)
    return rgb_to_hex(
        ra * (1.0 - t) + rb * t,
        ga * (1.0 - t) + gb * t,
        ba * (1.0 - t) + bb * t,
    )


def relative_luminance(hex_color: str) -> float:
    """Compute perceptual relative luminance in [0.0, 1.0]."""
    r, g, b = parse_hex_rgb(hex_color)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def visual_color_metrics(color: str) -> Tuple[float, Tuple[float, float, float]]:
    """White contrast ratio and CIELAB (sRGB, D65), independent of styling heuristics."""
    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    def f(t: float) -> float:
        return t ** (1 / 3) if t > (6 / 29) ** 3 else t * 841 / 108 + 4 / 29

    r, g, b = (linear(c / 255) for c in parse_hex_rgb(color))
    x = f((0.4124564*r + 0.3575761*g + 0.1804375*b) / 0.95047)
    lum = 0.2126729*r + 0.7151522*g + 0.0721750*b
    y = f(lum)
    z = f((0.0193339*r + 0.1191920*g + 0.9503041*b) / 1.08883)
    return 1.05 / (lum + 0.05), (116*y - 16, 500*(x-y), 200*(y-z))


def origin_rgb_int(r: int, g: int, b: int) -> int:
    """
    Encode (r, g, b) to Origin LabTalk 24-bit ocolor integer:
        16777216 + r + g*256 + b*65536
    Remaps pure black (0, 0, 0) -> (1, 1, 1) (16843009) to prevent Origin's green-black bug.
    """
    ri = max(0, min(255, int(r)))
    gi = max(0, min(255, int(g)))
    bi = max(0, min(255, int(b)))
    if ri == 0 and gi == 0 and bi == 0:
        ri = gi = bi = 1
    return 16777216 + ri + gi * 256 + bi * 65536


def hex_to_origin_rgb_int(
    color_or_r: str | Sequence[int] | int,
    g: Optional[int] = None,
    b: Optional[int] = None,
) -> int:
    """
    Convert a hex string ('#RRGGBB'), an (r, g, b) sequence, or three (r, g, b) integers
    into an Origin LabTalk RGB integer, safely remapping (0, 0, 0) -> (1, 1, 1) (16843009).
    """
    if isinstance(color_or_r, str):
        if g is not None or b is not None:
            raise TypeError("Pass either a single hex string or three (r, g, b) integers.")
        return origin_rgb_int(*parse_hex_rgb(color_or_r))
    if isinstance(color_or_r, (tuple, list)):
        if len(color_or_r) != 3:
            raise ValueError(f"Expected 3-element RGB sequence, got length {len(color_or_r)}")
        return origin_rgb_int(int(color_or_r[0]), int(color_or_r[1]), int(color_or_r[2]))
    if g is None or b is None:
        raise TypeError("When passing integer r, both g and b must also be provided.")
    return origin_rgb_int(int(color_or_r), int(g), int(b))


def origin_bgr_int_to_hex(val: int) -> str:
    """
    Decode an Origin LabTalk 24-bit BGR/COLORREF integer (`16777216 + r + (g << 8) + (b << 16)`
    or raw `r + (g << 8) + (b << 16)`) into uppercase `'#RRGGBB'`.
    """
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Expected integer Origin color value, got {type(val).__name__}")
    iv = int(round(float(val)))
    if iv <= 0:
        return "#000000"
    rgb = iv & 0xFFFFFF
    r = rgb & 0xFF
    g = (rgb >> 8) & 0xFF
    b = (rgb >> 16) & 0xFF
    return f"#{r:02X}{g:02X}{b:02X}"


def interpolate_color_stops(hex_stops: Sequence[str], n_colors: int) -> List[str]:
    """Piecewise-linearly interpolate `n_colors` '#RRGGBB' colors across `hex_stops`."""
    if n_colors < 0:
        raise ValueError(f"n_colors must be >= 0, got {n_colors}")
    if n_colors == 0:
        return []
    if not hex_stops:
        raise ValueError("hex_stops must contain at least one color.")
    stops_rgb = [parse_hex_rgb(c) for c in hex_stops]
    if len(stops_rgb) == 1:
        single = rgb_to_hex(*stops_rgb[0])
        return [single] * n_colors
    if n_colors == 1:
        mid = stops_rgb[len(stops_rgb) // 2]
        return [rgb_to_hex(*mid)]

    m = len(stops_rgb) - 1
    out: List[str] = []
    for idx in range(n_colors):
        pos = (idx / (n_colors - 1)) * m
        seg = min(m - 1, int(pos))
        frac = pos - seg
        r0, g0, b0 = stops_rgb[seg]
        r1, g1, b1 = stops_rgb[seg + 1]
        out.append(
            rgb_to_hex(
                r0 + (r1 - r0) * frac,
                g0 + (g1 - g0) * frac,
                b0 + (b1 - b0) * frac,
            )
        )
    return out


def _classify_semantic_role(role: Optional[str]) -> Tuple[str, Optional[str]]:
    """
    Classify a role hint into ('direct', hex), ('control', modifier), ('pulse', modifier),
    ('inert', None), ('middle', None), or ('auto', None).
    """
    if not role:
        return "auto", None
    raw = str(role).strip()
    if not raw:
        return "auto", None
    low = raw.lower()
    if low in SEMANTIC_PALETTE:
        return "direct", SEMANTIC_PALETTE[low]
    if _HEX_RE.match(raw):
        return "direct", normalize_hex(raw)

    inert_tokens = ("inert", "binder", "pvdf", "background", "bg", "slate", "bottom", "惰性", "背景", "基底")
    if any(tok in low for tok in inert_tokens):
        return "inert", None

    pulse_tokens = (
        "pulse", "treat", "treatment", "mod", "modified", "active", "dominant",
        "target", "fast", "high_rate", "retest", "des", "desorption", "top",
        "脉冲", "处理", "改性", "活性", "复测", "强极化",
    )
    control_tokens = (
        "control", "ctrl", "ref", "reference", "pristine", "raw", "initial",
        "base", "baseline", "conv", "conventional", "normal", "const", "cc",
        "galvanostatic", "ads", "adsorption", "slow", "covalent",
        "对照", "常规", "原始", "恒流", "初测", "基准",
    )

    is_light = any(tok in low for tok in ("light", "mild", "pristine", "initial", "weak", "原始", "轻", "浅"))
    is_strong = any(tok in low for tok in ("strong", "deep", "heavy", "severe", "max", "dominant", "强", "深", "重"))
    modifier = "light" if is_light else ("strong" if is_strong else None)

    if any(tok in low for tok in pulse_tokens):
        return "pulse", modifier
    if any(tok in low for tok in control_tokens):
        return "control", modifier
    if "middle" in low or "mid" in low:
        return "middle", modifier
    return "auto", modifier


def resolve_series_colors(
    n: int,
    roles: Optional[Sequence[Optional[str]]] = None,
    scheme: str = "paired_semantic",
) -> List[str]:
    """
    Resolve `n` semantic series colors for OriginPro / Chart Grammar layers:
      - `paired_semantic`: control/baseline -> paired blues, pulse/treatment -> paired reds,
        guaranteeing strong within-plot luminance & hue contrast.
      - `sandwich_stack`: bottom inert/baseline (slate/ice) -> middle conventional (indigo/blue)
        -> top active/dominant (pink/rose/wine).
      - `sequential_blue_red`: smooth monotonic ramp across
        `#C5DBF5 -> #6579BE -> #3E86DE -> #D84B5C -> #A02333` (ideal for >5 ordered curves).
    """
    if n < 0:
        raise ValueError(f"Series count n must be >= 0, got {n}")
    if n == 0:
        return []
    if scheme not in VALID_COLOR_SCHEMES:
        raise ValueError(f"Unsupported color scheme {scheme!r}; expected one of {VALID_COLOR_SCHEMES}")
    if roles is not None and len(roles) != n:
        raise ValueError(f"Length of roles ({len(roles)}) must match n ({n})")

    if scheme == "sequential_blue_red":
        if roles is not None:
            resolved = []
            base_seq = interpolate_color_stops(SEQUENTIAL_BLUE_RED_STOPS, n)
            for idx, r_hint in enumerate(roles):
                cls, val = _classify_semantic_role(r_hint)
                resolved.append(val if cls == "direct" and val else base_seq[idx])
            return resolved
        return interpolate_color_stops(SEQUENTIAL_BLUE_RED_STOPS, n)

    if scheme == "deep_blue_to_red":
        if roles is not None:
            resolved = []
            base_seq = interpolate_color_stops(DEEP_BLUE_TO_RED_STOPS, n)
            for idx, r_hint in enumerate(roles):
                cls, val = _classify_semantic_role(r_hint)
                resolved.append(val if cls == "direct" and val else base_seq[idx])
            return resolved
        return interpolate_color_stops(DEEP_BLUE_TO_RED_STOPS, n)

    if scheme == "pseudocolor_zero_white":
        return interpolate_color_stops(PSEUDOCOLOR_ZERO_WHITE_STOPS, n)

    if scheme == "diverging_blue_white_red":
        return interpolate_color_stops(DIVERGING_BLUE_WHITE_RED_STOPS, n)

    if scheme in ("okabe_ito", "tol_muted"):
        discrete_pool = OKABE_ITO_COLORS if scheme == "okabe_ito" else TOL_MUTED_COLORS
        base_disc = [discrete_pool[i % len(discrete_pool)] for i in range(n)]
        if roles is not None:
            resolved_disc: List[str] = []
            for idx, r_hint in enumerate(roles):
                cls, val = _classify_semantic_role(r_hint)
                resolved_disc.append(val if cls == "direct" and val else base_disc[idx])
            return resolved_disc
        return base_disc

    if scheme in ("viridis", "cividis", "batlow", "vik", "magma"):
        ramp_map = {
            "viridis": VIRIDIS_STOPS,
            "cividis": CIVIDIS_STOPS,
            "batlow": BATLOW_STOPS,
            "vik": VIK_STOPS,
            "magma": MAGMA_STOPS,
        }
        base_ramp = interpolate_color_stops(ramp_map[scheme], n)
        if roles is not None:
            resolved_ramp: List[str] = []
            for idx, r_hint in enumerate(roles):
                cls, val = _classify_semantic_role(r_hint)
                resolved_ramp.append(val if cls == "direct" and val else base_ramp[idx])
            return resolved_ramp
        return base_ramp

    if scheme == "sandwich_stack":
        base_stack = (
            list(_SANDWICH_BY_COUNT[n])
            if n in _SANDWICH_BY_COUNT
            else interpolate_color_stops(SANDWICH_STACK_ORDERED, n)
        )
        if roles is None:
            return base_stack
        inert_pool = ["#A8C4E8", "#C2D8F2"]
        mid_pool = ["#6579BE", "#3E86DE"]
        top_pool = ["#D84B5C", "#A02333", "#E88B9C"]
        c_inert = c_mid = c_top = 0
        out_stack: List[str] = []
        for idx, r_hint in enumerate(roles):
            cls, val = _classify_semantic_role(r_hint)
            if cls == "direct" and val:
                out_stack.append(val)
            elif cls == "inert":
                out_stack.append(inert_pool[c_inert % len(inert_pool)])
                c_inert += 1
            elif cls in ("control", "middle"):
                out_stack.append(mid_pool[c_mid % len(mid_pool)])
                c_mid += 1
            elif cls == "pulse":
                out_stack.append(top_pool[c_top % len(top_pool)])
                c_top += 1
            else:
                out_stack.append(base_stack[idx])
        return out_stack

    # scheme == "paired_semantic"
    if roles is None:
        if n <= len(_PAIRED_INTERLEAVED):
            return list(_PAIRED_INTERLEAVED[:n])
        # Extend beyond 6 while keeping high adjacent contrast
        extra = interpolate_color_stops(SEQUENTIAL_BLUE_RED_STOPS, n - len(_PAIRED_INTERLEAVED))
        return list(_PAIRED_INTERLEAVED) + extra

    classified = [_classify_semantic_role(r) for r in roles]
    total_ctrl = sum(1 for c, _ in classified if c == "control")
    total_pulse = sum(1 for c, _ in classified if c == "pulse")

    # High-contrast within-family pools (never pale near-white on white paper)
    ctrl_pool = ["#7BA8E0", "#2B6CB0", "#6579BE"] if total_ctrl >= 2 and total_pulse == 0 else ["#2B6CB0", "#3E86DE", "#6579BE"]
    pulse_pool = ["#E07A8C", "#A02333", "#D84B5C"] if total_pulse >= 2 and total_ctrl == 0 else ["#D84B5C", "#A02333", "#E07A8C"]
    inert_pool = ["#9BB8E0", "#B5CCE8"]

    i_ctrl = i_pulse = i_inert = i_auto = 0
    colors: List[str] = []
    for cls, mod in classified:
        if cls == "direct" and mod:
            colors.append(mod)
        elif cls == "inert":
            colors.append(inert_pool[i_inert % len(inert_pool)])
            i_inert += 1
        elif cls == "control":
            if mod == "light":
                colors.append("#7BA8E0")
            elif mod == "strong":
                colors.append("#2B6CB0" if "#2B6CB0" not in colors else "#6579BE")
            else:
                colors.append(ctrl_pool[i_ctrl % len(ctrl_pool)])
                i_ctrl += 1
        elif cls == "pulse":
            if mod == "light":
                colors.append("#E07A8C")
            elif mod == "strong":
                colors.append("#A02333")
            else:
                colors.append(pulse_pool[i_pulse % len(pulse_pool)])
                i_pulse += 1
        else:
            colors.append(_PAIRED_INTERLEAVED[i_auto % len(_PAIRED_INTERLEAVED)])
            i_auto += 1
    return colors


# ---------------------------------------------------------------------------
# Unified Publication Layout & Typography Spec (Single Source of Truth)
# ---------------------------------------------------------------------------
UNIFIED_SPEC: Dict[str, Any] = {
    # Family A: Standard 4:3 Rectangular Single Panel -> 3120 x 2340 px @ 300 DPI (exact 4:3 outer & inner!)
    "page_rect_w_in": 10.40,
    "page_rect_h_in": 7.80,
    "box_rect_left_in": 2.15,
    "box_rect_top_in": 0.95,
    "box_rect_w_in": 6.40,
    "box_rect_h_in": 4.80,
    # Family B: 1:1 Square Single Panel (EIS, DRT Contour, Heatmap) -> 3120 x 2340 px @ 300 DPI
    # Shares EXACT SAME 10.40 x 7.80 in canvas, top (0.95 in), and bottom (5.75 in) as Family A so equal-width layouts never distort!
    "page_sq_w_in": 10.40,
    "page_sq_h_in": 7.80,
    "box_sq_left_in": 2.80,
    "box_sq_top_in": 0.95,
    "box_sq_side_in": 4.80,
    # Bode Dual-Panel (total top..bottom = 0.95 .. 5.75 in = 4.80 in, aligned 0 px with Family A & B!)
    "bode_top_in": 0.95,
    "bode_sub_h_in": 2.22,
    "bode_gap_in": 0.36,
    # Default Typography & Font Profile (Preset 1: Times New Roman Bold 28/24/22/22 pt)
    "font_family": "Times New Roman",
    "bold": True,
    "bold_int": 1,
    "axis_title_pt": 28.0,
    "tick_label_pt": 24.0,
    "legend_pt": 22.0,
    "callout_pt": 22.0,
    "inset_tick_pt": 15.0,
    "inset_title_pt": 16.0,
    # Unified Stroke Hierarchy & 2D Pure Markers
    "box_lw_pt": 3.0,
    "curve_lw_pt": 3.0,
    "curve_w_units": 1500,
    "sub_lw_pt": 1.6,
    "sub_w_units": 800,
    "inset_box_lw_pt": 2.0,
    "bar_border_lw_pt": 1.5,
    "pastel_fill_weight": 0.36,
    "marker_cmd_2d": 2,  # Origin `-k 2`: pure 2D circle (interior 1=solid, 2=open white)
    "marker_size_pt": 7.5,
    "inset_marker_size_pt": 5.0,
    # Composable Axis Frame / Tick / Ink / Legend Defaults (v8.4 / v9.2.2)
    "axis_frame": "box",
    "tick_direction": "in",
    "mirror_ticks": False,
    "minor_ticks_linear": 1,
    "minor_ticks_log": 8,
    "ink_color": "#111111",
    "grid_x": False,
    "grid_y": False,
    "grid_color": "#D8E0EA",
    "grid_style": "dashed",
    "grid_lw_pt": 0.8,
    "legend_box": False,
    "legend_layout": "auto",
    "fixed_layer_scale": False,
    "lock_legend_pt": False,
    "legend_ncols": None,
    "legend_grid_align": True,
    "legend_linespace": None,
    "series_palette": None,
}


def _extract_flat_style_overrides(style_overrides: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalize structured (`typography`, `axes`, `colors`, `plots`) or flat style_overrides into canonical runtime keys."""
    if not isinstance(style_overrides, dict) or not style_overrides:
        return {}
    flat: Dict[str, Any] = {}

    typo = style_overrides.get("typography")
    if isinstance(typo, dict):
        if typo.get("font_family"):
            flat["font_family"] = str(typo["font_family"]).strip()
        if typo.get("font_weight") is not None:
            wt = str(typo["font_weight"]).strip().lower()
            flat["font_weight"] = wt
            flat["bold"] = wt in ("bold", "700", "800", "900", "semibold", "demi")
        elif "bold" in typo and typo["bold"] is not None:
            is_b = bool(typo["bold"])
            flat["bold"] = is_b
            flat["font_weight"] = "bold" if is_b else "regular"
        for k in ("axis_title_pt", "tick_label_pt", "legend_pt", "callout_pt", "inset_tick_pt", "inset_title_pt"):
            if typo.get(k) is not None:
                flat[k] = float(typo[k])
        if typo.get("lock_legend_pt") is not None:
            flat["lock_legend_pt"] = bool(typo["lock_legend_pt"])
        if typo.get("fixed_layer_scale") is not None:
            flat["fixed_layer_scale"] = bool(typo["fixed_layer_scale"])
        if typo.get("scale_elements") is not None:
            se_tok = str(typo["scale_elements"]).strip().lower()
            if se_tok in ("fixed", "fixed_factor_1", "fixed_1", "1"):
                flat["fixed_layer_scale"] = True
            elif se_tok in ("auto", "default", "layer_scale"):
                flat["fixed_layer_scale"] = False

    axes_ov = style_overrides.get("axes")
    if isinstance(axes_ov, dict):
        frame_val = axes_ov.get("frame", axes_ov.get("axis_frame"))
        if frame_val is not None:
            fv = str(frame_val).strip().lower()
            flat["axis_frame"] = "open_l" if fv in ("open_l", "l_frame", "open", "l") else "box"
        if axes_ov.get("mirror_ticks") is not None:
            flat["mirror_ticks"] = bool(axes_ov["mirror_ticks"])
        if axes_ov.get("minor_ticks_linear") is not None:
            flat["minor_ticks_linear"] = max(0, int(axes_ov["minor_ticks_linear"]))
        if axes_ov.get("minor_ticks_log") is not None:
            flat["minor_ticks_log"] = max(0, int(axes_ov["minor_ticks_log"]))
        lw_val = axes_ov.get("box_lw_pt", axes_ov.get("line_width_pt"))
        if lw_val is not None:
            flat["box_lw_pt"] = float(lw_val)
        if axes_ov.get("inset_box_lw_pt") is not None:
            flat["inset_box_lw_pt"] = float(axes_ov["inset_box_lw_pt"])
        if axes_ov.get("ink_color"):
            flat["ink_color"] = str(axes_ov["ink_color"]).strip()
        td_val = axes_ov.get("tick_direction", axes_ov.get("ticks"))
        if td_val is not None and str(td_val).strip():
            flat["tick_direction"] = normalize_tick_direction(td_val)
        if axes_ov.get("show_grid") is not None:
            sg_v = axes_ov["show_grid"]
            if isinstance(sg_v, bool):
                flat["grid_x"] = sg_v
                flat["grid_y"] = sg_v
            else:
                sg_t = str(sg_v).strip().lower()
                if sg_t in ("true", "1", "yes", "both", "xy"):
                    flat["grid_x"], flat["grid_y"] = True, True
                elif sg_t == "y":
                    flat["grid_x"], flat["grid_y"] = False, True
                elif sg_t == "x":
                    flat["grid_x"], flat["grid_y"] = True, False
                else:
                    flat["grid_x"], flat["grid_y"] = False, False
        if axes_ov.get("grid_x") is not None:
            flat["grid_x"] = bool(axes_ov["grid_x"])
        if axes_ov.get("grid_y") is not None:
            flat["grid_y"] = bool(axes_ov["grid_y"])
        if axes_ov.get("grid_color"):
            flat["grid_color"] = str(axes_ov["grid_color"]).strip()
        if axes_ov.get("grid_style"):
            flat["grid_style"] = str(axes_ov["grid_style"]).strip().lower()
        if axes_ov.get("grid_lw_pt") is not None:
            flat["grid_lw_pt"] = float(axes_ov["grid_lw_pt"])

    leg_ov = style_overrides.get("legend")
    if isinstance(leg_ov, dict):
        if leg_ov.get("box") is not None:
            flat["legend_box"] = bool(leg_ov["box"])
        elif leg_ov.get("framed") is not None:
            flat["legend_box"] = bool(leg_ov["framed"])
        if leg_ov.get("layout") is not None and str(leg_ov["layout"]).strip():
            flat["legend_layout"] = str(leg_ov["layout"]).strip().lower()
        if leg_ov.get("lock_pt") is not None:
            flat["lock_legend_pt"] = bool(leg_ov["lock_pt"])
        elif leg_ov.get("lock_legend_pt") is not None:
            flat["lock_legend_pt"] = bool(leg_ov["lock_legend_pt"])
        if leg_ov.get("ncols") is not None:
            flat["legend_ncols"] = int(leg_ov["ncols"])
        elif leg_ov.get("legend_ncols") is not None:
            flat["legend_ncols"] = int(leg_ov["legend_ncols"])
        if leg_ov.get("grid_align") is not None:
            flat["legend_grid_align"] = bool(leg_ov["grid_align"])
        elif leg_ov.get("legend_grid_align") is not None:
            flat["legend_grid_align"] = bool(leg_ov["legend_grid_align"])
        if leg_ov.get("linespace") is not None:
            flat["legend_linespace"] = int(round(float(leg_ov["linespace"])))
        elif leg_ov.get("legend_linespace") is not None:
            flat["legend_linespace"] = int(round(float(leg_ov["legend_linespace"])))

    def _apply_canvas_box_pairs(src_map: Dict[str, Any]) -> None:
        raw_cin = src_map.get("canvas_in")
        if isinstance(raw_cin, (list, tuple)) and len(raw_cin) == 2:
            cw_i, ch_i = float(raw_cin[0]), float(raw_cin[1])
            flat["page_rect_w_in"] = cw_i
            flat["page_rect_h_in"] = ch_i
            flat["page_sq_w_in"] = cw_i
            flat["page_sq_h_in"] = ch_i
        raw_bin = src_map.get("plot_box_in")
        if isinstance(raw_bin, (list, tuple)) and len(raw_bin) == 4:
            bl_i, bt_i, bw_i, bh_i = [float(v) for v in raw_bin]
            flat["box_rect_left_in"] = bl_i
            flat["box_rect_top_in"] = bt_i
            flat["box_rect_w_in"] = bw_i
            flat["box_rect_h_in"] = bh_i
            sq_side = min(bw_i, bh_i)
            flat["box_sq_top_in"] = bt_i
            flat["box_sq_side_in"] = sq_side
            flat["box_sq_left_in"] = round(bl_i + 0.5 * max(0.0, bw_i - sq_side), 4)
        for ck in (
            "page_rect_w_in",
            "page_rect_h_in",
            "box_rect_left_in",
            "box_rect_top_in",
            "box_rect_w_in",
            "box_rect_h_in",
            "page_sq_w_in",
            "page_sq_h_in",
            "box_sq_left_in",
            "box_sq_top_in",
            "box_sq_side_in",
        ):
            if src_map.get(ck) is not None:
                flat[ck] = float(src_map[ck])

    canvas_ov = style_overrides.get("canvas")
    if isinstance(canvas_ov, dict):
        _apply_canvas_box_pairs(canvas_ov)
        if canvas_ov.get("fixed_layer_scale") is not None:
            flat["fixed_layer_scale"] = bool(canvas_ov["fixed_layer_scale"])
        if canvas_ov.get("scale_elements") is not None:
            se_c = str(canvas_ov["scale_elements"]).strip().lower()
            if se_c in ("fixed", "fixed_factor_1", "fixed_1", "1"):
                flat["fixed_layer_scale"] = True
            elif se_c in ("auto", "default", "layer_scale"):
                flat["fixed_layer_scale"] = False

    colors_ov = style_overrides.get("colors")
    if isinstance(colors_ov, dict):
        pal = colors_ov.get("palette", colors_ov.get("series_palette"))
        if isinstance(pal, (list, tuple)) and pal:
            flat["series_palette"] = [str(c) for c in pal]
        if colors_ov.get("color_scheme"):
            flat["color_scheme"] = str(colors_ov["color_scheme"]).strip()
        if colors_ov.get("ink_color"):
            flat["ink_color"] = str(colors_ov["ink_color"]).strip()

    plots_ov = style_overrides.get("plots")
    if isinstance(plots_ov, dict):
        for k in ("curve_lw_pt", "sub_lw_pt", "marker_size_pt", "inset_marker_size_pt", "bar_border_lw_pt", "pastel_fill_weight"):
            if plots_ov.get(k) is not None:
                flat[k] = float(plots_ov[k])

    # Also honor direct flat keys in style_overrides
    direct_float_keys = (
        "axis_title_pt",
        "tick_label_pt",
        "legend_pt",
        "callout_pt",
        "inset_tick_pt",
        "inset_title_pt",
        "box_lw_pt",
        "inset_box_lw_pt",
        "bar_border_lw_pt",
        "pastel_fill_weight",
        "grid_lw_pt",
        "curve_lw_pt",
        "sub_lw_pt",
        "marker_size_pt",
        "inset_marker_size_pt",
    )
    for k in direct_float_keys:
        if style_overrides.get(k) is not None:
            flat[k] = float(style_overrides[k])
    if style_overrides.get("font_family"):
        flat["font_family"] = str(style_overrides["font_family"]).strip()
    if style_overrides.get("font_weight") is not None:
        wt = str(style_overrides["font_weight"]).strip().lower()
        flat["font_weight"] = wt
        flat["bold"] = wt in ("bold", "700", "800", "900", "semibold", "demi")
    elif "bold" in style_overrides and style_overrides["bold"] is not None:
        is_b = bool(style_overrides["bold"])
        flat["bold"] = is_b
        flat["font_weight"] = "bold" if is_b else "regular"
    if style_overrides.get("axis_frame") is not None:
        fv = str(style_overrides["axis_frame"]).strip().lower()
        flat["axis_frame"] = "open_l" if fv in ("open_l", "l_frame", "open", "l") else "box"
    if style_overrides.get("tick_direction") is not None and str(style_overrides["tick_direction"]).strip():
        flat["tick_direction"] = normalize_tick_direction(style_overrides["tick_direction"])
    if style_overrides.get("mirror_ticks") is not None:
        flat["mirror_ticks"] = bool(style_overrides["mirror_ticks"])
    if style_overrides.get("minor_ticks_linear") is not None:
        flat["minor_ticks_linear"] = max(0, int(style_overrides["minor_ticks_linear"]))
    if style_overrides.get("minor_ticks_log") is not None:
        flat["minor_ticks_log"] = max(0, int(style_overrides["minor_ticks_log"]))
    if style_overrides.get("show_grid") is not None:
        sg_f = style_overrides["show_grid"]
        if isinstance(sg_f, bool):
            flat["grid_x"], flat["grid_y"] = sg_f, sg_f
        else:
            sg_ft = str(sg_f).strip().lower()
            if sg_ft in ("true", "1", "yes", "both", "xy"):
                flat["grid_x"], flat["grid_y"] = True, True
            elif sg_ft == "y":
                flat["grid_x"], flat["grid_y"] = False, True
            elif sg_ft == "x":
                flat["grid_x"], flat["grid_y"] = True, False
            else:
                flat["grid_x"], flat["grid_y"] = False, False
    if style_overrides.get("grid_x") is not None:
        flat["grid_x"] = bool(style_overrides["grid_x"])
    if style_overrides.get("grid_y") is not None:
        flat["grid_y"] = bool(style_overrides["grid_y"])
    if style_overrides.get("grid_color"):
        flat["grid_color"] = str(style_overrides["grid_color"]).strip()
    if style_overrides.get("grid_style"):
        flat["grid_style"] = str(style_overrides["grid_style"]).strip().lower()
    if style_overrides.get("legend_box") is not None:
        flat["legend_box"] = bool(style_overrides["legend_box"])
    if style_overrides.get("legend_layout") is not None and str(style_overrides["legend_layout"]).strip():
        flat["legend_layout"] = str(style_overrides["legend_layout"]).strip().lower()
    if style_overrides.get("fixed_layer_scale") is not None:
        flat["fixed_layer_scale"] = bool(style_overrides["fixed_layer_scale"])
    if style_overrides.get("scale_elements") is not None:
        se_flat = str(style_overrides["scale_elements"]).strip().lower()
        if se_flat in ("fixed", "fixed_factor_1", "fixed_1", "1"):
            flat["fixed_layer_scale"] = True
        elif se_flat in ("auto", "default", "layer_scale"):
            flat["fixed_layer_scale"] = False
    if style_overrides.get("lock_legend_pt") is not None:
        flat["lock_legend_pt"] = bool(style_overrides["lock_legend_pt"])
    if style_overrides.get("legend_ncols") is not None:
        flat["legend_ncols"] = int(style_overrides["legend_ncols"])
    if style_overrides.get("legend_grid_align") is not None:
        flat["legend_grid_align"] = bool(style_overrides["legend_grid_align"])
    if style_overrides.get("legend_linespace") is not None:
        flat["legend_linespace"] = int(round(float(style_overrides["legend_linespace"])))
    _apply_canvas_box_pairs(style_overrides)
    if style_overrides.get("ink_color"):
        flat["ink_color"] = str(style_overrides["ink_color"]).strip()
    if isinstance(style_overrides.get("custom_palette"), (list, tuple)) and style_overrides["custom_palette"]:
        flat["series_palette"] = [str(c) for c in style_overrides["custom_palette"]]
    if isinstance(style_overrides.get("series_palette"), (list, tuple)) and style_overrides["series_palette"]:
        flat["series_palette"] = [str(c) for c in style_overrides["series_palette"]]
    if style_overrides.get("color_scheme"):
        flat["color_scheme"] = str(style_overrides["color_scheme"]).strip()

    return flat


def _apply_flat_overrides_to_theme_inplace(
    out: Dict[str, Any],
    flat: Dict[str, Any],
    *,
    is_figure_override: bool = False,
) -> None:
    """Apply normalized flat style override keys onto a theme dictionary in place."""
    if not flat:
        return
    on = out.setdefault("origin_native", {})

    if "font_family" in flat:
        out["font_family"] = flat["font_family"]
    if "font_weight" in flat:
        out["font_weight"] = flat["font_weight"]
    elif "bold" in flat:
        out["font_weight"] = "bold" if bool(flat["bold"]) else "regular"
    if "box_lw_pt" in flat:
        out["figure_box_linewidth"] = flat["box_lw_pt"]
        out["tick_width"] = flat["box_lw_pt"]
        out["major_tick_length"] = max(2.4, round(flat["box_lw_pt"] * 3.6, 2))
        out["log_minor_tick_length"] = max(1.5, round(flat["box_lw_pt"] * 2.2, 2))
        on["box_linewidth_pt"] = flat["box_lw_pt"]
    if "inset_box_lw_pt" in flat:
        out["inset_box_linewidth"] = flat["inset_box_lw_pt"]
        on["inset_box_linewidth_pt"] = flat["inset_box_lw_pt"]
    if "curve_lw_pt" in flat:
        out["curve_linewidth"] = flat["curve_lw_pt"]
        on["curve_w"] = int(round(flat["curve_lw_pt"] * 500.0))
        on["fit_envelope_w"] = int(round(flat["curve_lw_pt"] * 500.0))
    if "sub_lw_pt" in flat:
        out["guide_linewidth"] = flat["sub_lw_pt"]
        out["callout_leader_linewidth"] = flat["sub_lw_pt"]
        on["component_w"] = int(round(flat["sub_lw_pt"] * 500.0))
        on["baseline_w"] = int(round(flat["sub_lw_pt"] * 460.0))
        on["guide_w"] = int(round(flat["sub_lw_pt"] * 500.0))
    if "bar_border_lw_pt" in flat:
        on["bar_border_linewidth_pt"] = flat["bar_border_lw_pt"]
    if "pastel_fill_weight" in flat:
        on["pastel_fill_mix"] = max(0.0, min(1.0, float(flat["pastel_fill_weight"])))
    if "axis_title_pt" in flat:
        out["axis_label_size"] = flat["axis_title_pt"]
        on["axis_title_pt"] = flat["axis_title_pt"]
        on["dual_y_axis_title_pt"] = flat["axis_title_pt"]
    if "tick_label_pt" in flat:
        out["tick_label_size"] = flat["tick_label_pt"]
        on["tick_label_pt"] = flat["tick_label_pt"]
    if "legend_pt" in flat:
        out["title_annot_size"] = flat["legend_pt"]
        on["legend_pt"] = flat["legend_pt"]
    if "callout_pt" in flat:
        out["callout_font_size"] = flat["callout_pt"]
        out["bar_value_label_size"] = flat["callout_pt"]
        on["value_label_pt"] = flat["callout_pt"]
    if "inset_tick_pt" in flat:
        on["inset_tick_label_pt"] = flat["inset_tick_pt"]
    if "inset_title_pt" in flat:
        on["inset_title_pt"] = flat["inset_title_pt"]
    if "marker_size_pt" in flat:
        on["marker_size_pt"] = flat["marker_size_pt"]
    if "inset_marker_size_pt" in flat:
        on["inset_marker_size_pt"] = flat["inset_marker_size_pt"]
    if "series_palette" in flat:
        pal_norm = [normalize_hex(c) for c in flat["series_palette"]]
        out["series_palette"] = list(pal_norm)
        out["_custom_palette_override"] = list(pal_norm)
        if is_figure_override:
            out["_figure_palette_override"] = list(pal_norm)
    if "color_scheme" in flat:
        out["color_scheme"] = flat["color_scheme"]
        out["_color_scheme_override"] = flat["color_scheme"]
    if "ink_color" in flat:
        out["ink_color"] = normalize_hex(flat["ink_color"])
    if "grid_color" in flat:
        out["grid_color"] = normalize_hex(flat["grid_color"])
    for ax_k in (
        "axis_frame",
        "tick_direction",
        "mirror_ticks",
        "minor_ticks_linear",
        "minor_ticks_log",
        "grid_x",
        "grid_y",
        "grid_style",
        "grid_lw_pt",
        "legend_box",
        "legend_layout",
        "fixed_layer_scale",
        "lock_legend_pt",
        "legend_ncols",
        "legend_grid_align",
        "legend_linespace",
    ):
        if ax_k in flat:
            out[ax_k] = flat[ax_k]
    for geom_k in (
        "page_rect_w_in",
        "page_rect_h_in",
        "box_rect_left_in",
        "box_rect_top_in",
        "box_rect_w_in",
        "box_rect_h_in",
        "page_sq_w_in",
        "page_sq_h_in",
        "box_sq_left_in",
        "box_sq_top_in",
        "box_sq_side_in",
    ):
        if geom_k in flat:
            on[geom_k] = float(flat[geom_k])
    if "mirror_ticks" in flat:
        out["tick_top"] = bool(flat["mirror_ticks"])
        out["tick_right"] = bool(flat["mirror_ticks"])
    if "minor_ticks_linear" in flat:
        out["show_minor_ticks"] = bool(int(flat["minor_ticks_linear"]) > 0)

    if ("box_lw_pt" in flat or "inset_box_lw_pt" in flat or "tick_direction" in flat or "mirror_ticks" in flat) and isinstance(out.get("axis_tick_matrix"), dict):
        for ak, apol in out["axis_tick_matrix"].items():
            if not isinstance(apol, dict):
                continue
            if ak == "inset" and "inset_box_lw_pt" in flat:
                apol["box_linewidth_pt"] = flat["inset_box_lw_pt"]
            elif ak != "inset" and "box_lw_pt" in flat:
                apol["box_linewidth_pt"] = flat["box_lw_pt"]
            if "tick_direction" in flat and ak != "inset":
                td_m = flat["tick_direction"]
                if apol.get("x_major") not in (None, "none"):
                    apol["x_major"] = td_m
                if apol.get("y_major") not in (None, "none"):
                    apol["y_major"] = td_m
                if apol.get("y2_major") not in (None, "none"):
                    apol["y2_major"] = td_m
            if "mirror_ticks" in flat and ak != "inset":
                if "top_ticks" in apol:
                    apol["top_ticks"] = bool(flat["mirror_ticks"])
                if "right_ticks" in apol:
                    apol["right_ticks"] = bool(flat["mirror_ticks"])

    if isinstance(out.get("bar_style"), dict) and isinstance(out["bar_style"].get("grouped_gradient"), dict):
        gg = out["bar_style"]["grouped_gradient"]
        if "bar_border_lw_pt" in flat:
            gg["edge_linewidth_pt"] = flat["bar_border_lw_pt"]
        if "callout_pt" in flat:
            cp = float(flat["callout_pt"])
            gg["value_label_size_pt"] = cp
            gg["dense_value_label_size_pt"] = (
                max(5.0, round(cp - 1.0, 2)) if cp <= 14.0 else max(5.0, round(cp * (16.0 / 22.0), 2))
            )
        if "sub_lw_pt" in flat:
            gg["error_bar_linewidth_pt"] = flat["sub_lw_pt"]

    if isinstance(out.get("composite_print_profile"), dict):
        cpp = out["composite_print_profile"]
        if "axis_title_pt" in flat:
            cpp["axis_title_pt"] = flat["axis_title_pt"]
        if "tick_label_pt" in flat:
            cpp["tick_label_pt"] = flat["tick_label_pt"]
        if "legend_pt" in flat:
            cpp["legend_pt"] = flat["legend_pt"]
        if "box_lw_pt" in flat:
            cpp["box_linewidth_pt"] = flat["box_lw_pt"]
        if "curve_lw_pt" in flat:
            cpp["curve_linewidth_pt"] = flat["curve_lw_pt"]


def apply_style_overrides_to_theme(
    theme_dict: Dict[str, Any],
    style_overrides: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Layer figure-level `style_overrides` (`typography`, `axes`, `colors`, `plots` or flat keys)
    onto a loaded theme dictionary so downstream compilers inherit custom fonts, palettes, and stroke sizes.
    """
    out = copy.deepcopy(theme_dict)
    if not isinstance(style_overrides, dict) or not style_overrides:
        return out

    merged_ov = copy.deepcopy(out.get("style_overrides") or {})
    for k, v in style_overrides.items():
        if isinstance(v, dict) and isinstance(merged_ov.get(k), dict):
            merged_ov[k].update(copy.deepcopy(v))
        else:
            merged_ov[k] = copy.deepcopy(v)
    out["style_overrides"] = merged_ov

    flat = _extract_flat_style_overrides(merged_ov)
    _apply_flat_overrides_to_theme_inplace(out, flat, is_figure_override=True)
    return out


def _normalize_sample_visual_entry(
    sample_id: str,
    raw_entry: Any,
    paper_id: str,
) -> Dict[str, Any]:
    """Normalize a single sample entry inside `paper_style.samples`."""
    sid = str(sample_id or "").strip()
    if not sid:
        raise ValueError("paper_style sample_id must be a non-empty string.")
    if isinstance(raw_entry, str):
        return {
            "sample_id": sid,
            "canonical_name": sid,
            "aliases": [],
            "color": normalize_hex(raw_entry),
            "line_style": None,
            "line_width_pt": None,
            "marker_style": None,
            "marker_size_pt": None,
            "role": None,
            "paper_id": paper_id,
        }
    if not isinstance(raw_entry, dict):
        raise TypeError(
            f"paper_style.samples[{sid!r}] must be a dict or hex color string, got {type(raw_entry).__name__}"
        )

    canonical_name = str(
        raw_entry.get("canonical_name") or raw_entry.get("name") or sid
    ).strip() or sid

    raw_aliases = raw_entry.get("aliases")
    aliases: List[str] = []
    if isinstance(raw_aliases, str):
        raw_aliases = [raw_aliases]
    if isinstance(raw_aliases, (list, tuple)):
        seen_a: set[str] = set()
        for a in raw_aliases:
            a_s = str(a or "").strip()
            if a_s and a_s not in seen_a:
                seen_a.add(a_s)
                aliases.append(a_s)

    raw_color = raw_entry.get("color")
    color = normalize_hex(str(raw_color)) if raw_color is not None and str(raw_color).strip() else None

    raw_ls = raw_entry.get("line_style", raw_entry.get("linestyle"))
    line_style = str(raw_ls).strip().lower() if raw_ls is not None and str(raw_ls).strip() else None

    raw_lw = raw_entry.get("line_width_pt", raw_entry.get("linewidth_pt"))
    line_width_pt = float(raw_lw) if raw_lw is not None else None

    raw_ms = raw_entry.get("marker_style", raw_entry.get("marker"))
    marker_style = str(raw_ms).strip() if raw_ms is not None and str(raw_ms).strip() else None

    raw_msz = raw_entry.get("marker_size_pt", raw_entry.get("markersize_pt"))
    marker_size_pt = float(raw_msz) if raw_msz is not None else None

    raw_role = raw_entry.get("role")
    role = str(raw_role).strip() if raw_role is not None and str(raw_role).strip() else None

    return {
        "sample_id": sid,
        "canonical_name": canonical_name,
        "aliases": aliases,
        "color": color,
        "line_style": line_style,
        "line_width_pt": line_width_pt,
        "marker_style": marker_style,
        "marker_size_pt": marker_size_pt,
        "role": role,
        "paper_id": paper_id,
    }


def load_paper_style(
    path_or_dict: Dict[str, Any] | str | Path,
    *,
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Load and normalize a paper-level visual consistency specification (`paper_style.json` path
    or inline dict).

    Supported schema fields:
      - `paper_id`: identifier recorded in `_provenance` (`"paper_style:<paper_id>"`)
      - `base_theme` / `style_preset`: paper default base theme preset
      - `journal_spec`: optional paper-level journal physical layout spec
      - `style_overrides`: global `typography`, `axes`, `colors`, `plots` (or flat keys)
      - `color_cycle` / `palette`: ordered hex/semantic color cycle for unmatched series
      - `color_scheme`: optional fallback semantic color scheme
      - `samples`: mapping (`sample_id -> {canonical_name, aliases, color, line_style,
        line_width_pt, marker_style, marker_size_pt, role}`) or list of sample spec dicts
    """
    source_path: Optional[str] = None
    file_stem: Optional[str] = None

    if isinstance(path_or_dict, dict):
        if path_or_dict.get("_normalized") is True:
            return copy.deepcopy(path_or_dict)
        raw = copy.deepcopy(path_or_dict)
    elif isinstance(path_or_dict, (str, Path)):
        raw_str = str(path_or_dict).strip()
        if not raw_str:
            raise ValueError("paper_style path cannot be empty.")
        cand = Path(raw_str)
        target: Optional[Path] = None
        if cand.is_absolute() and cand.exists():
            target = cand.resolve()
        elif base_dir is not None and (Path(base_dir) / cand).exists():
            target = (Path(base_dir) / cand).resolve()
        elif cand.exists():
            target = cand.resolve()
        elif (PRESET_DIR / raw_str).exists():
            target = (PRESET_DIR / raw_str).resolve()
        elif (PRESET_DIR / f"{raw_str}.json").exists():
            target = (PRESET_DIR / f"{raw_str}.json").resolve()
        if target is None:
            raise FileNotFoundError(f"Paper style file not found: {path_or_dict}")
        loaded_obj = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded_obj, dict):
            raise ValueError(
                f"Paper style file {target} must contain a JSON object, got {type(loaded_obj).__name__}"
            )
        raw = loaded_obj
        source_path = str(target)
        file_stem = target.stem
    else:
        raise TypeError(
            f"load_paper_style expects a dict or path, got {type(path_or_dict).__name__}"
        )

    paper_id = str(
        raw.get("paper_id") or raw.get("id") or file_stem or "inline"
    ).strip() or "inline"

    raw_base_theme = raw.get("base_theme") or raw.get("style_preset")
    if isinstance(raw_base_theme, dict):
        base_theme: Optional[str | Dict[str, Any]] = copy.deepcopy(raw_base_theme) if raw_base_theme else None
    elif raw_base_theme is not None and str(raw_base_theme).strip():
        base_theme = str(raw_base_theme).strip()
    else:
        base_theme = None

    raw_js = raw.get("journal_spec")
    journal_spec: Optional[str] = None
    if raw_js is not None and raw_js != "":
        if not isinstance(raw_js, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", raw_js):
            raise ValueError(f"Unsupported journal_spec {raw_js!r}: control characters are not allowed")
        if raw_js.strip():
            resolved_key, _ = resolve_journal_spec_entry(raw_js)
            journal_spec = resolved_key or _JOURNAL_SPEC_ALIASES.get(raw_js.strip().lower(), raw_js.strip())

    # Merge optional top-level structured blocks (`typography`, `axes`, `colors`, `plots`, `legend`, `canvas`) with `style_overrides`
    merged_so: Dict[str, Any] = {}
    for sec_k in ("typography", "axes", "colors", "plots", "legend", "canvas"):
        if isinstance(raw.get(sec_k), dict):
            merged_so[sec_k] = copy.deepcopy(raw[sec_k])
    raw_so = raw.get("style_overrides")
    if isinstance(raw_so, dict):
        for k, v in raw_so.items():
            if isinstance(v, dict) and isinstance(merged_so.get(k), dict):
                merged_so[k].update(copy.deepcopy(v))
            else:
                merged_so[k] = copy.deepcopy(v)

    # Normalize top-level `color_cycle` / `palette` / `series_palette` & `color_scheme`
    raw_cycle = (
        raw.get("color_cycle")
        if isinstance(raw.get("color_cycle"), (list, tuple)) and raw.get("color_cycle")
        else (
            raw.get("palette")
            if isinstance(raw.get("palette"), (list, tuple)) and raw.get("palette")
            else (
                raw.get("series_palette")
                if isinstance(raw.get("series_palette"), (list, tuple)) and raw.get("series_palette")
                else None
            )
        )
    )
    so_colors = merged_so.get("colors") if isinstance(merged_so.get("colors"), dict) else {}
    so_pal = so_colors.get("palette", so_colors.get("series_palette"))
    if raw_cycle is None and isinstance(so_pal, (list, tuple)) and so_pal:
        raw_cycle = so_pal
    color_cycle: Optional[List[str]] = (
        [normalize_hex(str(c)) for c in raw_cycle] if raw_cycle else None
    )
    if color_cycle is not None:
        merged_so.setdefault("colors", {})
        if isinstance(merged_so["colors"], dict) and not merged_so["colors"].get("palette") and not merged_so["colors"].get("series_palette"):
            merged_so["colors"]["palette"] = list(color_cycle)
        elif isinstance(merged_so["colors"], dict) and merged_so["colors"].get("palette"):
            merged_so["colors"]["palette"] = [normalize_hex(str(c)) for c in merged_so["colors"]["palette"]]
            color_cycle = list(merged_so["colors"]["palette"])

    raw_cs = raw.get("color_scheme") or so_colors.get("color_scheme")
    color_scheme = str(raw_cs).strip() if raw_cs is not None and str(raw_cs).strip() else None
    if color_scheme:
        merged_so.setdefault("colors", {})
        if isinstance(merged_so["colors"], dict) and not merged_so["colors"].get("color_scheme"):
            merged_so["colors"]["color_scheme"] = color_scheme

    # Normalize `samples` mapping (supports both dict and list-of-dicts)
    samples_norm: Dict[str, Dict[str, Any]] = {}
    raw_samples = raw.get("samples")
    if isinstance(raw_samples, dict):
        for sid, entry in raw_samples.items():
            norm_e = _normalize_sample_visual_entry(str(sid), entry, paper_id)
            samples_norm[norm_e["sample_id"]] = norm_e
    elif isinstance(raw_samples, (list, tuple)):
        for idx, entry in enumerate(raw_samples):
            if not isinstance(entry, dict):
                raise TypeError(
                    f"paper_style.samples[{idx}] must be a dict, got {type(entry).__name__}"
                )
            sid = str(
                entry.get("sample_id") or entry.get("id") or entry.get("canonical_name") or entry.get("name") or ""
            ).strip()
            if not sid:
                raise ValueError(f"paper_style.samples[{idx}] requires 'sample_id', 'id', or 'canonical_name'.")
            norm_e = _normalize_sample_visual_entry(sid, entry, paper_id)
            samples_norm[norm_e["sample_id"]] = norm_e
    elif raw_samples is not None:
        raise TypeError(
            f"paper_style.samples must be a dict or list, got {type(raw_samples).__name__}"
        )

    out: Dict[str, Any] = {
        "paper_id": paper_id,
        "base_theme": base_theme,
        "style_preset": base_theme,
        "journal_spec": journal_spec,
        "style_overrides": merged_so,
        "color_cycle": color_cycle,
        "palette": list(color_cycle) if color_cycle is not None else None,
        "color_scheme": color_scheme,
        "samples": samples_norm,
        "_normalized": True,
    }
    if source_path is not None:
        out["_source_path"] = source_path
        out["_source_dir"] = str(Path(source_path).parent)
    elif base_dir is not None:
        # Inline paper_style: a relative `base_theme` file resolves against the config directory.
        out["_source_dir"] = str(Path(base_dir).resolve())
    return out


def _extract_paper_style_flat_overrides(paper_style: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Extract canonical flat runtime override keys declared directly by a normalized `paper_style`."""
    if not isinstance(paper_style, dict) or not paper_style:
        return {}
    ps = paper_style if paper_style.get("_normalized") is True else load_paper_style(paper_style)
    flat = _extract_flat_style_overrides(ps.get("style_overrides"))
    if ps.get("color_cycle") and "series_palette" not in flat:
        flat["series_palette"] = [normalize_hex(c) for c in ps["color_cycle"]]
    elif "series_palette" in flat:
        flat["series_palette"] = [normalize_hex(c) for c in flat["series_palette"]]
    if ps.get("color_scheme") and "color_scheme" not in flat:
        flat["color_scheme"] = str(ps["color_scheme"])
    return flat


def _extract_theme_runtime_snapshot(theme_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Snapshot core runtime keys from a theme dict for diffing `paper_style.base_theme` overrides."""
    on = theme_dict.get("origin_native") or {}
    wt = str(theme_dict.get("font_weight") or "bold").strip().lower()
    snap: Dict[str, Any] = {
        "font_family": str(theme_dict.get("font_family") or UNIFIED_SPEC["font_family"]).strip(),
        "bold": wt in ("bold", "700", "800", "900", "semibold", "demi"),
        "box_lw_pt": float(theme_dict.get("figure_box_linewidth", on.get("box_linewidth_pt", UNIFIED_SPEC["box_lw_pt"]))),
        "inset_box_lw_pt": float(theme_dict.get("inset_box_linewidth", on.get("inset_box_linewidth_pt", UNIFIED_SPEC["inset_box_lw_pt"]))),
        "bar_border_lw_pt": float(on.get("bar_border_linewidth_pt", UNIFIED_SPEC["bar_border_lw_pt"])),
        "curve_lw_pt": float(theme_dict.get("curve_linewidth", UNIFIED_SPEC["curve_lw_pt"])),
        "sub_lw_pt": float(theme_dict.get("guide_linewidth", UNIFIED_SPEC["sub_lw_pt"])),
        "axis_title_pt": float(theme_dict.get("axis_label_size", on.get("axis_title_pt", UNIFIED_SPEC["axis_title_pt"]))),
        "tick_label_pt": float(theme_dict.get("tick_label_size", on.get("tick_label_pt", UNIFIED_SPEC["tick_label_pt"]))),
        "legend_pt": float(theme_dict.get("title_annot_size", on.get("legend_pt", UNIFIED_SPEC["legend_pt"]))),
        "callout_pt": float(theme_dict.get("callout_font_size", on.get("value_label_pt", UNIFIED_SPEC["callout_pt"]))),
        "inset_tick_pt": float(on.get("inset_tick_label_pt", UNIFIED_SPEC["inset_tick_pt"])),
        "inset_title_pt": float(on.get("inset_title_pt", UNIFIED_SPEC["inset_title_pt"])),
        "marker_size_pt": float(on.get("marker_size_pt", UNIFIED_SPEC["marker_size_pt"])),
        "inset_marker_size_pt": float(on.get("inset_marker_size_pt", UNIFIED_SPEC["inset_marker_size_pt"])),
    }
    for ax_k in ("axis_frame", "tick_direction", "mirror_ticks", "minor_ticks_linear", "minor_ticks_log", "ink_color", "grid_x", "grid_y", "grid_color", "grid_style", "grid_lw_pt", "legend_box", "legend_layout"):
        if ax_k in theme_dict:
            snap[ax_k] = theme_dict[ax_k]
    if isinstance(theme_dict.get("series_palette"), list):
        snap["series_palette"] = list(theme_dict["series_palette"])
    return snap


def apply_paper_style_to_theme(
    theme_dict: Dict[str, Any],
    paper_style: Optional[Dict[str, Any] | str | Path],
) -> Dict[str, Any]:
    """
    Layer a `paper_style` (`paper_style.json` path or dict) onto `theme_dict` cleanly inside the
    single precedence chain:
        `Engine Defaults < Base Theme (preset) < Paper Style < Journal Spec < Figure Style Overrides`.

    Does NOT pollute `theme_dict["style_overrides"]` (reserved for Figure Style Overrides).
    If `theme_dict` already has an applied `journal_spec` or figure `style_overrides`, those
    higher-precedence layers are preserved on top of `paper_style`.
    """
    out = copy.deepcopy(theme_dict)
    if paper_style is None or (isinstance(paper_style, dict) and not paper_style):
        return out

    ps = load_paper_style(paper_style)
    existing_js = out.get("_journal_spec_applied") or out.get("journal_spec")
    existing_fig_ov = copy.deepcopy(out.get("style_overrides")) if isinstance(out.get("style_overrides"), dict) else None
    orig_preset_id = out.get("preset_id")

    ps_flat: Dict[str, Any] = {}

    # If paper_style specifies a `base_theme` that differs from the current preset, merge its differences as paper_style layer
    if ps.get("base_theme"):
        ps_base = load_theme(ps["base_theme"], base_dir=ps.get("_source_dir"))
        if ps_base.get("preset_id") != orig_preset_id:
            before_snap = _extract_theme_runtime_snapshot(out)
            after_snap = _extract_theme_runtime_snapshot(ps_base)
            for k, v_after in after_snap.items():
                if before_snap.get(k) != v_after:
                    ps_flat[k] = copy.deepcopy(v_after)
            for k, v in ps_base.items():
                if k in ("preset_id", "journal_spec", "_journal_spec_applied", "style_overrides"):
                    continue
                if isinstance(v, dict) and isinstance(out.get(k), dict):
                    out[k].update(copy.deepcopy(v))
                else:
                    out[k] = copy.deepcopy(v)
            if orig_preset_id:
                out["preset_id"] = orig_preset_id

    ov_flat = _extract_paper_style_flat_overrides(ps)
    ps_flat.update(ov_flat)
    _apply_flat_overrides_to_theme_inplace(out, ov_flat, is_figure_override=False)

    out["paper_style"] = ps
    out["_paper_style_id"] = ps["paper_id"]
    out["_paper_style_applied"] = ps["paper_id"]
    out["_paper_style_flat"] = copy.deepcopy(ps_flat)
    if ps.get("color_cycle"):
        out["_paper_style_palette"] = list(ps["color_cycle"])

    # Enforce strict precedence: Paper Style < Journal Spec < Figure Style Overrides
    eff_js = existing_js or ps.get("journal_spec")
    if eff_js:
        out.pop("_journal_spec_applied", None)
        out = apply_journal_spec(out, str(eff_js))
    if existing_fig_ov:
        out["style_overrides"] = existing_fig_ov
        _apply_flat_overrides_to_theme_inplace(
            out, _extract_flat_style_overrides(existing_fig_ov), is_figure_override=True
        )
    return out


def resolve_sample_visual_spec(
    sample_name: Optional[str],
    paper_style: Optional[Dict[str, Any] | str | Path],
) -> Optional[Dict[str, Any]]:
    """
    Resolve a sample's canonical visual identity (`canonical_name`, `color`, `line_style`,
    `line_width_pt`, `marker_style`, `marker_size_pt`, `role`) from `paper_style.samples`.

    Matching priority:
      1. Exact match on `sample_id` or `canonical_name`
      2. Trimmed match on `sample_id` or `canonical_name`
      3. Exact or trimmed match on `aliases`
      4. Case-insensitive trimmed match on `sample_id` or `canonical_name`
      5. Case-insensitive trimmed match on `aliases`
      6. `clean_semantic_sample_name` match (`strip_prefix=False`, then `strip_prefix=True`)
         across `sample_id`, `canonical_name`, and `aliases` (exact then case-insensitive)
    """
    if sample_name is None or paper_style is None:
        return None
    raw_name = str(sample_name)
    s_trim = raw_name.strip()
    if not s_trim:
        return None
    if isinstance(paper_style, dict) and not paper_style:
        return None

    ps = paper_style if (isinstance(paper_style, dict) and paper_style.get("_normalized") is True) else load_paper_style(paper_style)
    samples = ps.get("samples")
    if not isinstance(samples, dict) or not samples:
        return None

    entries = list(samples.values())

    def _emit(entry: Dict[str, Any], matched_by: str) -> Dict[str, Any]:
        res = copy.deepcopy(entry)
        res["matched_by"] = matched_by
        return res

    # 1. Exact match on sample_id or canonical_name
    for e in entries:
        if raw_name == e["sample_id"] or raw_name == e["canonical_name"]:
            return _emit(e, "exact")

    # 2. Trimmed match on sample_id or canonical_name
    for e in entries:
        if s_trim == e["sample_id"].strip() or s_trim == e["canonical_name"].strip():
            return _emit(e, "trimmed")

    # 3. Exact or trimmed match on aliases
    for e in entries:
        for a in e.get("aliases") or ():
            if raw_name == a or s_trim == a.strip():
                return _emit(e, "alias")

    s_low = s_trim.lower()

    # 4. Case-insensitive trimmed match on sample_id or canonical_name
    for e in entries:
        if s_low == e["sample_id"].strip().lower() or s_low == e["canonical_name"].strip().lower():
            return _emit(e, "case_insensitive")

    # 5. Case-insensitive trimmed match on aliases
    for e in entries:
        for a in e.get("aliases") or ():
            if s_low == a.strip().lower():
                return _emit(e, "alias_case_insensitive")

    # 6. clean_semantic_sample_name matching (preserve colons first, then strip legacy slot prefixes)
    for strip_pfx in (False, True):
        s_clean = clean_semantic_sample_name(s_trim, strip_prefix=strip_pfx).strip()
        if not s_clean:
            continue
        s_clean_low = s_clean.lower()
        # 6a. Exact cleaned match against primary keys / aliases
        for e in entries:
            cand_keys = [e["sample_id"], e["canonical_name"], *(e.get("aliases") or ())]
            for ck in cand_keys:
                ck_clean = clean_semantic_sample_name(ck, strip_prefix=strip_pfx).strip()
                if s_clean == ck.strip() or (ck_clean and s_clean == ck_clean):
                    return _emit(e, "clean_semantic")
        # 6b. Case-insensitive cleaned match against primary keys / aliases
        for e in entries:
            cand_keys = [e["sample_id"], e["canonical_name"], *(e.get("aliases") or ())]
            for ck in cand_keys:
                ck_clean = clean_semantic_sample_name(ck, strip_prefix=strip_pfx).strip()
                if s_clean_low == ck.strip().lower() or (ck_clean and s_clean_low == ck_clean.lower()):
                    return _emit(e, "clean_semantic")

    return None


def load_journal_specs() -> Dict[str, Dict[str, Any]]:
    """Load orthogonal journal physical print layout specifications from `presets/journal_specs.json`."""
    spec_file = PRESET_DIR / "journal_specs.json"
    if not spec_file.exists():
        raise FileNotFoundError(f"Journal specs preset missing: {spec_file}")
    raw_data: Dict[str, Any] = json.loads(spec_file.read_text(encoding="utf-8"))
    specs = raw_data["specs"] if isinstance(raw_data.get("specs"), dict) else raw_data
    return copy.deepcopy(specs)


def _get_scifigure_registry():
    try:
        import scifigure_registry as _sf_reg  # type: ignore[import-not-found]
        return _sf_reg
    except Exception:
        return None


def scifigure_catalog_summary() -> Dict[str, Any]:
    """Return metadata for the bundled 253-journal SciFigureAtlas SSOT catalog (if present)."""
    reg = _get_scifigure_registry()
    cat_file = PRESET_DIR / "scifigure_catalog.json"
    if reg is None or not cat_file.is_file():
        return {"available": False, "total_journals": 0, "total_publishers": 0}
    try:
        cat = reg.load_catalog(cat_file)
        return {
            "available": True,
            "total_journals": int(cat.get("total_journals", 0)),
            "total_publishers": int(cat.get("total_publishers", 0)),
            "verified_date": str(cat.get("verified_date", "")),
        }
    except Exception:
        return {"available": False, "total_journals": 0, "total_publishers": 0}


def resolve_journal_spec_entry(journal_spec: Optional[str]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Resolve a built-in `journal_specs.json` preset OR any of the 253 SciFigureAtlas journals.

    Built-in keys and legacy aliases in `journal_specs.json` always take precedence for 100%
    backward compatibility. Any other journal name, abbreviation, alias, or column-suffixed token
    (e.g. `'jacs'`, `'jacs_double'`, `'am_single'`, `'science_2col'`, `'nature_1.5col'`, `'cvpr_double'`)
    resolves deterministically from `presets/scifigure_catalog.json`.
    """
    if not isinstance(journal_spec, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", journal_spec):
        return None, None
    raw_key = journal_spec.strip()
    if not raw_key:
        return None, None
    all_specs = load_journal_specs()
    alias_key = _JOURNAL_SPEC_ALIASES.get(raw_key.lower(), raw_key)
    if alias_key in all_specs:
        return alias_key, copy.deepcopy(all_specs[alias_key])
    # Case-insensitive exact match against built-in keys
    low_key = raw_key.lower()
    for bk in all_specs:
        if bk.lower() == low_key:
            return bk, copy.deepcopy(all_specs[bk])

    reg = _get_scifigure_registry()
    cat_file = PRESET_DIR / "scifigure_catalog.json"
    if reg is not None and cat_file.is_file():
        resolved = reg.resolve_journal(journal_spec, catalog_path=cat_file)
        if resolved is not None:
            entry = reg.to_originsci_spec(resolved)
            return str(entry["spec_id"]), entry
    return None, None


def is_valid_journal_spec(journal_spec: Optional[str]) -> bool:
    """Return True when `journal_spec` resolves to either a built-in preset or a SciFigureAtlas journal."""
    if not isinstance(journal_spec, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", journal_spec) or journal_spec.strip() == "":
        return False
    spec_key, entry = resolve_journal_spec_entry(journal_spec)
    return spec_key is not None and isinstance(entry, dict)


def build_journal_spec_report(
    raw_cfg: Dict[str, Any],
    *,
    resolved_journal_spec: Optional[str],
    effective_width_mm: Optional[float] = None,
    effective_height_mm: Optional[float] = None,
    effective_panel_tags: Optional[Dict[str, Any]] = None,
    effective_export_spec: Optional[Dict[str, Any]] = None,
    resolved_paper_style: Optional[Dict[str, Any]] = None,
    mode: str = "chart_grammar",
    requested_journal_spec: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Build a factual provenance & conflict report for an active `journal_spec`.

    Distinguishes fields inherited from the target specification vs fields locked by explicit
    user config, and reports concrete bound/policy conflicts without mutating config or claiming
    downstream print compliance.
    """
    if not resolved_journal_spec or not str(resolved_journal_spec).strip():
        return None
    spec_key, js_entry = resolve_journal_spec_entry(str(resolved_journal_spec))
    if spec_key is None or not isinstance(js_entry, dict):
        return None

    is_sf = js_entry.get("source_catalog") == "scifigure_catalog"
    is_pub_fb = bool(js_entry.get("is_publisher_fallback", False))
    scope = (
        "publisher_family_fallback"
        if is_pub_fb
        else ("journal" if is_sf else "builtin_preset")
    )

    fields: Dict[str, Dict[str, Any]] = {}
    inherited_fields: List[str] = []
    locked_fields: List[str] = []
    conflicts: List[Dict[str, Any]] = []

    def _record_field(name: str, info: Dict[str, Any]) -> None:
        fields[name] = info
        src = info.get("source")
        if src == "inherited_journal_spec":
            inherited_fields.append(name)
        elif src == "locked_user_config":
            locked_fields.append(name)

    def _add_conflict(field: str, effective: Any, target: Any, code: str, detail: str) -> None:
        conflicts.append(
            {
                "field": field,
                "effective": effective,
                "target": target,
                "code": code,
                "detail": detail,
            }
        )

    is_pres = spec_key == "presentation_4_3" or bool(js_entry.get("preserve_theme_typography", False))
    target_w = float(js_entry["width_mm"]) if js_entry.get("width_mm") is not None else None
    min_w = float(js_entry["min_width_mm"]) if js_entry.get("min_width_mm") is not None else None
    max_w = float(js_entry["max_width_mm"]) if js_entry.get("max_width_mm") is not None else (target_w if not is_pres else None)
    w_bound_mode = str(js_entry.get("width_bound_mode") or "max")
    target_h = float(js_entry["height_mm"]) if js_entry.get("height_mm") is not None else None
    max_h = float(js_entry["max_height_mm"]) if js_entry.get("max_height_mm") is not None else None
    max_h_mode = str(js_entry.get("max_height_mode") or ("fixed" if max_h is not None else "unspecified"))
    col_mode = str(js_entry.get("column_mode") or "single")

    tallest_cond_h: Optional[float] = None
    if max_h_mode == "conditional" and isinstance(js_entry.get("max_height_conditions"), dict):
        tiers = [t for t in (js_entry["max_height_conditions"].get("tiers") or []) if isinstance(t, dict)]
        tier_vals = [
            float(t["single_mm"] if col_mode == "single" else t.get("double_mm", t["single_mm"]))
            for t in tiers
            if t.get("single_mm") is not None
        ]
        if tier_vals:
            tallest_cond_h = max(tier_vals)

    raw_export = raw_cfg.get("export") if isinstance(raw_cfg.get("export"), dict) else (
        raw_cfg.get("export_spec") if isinstance(raw_cfg.get("export_spec"), dict) else {}
    )
    default_nonlocked_src = "theme_default" if is_pres else "inherited_journal_spec"

    if mode == "compose_figure":
        raw_canvas = raw_cfg.get("canvas") if isinstance(raw_cfg.get("canvas"), dict) else {}
        w_locked = raw_canvas.get("width_mm") is not None
        h_locked = raw_canvas.get("height_mm") is not None
        _record_field(
            "canvas.width_mm",
            {
                "effective": effective_width_mm,
                "target": target_w,
                "width_bound_mode": w_bound_mode,
                "source": "locked_user_config" if w_locked else default_nonlocked_src,
            },
        )
        _record_field(
            "canvas.height_mm",
            {
                "effective": effective_height_mm,
                "target": target_h,
                "max_height_mm": max_h,
                "max_height_mode": max_h_mode,
                "source": "locked_user_config" if h_locked else default_nonlocked_src,
            },
        )
        width_field_name = "canvas.width_mm"
        height_field_name = "canvas.height_mm"
    else:
        w_locked = raw_cfg.get("width_mm") is not None
        h_locked = raw_cfg.get("height_mm") is not None
        if effective_width_mm is not None or target_w is not None:
            _record_field(
                "width_mm",
                {
                    "effective": effective_width_mm,
                    "target": target_w,
                    "width_bound_mode": w_bound_mode,
                    "source": "locked_user_config" if w_locked else default_nonlocked_src,
                },
            )
        if effective_height_mm is not None or target_h is not None:
            _record_field(
                "height_mm",
                {
                    "effective": effective_height_mm,
                    "target": target_h,
                    "max_height_mm": max_h,
                    "max_height_mode": max_h_mode,
                    "source": "locked_user_config" if h_locked else default_nonlocked_src,
                },
            )
        width_field_name = "width_mm"
        height_field_name = "height_mm"

    def _check_width_bounds(field_label: str, eff_w_val: float) -> None:
        if w_bound_mode == "min":
            if min_w is not None and eff_w_val < min_w - 0.05:
                _add_conflict(
                    field_label,
                    eff_w_val,
                    min_w,
                    "below_min_width",
                    f"{field_label}={eff_w_val:g} mm is below {spec_key} minimum width ({min_w:g} mm).",
                )
        else:
            if max_w is not None and eff_w_val > max_w + 0.05:
                _add_conflict(
                    field_label,
                    eff_w_val,
                    max_w,
                    "exceeds_max_width",
                    f"{field_label}={eff_w_val:g} mm exceeds {spec_key} max width ({max_w:g} mm); remove explicit width to inherit.",
                )
            elif min_w is not None and eff_w_val < min_w - 0.05:
                _add_conflict(
                    field_label,
                    eff_w_val,
                    min_w,
                    "below_min_width",
                    f"{field_label}={eff_w_val:g} mm is below {spec_key} min width ({min_w:g} mm).",
                )

    if not is_pres and effective_width_mm is not None:
        _check_width_bounds(width_field_name, float(effective_width_mm))

    exp_w_locked = (
        raw_export.get("target_width_mm") is not None
        or raw_export.get("target_width_in") is not None
        or raw_cfg.get("target_width_mm") is not None
        or raw_cfg.get("target_width_in") is not None
    )
    if exp_w_locked and isinstance(effective_export_spec, dict) and effective_export_spec.get("target_width_mm") is not None:
        eff_exp_w = float(effective_export_spec["target_width_mm"])
        _record_field(
            "export.target_width_mm",
            {
                "effective": eff_exp_w,
                "target": target_w,
                "width_bound_mode": w_bound_mode,
                "source": "locked_user_config",
            },
        )
        if not is_pres:
            _check_width_bounds("export.target_width_mm", eff_exp_w)

    if not is_pres and effective_height_mm is not None:
        eff_h = float(effective_height_mm)
        if max_h is not None and eff_h > max_h + 0.05:
            _add_conflict(
                height_field_name,
                eff_h,
                max_h,
                "exceeds_max_height",
                f"{height_field_name}={eff_h:g} mm exceeds {spec_key} max height ({max_h:g} mm).",
            )
        elif tallest_cond_h is not None and eff_h > tallest_cond_h + 0.05:
            _add_conflict(
                height_field_name,
                eff_h,
                tallest_cond_h,
                "exceeds_max_conditional_height",
                f"{height_field_name}={eff_h:g} mm exceeds {spec_key} tallest conditional height tier ({tallest_cond_h:g} mm).",
            )

    if mode == "compose_figure" and isinstance(effective_panel_tags, dict):
        raw_pt = raw_cfg.get("panel_tags") if isinstance(raw_cfg.get("panel_tags"), dict) else {}
        pt_enabled = bool(effective_panel_tags.get("enabled", True))
        target_case = str(js_entry.get("panel_tag_case") or "").strip().lower()
        target_case_policy = str(js_entry.get("panel_tag_case_policy") or target_case).strip().lower()
        case_to_style = {
            "upper_bold": "upper",
            "lower_bold": "lower",
            "paren_lower": "paren_lower",
            "paren_upper": "paren_upper",
        }
        target_style = case_to_style.get(target_case)
        target_pt = float(js_entry["panel_tag_pt"]) if js_entry.get("panel_tag_pt") is not None else None
        official_pt = float(js_entry["panel_label_font_pt"]) if js_entry.get("panel_label_font_pt") is not None else None

        style_locked = raw_pt.get("style") is not None
        font_locked = raw_pt.get("font") is not None
        bold_locked = raw_pt.get("bold") is not None
        size_locked = raw_pt.get("size_pt") is not None
        want_bold = (
            not is_pres
            and (
                target_case_policy in ("upper_bold", "lower_bold", "either_bold")
                or "bold" in str(js_entry.get("panel_label_style") or "").lower()
            )
        )

        _record_field(
            "panel_tags.style",
            {
                "effective": effective_panel_tags.get("style"),
                "target": None if is_pres else target_style,
                "case_policy": None if is_pres else (target_case_policy or None),
                "source": "locked_user_config" if style_locked else default_nonlocked_src,
            },
        )
        font_src = "locked_user_config" if font_locked else default_nonlocked_src
        if not font_locked:
            ps_rep = (
                resolved_paper_style
                if isinstance(resolved_paper_style, dict)
                else (raw_cfg.get("paper_style") if isinstance(raw_cfg.get("paper_style"), dict) else None)
            )
            ps_ov = (ps_rep.get("style_overrides") or {}) if isinstance(ps_rep, dict) else {}
            ps_ff = ps_ov.get("font_family") or ((ps_ov.get("typography") or {}).get("font_family") if isinstance(ps_ov.get("typography"), dict) else None)
            if ps_ff:
                font_src = "paper_style"
            elif raw_cfg.get("style_preset") or (isinstance(ps_rep, dict) and ps_rep.get("base_theme")):
                font_src = "style_preset"

        _record_field(
            "panel_tags.font",
            {
                "effective": effective_panel_tags.get("font"),
                "target": None if is_pres else js_entry.get("font_family"),
                "source": font_src,
            },
        )
        _record_field(
            "panel_tags.bold",
            {
                "effective": effective_panel_tags.get("bold"),
                "target": True if want_bold else None,
                "source": "locked_user_config" if bold_locked else default_nonlocked_src,
            },
        )
        _record_field(
            "panel_tags.size_pt",
            {
                "effective": effective_panel_tags.get("size_pt"),
                "target": None if is_pres else (official_pt if official_pt is not None else target_pt),
                "source": "locked_user_config" if size_locked else default_nonlocked_src,
            },
        )

        if not is_pres and pt_enabled:
            eff_style = str(effective_panel_tags.get("style") or "").strip().lower()
            if style_locked and target_case and target_case_policy != "either_bold":
                eff_is_upper = eff_style in ("upper", "paren_upper")
                want_is_upper = target_case in ("upper_bold", "paren_upper")
                if eff_is_upper != want_is_upper:
                    _add_conflict(
                        "panel_tags.style",
                        eff_style,
                        target_style or target_case,
                        "panel_tag_case_mismatch",
                        f"Locked panel_tags.style={eff_style!r} conflicts with {spec_key} panel tag case ({js_entry.get('panel_label_style') or target_case}); remove panel_tags.style to inherit.",
                    )
            if bold_locked and want_bold and not bool(effective_panel_tags.get("bold", False)):
                _add_conflict(
                    "panel_tags.bold",
                    False,
                    True,
                    "panel_tag_bold_mismatch",
                    f"Locked panel_tags.bold=false conflicts with {spec_key} bold panel label requirement ({js_entry.get('panel_label_style') or target_case_policy}); set bold=true or omit to inherit.",
                )
            eff_pt = effective_panel_tags.get("size_pt")
            if size_locked and eff_pt is not None:
                eff_pt_f = float(eff_pt)
                if official_pt is not None and abs(eff_pt_f - official_pt) > 0.05:
                    _add_conflict(
                        "panel_tags.size_pt",
                        eff_pt_f,
                        official_pt,
                        "panel_tag_size_mismatch",
                        f"Locked panel_tags.size_pt={eff_pt_f:g} pt differs from {spec_key} explicit panel label size ({official_pt:g} pt); remove panel_tags.size_pt to inherit.",
                    )
                elif js_entry.get("font_min_pt") is not None and eff_pt_f < float(js_entry["font_min_pt"]) - 0.05:
                    _add_conflict(
                        "panel_tags.size_pt",
                        eff_pt_f,
                        float(js_entry["font_min_pt"]),
                        "below_min_font_pt",
                        f"panel_tags.size_pt={eff_pt_f:g} pt is below {spec_key} minimum font size ({float(js_entry['font_min_pt']):g} pt).",
                    )

    if isinstance(effective_export_spec, dict):
        dpi_locked = raw_export.get("dpi") is not None or raw_cfg.get("tif_dpi") is not None
        eff_dpi = int(effective_export_spec.get("dpi") or 300)
        dpi_is_rec = bool(js_entry.get("dpi_is_recommended", False)) if is_sf else False
        raw_js_dpi = js_entry.get("dpi_halftone") if is_sf else None
        target_min_dpi = max(300, int(raw_js_dpi)) if (raw_js_dpi is not None and not dpi_is_rec) else 300
        rec_dpi = max(300, int(raw_js_dpi)) if (raw_js_dpi is not None and dpi_is_rec) else None
        dpi_max = int(js_entry["dpi_max"]) if js_entry.get("dpi_max") is not None else None
        _record_field(
            "export.dpi",
            {
                "effective": eff_dpi,
                "target_min": target_min_dpi,
                "recommended_min": rec_dpi,
                "max": dpi_max,
                "source": "locked_user_config" if dpi_locked else default_nonlocked_src,
            },
        )
        if not is_pres:
            if eff_dpi < target_min_dpi:
                _add_conflict(
                    "export.dpi",
                    eff_dpi,
                    target_min_dpi,
                    "below_min_dpi",
                    f"export.dpi={eff_dpi} is below {spec_key} mandatory minimum ({target_min_dpi} DPI).",
                )
            elif dpi_max is not None and eff_dpi > dpi_max:
                _add_conflict(
                    "export.dpi",
                    eff_dpi,
                    dpi_max,
                    "exceeds_max_dpi",
                    f"export.dpi={eff_dpi} exceeds {spec_key} maximum allowed DPI ({dpi_max} DPI).",
                )

    return {
        "requested": str(requested_journal_spec) if requested_journal_spec else spec_key,
        "spec_id": spec_key,
        "scope": scope,
        "journal": str(js_entry.get("journal") or spec_key),
        "publisher_id": js_entry.get("publisher_id"),
        "evidence_status": js_entry.get("evidence_status"),
        "is_publisher_fallback": is_pub_fb,
        "disclaimer": js_entry.get("fallback_disclaimer"),
        "inherited_fields": sorted(inherited_fields),
        "locked_fields": sorted(locked_fields),
        "conflicts": conflicts,
        "fields": fields,
    }


def apply_journal_spec(theme_dict: Dict[str, Any], journal_spec: Optional[str]) -> Dict[str, Any]:
    """
    Apply an orthogonal journal physical layout & typography spec (`nature_single_89mm`,
    `science_single_55mm`, `cell_single_85mm`, `acs_single_3.25in`, `ieee_single_3.5in`,
    or any of the 253 SciFigureAtlas journals such as `jacs_double`, `am_single`, `science_2col`)
    onto `theme_dict` while strictly preserving `font_family` and `font_weight` of the style preset.
    Returns an untouched deep copy when `journal_spec` is `None` or `'presentation_4_3'`.
    """
    out = copy.deepcopy(theme_dict)
    if journal_spec is None or (
        isinstance(journal_spec, str)
        and not re.search(r"[\x00-\x1f\x7f-\x9f]", journal_spec)
        and journal_spec.strip() == ""
    ):
        return out

    spec_key, js = resolve_journal_spec_entry(journal_spec)
    if spec_key is None or js is None:
        raise ValueError(
            f"Unsupported journal_spec {journal_spec!r}; expected one of {VALID_JOURNAL_SPECS}, "
            "a SciFigureAtlas journal name/abbr (e.g. 'jacs_single', 'am_double', 'science_2col'), "
            "or a publisher family default (e.g. 'publisher:elsevier_double', 'publisher:wiley_double')"
        )
    if theme_dict.get("_journal_spec_applied") == spec_key:
        out["journal_spec"] = spec_key
        return out

    out["journal_spec"] = spec_key
    if spec_key == "presentation_4_3" or bool(js.get("preserve_theme_typography", False)):
        out.pop("panel_tag_pt", None)
        if isinstance(out.get("origin_native"), dict):
            out["origin_native"].pop("panel_tag_pt", None)
        out["_journal_spec_applied"] = spec_key
        return out

    if out.get("_journal_spec_applied") == spec_key:
        return out

    box_lw = float(js["box_lw_pt"])
    curve_lw = float(js["curve_lw_pt"])
    guide_lw = float(js.get("guide_lw_pt", max(0.55, round(curve_lw * 0.6, 2))))
    inset_box_lw = float(js.get("inset_box_lw_pt", max(0.5, round(box_lw * 0.72, 2))))
    bar_border_lw = float(js.get("bar_border_lw_pt", max(0.5, round(box_lw * 0.8, 2))))
    axis_pt = float(js["axis_title_pt"])
    tick_pt = float(js["tick_label_pt"])
    leg_pt = float(js["legend_pt"])
    callout_pt = float(js.get("callout_pt", leg_pt))
    inset_tk_pt = float(js.get("inset_tick_pt", max(5.0, tick_pt - 1.5)))
    inset_ttl_pt = float(js.get("inset_title_pt", max(5.5, tick_pt - 1.0)))
    # Only propagate panel_tag_pt into runtime spec for dynamic SciFigureAtlas journals;
    # keep legacy 9 built-in presets 100% bit-for-bit compatible with origin_renderer.py.
    explicit_panel_tag_pt = (
        float(js["panel_tag_pt"])
        if (js.get("source_catalog") == "scifigure_catalog" and js.get("panel_tag_pt") is not None)
        else None
    )
    mk_pt = float(js.get("marker_size_pt", 3.5))
    inset_mk_pt = float(js.get("inset_marker_size_pt", max(2.2, round(mk_pt * 0.7, 2))))

    out.update(
        {
            "width_mm": float(js["width_mm"]),
            "height_mm": float(js["height_mm"]),
            "panel_tag_case": str(js.get("panel_tag_case", "lower_bold")),
            "figure_box_linewidth": box_lw,
            "inset_box_linewidth": inset_box_lw,
            "curve_linewidth": curve_lw,
            "guide_linewidth": guide_lw,
            "callout_leader_linewidth": guide_lw,
            "axis_label_size": axis_pt,
            "tick_label_size": tick_pt,
            "title_annot_size": leg_pt,
            "callout_font_size": callout_pt,
            "bar_value_label_size": callout_pt,
            "tick_width": box_lw,
            "major_tick_length": max(2.4, round(box_lw * 3.6, 2)),
            "log_minor_tick_length": max(1.5, round(box_lw * 2.2, 2)),
        }
    )
    if explicit_panel_tag_pt is not None:
        out["panel_tag_pt"] = explicit_panel_tag_pt
    else:
        out.pop("panel_tag_pt", None)

    on = out.setdefault("origin_native", {})
    on.update(
        {
            "page_rect_w_in": float(js["page_rect_w_in"]),
            "page_rect_h_in": float(js["page_rect_h_in"]),
            "box_rect_left_in": float(js["box_rect_left_in"]),
            "box_rect_top_in": float(js["box_rect_top_in"]),
            "box_rect_w_in": float(js["box_rect_w_in"]),
            "box_rect_h_in": float(js["box_rect_h_in"]),
            "page_sq_w_in": float(js["page_sq_w_in"]),
            "page_sq_h_in": float(js["page_sq_h_in"]),
            "box_sq_left_in": float(js["box_sq_left_in"]),
            "box_sq_top_in": float(js["box_sq_top_in"]),
            "box_sq_side_in": float(js["box_sq_side_in"]),
            "equal_aspect_square_inch": float(js["box_sq_side_in"]),
            "box_linewidth_pt": box_lw,
            "inset_box_linewidth_pt": inset_box_lw,
            "bar_border_linewidth_pt": bar_border_lw,
            "axis_title_pt": axis_pt,
            "dual_y_axis_title_pt": axis_pt,
            "tick_label_pt": tick_pt,
            "legend_pt": leg_pt,
            "value_label_pt": callout_pt,
            "inset_tick_label_pt": inset_tk_pt,
            "inset_title_pt": inset_ttl_pt,
            "curve_w": int(round(curve_lw * 500.0)),
            "fit_envelope_w": int(round(curve_lw * 500.0)),
            "component_w": int(round(guide_lw * 500.0)),
            "baseline_w": int(round(guide_lw * 460.0)),
            "guide_w": int(round(guide_lw * 500.0)),
            "marker_size_pt": mk_pt,
            "inset_marker_size_pt": inset_mk_pt,
        }
    )
    if explicit_panel_tag_pt is not None:
        on["panel_tag_pt"] = explicit_panel_tag_pt
    else:
        on.pop("panel_tag_pt", None)

    if isinstance(out.get("axis_tick_matrix"), dict):
        for ak, apol in out["axis_tick_matrix"].items():
            if isinstance(apol, dict):
                apol["box_linewidth_pt"] = inset_box_lw if ak == "inset" else box_lw

    if isinstance(out.get("bar_style"), dict) and isinstance(out["bar_style"].get("grouped_gradient"), dict):
        gg = out["bar_style"]["grouped_gradient"]
        gg["edge_linewidth_pt"] = bar_border_lw
        gg["value_label_size_pt"] = callout_pt
        gg["dense_value_label_size_pt"] = max(5.0, round(callout_pt - 1.0, 2))
        gg["error_bar_linewidth_pt"] = guide_lw

    if isinstance(out.get("composite_print_profile"), dict):
        cpp = out["composite_print_profile"]
        cpp["panel_tag_pt"] = float(js.get("panel_tag_pt", axis_pt + 0.5))
        cpp["axis_title_pt"] = axis_pt
        cpp["tick_label_pt"] = tick_pt
        cpp["legend_pt"] = leg_pt
        cpp["box_linewidth_pt"] = box_lw
        cpp["curve_linewidth_pt"] = curve_lw

    out["_journal_spec_applied"] = spec_key
    return out


def resolve_runtime_spec(
    theme_or_name: Optional[Dict[str, Any] | str | Path] = None,
    *,
    paper_style: Optional[Dict[str, Any] | str | Path] = None,
    style_overrides: Optional[Dict[str, Any]] = None,
    journal_spec: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Resolve a complete runtime layout/typography/stroke specification dictionary with strict
    5-layer precedence (`default < preset < paper_style < journal_spec < style_overrides`)
    and exact `_provenance` tracking.
    """
    spec = copy.deepcopy(UNIFIED_SPEC)
    prov: Dict[str, str] = {k: "default" for k in spec.keys()}
    if theme_or_name is None and not paper_style and not style_overrides and not journal_spec:
        spec["_provenance"] = prov
        return spec

    kw_ps: Optional[Dict[str, Any]] = None
    if paper_style is not None and not (isinstance(paper_style, dict) and not paper_style):
        kw_ps = load_paper_style(paper_style)

    if isinstance(theme_or_name, dict):
        th = copy.deepcopy(theme_or_name)
    elif theme_or_name is not None:
        th = load_theme(theme_or_name)
    else:
        th = load_theme(
            kw_ps.get("base_theme") if kw_ps else None,
            base_dir=(kw_ps.get("_source_dir") if kw_ps else None),
        )

    preset_id = str(th.get("preset_id") or DEFAULT_STYLE_PRESET)
    preset_tag = f"preset:{preset_id}"

    # Layer L2: Paper Style (strictly above Base Theme, strictly below Journal Spec & Figure Overrides)
    if kw_ps is not None:
        if th.get("_paper_style_applied") != kw_ps["paper_id"] or th.get("paper_style") != kw_ps:
            th = apply_paper_style_to_theme(th, kw_ps)
    elif isinstance(th.get("paper_style"), dict) and th["paper_style"] and not th.get("_paper_style_applied"):
        th = apply_paper_style_to_theme(th, th["paper_style"])

    eff_ps = th.get("paper_style") if isinstance(th.get("paper_style"), dict) and th["paper_style"] else None
    ps_id = str(th.get("_paper_style_id") or (eff_ps.get("paper_id") if eff_ps else "") or "").strip()
    ps_tag = f"paper_style:{ps_id}" if ps_id else ""
    ps_flat: Dict[str, Any] = (
        dict(th.get("_paper_style_flat") or {})
        if isinstance(th.get("_paper_style_flat"), dict)
        else (_extract_paper_style_flat_overrides(eff_ps) if eff_ps else {})
    )

    # Layer L3: Journal Spec (strictly above Paper Style, strictly below Figure Overrides)
    eff_js = (
        journal_spec
        if (journal_spec is not None and journal_spec != "")
        else (th.get("journal_spec") or (eff_ps.get("journal_spec") if eff_ps else None))
    )
    if eff_js is not None and eff_js != "":
        eff_js_key, _ = resolve_journal_spec_entry(eff_js)
        if eff_js_key is None or th.get("_journal_spec_applied") != eff_js_key:
            th = apply_journal_spec(th, eff_js)
    applied_js = str(th.get("_journal_spec_applied") or th.get("journal_spec") or "")

    # Track Layer L1 (preset-sourced) keys
    on = th.get("origin_native") or {}
    if th.get("font_family"):
        prov["font_family"] = preset_tag
    if th.get("font_weight") is not None:
        prov["bold"] = preset_tag
        prov["bold_int"] = preset_tag
    if th.get("figure_box_linewidth") is not None or "box_linewidth_pt" in on:
        prov["box_lw_pt"] = preset_tag
    if th.get("curve_linewidth") is not None or "curve_w" in on:
        prov["curve_lw_pt"] = preset_tag
        prov["curve_w_units"] = preset_tag
    if th.get("guide_linewidth") is not None or "component_w" in on:
        prov["sub_lw_pt"] = preset_tag
        prov["sub_w_units"] = preset_tag
    if th.get("inset_box_linewidth") is not None or "inset_box_linewidth_pt" in on:
        prov["inset_box_lw_pt"] = preset_tag
    for th_k, sp_k in (
        ("axis_label_size", "axis_title_pt"),
        ("tick_label_size", "tick_label_pt"),
        ("title_annot_size", "legend_pt"),
        ("callout_font_size", "callout_pt"),
    ):
        if th_k in th:
            prov[sp_k] = preset_tag
    for on_k, sp_k in (
        ("bar_border_linewidth_pt", "bar_border_lw_pt"),
        ("inset_tick_label_pt", "inset_tick_pt"),
        ("inset_title_pt", "inset_title_pt"),
        ("marker_size_pt", "marker_size_pt"),
        ("inset_marker_size_pt", "inset_marker_size_pt"),
        ("page_rect_w_in", "page_rect_w_in"),
        ("page_rect_h_in", "page_rect_h_in"),
        ("box_rect_left_in", "box_rect_left_in"),
        ("box_rect_top_in", "box_rect_top_in"),
        ("box_rect_w_in", "box_rect_w_in"),
        ("box_rect_h_in", "box_rect_h_in"),
        ("page_sq_w_in", "page_sq_w_in"),
        ("page_sq_h_in", "page_sq_h_in"),
        ("box_sq_left_in", "box_sq_left_in"),
        ("box_sq_top_in", "box_sq_top_in"),
        ("box_sq_side_in", "box_sq_side_in"),
    ):
        if on_k in on:
            prov[sp_k] = preset_tag
    for ax_k in (
        "axis_frame",
        "tick_direction",
        "mirror_ticks",
        "minor_ticks_linear",
        "minor_ticks_log",
        "ink_color",
        "legend_box",
        "legend_layout",
        "fixed_layer_scale",
        "lock_legend_pt",
        "legend_ncols",
        "legend_grid_align",
        "legend_linespace",
    ):
        if ax_k in th:
            prov[ax_k] = preset_tag
    if isinstance(th.get("series_palette"), list):
        prov["series_palette"] = preset_tag

    # Track Layer L2 (paper_style-sourced) keys
    if ps_tag:
        prov["paper_id"] = ps_tag
        for pk in ps_flat:
            if pk == "font_weight":
                continue
            prov[pk] = ps_tag
            if pk == "bold":
                prov["bold_int"] = ps_tag
            elif pk == "curve_lw_pt":
                prov["curve_w_units"] = ps_tag
            elif pk == "sub_lw_pt":
                prov["sub_w_units"] = ps_tag

    # Track Layer L3 (journal_spec-sourced) keys
    if applied_js and applied_js != "presentation_4_3":
        js_tag = f"journal_spec:{applied_js}"
        for jk in (
            "journal_spec",
            "panel_tag_case",
            "box_lw_pt",
            "curve_lw_pt",
            "curve_w_units",
            "sub_lw_pt",
            "sub_w_units",
            "inset_box_lw_pt",
            "bar_border_lw_pt",
            "axis_title_pt",
            "tick_label_pt",
            "legend_pt",
            "callout_pt",
            "inset_tick_pt",
            "inset_title_pt",
            "page_rect_w_in",
            "page_rect_h_in",
            "box_rect_left_in",
            "box_rect_top_in",
            "box_rect_w_in",
            "box_rect_h_in",
            "page_sq_w_in",
            "page_sq_h_in",
            "box_sq_left_in",
            "box_sq_top_in",
            "box_sq_side_in",
            "bode_top_in",
            "bode_gap_in",
            "bode_sub_h_in",
            "marker_size_pt",
            "inset_marker_size_pt",
        ):
            prov[jk] = js_tag
        if th.get("panel_tag_pt") is not None or on.get("panel_tag_pt") is not None:
            prov["panel_tag_pt"] = js_tag

    fam = str(th.get("font_family") or spec["font_family"]).strip()
    wt = str(th.get("font_weight") or "bold").strip().lower()
    is_bold = wt in ("bold", "700", "800", "900", "semibold", "demi")
    box_lw = float(th.get("figure_box_linewidth", on.get("box_linewidth_pt", spec["box_lw_pt"])))
    curve_lw = float(th.get("curve_linewidth", spec["curve_lw_pt"]))
    curve_w = int(round(float(on.get("curve_w", curve_lw * 500.0))))
    sub_lw = float(th.get("guide_linewidth", max(0.55, round(curve_lw * 0.56, 2))))
    sub_w = int(round(float(on.get("component_w", sub_lw * 500.0))))
    inset_lw = float(th.get("inset_box_linewidth", on.get("inset_box_linewidth_pt", max(0.5, round(box_lw * 0.67, 2)))))
    page_rect_h = float(on.get("page_rect_h_in", spec["page_rect_h_in"]))
    box_rect_top = float(on.get("box_rect_top_in", spec["box_rect_top_in"]))
    box_rect_h = float(on.get("box_rect_h_in", spec["box_rect_h_in"]))
    sy_scale = page_rect_h / 7.80

    if th.get("panel_tag_pt") is not None:
        spec["panel_tag_pt"] = float(th["panel_tag_pt"])
    elif on.get("panel_tag_pt") is not None:
        spec["panel_tag_pt"] = float(on["panel_tag_pt"])

    spec.update(
        {
            "preset_id": preset_id,
            "paper_id": ps_id or None,
            "journal_spec": th.get("journal_spec"),
            "panel_tag_case": str(th.get("panel_tag_case") or "lower_bold"),
            "font_family": fam,
            "bold": is_bold,
            "bold_int": 1 if is_bold else 0,
            "box_lw_pt": box_lw,
            "curve_lw_pt": curve_lw,
            "curve_w_units": curve_w,
            "sub_lw_pt": sub_lw,
            "sub_w_units": sub_w,
            "inset_box_lw_pt": inset_lw,
            "bar_border_lw_pt": float(on.get("bar_border_linewidth_pt", spec["bar_border_lw_pt"])),
            "pastel_fill_weight": float(on.get("pastel_fill_mix", spec["pastel_fill_weight"])),
            "axis_title_pt": float(th.get("axis_label_size", on.get("axis_title_pt", spec["axis_title_pt"]))),
            "tick_label_pt": float(th.get("tick_label_size", on.get("tick_label_pt", spec["tick_label_pt"]))),
            "legend_pt": float(th.get("title_annot_size", on.get("legend_pt", spec["legend_pt"]))),
            "callout_pt": float(th.get("callout_font_size", on.get("value_label_pt", spec["callout_pt"]))),
            "inset_tick_pt": float(on.get("inset_tick_label_pt", spec["inset_tick_pt"])),
            "inset_title_pt": float(on.get("inset_title_pt", spec["inset_title_pt"])),
            "page_rect_w_in": float(on.get("page_rect_w_in", spec["page_rect_w_in"])),
            "page_rect_h_in": page_rect_h,
            "box_rect_left_in": float(on.get("box_rect_left_in", spec["box_rect_left_in"])),
            "box_rect_top_in": box_rect_top,
            "box_rect_w_in": float(on.get("box_rect_w_in", spec["box_rect_w_in"])),
            "box_rect_h_in": box_rect_h,
            "page_sq_w_in": float(on.get("page_sq_w_in", spec["page_sq_w_in"])),
            "page_sq_h_in": float(on.get("page_sq_h_in", spec["page_sq_h_in"])),
            "box_sq_left_in": float(on.get("box_sq_left_in", spec["box_sq_left_in"])),
            "box_sq_top_in": float(on.get("box_sq_top_in", spec["box_sq_top_in"])),
            "box_sq_side_in": float(on.get("box_sq_side_in", spec["box_sq_side_in"])),
            "bode_top_in": box_rect_top,
            "bode_gap_in": round(0.36 * sy_scale, 4),
            "bode_sub_h_in": round(0.5 * max(0.4, box_rect_h - 0.36 * sy_scale), 4),
            "marker_size_pt": float(on.get("marker_size_pt", spec["marker_size_pt"])),
            "inset_marker_size_pt": float(on.get("inset_marker_size_pt", spec["inset_marker_size_pt"])),
            "axis_frame": str(th.get("axis_frame") or spec["axis_frame"]),
            "tick_direction": normalize_tick_direction(th.get("tick_direction"), default=str(spec["tick_direction"])),
            "mirror_ticks": bool(th.get("mirror_ticks", spec["mirror_ticks"])),
            "minor_ticks_linear": int(th.get("minor_ticks_linear", spec["minor_ticks_linear"])),
            "minor_ticks_log": int(th.get("minor_ticks_log", spec["minor_ticks_log"])),
            "ink_color": str(th.get("ink_color") or spec["ink_color"]),
            "grid_x": bool(
                th.get("grid_x")
                if th.get("grid_x") is not None
                else (
                    str(th.get("show_grid") or "").strip().lower() in ("true", "1", "yes", "both", "xy", "x")
                    if th.get("show_grid") is not None
                    else spec["grid_x"]
                )
            ),
            "grid_y": bool(
                th.get("grid_y")
                if th.get("grid_y") is not None
                else (
                    str(th.get("show_grid") or "").strip().lower() in ("true", "1", "yes", "both", "xy", "y")
                    if th.get("show_grid") is not None
                    else spec["grid_y"]
                )
            ),
            "grid_color": str(th.get("grid_color") or spec["grid_color"]),
            "grid_style": str(th.get("grid_style") or spec["grid_style"]).strip().lower(),
            "grid_lw_pt": float(th.get("grid_lw_pt", spec["grid_lw_pt"])),
            "legend_box": bool(th.get("legend_box", spec["legend_box"])),
            "legend_layout": str(th.get("legend_layout") or spec["legend_layout"]).strip().lower(),
            "fixed_layer_scale": bool(th.get("fixed_layer_scale", spec["fixed_layer_scale"])),
            "lock_legend_pt": bool(th.get("lock_legend_pt", spec["lock_legend_pt"])),
            "legend_ncols": (int(th["legend_ncols"]) if th.get("legend_ncols") is not None else spec["legend_ncols"]),
            "legend_grid_align": bool(th.get("legend_grid_align", spec["legend_grid_align"])),
            "legend_linespace": (
                int(th["legend_linespace"]) if th.get("legend_linespace") is not None else spec["legend_linespace"]
            ),
            "series_palette": list(th["series_palette"]) if isinstance(th.get("series_palette"), list) else None,
        }
    )
    if th.get("color_scheme"):
        spec["color_scheme"] = str(th["color_scheme"])

    # Layer L4: explicit Figure Style Overrides (from theme dict first, then explicit kwarg)
    merged_ov_flat: Dict[str, Any] = {}
    if isinstance(th.get("style_overrides"), dict):
        merged_ov_flat.update(_extract_flat_style_overrides(th["style_overrides"]))
    if isinstance(style_overrides, dict):
        merged_ov_flat.update(_extract_flat_style_overrides(style_overrides))

    for ok, ov in merged_ov_flat.items():
        if ok == "font_weight":
            continue
        spec[ok] = [normalize_hex(c) for c in ov] if ok == "series_palette" else ov
        prov[ok] = "override"
        if ok == "bold":
            spec["bold_int"] = 1 if bool(ov) else 0
            prov["bold_int"] = "override"
        elif ok == "curve_lw_pt":
            spec["curve_w_units"] = int(round(float(ov) * 500.0))
            prov["curve_w_units"] = "override"
        elif ok == "sub_lw_pt":
            spec["sub_w_units"] = int(round(float(ov) * 500.0))
            prov["sub_w_units"] = "override"

    if any(k in merged_ov_flat for k in ("page_rect_h_in", "box_rect_top_in", "box_rect_h_in")):
        sy_ov = float(spec["page_rect_h_in"]) / 7.80
        spec["bode_top_in"] = float(spec["box_rect_top_in"])
        spec["bode_gap_in"] = round(0.36 * sy_ov, 4)
        spec["bode_sub_h_in"] = round(0.5 * max(0.4, float(spec["box_rect_h_in"]) - 0.36 * sy_ov), 4)

    spec["_provenance"] = prov
    return spec


def rect_in_to_page_pct(
    left_in: float, top_in: float, width_in: float, height_in: float, page_w_in: float, page_h_in: float
) -> Tuple[float, float, float, float]:
    """Convert physical inch layer bounds into exact Page-% coordinates."""
    return (
        (float(left_in) / float(page_w_in)) * 100.0,
        (float(top_in) / float(page_h_in)) * 100.0,
        (float(width_in) / float(page_w_in)) * 100.0,
        (float(height_in) / float(page_h_in)) * 100.0,
    )


def compute_origin_layer_scale(lw_in: float, lh_in: float, pw_in: float, ph_in: float) -> float:
    """Return Origin's effective `layer.fsize=1` sub-layer scaling factor (`~ sqrt(layer_area / page_area) / 0.93`)."""
    area_ratio = (max(0.35, float(lw_in)) * max(0.35, float(lh_in))) / (
        max(2.0, float(pw_in)) * max(2.0, float(ph_in))
    )
    return max(0.12, min(1.0, math.sqrt(area_ratio) / 0.93))


def compensate_origin_layer_pt(
    target_true_pt: float, lw_in: float, lh_in: float, pw_in: float, ph_in: float
) -> float:
    """
    Compensate Origin's automatic sub-layer font downscaling (`scale ~ sqrt(layer_area/page_area) / 0.93`)
    so native `layer.x.label.pt` / `layer.y.label.pt` render at the exact same pixel height as `gl_ov` true points.
    """
    scale_fac = compute_origin_layer_scale(lw_in, lh_in, pw_in, ph_in)
    return round(float(target_true_pt) / scale_fac, 2)


def compute_pastel_fill_and_border(
    hex_color: str, pastel_weight: Optional[float] = None
) -> Dict[str, str]:
    """
    Unified Bar / Stacked-Bar / Boxplot / Band visual language.
    `pastel_weight` (`origin_native.pastel_fill_mix` in `[0.0, 1.0]`) is the **series-color weight**:
      - `0.0` -> `#FFFFFF` (pure white / hollow interior),
      - `0.38` (default) -> luminous pastel (`62%` white + `38%` stroke color),
      - `1.0` -> `100%` pure solid `hex_color` (preserving bright hues without border darkening).
    Returns `{'fill_hex': fill_color, 'border_hex': crisp_deep_stroke, 'label_hex': crisp_deep_stroke}`.
    """
    pw = max(0.0, min(1.0, float(UNIFIED_SPEC["pastel_fill_weight"] if pastel_weight is None else pastel_weight)))
    primary = normalize_hex(hex_color)
    lum = relative_luminance(primary)
    r, g, b = parse_hex_rgb(primary)
    is_warm = (r > b) and (r > g)
    if lum >= 0.52:
        anchor = SEMANTIC_PALETTE["rose"] if is_warm else SEMANTIC_PALETTE["blue"]
        border_hex = mix_hex(primary, anchor, 0.55)
    else:
        border_hex = primary
    if pw >= 0.995:
        fill_hex = primary
    elif pw > 0.65 and lum >= 0.52:
        # Smoothly transition toward true `primary` hue as weight approaches solid fill (`1.0`)
        t_hue = (pw - 0.65) / 0.35
        fill_target = mix_hex(border_hex, primary, t_hue)
        fill_hex = mix_hex("#FFFFFF", fill_target, pw)
    else:
        fill_hex = mix_hex("#FFFFFF", border_hex, pw)
    return {
        "fill_hex": fill_hex,
        "border_hex": border_hex,
        "label_hex": border_hex,
    }


def compute_gradient_pair_and_label_color(
    hex_color: str,
    light_luminance_threshold: float = 0.65,
) -> GradientLabelColors:
    """
    Compute vertical bar gradient `(top_hex, bottom_hex, label_hex)`:
      - Dark/medium bar (`luminance < 0.65`):
        top = `hex_color`, bottom = mixed with 34% `#FFFFFF` (visible pastel base, never vanishing), label = `hex_color`.
      - Light/pastel bar (`luminance >= 0.65`):
        top = deepened with 35% semantic accent, bottom = mixed with 22% `#FFFFFF` so the bar silhouette
        remains crisp from top to bottom on white paper backgrounds.
    """
    primary = normalize_hex(hex_color)
    r, g, b = parse_hex_rgb(primary)
    lum = relative_luminance(primary)
    is_warm = (r > b) and (r > g)

    if lum < light_luminance_threshold:
        top_hex = primary
        bottom_hex = mix_hex(primary, "#FFFFFF", 0.34)
        label_hex = primary
    else:
        accent_bottom = SEMANTIC_PALETTE["rose"] if is_warm else SEMANTIC_PALETTE["blue"]
        top_hex = mix_hex(primary, accent_bottom, 0.35)
        bottom_hex = mix_hex(primary, "#FFFFFF", 0.22)
        label_anchor = SEMANTIC_PALETTE["wine"] if is_warm else SEMANTIC_PALETTE["blue"]
        stepped = mix_hex(primary, label_anchor, 0.48)
        if relative_luminance(stepped) > 0.56:
            stepped = mix_hex(stepped, SEMANTIC_PALETTE["ink"], 0.25)
        label_hex = stepped

    return GradientLabelColors(top_hex=top_hex, bottom_hex=bottom_hex, label_hex=label_hex)


def resolve_axis_tick_policy(
    axis_kind: str,
    scale: str = "linear",
    *,
    right_axis_color: str = "#3E86DE",
    left_axis_color: str = "#111111",
    box_linewidth_pt: float = 3.0,
) -> Dict[str, Any]:
    """
    Enforce the publication-minimal axis tick decision matrix:
      - `intensity_arbitrary`: turn OFF left-Y ticks & tick labels; keep inward bottom-X major ticks (+ 1 inward minor tick for continuous linear spectra, 8 for log10).
      - `categorical`: turn OFF bottom-X tick lines & minor ticks (keep semantic labels); turn ON inward left-Y major ticks (0 minor ticks).
      - `quantitative`: turn ON inward bottom-X & left-Y major ticks; enable 1 inward minor tick on continuous linear axes (`ticks=5; minorTicks=1;`), and 8 inward minor ticks on `log10` axes (`ticks=5; minorTicks=8;`).
      - `dual_y_left` / `dual_y_right`: turn ON inward major ticks on both left & right Y, turn OFF minor ticks,
        suppress overlapping right spine on layer 1 (`y.showAxes=1`), and bind right-Y axis/label color.
      - `inset`: sparse inward major ticks (`max_major_ticks=4`) + `1.6pt` closed frame + opaque `#FFFFFF` fill.
    """
    kind = str(axis_kind).strip().lower()
    if kind not in VALID_AXIS_KINDS:
        raise ValueError(f"Unsupported axis_kind {axis_kind!r}; expected one of {VALID_AXIS_KINDS}")

    sc = str(scale).strip().lower()
    if sc == "log":
        sc = "log10"
    if sc not in VALID_AXIS_SCALES:
        raise ValueError(f"Unsupported scale {scale!r}; expected one of {VALID_AXIS_SCALES}")

    is_log = sc == "log10"
    origin_scale_type = 2 if is_log else 1  # Origin LabTalk: 1 = Linear, 2 = Log10
    left_hex = normalize_hex(left_axis_color)
    right_hex = normalize_hex(right_axis_color)

    if kind == "intensity_arbitrary":
        bt = float(box_linewidth_pt)
        x_minor_cnt = 8 if is_log else 1
        return {
            "axis_kind": kind,
            "scale": sc,
            "box_linewidth_pt": bt,
            "tick_direction": "in",
            "x_major_ticks": "in",
            "x_minor_ticks": True,
            "x_minor_count": x_minor_cnt,
            "x_tick_labels": True,
            "y_major_ticks": "none",
            "y_minor_ticks": False,
            "y_minor_count": 0,
            "y_tick_labels": False,
            "top_ticks": False,
            "right_ticks": False,
            "show_minor_ticks": True,
            "axis_color": left_hex,
            "axis_color_origin_int": hex_to_origin_rgb_int(left_hex),
            "origin": {
                "x_show_axes": 3,
                "y_show_axes": 3,
                "x_ticks": 5,
                "x_minor_ticks": x_minor_cnt,
                "x_show_minor": 1,
                "x_show_labels": 1,
                "y_ticks": 0,
                "y_minor_ticks": 0,
                "y_show_minor": 0,
                "y_show_labels": 0,
                "x2_ticks": 0,
                "y2_ticks": 0,
                "scale_type": origin_scale_type,
                "lt_snippet": (
                    f"layer.x.showAxes=3; layer.y.showAxes=3; "
                    f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
                    f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
                    f"layer.x.ticks=5; layer.x.minorTicks={x_minor_cnt}; "
                    f"layer.y.ticks=0; layer.y.showMinorTicks=0; layer.y.showLabels=0; "
                    f"layer.x2.ticks=0; layer.y2.ticks=0;"
                ),
            },
        }

    if kind == "categorical":
        bt = float(box_linewidth_pt)
        y_minor_flag = 1 if is_log else 0
        y_minor_cnt = 8 if is_log else 0
        y_ticks_code = 5 if is_log else 1
        return {
            "axis_kind": kind,
            "scale": sc,
            "box_linewidth_pt": bt,
            "tick_direction": "in",
            "x_major_ticks": "none",
            "x_minor_ticks": False,
            "x_minor_count": 0,
            "x_tick_labels": True,
            "y_major_ticks": "in",
            "y_minor_ticks": is_log,
            "y_minor_count": y_minor_cnt,
            "y_tick_labels": True,
            "top_ticks": False,
            "right_ticks": False,
            "show_minor_ticks": is_log,
            "axis_color": left_hex,
            "axis_color_origin_int": hex_to_origin_rgb_int(left_hex),
            "origin": {
                "x_show_axes": 3,
                "y_show_axes": 3,
                "x_ticks": 0,
                "x_minor_ticks": 0,
                "x_show_minor": 0,
                "x_show_labels": 1,
                "y_ticks": y_ticks_code,
                "y_minor_ticks": y_minor_cnt,
                "y_show_minor": y_minor_flag,
                "y_show_labels": 1,
                "x2_ticks": 0,
                "y2_ticks": 0,
                "scale_type": origin_scale_type,
                "lt_snippet": (
                    f"layer.x.showAxes=3; layer.y.showAxes=3; "
                    f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
                    f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
                    f"layer.x.ticks=0; layer.x.showMinorTicks=0; "
                    f"layer.y.ticks={y_ticks_code}; layer.y.minorTicks={y_minor_cnt}; layer.y.showLabels=1; "
                    f"layer.x2.ticks=0; layer.y2.ticks=0;"
                ),
            },
        }

    if kind == "quantitative":
        bt = float(box_linewidth_pt)
        minor_cnt = 8 if is_log else 1
        return {
            "axis_kind": kind,
            "scale": sc,
            "box_linewidth_pt": bt,
            "tick_direction": "in",
            "x_major_ticks": "in",
            "x_minor_ticks": True,
            "x_minor_count": minor_cnt,
            "x_tick_labels": True,
            "y_major_ticks": "in",
            "y_minor_ticks": True,
            "y_minor_count": minor_cnt,
            "y_tick_labels": True,
            "top_ticks": False,
            "right_ticks": False,
            "show_minor_ticks": True,
            "axis_color": left_hex,
            "axis_color_origin_int": hex_to_origin_rgb_int(left_hex),
            "origin": {
                "x_show_axes": 3,
                "y_show_axes": 3,
                "x_ticks": 5,
                "x_minor_ticks": minor_cnt,
                "x_show_minor": 1,
                "x_show_labels": 1,
                "y_ticks": 5,
                "y_minor_ticks": minor_cnt,
                "y_show_minor": 1,
                "y_show_labels": 1,
                "x2_ticks": 0,
                "y2_ticks": 0,
                "scale_type": origin_scale_type,
                "lt_snippet": (
                    f"layer.x.showAxes=3; layer.y.showAxes=3; "
                    f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
                    f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
                    f"layer.x.ticks=5; layer.x.minorTicks={minor_cnt}; "
                    f"layer.y.ticks=5; layer.y.minorTicks={minor_cnt}; "
                    f"layer.x2.ticks=0; layer.y2.ticks=0;"
                ),
            },
        }

    if kind == "dual_y_left":
        bt = float(box_linewidth_pt)
        c_left_int = hex_to_origin_rgb_int(left_hex)
        return {
            "axis_kind": kind,
            "scale": sc,
            "box_linewidth_pt": bt,
            "tick_direction": "in",
            "x_major_ticks": "in",
            "x_minor_ticks": False,
            "x_tick_labels": True,
            "y_major_ticks": "in",
            "y_minor_ticks": False,
            "y_tick_labels": True,
            "y2_major_ticks": "in",
            "y2_minor_ticks": False,
            "top_ticks": False,
            "right_ticks": True,
            "show_minor_ticks": False,
            "bind_right_axis_color": True,
            "axis_color": left_hex,
            "axis_color_origin_int": c_left_int,
            "right_axis_color": right_hex,
            "right_axis_color_origin_int": hex_to_origin_rgb_int(right_hex),
            "align_zero": True,
            "origin": {
                "x_show_axes": 3,
                "y_show_axes": 1,  # Only left spine on Layer 1 so Layer 2 owns colored right Y spine
                "x_ticks": 1,
                "x_show_minor": 0,
                "y_ticks": 1,
                "y_show_minor": 0,
                "y_show_labels": 1,
                "x2_ticks": 0,
                "scale_type": origin_scale_type,
                "lt_snippet": (
                    f"layer.x.showAxes=3; layer.y.showAxes=1; "
                    f"layer.x.thickness={bt}; layer.x2.thickness={bt}; layer.y.thickness={bt}; "
                    f"layer.x.ticks=1; layer.x.showMinorTicks=0; layer.x2.ticks=0; "
                    f"layer.y.ticks=1; layer.y.showMinorTicks=0; "
                    f"layer.y.color={c_left_int}; layer.y.label.color={c_left_int}; YL.color={c_left_int};"
                ),
            },
        }

    if kind == "dual_y_right":
        bt = float(box_linewidth_pt)
        c_right_int = hex_to_origin_rgb_int(right_hex)
        return {
            "axis_kind": kind,
            "scale": sc,
            "box_linewidth_pt": bt,
            "tick_direction": "in",
            "y_major_ticks": "in",
            "y_minor_ticks": False,
            "y2_major_ticks": "in",
            "y2_minor_ticks": False,
            "y2_tick_labels": True,
            "top_ticks": False,
            "right_ticks": True,
            "show_minor_ticks": False,
            "bind_right_axis_color": True,
            "axis_color": right_hex,
            "axis_color_origin_int": c_right_int,
            "right_axis_color": right_hex,
            "right_axis_color_origin_int": c_right_int,
            "align_zero": True,
            "origin": {
                "layer_add_type": 2,  # gp.add_layer(2) -> linked Right-Y layer
                "y2_ticks": 1,
                "y2_show_minor": 0,
                "y2_show_labels": 1,
                "scale_type": origin_scale_type,
                "lt_snippet": (
                    f"layer.y.thickness={bt}; layer.y2.thickness={bt}; "
                    f"layer.y.ticks=1; layer.y2.ticks=1; "
                    f"layer.y.showMinorTicks=0; layer.y2.showMinorTicks=0; "
                    f"layer.y.color={c_right_int}; layer.y2.color={c_right_int}; "
                    f"layer.y.label.color={c_right_int}; layer.y2.label.color={c_right_int}; "
                    f"YR.color={c_right_int}; Legend.show=0;"
                ),
            },
        }

    # kind == "inset"
    inset_bt = 1.6
    minor_flag = 1 if is_log else 0
    white_int = hex_to_origin_rgb_int("#FFFFFF")
    return {
        "axis_kind": "inset",
        "scale": sc,
        "box_linewidth_pt": inset_bt,
        "tick_direction": "in",
        "x_major_ticks": "in",
        "x_minor_ticks": is_log,
        "x_tick_labels": True,
        "y_major_ticks": "in",
        "y_minor_ticks": is_log,
        "y_tick_labels": True,
        "sparse_major_ticks": True,
        "max_major_ticks": 4,
        "top_ticks": False,
        "right_ticks": False,
        "show_minor_ticks": is_log,
        "omit_redundant_axis_titles": True,
        "background_color": "#FFFFFF",
        "axis_color": left_hex,
        "axis_color_origin_int": hex_to_origin_rgb_int(left_hex),
        "origin": {
            "layer_add_type": 6,  # gp.add_layer(6) -> linked inset
            "layer_unit": 7,      # % of Linked Parent Layer (never unit=2 inches!)
            "background_origin_int": white_int,
            "x_show_axes": 3,
            "y_show_axes": 3,
            "x_ticks": 1,
            "y_ticks": 1,
            "x_show_minor": minor_flag,
            "y_show_minor": minor_flag,
            "x2_ticks": 0,
            "y2_ticks": 0,
            "tick_label_pt": 15,
            "scale_type": origin_scale_type,
            "lt_snippet": (
                f"layer.unit=7; layer.color={white_int}; "
                f"layer.x.showAxes=3; layer.y.showAxes=3; "
                f"layer.x.thickness={inset_bt}; layer.y.thickness={inset_bt}; "
                f"layer.x2.thickness={inset_bt}; layer.y2.thickness={inset_bt}; "
                f"layer.x.ticks=1; layer.y.ticks=1; "
                f"layer.x.showMinorTicks={minor_flag}; layer.y.showMinorTicks={minor_flag}; "
                f"layer.x2.ticks=0; layer.y2.ticks=0; "
                f"layer.x.label.pt=15; layer.y.label.pt=15; Legend.show=0;"
            ),
        },
    }


def _snap_dec_places(inc: float) -> int:
    """Return minimal clean decimal places matching tick increment magnitude."""
    a = abs(float(inc))
    if a <= 0.0:
        return 1
    if a >= 0.5 and abs(a - round(a)) <= 1e-6:
        return 0
    for dp in (1, 2, 3, 4):
        scaled = a * (10 ** dp)
        if scaled >= 0.5 and abs(scaled - round(scaled)) <= 1e-4:
            return dp
    return 2


def compute_nice_axis_range(
    data_min: float,
    data_max: float,
    *,
    axis_kind: str = "quantitative",
    reversed_axis: bool = False,
    zero_anchor: bool = False,
    zero_breath_frac: float = 0.05,
    is_100pct_stacked: bool = False,
    top_legend_headroom: bool = False,
    target_ticks: Tuple[int, int] = (5, 8),
    discrete_step: Optional[float] = None,
    n_categories: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Compute clean, publication-grade Origin axis bounds (`from`, `to`, `inc`, `minor_ticks`, `dec_places`)
    following the 6 empirical axis rules:
    1) Zero ragged tail endpoints: bounds snap to clean multiples of `inc` (or `0.5 * inc`);
    2) Symmetric whole/half-step framing for discrete/categorical X axes (`[0.5, N+0.5]` if N<=6 else `[0, N+1]`);
    3) Tight framing for narrow-range non-zero trends (e.g., 93-98% retention -> ~45-70% fill);
    4) Reversed spectroscopy axes enforce `from > to` AND `inc < 0`;
    5) Clean negative breathing room when zero-touching curves/points sit on the frame;
       100% stacked bars reserve `[0, 130, inc=20]` when `top_legend_headroom=True`;
    6) Restrained tick density (5-8 major steps) and decimal precision without trailing `.0` clutter.
    """
    kind = str(axis_kind or "quantitative").strip().lower()

    if kind == "categorical":
        n_cat = int(n_categories if n_categories is not None else max(round(data_max), 1))
        if n_cat <= 6:
            ax_from, ax_to = 0.5, float(n_cat) + 0.5
        else:
            ax_from, ax_to = 0.0, float(n_cat) + 1.0
        return {
            "from": ax_from,
            "to": ax_to,
            "inc": 1.0,
            "minor_ticks": 0,
            "dec_places": 0,
        }

    if is_100pct_stacked:
        ax_to = 130.0 if top_legend_headroom else 100.0
        return {
            "from": 0.0,
            "to": ax_to,
            "inc": 20.0,
            "minor_ticks": 0,
            "dec_places": 0,
        }

    lo = float(min(data_min, data_max))
    hi = float(max(data_min, data_max))
    if math.isclose(lo, hi, rel_tol=1e-9, abs_tol=0.0):
        pad = max(abs(lo) * 0.1, 1.0)
        lo -= pad
        hi += pad

    if discrete_step is not None and float(discrete_step) > 0.0:
        step = float(discrete_step)
        ax_from = math.floor((lo - 0.5 * step) / step + 1e-9) * step
        if lo - ax_from < 0.35 * step:
            ax_from -= step
        ax_to = math.ceil((hi + 0.5 * step) / step - 1e-9) * step
        if ax_to - hi < 0.35 * step:
            ax_to += step
        dp = _snap_dec_places(step)
        return {
            "from": round(ax_from, dp + 2),
            "to": round(ax_to, dp + 2),
            "inc": -step if reversed_axis else step,
            "minor_ticks": 0,
            "dec_places": dp,
        }

    span_raw = hi - lo
    # Frame narrow non-zero trends tightly so data occupies ~45-70% of axis height
    work_lo = 0.0 if (zero_anchor and lo >= 0.0) else lo
    work_hi = hi + (0.28 * span_raw if top_legend_headroom else 0.10 * span_raw)
    if not zero_anchor and lo > 0.0 and span_raw < 0.35 * hi:
        work_lo = max(0.0, lo - 0.18 * span_raw)
        work_hi = hi + (0.28 * span_raw if top_legend_headroom else 0.15 * span_raw)

    raw_work_span = work_hi - work_lo
    if raw_work_span > 0.0:
        work_span = raw_work_span
    else:
        mag_w = max(abs(work_hi), abs(work_lo))
        work_span = (mag_w * 0.1) if mag_w > 0.0 else 1.0
    min_ticks, max_ticks = max(int(target_ticks[0]), 2), max(int(target_ticks[1]), 4)
    mid_ticks = 0.5 * (min_ticks + max_ticks)

    nice_mults = (1.0, 2.0, 2.5, 3.0, 4.0, 5.0, 10.0)
    raw_step = work_span / mid_ticks
    exp = math.floor(math.log10(raw_step))
    cands: List[float] = []
    for e in (exp - 1, exp, exp + 1):
        scale = 10.0 ** e
        for m in nice_mults:
            cands.append(m * scale)

    best_score = float("inf")
    best_inc = cands[0]
    best_from = work_lo
    best_to = work_hi

    for inc in cands:
        half_inc = 0.5 * inc
        cand_from = 0.0 if (zero_anchor and lo >= 0.0) else math.floor(work_lo / inc + 1e-9) * inc
        # Snap top to full `inc` first, or half-step `0.5 * inc` if full `inc` overshoots too much
        cand_to_full = math.ceil(work_hi / inc - 1e-9) * inc
        cand_to_half = math.ceil(work_hi / half_inc - 1e-9) * half_inc
        cand_to = cand_to_half if (cand_to_full - work_hi > 0.45 * inc) else cand_to_full

        if zero_anchor and lo >= 0.0 and lo <= 0.05 * work_span and zero_breath_frac > 0.0:
            breath = max(zero_breath_frac * (cand_to - 0.0), half_inc * 0.25)
            # Round breathing margin to a clean 0.1*inc or 0.5*inc grid
            grid = min(half_inc, 10.0 ** math.floor(math.log10(max(breath, 1e-300))))
            cand_from = -math.ceil(breath / grid - 1e-9) * grid

        n_steps = (cand_to - cand_from) / inc
        if not (min_ticks - 0.5 <= n_steps <= max_ticks + 1.5):
            continue
        fill_ratio = span_raw / max(cand_to - cand_from, 1e-300)
        pen = abs(n_steps - mid_ticks) + (2.0 if fill_ratio < 0.35 else 0.0) + (0.2 if abs(cand_to - cand_to_full) > 1e-6 * inc else 0.0)
        if pen < best_score:
            best_score = pen
            best_inc = inc
            best_from = cand_from
            best_to = cand_to

    dp = _snap_dec_places(best_inc)
    # Include precision needed if breathing bottom or half-step top uses one extra digit
    dp_from = _snap_dec_places(best_from)
    dp_to = _snap_dec_places(best_to)
    dec_places = min(max(dp, dp_from if best_from != 0.0 else 0, dp_to if best_to != 0.0 else 0), 3)

    # Preserve full scientific precision across sub-micro, sub-nano, and femto scales without collapsing bounds to 0.0!
    step_mag_dp = (-math.floor(math.log10(max(abs(best_inc), 1e-300))) + 4) if best_inc != 0.0 else 4
    if step_mag_dp <= 15:
        sig_dp = max(dec_places + 2, step_mag_dp)
        best_from_r = round(best_from, sig_dp)
        best_to_r = round(best_to, sig_dp)
        best_inc_r = round(best_inc, max(dp + 2, step_mag_dp))
    else:
        best_from_r = float(f"{best_from:.10g}")
        best_to_r = float(f"{best_to:.10g}")
        best_inc_r = float(f"{best_inc:.10g}")

    if reversed_axis:
        return {
            "from": best_to_r,
            "to": best_from_r,
            "inc": -abs(best_inc_r),
            "minor_ticks": 1,
            "dec_places": dec_places,
        }
    return {
        "from": best_from_r,
        "to": best_to_r,
        "inc": abs(best_inc_r),
        "minor_ticks": 1,
        "dec_places": dec_places,
    }


def audit_axis_range(
    ax_from: float,
    ax_to: float,
    ax_inc: float,
    data_min: Optional[float] = None,
    data_max: Optional[float] = None,
    *,
    scale: str = "linear",
    invert: bool = False,
    is_categorical: bool = False,
    is_100pct_stacked: bool = False,
    has_top_legend: bool = False,
) -> List[str]:
    """
    Audit an axis specification against the 6 empirical axis rules (plus log10 monotonicity)
    and return concrete warning messages.
    """
    issues: List[str] = []
    f_val = float(ax_from)
    t_val = float(ax_to)
    inc_val = float(ax_inc)
    sc = str(scale or "linear").strip().lower()
    if sc == "log":
        sc = "log10"

    if sc == "log10":
        if f_val <= 0.0 or t_val <= 0.0:
            issues.append(
                f"Log10 axis [{f_val:g}, {t_val:g}] has non-positive bound; log10 bounds must be > 0."
            )
        if f_val == t_val:
            issues.append(
                f"Log10 axis [{f_val:g}, {t_val:g}] is degenerate (from == to)."
            )
        elif f_val > t_val and not invert:
            issues.append(
                f"Log10 axis [{f_val:g}, {t_val:g}] is inverted (from > to) without invert=True; enforce ascending order or set invert=True."
            )
    else:
        if inc_val == 0.0:
            issues.append("Axis increment `inc` must be non-zero.")
            return issues

        if f_val > t_val and inc_val > 0.0:
            issues.append(
                f"Reversed axis [{f_val:g}, {t_val:g}] has positive inc={inc_val:g}; use negative inc={-abs(inc_val):g}."
            )
        if f_val < t_val and inc_val < 0.0:
            issues.append(
                f"Ascending axis [{f_val:g}, {t_val:g}] has negative inc={inc_val:g}; use positive inc={abs(inc_val):g}."
            )

        step = abs(inc_val)
        half_step = 0.5 * step
        if not is_categorical:
            rem_to = abs(t_val / half_step - round(t_val / half_step)) * half_step
            if rem_to > max(1e-4, 0.02 * step):
                issues.append(
                    f"Ragged upper bound {t_val:g} is not aligned to inc={step:g} or 0.5*inc={half_step:g}."
                )

        n_ticks = abs(t_val - f_val) / step
        if not is_categorical and (n_ticks < 2.5 or n_ticks > 12.5):
            issues.append(
                f"Major tick count ({n_ticks:.1f}) outside clean 3..12 range for [{f_val:g}, {t_val:g}, inc={inc_val:g}]."
            )

    if is_100pct_stacked and has_top_legend and max(f_val, t_val) < 125.0:
        issues.append(
            f"100% stacked chart with top legend stops at {max(f_val, t_val):g}%; raise ceiling to 130% to avoid bar-top collision."
        )

    if data_min is not None and data_max is not None and not is_100pct_stacked:
        d_lo = float(min(data_min, data_max))
        d_hi = float(max(data_min, data_max))
        ax_lo = min(f_val, t_val)
        ax_hi = max(f_val, t_val)
        if d_lo < ax_lo - 1e-6 or d_hi > ax_hi + 1e-6:
            issues.append(
                f"Data range [{d_lo:g}, {d_hi:g}] exceeds axis bounds [{ax_lo:g}, {ax_hi:g}]."
            )
        if sc != "log10":
            ax_span = max(ax_hi - ax_lo, 1e-9)
            fill = (d_hi - d_lo) / ax_span
            if fill < 0.30 and ax_lo > 0.0:
                issues.append(
                    f"Narrow non-zero trend fills only {fill*100:.1f}% of axis [{ax_lo:g}, {ax_hi:g}]; tighten window so data spans 45-70%."
                )

    return issues


def get_scheme_color_stops(scheme: str) -> List[str]:
    """Return canonical hex stop/palette list for any supported color scheme name."""
    key = str(scheme or "paired_semantic").strip().lower()
    scheme_map: Dict[str, List[str]] = {
        "paired_semantic": list(_PAIRED_INTERLEAVED),
        "sandwich_stack": list(SANDWICH_STACK_ORDERED),
        "sequential_blue_red": list(SEQUENTIAL_BLUE_RED_STOPS),
        "deep_blue_to_red": list(DEEP_BLUE_TO_RED_STOPS),
        "pseudocolor_zero_white": list(PSEUDOCOLOR_ZERO_WHITE_STOPS),
        "diverging_blue_white_red": list(DIVERGING_BLUE_WHITE_RED_STOPS),
        "okabe_ito": list(OKABE_ITO_COLORS),
        "tol_muted": list(TOL_MUTED_COLORS),
        "viridis": list(VIRIDIS_STOPS),
        "cividis": list(CIVIDIS_STOPS),
        "batlow": list(BATLOW_STOPS),
        "vik": list(VIK_STOPS),
        "magma": list(MAGMA_STOPS),
    }
    if key not in scheme_map:
        raise ValueError(f"Unsupported color scheme {scheme!r}; expected one of {VALID_COLOR_SCHEMES}")
    return scheme_map[key]


def _pack_riff_pal_256_bytes(rgbs_256: Sequence[Tuple[int, int, int]]) -> bytes:
    """Build standard 1052-byte Microsoft/OriginPro 256-entry RIFF `.pal` binary payload."""
    if len(rgbs_256) != 256:
        raise ValueError(f"RIFF .pal requires 256 RGB slots, got {len(rgbs_256)}")
    entries = b"".join(
        struct.pack("<BBBB", max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), 0)
        for r, g, b in rgbs_256
    )
    trailing_pad = b"\x00\x00\x00\x00"
    data_payload = struct.pack("<HH", 0x0300, 256) + entries + trailing_pad  # 4 + 1024 + 4 = 1032B
    data_chunk = struct.pack("<4sI", b"data", len(data_payload)) + data_payload  # 8 + 1032 = 1040B
    return struct.pack("<4sI4s", b"RIFF", 4 + len(data_chunk), b"PAL ") + data_chunk  # 12 + 1040 = 1052B


def _pack_riff_pal_256(rgbs_256: Sequence[Tuple[int, int, int]], out_path: str | Path) -> str:
    """
    Write a standard 1052-byte Microsoft/OriginPro 256-entry RIFF `.pal` binary file:
      - 12B RIFF header: b'RIFF' + uint32(1044) + b'PAL '
      - 12B LOGPALETTE header: b'data' + uint32(1032) + uint16(0x0300) + uint16(256)
      - 1024B PALETTEENTRY[256]: 256 * <BBBB(r, g, b, 0)
      - 4B LOGPALETTE trailing struct pad: b'\\x00\\x00\\x00\\x00'
      Total = 12 + 12 + 1024 + 4 = 1052 bytes (matches OriginPro native Palettes/*.PAL).
    """
    riff_bytes = _pack_riff_pal_256_bytes(rgbs_256)
    p = Path(out_path).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(riff_bytes)
    return str(p)


def build_riff_palette_bytes(
    hex_stops_or_scheme: Sequence[str] | str,
    *,
    continuous: Optional[bool] = None,
    n_colors: int = 256,
) -> bytes:
    """
    Build 1052-byte OriginPro RIFF `.pal` bytes from either a color scheme name
    ('viridis', 'cividis', 'batlow', 'okabe_ito', 'tol_muted', etc.) or a list of hex colors.
    """
    if isinstance(hex_stops_or_scheme, str):
        scheme_key = hex_stops_or_scheme.strip().lower()
        stops = get_scheme_color_stops(scheme_key)
        if continuous is None:
            continuous = scheme_key not in ("okabe_ito", "tol_muted", "paired_semantic", "sandwich_stack")
    else:
        stops = list(hex_stops_or_scheme)
        if continuous is None:
            continuous = True

    if not stops:
        raise ValueError("Palette stops cannot be empty.")

    if not continuous:
        parsed = [parse_hex_rgb(c) for c in stops]
        rgbs_256 = [parsed[i % len(parsed)] for i in range(256)]
        return _pack_riff_pal_256_bytes(rgbs_256)

    if len(stops) < 2:
        raise ValueError("Continuous RIFF .pal requires at least 2 color stops.")
    if n_colors < 2 or n_colors > 256:
        raise ValueError(f"n_colors must be in [2, 256], got {n_colors}")

    ramp_hex = interpolate_color_stops(stops, n_colors)
    ramp_rgb = [parse_hex_rgb(c) for c in ramp_hex]
    if n_colors == 256:
        rgbs_256 = ramp_rgb
    else:
        rgbs_256 = [ramp_rgb[min(n_colors - 1, (i * n_colors) // 256)] for i in range(256)]
    return _pack_riff_pal_256_bytes(rgbs_256)


def write_origin_pal_file(
    path: str | Path,
    hex_stops_or_scheme: Sequence[str] | str,
    *,
    continuous: Optional[bool] = None,
    n_colors: int = 256,
) -> str:
    """Write a 1052-byte OriginPro `.pal` file from a scheme name or hex color sequence."""
    payload = build_riff_palette_bytes(hex_stops_or_scheme, continuous=continuous, n_colors=n_colors)
    p = Path(path).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(payload)
    return str(p)


def write_discrete_riff_pal(path: str | Path, hex_list: Sequence[str] | str) -> str:
    """
    Generate a 1052-byte discrete Microsoft RIFF `.pal` cycling `hex_list` across 256 slots
    for Origin `STACKCOLUMN` / `StackColP` / `COLUMN` (`plot1.colorlist` with `stretchpal=0`).
    """
    stops = get_scheme_color_stops(hex_list) if isinstance(hex_list, str) else list(hex_list)
    if not stops:
        raise ValueError("hex_list must contain at least one color.")
    parsed = [parse_hex_rgb(c) for c in stops]
    rgbs_256 = [parsed[i % len(parsed)] for i in range(256)]
    return _pack_riff_pal_256(rgbs_256, path)


def write_continuous_riff_pal(
    path: str | Path,
    hex_stops: Sequence[str] | str,
    n_colors: int = 256,
) -> str:
    """
    Generate a 1052-byte continuous (or `n_colors`-quantized) Microsoft RIFF `.pal`
    interpolated across `hex_stops` (or a named scheme like 'viridis'/'cividis'/'batlow')
    for Origin 2D `CONTOUR` / `HeatMap` (`p.colormap`).
    """
    stops = get_scheme_color_stops(hex_stops) if isinstance(hex_stops, str) else list(hex_stops)
    if not stops or len(stops) < 2:
        raise ValueError("hex_stops must contain at least 2 color stops for continuous interpolation.")
    if n_colors < 2 or n_colors > 256:
        raise ValueError(f"n_colors must be in [2, 256], got {n_colors}")

    ramp_hex = interpolate_color_stops(stops, n_colors)
    ramp_rgb = [parse_hex_rgb(c) for c in ramp_hex]
    if n_colors == 256:
        rgbs_256 = ramp_rgb
    else:
        rgbs_256 = [ramp_rgb[min(n_colors - 1, (i * n_colors) // 256)] for i in range(256)]
    return _pack_riff_pal_256(rgbs_256, path)


def compute_optimal_bar_spacing(n_categories: int, n_series: int = 1) -> Dict[str, int]:
    """
    Compute optimal OriginPro bar gap/overlap/grad_lightness settings to prevent
    over-fat single bars while keeping multi-series grouped bars with breathing space.

    Returns:
        dict with keys: "gap" (int), "overlap" (int), "grad_lightness" (int)

    Gap rules (n_categories):
        <= 2  -> gap=50  (防过胖)
        == 3  -> gap=38
        == 4  -> gap=28
        >= 5  -> gap=20

    n_series >= 2 (grouped clusters):
        overlap=-18  (留白呼吸缝)
        grad_lightness=85
    """
    nc = max(1, int(n_categories))
    ns = max(1, int(n_series))

    if nc <= 2:
        gap = 50
    elif nc == 3:
        gap = 38
    elif nc == 4:
        gap = 28
    else:
        gap = 20

    if ns >= 2:
        overlap = -18
        grad_lightness = 85
    else:
        overlap = 0
        grad_lightness = 80

    return {"gap": gap, "overlap": overlap, "grad_lightness": grad_lightness}


_FILE_EXT_RE = re.compile(
    r"\s*\(\.(?:ndax|nda|bin|mpt|dta|csv|txt|xlsx?)\)\s*$",
    re.IGNORECASE,
)

def clean_semantic_sample_name(
    name: str,
    strip_prefix: bool = False,
    *,
    enabled: bool = True,
) -> str:
    """
    Strip trailing file extension suffixes like (.ndax) / (.nda) / (.bin) / (.mpt) / (.dta)
    while preserving scientific colon notation ('B:T Ratio', 'G1: S', 'WT:KO', 'p: 0.01',
    '1:10 Dilution'). Legacy slot prefixes ('A: Sample 1') are stripped ONLY when
    `strip_prefix=True` and matched by `_SAMPLE_PREFIX_RE`.
    """
    text = str(name or "").strip()
    if not enabled:
        return text
    text = _FILE_EXT_RE.sub("", text)
    if strip_prefix:
        text = _SAMPLE_PREFIX_RE.sub("", text)
    return text


def format_generic_sample_labels(count: int, prefix: str = "Sample") -> List[str]:
    """Generate clean sequential generic labels `['Sample 1', 'Sample 2', ...]`."""
    pfx = str(prefix or "Sample").strip()
    return [f"{pfx} {i + 1}" for i in range(max(0, int(count)))]


_GREEK_LATEX_TO_ORIGIN: Tuple[Tuple[str, str], ...] = (
    ("\\Gamma", "\\g(G)"),
    ("\\Delta", "\\g(D)"),
    ("\\Theta", "\\g(Q)"),
    ("\\Lambda", "\\g(L)"),
    ("\\Pi", "\\g(P)"),
    ("\\Sigma", "\\g(S)"),
    ("\\Phi", "\\g(F)"),
    ("\\Psi", "\\g(Y)"),
    ("\\Omega", "\\g(W)"),
    ("\\varepsilon", "\\g(e)"),
    ("\\vartheta", "\\g(q)"),
    ("\\varphi", "\\g(f)"),
    ("\\alpha", "\\g(a)"),
    ("\\beta", "\\g(b)"),
    ("\\gamma", "\\g(g)"),
    ("\\delta", "\\g(d)"),
    ("\\epsilon", "\\g(e)"),
    ("\\eta", "\\g(h)"),
    ("\\theta", "\\g(q)"),
    ("\\kappa", "\\g(k)"),
    ("\\lambda", "\\g(l)"),
    ("\\mu", "\\g(m)"),
    ("\\nu", "\\g(n)"),
    ("\\pi", "\\g(p)"),
    ("\\rho", "\\g(r)"),
    ("\\sigma", "\\g(s)"),
    ("\\tau", "\\g(t)"),
    ("\\phi", "\\g(f)"),
    ("\\chi", "\\g(c)"),
    ("\\psi", "\\g(y)"),
    ("\\omega", "\\g(w)"),
)

_GREEK_UNICODE_TO_ORIGIN: Tuple[Tuple[str, str], ...] = (
    ("Γ", "\\g(G)"),
    ("Δ", "\\g(D)"),
    ("Θ", "\\g(Q)"),
    ("Λ", "\\g(L)"),
    ("Π", "\\g(P)"),
    ("Σ", "\\g(S)"),
    ("Φ", "\\g(F)"),
    ("Ψ", "\\g(Y)"),
    ("Ω", "\\g(W)"),
    ("α", "\\g(a)"),
    ("β", "\\g(b)"),
    ("γ", "\\g(g)"),
    ("δ", "\\g(d)"),
    ("ε", "\\g(e)"),
    ("η", "\\g(h)"),
    ("θ", "\\g(q)"),
    ("κ", "\\g(k)"),
    ("λ", "\\g(l)"),
    ("μ", "\\g(m)"),
    ("µ", "\\g(m)"),
    ("ν", "\\g(n)"),
    ("π", "\\g(p)"),
    ("ρ", "\\g(r)"),
    ("σ", "\\g(s)"),
    ("τ", "\\g(t)"),
    ("φ", "\\g(f)"),
    ("χ", "\\g(c)"),
    ("ψ", "\\g(y)"),
    ("ω", "\\g(w)"),
)


_UNICODE_SUBSCRIPT_MAP: Dict[str, str] = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "₊": "+", "₋": "-", "₌": "=",
    "ₐ": "a", "ₑ": "e", "ₒ": "o", "ₓ": "x", "ₕ": "h",
    "ₖ": "k", "ₗ": "l", "ₘ": "m", "ₙ": "n", "ₚ": "p",
    "ₛ": "s", "ₜ": "t",
}
_UNICODE_SUPERSCRIPT_MAP: Dict[str, str] = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-", "⁼": "=",
    "ⁿ": "n", "ⁱ": "i",
}
_UNICODE_SUB_RUN_RE = re.compile("[" + "".join(re.escape(k) for k in _UNICODE_SUBSCRIPT_MAP) + "]+")
_UNICODE_SUP_RUN_RE = re.compile("[" + "".join(re.escape(k) for k in _UNICODE_SUPERSCRIPT_MAP) + "]+")


def convert_unicode_scripts_to_origin(text: str) -> str:
    """
    Convert Unicode subscript/superscript runs (e.g. `Al₂O₃`, `g⁻¹`, `cm⁻²`, `Li⁺`)
    into Origin native rich text (`Al\\-(2)O\\-(3)`, `g\\+(-1)`, `cm\\+(-2)`, `Li\\+(+)`).
    Uses standard ASCII `-` inside `\\+(...)` so ArialMT/Times New Roman never emit missing-glyph
    boxes (`□`) in raster PNG/TIFF or embedded-font vector PDF exports.
    Intentionally excludes Unicode parentheses (`₍₎⁽⁾`) from raw `(`/`)` substitution so Origin
    `\\-(...)` / `\\+(...)` command delimiters can never become unbalanced.
    """
    s = str(text or "")
    if not s:
        return ""
    if not (_UNICODE_SUB_RUN_RE.search(s) or _UNICODE_SUP_RUN_RE.search(s)):
        return s

    out: List[str] = []
    i = 0
    n = len(s)
    sub_depth = 0
    sup_depth = 0
    script_stack: List[str] = []
    while i < n:
        if s[i : i + 3] == r"\-(":
            out.append(r"\-(")
            script_stack.append("sub")
            sub_depth += 1
            i += 3
            continue
        if s[i : i + 3] == r"\+(":
            out.append(r"\+(")
            script_stack.append("sup")
            sup_depth += 1
            i += 3
            continue
        ch = s[i]
        if ch == "(" and script_stack:
            script_stack.append("paren")
            out.append(ch)
            i += 1
            continue
        if ch == ")" and script_stack:
            top = script_stack.pop()
            if top == "sub":
                sub_depth -= 1
            elif top == "sup":
                sup_depth -= 1
            out.append(ch)
            i += 1
            continue
        if ch in _UNICODE_SUBSCRIPT_MAP:
            j = i
            buf: List[str] = []
            while j < n and s[j] in _UNICODE_SUBSCRIPT_MAP:
                buf.append(_UNICODE_SUBSCRIPT_MAP[s[j]])
                j += 1
            mapped = "".join(buf)
            out.append(mapped if sub_depth > 0 else f"\\-({mapped})")
            i = j
            continue
        if ch in _UNICODE_SUPERSCRIPT_MAP:
            j = i
            buf = []
            while j < n and s[j] in _UNICODE_SUPERSCRIPT_MAP:
                buf.append(_UNICODE_SUPERSCRIPT_MAP[s[j]])
                j += 1
            mapped = "".join(buf)
            out.append(mapped if sup_depth > 0 else f"\\+({mapped})")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def format_origin_axis_title(label: str, bold: bool = True) -> str:
    r"""
    Convert plain/LaTeX scientific axis titles into Origin native GraphObject rich text.
    Special conversions (in order):
      - '2theta' / '2\theta' -> '2\g(q)'  (number-prefixed: bypasses word-boundary)
      - '(\mu m)' / Unicode mu -> '(\g(m)m)'
      - Z' / -Z'' -> italic \i(Z') / -\i(Z'')
      - g-factor -> \i(g)-factor
      - I_D/I_G, A_D/A_G -> \i(I)\-(D) / \i(I)\-(G)
      - Stoichiometric italic variable subscripts (`CFx`, `MO_x`)
      - Unicode sub/superscripts (`Al₂O₃`, `g⁻¹`) -> Origin native `\-(...)` / `\+(...)`
    """
    s = str(label or "").strip()
    if not s:
        return ""
    s = s.replace("$", "").replace("\\ ", " ")

    # Unwrap LaTeX font macros from inside out
    for _ in range(4):
        updated = re.sub(r"\\(?:mathrm|text|mathbf|mathit|mathsf)\{([^{}]*)\}", r"\1", s)
        if updated == s:
            break
        s = updated
    s = re.sub(r"\\(?:mathrm|text|mathbf|mathit|mathsf)\b", "", s)
    s = re.sub(r"\\(log|ln|sin|cos|tan|exp)\b", r"\1", s)

    # 2theta / 2\theta -> 2\g(q)   (number-prefix safe: use group ref in lambda)
    def _sub_2theta_plain(m):
        return m.group(1) + r"\g(q)"
    s = re.sub(r"(\b2)\s*theta\b", _sub_2theta_plain, s, flags=re.IGNORECASE)
    def _sub_2theta_latex(m):
        return m.group(1) + r"\g(q)"
    s = re.sub(r"(\b2)\s*\\theta\b", _sub_2theta_latex, s)

    # (\mu m) / Unicode mu -> (\g(m)m)
    s = re.sub(r"\(\\mu\s*m\)", r"(\\g(m)m)", s)
    s = re.sub(r"\([\xb5\u03bc]m\)", r"(\\g(m)m)", s)

    # Impedance italic: -Z'' then Z' (order matters)
    s = re.sub(r"(?<![A-Za-z\\])-Z''", r"-\\i(Z'')", s)
    s = re.sub(r"(?<![A-Za-z\\])Z'(?!')", r"\\i(Z')", s)

    # g-factor
    s = re.sub(r"\bg-factor\b", r"\\i(g)-factor", s)

    # I_D / I_G, A_D / A_G -> italic stem + subscript
    def _sub_I_dg(m):
        return r"\i(I)" + r"\-(" + m.group(1) + ")"
    s = re.sub(r"\bI_([DG])\b", _sub_I_dg, s)
    def _sub_A_dg(m):
        return r"\i(A)" + r"\-(" + m.group(1) + ")"
    s = re.sub(r"\bA_([DG])\b", _sub_A_dg, s)

    # Greek tokens (from module-level lookup tables)
    for latex_tok, orig_sym in _GREEK_LATEX_TO_ORIGIN:
        s = re.sub(rf"{re.escape(latex_tok)}(?![A-Za-z])", lambda _, rep=orig_sym: rep, s)
    for uni_ch, orig_sym in _GREEK_UNICODE_TO_ORIGIN:
        s = s.replace(uni_ch, orig_sym)
    s = re.sub(r"\bDelta\s+(?=[A-Za-z])", lambda _: r"\g(D)", s)
    s = re.sub(r"\b(tau)\b", lambda _: r"\g(t)", s)
    s = re.sub(r"\b(gamma)\b", lambda _: r"\g(g)", s)
    # theta only when NOT preceded by a digit (preserve "2\g(q)" already substituted above)
    s = re.sub(r"(?<!\d)\b(theta)\b", lambda _: r"\g(q)", s)

    # Normalize multi-part subscript tokens
    s = s.replace("pulse_end", "pulse,end")

    # Stoichiometric italic variable subscripts (e.g. CFx -> CF\-(\i(x)), MO_x -> MO\-(\i(x)), Li_x -> Li\-(\i(x)))
    s = re.sub(r"\bCFx\b", r"CF\\-(\\i(x))", s)
    s = re.sub(r"\b(CF|MO|Li|Na|K|Fe|Co|Ni|Mn|O)_([xyn])\b", r"\1\\-(\\i(\2))", s)

    # Unicode subscripts/superscripts (run AFTER CFx/MO_x rules so mixed `CFx / Al₂O₃` preserves italic subscript)
    s = convert_unicode_scripts_to_origin(s)

    # Superscripts
    s = re.sub(r"\^\{([^{}]+)\}", r"\\+(\1)", s)
    s = re.sub(r"\^([+-]?\d+[+-]?|[+-])", r"\\+(\1)", s)

    # Subscripts
    s = re.sub(r"_\{([^{}]+)\}", r"\\-(\1)", s)
    s = re.sub(r"\b([A-Za-z0-9]+)_([A-Za-z0-9,+-]+)\b", r"\1\\-(\2)", s)

    s = re.sub(r"\{\s*([^{}]*)\s*\}", r"\1", s)
    if bold and not s.startswith("\\b("):
        return f"\\b({s})"
    return s


_ORIGIN_SYMBOL_TO_UNICODE: Dict[str, str] = {
    "A": "Α", "B": "Β", "G": "Γ", "D": "Δ", "E": "Ε", "Z": "Ζ", "H": "Η", "Q": "Θ",
    "I": "Ι", "K": "Κ", "L": "Λ", "M": "Μ", "N": "Ν", "X": "Ξ", "O": "Ο", "P": "Π",
    "R": "Ρ", "S": "Σ", "T": "Τ", "U": "Υ", "F": "Φ", "C": "Χ", "Y": "Ψ", "W": "Ω",
    "a": "α", "b": "β", "g": "γ", "d": "δ", "e": "ε", "z": "ζ", "h": "η", "q": "θ",
    "i": "ι", "k": "κ", "l": "λ", "m": "μ", "n": "ν", "x": "ξ", "o": "ο", "p": "π",
    "r": "ρ", "s": "σ", "t": "τ", "u": "υ", "f": "φ", "c": "χ", "y": "ψ", "w": "ω",
}
_ASCII_TO_UNICODE_SUB: Dict[str, str] = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄",
    "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
    "+": "₊", "-": "₋", "=": "₌",
}
_ASCII_TO_UNICODE_SUP: Dict[str, str] = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
    "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
    "+": "⁺", "-": "⁻", "=": "⁼", "n": "ⁿ", "i": "ⁱ",
}
_ORIGIN_FMT_CMD_RE = re.compile(
    r"^\\(?:([biusg+-])|l|p\d+|c\d+|f:[^()]+)\("
)


def _find_matching_paren(s: str, open_idx: int) -> int:
    """Return index of matching `)` for `s[open_idx] == '('`, or `-1` if unbalanced."""
    depth = 0
    for idx in range(open_idx, len(s)):
        ch = s[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def strip_origin_rich_text(text: str) -> str:
    """
    Convert Origin native GraphObject rich-text escape sequences (`\\g(D)` -> `Δ`,
    `\\i(...)`, `\\b(...)`, `\\-(...)`, `\\+(...)`, `\\l(1)`) into clean readable
    Unicode/plain text suitable for Matplotlib offline previews and plain-text reports.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw or "\\" not in raw:
        return raw

    def _convert_segment(seg: str) -> str:
        out: List[str] = []
        i = 0
        n = len(seg)
        while i < n:
            if seg[i] == "\\":
                m_legend = re.match(r"^\\l\(\d+(?:\.\d+)?\)[ \t]*", seg[i:])
                if m_legend:
                    i += m_legend.end()
                    continue
                m_ascii = re.match(r"^\\\((\d{2,3})\)", seg[i:])
                if m_ascii:
                    ch_code = int(m_ascii.group(1))
                    if 32 <= ch_code <= 126:
                        out.append(chr(ch_code))
                        i += m_ascii.end()
                        continue
                m_cmd = _ORIGIN_FMT_CMD_RE.match(seg[i:])
                if m_cmd:
                    open_pos = i + m_cmd.end() - 1
                    close_pos = _find_matching_paren(seg, open_pos)
                    if close_pos != -1:
                        inner = _convert_segment(seg[open_pos + 1 : close_pos])
                        tag = m_cmd.group(1)
                        if tag == "g":
                            out.append("".join(_ORIGIN_SYMBOL_TO_UNICODE.get(ch, ch) for ch in inner))
                        elif tag == "-":
                            if inner and all(ch in _ASCII_TO_UNICODE_SUB for ch in inner):
                                out.append("".join(_ASCII_TO_UNICODE_SUB[ch] for ch in inner))
                            elif inner:
                                out.append(f"_{inner}")
                        elif tag == "+":
                            if inner and all(ch in _ASCII_TO_UNICODE_SUP for ch in inner):
                                out.append("".join(_ASCII_TO_UNICODE_SUP[ch] for ch in inner))
                            elif inner:
                                out.append(f"^{inner}")
                        else:
                            out.append(inner)
                        i = close_pos + 1
                        continue
            out.append(seg[i])
            i += 1
        return "".join(out)

    return _convert_segment(raw)


def resolve_theme_file_source(
    preset_raw: str | Path,
    base_dir: Optional[str | Path] = None,
) -> Tuple[Path, bool]:
    """Canonical theme-file locator shared by `load_theme` and portable repro rewriting.

    Precedence: bare built-in alias > absolute file > `base_dir`-relative file > bundled preset
    (`presets/<name>` or `presets/<name>.json`) > CWD-relative file.
    Returns `(target_file, is_builtin)`; `is_builtin` means the spec stays a portable preset name.
    """
    raw_spec = str(preset_raw).strip()
    if raw_spec in BUILTIN_STYLE_ALIASES:
        return PRESET_DIR / f"{BUILTIN_STYLE_ALIASES[raw_spec]}.json", True
    cand = Path(raw_spec)
    if cand.is_absolute() and cand.exists():
        return cand, False
    if base_dir is not None and (Path(base_dir) / cand).exists():
        return (Path(base_dir) / cand).resolve(), False
    if (PRESET_DIR / raw_spec).exists():
        return PRESET_DIR / raw_spec, True
    if (PRESET_DIR / f"{raw_spec}.json").exists():
        return PRESET_DIR / f"{raw_spec}.json", True
    if cand.exists():
        return cand.resolve(), False
    raise FileNotFoundError(f"Style preset not found: {preset_raw}")


def load_theme(
    preset_name_or_path: Optional[str | Path | Dict[str, Any]] = None,
    *,
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Load an OriginPro visual theme preset dictionary.
    Defaults to `style_publication_minimal.json` while retaining full compatibility
    with `style_academic_acs_nature.json`, explicit `.json` file paths, and inline theme dicts.
    """
    default_file = PRESET_DIR / f"{DEFAULT_STYLE_PRESET}.json"
    if not default_file.exists():
        raise FileNotFoundError(f"Default theme preset missing: {default_file}")
    base_theme: Dict[str, Any] = json.loads(default_file.read_text(encoding="utf-8"))

    if preset_name_or_path is None or (not isinstance(preset_name_or_path, dict) and str(preset_name_or_path).strip() == ""):
        return copy.deepcopy(base_theme)

    if isinstance(preset_name_or_path, dict):
        loaded = copy.deepcopy(preset_name_or_path)
        is_builtin = False
        stem_hint = str(loaded.get("preset_id") or "custom_inline")
    else:
        target, is_builtin = resolve_theme_file_source(preset_name_or_path, base_dir)
        loaded = json.loads(target.read_text(encoding="utf-8"))
        stem_hint = target.stem
        if stem_hint == DEFAULT_STYLE_PRESET and is_builtin:
            return copy.deepcopy(loaded)

    # Preserve all explicit settings while deep-merging structural sub-dicts (`origin_native`, `semantic_palette`, etc.)
    merged = copy.deepcopy(base_theme)
    if "minimal_axes" not in loaded:
        merged["minimal_axes"] = False
    merged["preset_id"] = str(loaded.get("preset_id") or stem_hint)
    for k, v in copy.deepcopy(loaded).items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    if (not is_builtin or stem_hint in DISCIPLINE_STYLES) and loaded.get("series_palette") and isinstance(loaded["series_palette"], list):
        merged["_preset_palette"] = [normalize_hex(str(c)) for c in loaded["series_palette"]]
    return merged


# Alias for drop-in compatibility with existing pipeline callers
load_style = load_theme


def _validate_style_overrides_dict(style_overrides: Any) -> None:
    """Validate structure and values of `style_overrides` when `validate_overrides=True`."""
    if style_overrides is None:
        return
    if not isinstance(style_overrides, dict):
        raise ValueError(
            f"ERR_CONFIG_VALIDATION: 'style_overrides' must be a dict, got {type(style_overrides).__name__}."
        )
    if not style_overrides:
        return
    for sub_k in ("typography", "axes", "colors", "plots", "legend", "canvas"):
        if sub_k in style_overrides and style_overrides[sub_k] is not None and not isinstance(style_overrides[sub_k], dict):
            raise ValueError(
                f"ERR_CONFIG_VALIDATION: 'style_overrides.{sub_k}' must be a dict, got {type(style_overrides[sub_k]).__name__}."
            )
    axes_ov = style_overrides.get("axes") if isinstance(style_overrides.get("axes"), dict) else {}
    for raw_fv in (axes_ov.get("frame"), axes_ov.get("axis_frame"), style_overrides.get("axis_frame")):
        if raw_fv is not None:
            fv = str(raw_fv).strip().lower()
            if fv not in ("box", "closed", "full", "open_l", "l_frame", "open", "l"):
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: Unsupported axis frame {raw_fv!r}; expected 'box' or 'open_l'."
                )
    for raw_td in (axes_ov.get("tick_direction"), axes_ov.get("ticks"), style_overrides.get("tick_direction")):
        if raw_td is not None and str(raw_td).strip():
            normalize_tick_direction(raw_td)
    leg_ov = style_overrides.get("legend") if isinstance(style_overrides.get("legend"), dict) else {}
    for raw_ll in (leg_ov.get("layout"), style_overrides.get("legend_layout")):
        if raw_ll is not None and str(raw_ll).strip():
            ll_tok = str(raw_ll).strip().lower()
            if ll_tok not in VALID_LEGEND_LAYOUTS:
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: Unsupported legend_layout {raw_ll!r}; expected one of {VALID_LEGEND_LAYOUTS}."
                )
    # Validate `canvas_in` / `plot_box_in` shape explicitly before flat extraction
    for _c_src in (style_overrides, style_overrides.get("canvas") if isinstance(style_overrides.get("canvas"), dict) else {}):
        if not isinstance(_c_src, dict):
            continue
        if "canvas_in" in _c_src and _c_src["canvas_in"] is not None:
            _ci = _c_src["canvas_in"]
            if not isinstance(_ci, (list, tuple)) or len(_ci) != 2:
                raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.canvas_in must be a 2-element [w, h] list, got {_ci!r}.")
        if "plot_box_in" in _c_src and _c_src["plot_box_in"] is not None:
            _pb = _c_src["plot_box_in"]
            if not isinstance(_pb, (list, tuple)) or len(_pb) != 4:
                raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.plot_box_in must be a 4-element [l, t, w, h] list, got {_pb!r}.")

    flat = _extract_flat_style_overrides(style_overrides)
    if "color_scheme" in flat and flat["color_scheme"] not in VALID_COLOR_SCHEMES:
        raise ValueError(
            f"ERR_CONFIG_VALIDATION: Unsupported color_scheme {flat['color_scheme']!r}; expected one of {VALID_COLOR_SCHEMES}."
        )
    if "ink_color" in flat:
        normalize_hex(flat["ink_color"])
    if "series_palette" in flat:
        for c_tok in flat["series_palette"]:
            normalize_hex(c_tok)
    for num_k in (
        "axis_title_pt",
        "tick_label_pt",
        "legend_pt",
        "callout_pt",
        "inset_tick_pt",
        "inset_title_pt",
        "box_lw_pt",
        "inset_box_lw_pt",
        "curve_lw_pt",
        "sub_lw_pt",
        "marker_size_pt",
        "inset_marker_size_pt",
        "page_rect_w_in",
        "page_rect_h_in",
        "box_rect_w_in",
        "box_rect_h_in",
        "page_sq_w_in",
        "page_sq_h_in",
        "box_sq_side_in",
    ):
        if num_k in flat:
            val = float(flat[num_k])
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.{num_k} must be finite and > 0, got {val!r}.")
    for nonneg_k in ("bar_border_lw_pt", "box_rect_left_in", "box_rect_top_in", "box_sq_left_in", "box_sq_top_in"):
        if nonneg_k in flat:
            val = float(flat[nonneg_k])
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.{nonneg_k} must be finite and >= 0, got {val!r}.")
    if "pastel_fill_weight" in flat:
        pfw = float(flat["pastel_fill_weight"])
        if not math.isfinite(pfw) or pfw < 0.0 or pfw > 1.0:
            raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.pastel_fill_weight must be in [0, 1], got {pfw!r}.")
    if "legend_ncols" in flat and flat["legend_ncols"] is not None:
        nc_v = int(flat["legend_ncols"])
        if nc_v < 1 or nc_v > 12:
            raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.legend_ncols must be in [1, 12], got {nc_v}.")
    if "legend_linespace" in flat and flat["legend_linespace"] is not None:
        ls_v = int(flat["legend_linespace"])
        if ls_v < 80 or ls_v > 300:
            raise ValueError(f"ERR_CONFIG_VALIDATION: style_overrides.legend_linespace must be in [80, 300], got {ls_v}.")


def resolve_style_bundle(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cli_journal_spec: Optional[str] = None,
    cli_paper_style: Optional[Dict[str, Any] | str | Path] = None,
    base_dir: Optional[str | Path] = None,
    validate_overrides: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]]]:
    """
    Single-pass canonical L0-L4 style & export resolver:
        `default (L0) < preset (L1) < paper_style (L2) < journal_spec (L3) < style_overrides (L4)`
    Returns `(theme, runtime_spec, export_spec, paper_style_norm)`.
    """
    c = cfg if isinstance(cfg, dict) else {}
    eff_base_dir = base_dir if base_dir is not None else c.get("_config_dir")

    raw_ps: Any = (
        cli_paper_style
        if (cli_paper_style is not None and (isinstance(cli_paper_style, dict) or str(cli_paper_style).strip() != ""))
        else c.get("paper_style")
    )
    paper_style_norm: Optional[Dict[str, Any]] = None
    if raw_ps is not None and not (isinstance(raw_ps, dict) and not raw_ps) and not (isinstance(raw_ps, str) and not raw_ps.strip()):
        paper_style_norm = load_paper_style(raw_ps, base_dir=eff_base_dir)

    raw_sp = c.get("style_preset")
    if isinstance(raw_sp, dict) and raw_sp:
        style_name: Optional[str | Dict[str, Any]] = raw_sp
        style_base_dir: Optional[str | Path] = eff_base_dir
    elif raw_sp is not None and not isinstance(raw_sp, dict) and str(raw_sp).strip():
        style_name = str(raw_sp).strip()
        style_base_dir = eff_base_dir
    elif paper_style_norm and paper_style_norm.get("base_theme"):
        bt_ps = paper_style_norm["base_theme"]
        style_name = bt_ps if isinstance(bt_ps, dict) else str(bt_ps)
        style_base_dir = paper_style_norm.get("_source_dir") or eff_base_dir
    else:
        style_name = DEFAULT_STYLE_PRESET
        style_base_dir = eff_base_dir

    theme = load_theme(style_name, base_dir=style_base_dir)
    preset_palette = theme.get("series_palette") or resolve_series_colors(6)
    if paper_style_norm is not None:
        theme = apply_paper_style_to_theme(theme, paper_style_norm)

    _has_cli_js = cli_journal_spec is not None and (
        not isinstance(cli_journal_spec, str)
        or bool(re.search(r"[\x00-\x1f\x7f-\x9f]", cli_journal_spec))
        or bool(cli_journal_spec.strip())
    )
    raw_js = (
        cli_journal_spec
        if _has_cli_js
        else (c.get("journal_spec") if c.get("journal_spec") not in (None, "") else (paper_style_norm.get("journal_spec") if paper_style_norm else None))
    )
    _has_eff_js = raw_js is not None and (
        not isinstance(raw_js, str)
        or bool(re.search(r"[\x00-\x1f\x7f-\x9f]", raw_js))
        or bool(raw_js.strip())
    )
    eff_js: Optional[str] = raw_js if _has_eff_js else None
    if eff_js is not None:
        theme = apply_journal_spec(theme, eff_js)
        eff_js = str(theme.get("journal_spec") or eff_js)

    style_ov = c.get("style_overrides")
    if validate_overrides:
        _validate_style_overrides_dict(style_ov)
    if isinstance(style_ov, dict) and style_ov:
        theme = apply_style_overrides_to_theme(theme, style_ov)

    runtime_spec = resolve_runtime_spec(
        theme,
        paper_style=paper_style_norm,
        style_overrides=(style_ov if isinstance(style_ov, dict) else None),
        journal_spec=eff_js,
    )
    export_spec = resolve_export_spec(c, journal_spec=eff_js)
    if export_spec.get("trim_pad_px") is not None:
        eff_bundle_w_mm = export_spec.get("target_width_mm") or c.get("width_mm") or theme.get("width_mm")
        if eff_bundle_w_mm is not None and not isinstance(eff_bundle_w_mm, bool) and float(eff_bundle_w_mm) > 0.0:
            eff_bundle_px = int(round((float(eff_bundle_w_mm) / 25.4) * float(export_spec["dpi"])))
            if eff_bundle_px <= 2 * int(export_spec["trim_pad_px"]):
                raise ValueError(
                    f"ERR_EXPORT_TRIM_PAD_TOO_LARGE: trim_pad_px={export_spec['trim_pad_px']} requires total width > "
                    f"{2 * int(export_spec['trim_pad_px'])} px (2 * trim_pad_px), got {eff_bundle_px} px "
                    f"({float(eff_bundle_w_mm):.3g} mm @ {export_spec['dpi']} DPI)."
                )
    theme["_qa_palette"] = [c for c in preset_palette if visual_color_metrics(c)[0] >= 1.8]
    return theme, runtime_spec, export_spec, paper_style_norm


# OriginLab expGraph `tr.Margin` enum: 0=Border (auto outer margin), 1=Tight, 2=Page (exact page size), 3=Tight in Page
_EXPORT_CROP_TO_MARGIN: Dict[str, int] = {
    "border": 0,
    "tight": 1,
    "page": 2,
    "tight_in_page": 3,
}
_EXPORT_MARGIN_TO_CROP: Dict[int, str] = {v: k for k, v in _EXPORT_CROP_TO_MARGIN.items()}


def resolve_export_spec(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    journal_spec: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Resolve independent publication export contract (`formats`, `dpi`, `compression`,
    `crop`/`margin_mode`, `target_width_mm`, `build_opju`, `make_qa_preview`) while maintaining
    100% backward compatibility with legacy top-level keys (`export_pdf`, `export_png`,
    `build_opju`, `tif_dpi`, `margin_mode`).
    """
    c = dict(cfg) if isinstance(cfg, dict) else {}
    if isinstance(c.get("export"), dict) and isinstance(c.get("export_spec"), dict):
        raise ValueError("Specify either 'export' or 'export_spec', not both.")
    nested = c.get("export") if isinstance(c.get("export"), dict) else (
        c.get("export_spec") if isinstance(c.get("export_spec"), dict) else {}
    )
    # Also support passing an already-normalized export_spec dict cleanly
    if not nested and any(k in c for k in ("formats", "dpi", "crop", "compression")):
        nested = c

    raw_fmts = nested.get("formats")
    if isinstance(raw_fmts, str):
        raw_fmts = [raw_fmts]
    formats: List[str] = []
    explicit_opju_in_fmts = False
    if isinstance(raw_fmts, (list, tuple)):
        for f in raw_fmts:
            tok = str(f or "").strip().lower()
            if tok == "tiff":
                tok = "tif"
            if tok in ("opju", "opj"):
                explicit_opju_in_fmts = True
            elif tok in ("tif", "png", "pdf") and tok not in formats:
                formats.append(tok)
    if not formats and not explicit_opju_in_fmts:
        formats = ["tif"]

    leg_pdf = c.get("export_pdf")
    leg_png = c.get("export_png")
    if bool(leg_pdf) and "pdf" not in formats:
        formats.append("pdf")
    if bool(leg_png) and "png" not in formats:
        formats.append("png")

    export_tif = "tif" in formats
    export_png = ("png" in formats) or bool(nested.get("export_png", False)) or bool(leg_png)
    export_pdf = ("pdf" in formats) or bool(nested.get("export_pdf", False)) or bool(leg_pdf)
    if export_png and "png" not in formats:
        formats.append("png")
    if export_pdf and "pdf" not in formats:
        formats.append("pdf")

    explicit_dpi = nested.get("dpi") is not None or c.get("tif_dpi") is not None
    raw_dpi = nested.get("dpi", c.get("tif_dpi"))
    js_entry_for_dpi: Optional[Dict[str, Any]] = None
    if journal_spec is not None and journal_spec != "":
        if not isinstance(journal_spec, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", journal_spec):
            raise ValueError(f"Unsupported journal_spec {journal_spec!r}: control characters are not allowed")
        if journal_spec.strip():
            js_key_dpi, js_entry_for_dpi = resolve_journal_spec_entry(journal_spec)
            if js_key_dpi is None:
                raise ValueError(
                    f"Unsupported journal_spec {journal_spec!r}; expected one of {VALID_JOURNAL_SPECS}, "
                    "a SciFigureAtlas journal name/abbr (e.g. 'jacs_single', 'am_double', 'science_2col'), "
                    "or a publisher family default (e.g. 'publisher:elsevier_double', 'publisher:wiley_double')"
                )
    js_hard_min_dpi = 300
    js_rec_dpi: Optional[int] = None
    js_is_scifigure = isinstance(js_entry_for_dpi, dict) and js_entry_for_dpi.get("source_catalog") == "scifigure_catalog"
    js_dpi_is_recommended = bool(js_entry_for_dpi.get("dpi_is_recommended", False)) if js_is_scifigure else False
    if js_is_scifigure:
        raw_js_dpi = js_entry_for_dpi.get("dpi_halftone")
        if raw_js_dpi is not None:
            if js_dpi_is_recommended:
                js_rec_dpi = max(300, int(raw_js_dpi))
            else:
                js_hard_min_dpi = max(300, int(raw_js_dpi))
    if explicit_dpi and raw_dpi is not None:
        dpi = max(72, int(raw_dpi))
    else:
        dpi = js_hard_min_dpi
    compression = str(nested.get("compression", c.get("compression", "lzw")) or "lzw").strip().lower()

    raw_crop = nested.get("crop")
    raw_margin = nested.get("margin_mode", c.get("margin_mode"))
    if raw_crop is not None:
        crop_key = str(raw_crop).strip().lower().replace("-", "_")
        if crop_key not in _EXPORT_CROP_TO_MARGIN:
            raise ValueError(
                f"Unsupported export crop mode {raw_crop!r}; expected one of {tuple(_EXPORT_CROP_TO_MARGIN.keys())}."
            )
        margin_mode = _EXPORT_CROP_TO_MARGIN[crop_key]
    elif raw_margin is not None:
        margin_mode = int(raw_margin)
        crop_key = _EXPORT_MARGIN_TO_CROP.get(margin_mode, "tight_in_page")
    else:
        margin_mode = 3
        crop_key = "tight_in_page"

    raw_build = nested.get("build_opju", c.get("build_opju", True))
    build_opju = True if raw_build is None else bool(raw_build)
    raw_qa = nested.get("make_qa_preview", c.get("make_qa_preview", True))
    make_qa_preview = True if raw_qa is None else bool(raw_qa)
    raw_lb = nested.get("layout_backend", c.get("layout_backend", "auto"))
    layout_backend = str(raw_lb or "auto").strip().lower()
    if layout_backend not in ("auto", "emf_free_direct", "native_expgraph"):
        raise ValueError(
            f"Unsupported export.layout_backend {raw_lb!r}; expected 'auto', 'emf_free_direct', or 'native_expgraph'."
        )
    raw_cd = nested.get("clean_delivery", c.get("clean_delivery", False))
    clean_delivery = bool(raw_cd) if raw_cd is not None else False

    raw_trim_pad = nested.get("trim_pad_px", c.get("trim_pad_px"))
    trim_pad_px: Optional[int] = None
    if raw_trim_pad is not None:
        if isinstance(raw_trim_pad, bool) or not isinstance(raw_trim_pad, int):
            raise ValueError(f"export.trim_pad_px must be a non-negative integer (0..512), got {raw_trim_pad!r}.")
        if raw_trim_pad < 0 or raw_trim_pad > 512:
            raise ValueError(f"export.trim_pad_px must be between 0 and 512 pixels, got {raw_trim_pad}.")
        if crop_key == "page":
            raise ValueError(
                "Conflicting export options: export.trim_pad_px cannot be combined with export.crop='page' "
                "(fixed outer page width); use crop='tight_in_page' or 'tight' when trimming outer pixel margins."
            )
        trim_pad_px = int(raw_trim_pad)

    is_normalized_passthrough = (
        not isinstance(c.get("export"), dict)
        and not isinstance(c.get("export_spec"), dict)
        and all(k in c for k in ("formats", "export_tif", "margin_mode", "advisories"))
    )

    tw_mm_raw = nested.get("target_width_mm", c.get("target_width_mm"))
    tw_in_raw = nested.get("target_width_in", c.get("target_width_in"))
    target_width_mm: Optional[float] = None
    target_width_in: float = 0.0

    tw_mm_pos: Optional[float] = None
    if tw_mm_raw is not None:
        if isinstance(tw_mm_raw, bool):
            raise ValueError("export.target_width_mm must be a positive finite number, not bool.")
        tw_val = float(tw_mm_raw)
        if not math.isfinite(tw_val) or tw_val < 0.0:
            raise ValueError(f"export.target_width_mm must be positive and finite, got {tw_mm_raw!r}.")
        if tw_val > 0.0:
            tw_mm_pos = tw_val

    tw_in_pos: Optional[float] = None
    if tw_in_raw is not None:
        if isinstance(tw_in_raw, bool):
            raise ValueError("export.target_width_in must be a positive finite number, not bool.")
        ti_val = float(tw_in_raw)
        if not math.isfinite(ti_val):
            raise ValueError(f"export.target_width_in must be positive and finite, got {tw_in_raw!r}.")
        if ti_val == 0.0 and is_normalized_passthrough and tw_mm_pos is None:
            tw_in_pos = None
        elif ti_val <= 0.0:
            raise ValueError(f"export.target_width_in must be strictly positive, got {tw_in_raw!r}.")
        else:
            tw_in_pos = ti_val

    if tw_mm_pos is not None and tw_in_pos is not None:
        if abs(tw_mm_pos - tw_in_pos * 25.4) > 0.01:
            raise ValueError(
                f"Conflicting export widths: target_width_mm={tw_mm_pos:g} mm vs "
                f"target_width_in={tw_in_pos:g} in ({tw_in_pos * 25.4:.3f} mm, tolerance 0.01 mm)."
            )
        target_width_mm = round(tw_mm_pos, 3)
        target_width_in = round(tw_mm_pos / 25.4, 4)
    elif tw_mm_pos is not None:
        target_width_mm = round(tw_mm_pos, 3)
        target_width_in = round(tw_mm_pos / 25.4, 4)
    elif tw_in_pos is not None:
        target_width_mm = round(tw_in_pos * 25.4, 3)
        target_width_in = round(tw_in_pos, 4)

    if trim_pad_px is not None:
        chk_w_in: Optional[float] = None
        if tw_mm_pos is not None:
            chk_w_in = float(tw_mm_pos) / 25.4
        elif tw_in_pos is not None:
            chk_w_in = float(tw_in_pos)
        else:
            so_dict = c.get("style_overrides") if isinstance(c.get("style_overrides"), dict) else {}
            so_page = so_dict.get("page") if isinstance(so_dict.get("page"), dict) else {}
            so_layout = so_dict.get("layout") if isinstance(so_dict.get("layout"), dict) else {}
            so_w_mm = so_dict.get("width_mm", so_page.get("width_mm", so_layout.get("width_mm")))
            raw_fb_mm = nested.get("width_mm", c.get("width_mm", so_w_mm))
            raw_fb_in = nested.get("width_in", c.get("width_in", so_dict.get("width_in", so_page.get("width_in"))))
            if raw_fb_mm is not None and not isinstance(raw_fb_mm, bool) and math.isfinite(float(raw_fb_mm)) and float(raw_fb_mm) > 0.0:
                chk_w_in = float(raw_fb_mm) / 25.4
            elif raw_fb_in is not None and not isinstance(raw_fb_in, bool) and math.isfinite(float(raw_fb_in)) and float(raw_fb_in) > 0.0:
                chk_w_in = float(raw_fb_in)
            elif journal_spec and str(journal_spec).strip():
                _, js_entry = resolve_journal_spec_entry(str(journal_spec))
                if isinstance(js_entry, dict) and js_entry.get("width_mm") is not None and float(js_entry["width_mm"]) > 0.0:
                    chk_w_in = float(js_entry["width_mm"]) / 25.4
        if chk_w_in is not None and chk_w_in > 0.0:
            eff_w_px_chk = int(round(chk_w_in * float(dpi)))
            if eff_w_px_chk <= 2 * int(trim_pad_px):
                raise ValueError(
                    f"ERR_EXPORT_TRIM_PAD_TOO_LARGE: trim_pad_px={trim_pad_px} requires total width > "
                    f"{2 * int(trim_pad_px)} px (2 * trim_pad_px), got {eff_w_px_chk} px "
                    f"({chk_w_in * 25.4:.3g} mm @ {dpi} DPI)."
                )

    advisories: List[str] = []
    if target_width_mm is not None and margin_mode in (1, 3):
        advisories.append(
            f"target_width_mm={target_width_mm:g}mm combined with tight crop (margin_mode={margin_mode}, '{crop_key}') "
            "crops outer whitespace; set crop='page' (margin_mode=2) when exact outer canvas width is required."
        )
    elif (
        journal_spec
        and str(journal_spec).strip() not in ("", "presentation_4_3")
        and not is_normalized_passthrough
        and raw_crop is None
        and raw_margin is None
        and margin_mode in (1, 3)
    ):
        advisories.append(
            f"journal_spec={journal_spec!r} with default tight crop ('{crop_key}', margin_mode={margin_mode}) "
            "trims outer margins; set export.crop='page' (margin_mode=2) when exact journal column width is required."
        )
    if journal_spec and target_width_mm is not None:
        advisories.append(
            f"Explicit export target_width_mm={target_width_mm:g}mm overrides journal_spec={journal_spec!r} export width."
        )
    if js_is_scifigure and bool(js_entry_for_dpi.get("is_publisher_fallback", False)):
        fb_note = str(
            js_entry_for_dpi.get("fallback_disclaimer")
            or f"journal_spec={journal_spec!r} uses a publisher-family default; verify final unlisted journal guidelines before submission."
        )
        advisories.append(fb_note)
    if js_is_scifigure and not js_dpi_is_recommended and dpi < js_hard_min_dpi:
        advisories.append(
            f"export.dpi={dpi} is below journal_spec={journal_spec!r} mandatory minimum ({js_hard_min_dpi} DPI)."
        )
    elif js_rec_dpi is not None and dpi < js_rec_dpi:
        advisories.append(
            f"export.dpi={dpi} is below journal_spec={journal_spec!r} recommended halftone resolution ({js_rec_dpi} DPI)."
        )

    return {
        "formats": formats,
        "dpi": dpi,
        "compression": compression,
        "crop": crop_key,
        "margin_mode": margin_mode,
        "trim_pad_px": trim_pad_px,
        "build_opju": build_opju,
        "make_qa_preview": make_qa_preview,
        "export_tif": export_tif,
        "export_png": export_png,
        "export_pdf": export_pdf,
        "target_width_mm": target_width_mm,
        "target_width_in": target_width_in,
        "layout_backend": layout_backend,
        "clean_delivery": clean_delivery,
        "advisories": advisories,
    }


# ---------------------------------------------------------------------------
# v9.2.2 Offline `.pal` / `.oth` Decoders & Multi-Source Style Profile Synthesis
# ---------------------------------------------------------------------------
def _decode_ocolor_uint32_theme(uval: int) -> Optional[str]:
    """Decode an unsigned 32-bit Origin `ocolor` integer (`1..24` indexed or `0x01BBGGRR` RGB)."""
    flag = (uval >> 24) & 0xFF
    if flag in (0xFF, 0xFE, 0xFD):
        return None
    if flag == 0 and 1 <= uval <= 24:
        return _ORIGIN_INDEXED_24_THEME[uval]
    if uval == 0:
        return "#000000"
    r = uval & 0xFF
    g = (uval >> 8) & 0xFF
    b = (uval >> 16) & 0xFF
    return f"#{r:02X}{g:02X}{b:02X}"


def _sample_distinct_palette_stops(colors_all: Sequence[str], max_stops: int = 8) -> List[str]:
    """Extract a clean discrete palette cycle or evenly sampled ramp stops from a raw palette list."""
    if not colors_all:
        return []
    dedup_adj: List[str] = []
    for c in colors_all:
        hx = normalize_hex(c)
        if not dedup_adj or dedup_adj[-1] != hx:
            dedup_adj.append(hx)
    # Detect periodic discrete cycling inside 256-slot RIFF palettes (e.g. [c1, c2, c3, c1, c2, c3, ...])
    n_raw = len(colors_all)
    if n_raw >= 16:
        raw_norm = [normalize_hex(c) for c in colors_all]
        for period in range(2, min(17, n_raw // 2 + 1)):
            prefix = raw_norm[:period]
            if len(set(prefix)) >= 2 and all(raw_norm[i] == prefix[i % period] for i in range(min(n_raw, period * 3))):
                return prefix[:max_stops]
    if len(dedup_adj) <= max_stops:
        return dedup_adj
    cap = max(2, int(max_stops))
    return [dedup_adj[round(i * (len(dedup_adj) - 1) / (cap - 1))] for i in range(cap)]


def read_origin_pal_file(
    path: str | Path,
    *,
    max_discrete_stops: int = 8,
) -> Dict[str, Any]:
    """
    Pure-Python offline parser for Origin `.pal` (Microsoft RIFF `PAL data` or `JASC-PAL` text)
    and `.opu` XML ColorList files. Requires ZERO Origin COM runtime.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Palette file not found: {p}")
    raw = p.read_bytes()
    if not raw:
        raise ValueError(f"ERR_PALETTE_PARSE_FAILED: Palette file is empty: {p}")

    colors_all: List[str] = []
    fmt = "unknown"

    if len(raw) >= 24 and raw[:4] == b"RIFF" and raw[8:16] == b"PAL data":
        fmt = "riff_pal"
        cnt = struct.unpack_from("<H", raw, 22)[0]
        max_avail = max(0, (len(raw) - 24) // 4)
        n_read = min(int(cnt), max_avail)
        for i in range(n_read):
            off = 24 + i * 4
            r, g, b = raw[off], raw[off + 1], raw[off + 2]
            colors_all.append(f"#{r:02X}{g:02X}{b:02X}")
    else:
        txt = raw.decode("utf-8-sig", errors="replace").strip()
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        if lines and lines[0].upper().startswith("JASC-PAL"):
            fmt = "jasc_pal"
            for ln in lines[3:]:
                parts = ln.split()
                if len(parts) >= 3:
                    try:
                        r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
                        colors_all.append(rgb_to_hex(r, g, b))
                    except ValueError:
                        continue
        elif "<OriginStorage" in txt or "<?xml" in txt:
            fmt = "xml_colorlist"
            oth_res = extract_oth_color_lists_offline(p)
            for cl in oth_res.get("color_lists", ()):
                if cl:
                    colors_all.extend(cl)
                    break
        else:
            # Plain hex list fallback (one `#RRGGBB` or `R G B` per line)
            for ln in lines:
                if ln.startswith(("#", ";", "//")) and not _HEX_RE.match(ln):
                    continue
                if _HEX_RE.match(ln):
                    colors_all.append(normalize_hex(ln))
                else:
                    parts = re.split(r"[\s,]+", ln)
                    if len(parts) >= 3:
                        try:
                            colors_all.append(rgb_to_hex(int(parts[0]), int(parts[1]), int(parts[2])))
                        except ValueError:
                            continue
            if colors_all:
                fmt = "text_rgb"

    if not colors_all:
        raise ValueError(f"ERR_PALETTE_PARSE_FAILED: Unrecognized or empty palette format in '{p}'.")

    sampled = _sample_distinct_palette_stops(colors_all, max_stops=max_discrete_stops)
    is_continuous = bool(len(colors_all) > 32 and len(set(colors_all)) > 16)
    return {
        "status": "ok",
        "kind": "origin_palette",
        "source_path": str(p.resolve()),
        "name": p.name,
        "stem": p.stem,
        "format": fmt,
        "color_count": len(colors_all),
        "unique_color_count": len(set(colors_all)),
        "is_continuous_ramp": is_continuous,
        "sampled_stops": sampled,
        "colors_preview": colors_all[:16],
    }


def extract_oth_color_lists_offline(path: str | Path) -> Dict[str, Any]:
    """
    Offline XML inspector for Origin `.oth` Graph Theme files (`<OriginStorage>`).
    Decodes embedded Base64 `ColorList` binary blobs (`BlobArrElementaryType="3"`, 32-bit `ocolor` array)
    and inline rich-text font hints without launching OriginPro.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Graph theme file not found: {p}")
    raw = p.read_bytes()
    if b"<OriginStorage" not in raw[:1024] and b"<?xml" not in raw[:1024]:
        raise ValueError(f"ERR_THEME_PARSE_FAILED: '{p}' is not a valid Origin XML Graph Theme (.oth).")

    txt = raw.decode("utf-8-sig", errors="replace")
    root = ET.fromstring(txt)
    color_lists: List[List[str]] = []
    font_hints: List[str] = []

    for elem in root.iter():
        dt_attr = ""
        for k, v in elem.attrib.items():
            if k.endswith("dt") or k == "dt":
                dt_attr = str(v).strip().lower()
                break
        blob_elem_type = str(elem.attrib.get("BlobArrElementaryType") or "").strip()
        body = (elem.text or "").strip()
        if not body:
            continue
        if "base64" in dt_attr and blob_elem_type == "3":
            try:
                b_dec = base64.b64decode(body)
                if len(b_dec) >= 4 and len(b_dec) % 4 == 0:
                    n_u = len(b_dec) // 4
                    u_vals = struct.unpack(f"<{n_u}I", b_dec)
                    cols = [c for c in (_decode_ocolor_uint32_theme(u) for u in u_vals) if c is not None]
                    if len(cols) >= 2 and len(cols) <= 256:
                        color_lists.append(cols)
            except Exception:
                pass
        elif "\\f:" in body:
            for m in re.finditer(r"\\f:([^(\r\n\\]+)\(", body):
                fn = m.group(1).strip()
                if fn and fn not in font_hints:
                    font_hints.append(fn)

    primary_palette = _sample_distinct_palette_stops(color_lists[0], max_stops=10) if color_lists else []
    return {
        "source_path": str(p.resolve()),
        "name": p.name,
        "stem": p.stem,
        "theme_version": root.attrib.get("OThemeVersion"),
        "color_lists_count": len(color_lists),
        "color_lists": color_lists,
        "primary_palette": primary_palette,
        "inline_font_hints": font_hints,
    }


def _sanitize_profile_id(raw: Optional[str], prefix: str = "style_custom") -> str:
    s = str(raw or "").strip()
    if not s:
        return prefix
    cleaned = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", s).strip("_")
    return cleaned or prefix


def synthesize_style_profile(
    inspected_sources: Sequence[Dict[str, Any]],
    *,
    preset_id: Optional[str] = None,
    paper_id: Optional[str] = None,
    style_filename: Optional[str] = None,
    journal_spec: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Synthesize a standalone `style_preset` JSON dictionary, a companion `paper_style` JSON
    dictionary, and an auditable `extraction_report` from 1..N inspected local Origin
    templates/themes/palettes/projects (`.otpu`, `.otp`, `.oth`, `.pal`, `.opju`).

    Multi-source composition rule:
      - First graph-bearing source (`.otpu` / `.otp` / `.oth` / `.opju`) establishes base
        typography, canvas geometry, axis frame, tick direction, stroke widths, and legend rules.
      - Any source with a multi-color `series_palette` (or later `.pal` / color-list `.oth`
        explicitly passed after the base template) supplies/overrides `series_palette`.
      - Any bar-plot-bearing source refines `bar_style` (`enable_vertical_gradient`, border width/color).
      - Any multi-peak filled curve source (e.g. XPS template) refines `deconv_colors`.
    """
    if not inspected_sources:
        raise ValueError("synthesize_style_profile requires at least one inspected source.")

    base_theme = load_theme(DEFAULT_STYLE_PRESET)
    first_stem = str(inspected_sources[0].get("stem") or Path(str(inspected_sources[0].get("source_path") or "custom")).stem)
    eff_preset_id = _sanitize_profile_id(preset_id or f"style_{first_stem}", prefix="style_custom")
    eff_paper_id = _sanitize_profile_id(paper_id or f"paper_{first_stem}", prefix="paper_custom")

    extracted_facts: Dict[str, Any] = {}
    inferred_mappings: List[str] = []
    unmapped_features: List[str] = []
    sources_meta: List[Dict[str, Any]] = []

    typo_locked = False
    axes_locked = False
    canvas_locked = False
    curve_locked = False
    legend_locked = False
    marker_size_explicit = False
    tick_label_explicit = False
    chosen_palette: Optional[List[str]] = None
    palette_source_name: Optional[str] = None
    bar_extracted: Optional[Dict[str, Any]] = None
    deconv_extracted: Optional[Dict[str, Any]] = None
    geom_extracted: Optional[Dict[str, Any]] = None
    stroke_ratios_extracted: Optional[Dict[str, Any]] = None
    leg_bg_mode_extracted: Optional[str] = None
    fidelity_summary_extracted: Optional[Any] = None

    for idx_s, src in enumerate(inspected_sources):
        s_kind = str(src.get("kind") or "")
        s_name = str(src.get("name") or Path(str(src.get("source_path") or f"source_{idx_s + 1}")).name)
        sources_meta.append(
            {
                "name": s_name,
                "kind": s_kind,
                "source_path": src.get("source_path"),
                "probe_mode": src.get("probe_mode", "offline"),
            }
        )

        # 1. Pure palette source (`.pal` / `.opu`)
        if s_kind == "origin_palette":
            stops = [normalize_hex(c) for c in (src.get("sampled_stops") or []) if c]
            if stops:
                chosen_palette = stops
                palette_source_name = s_name
                extracted_facts["palette_from_pal"] = {"source": s_name, "colors": stops}
            continue

        style_blk = src.get("extracted_style") if isinstance(src.get("extracted_style"), dict) else {}
        for uf in (src.get("unmapped_features") or ()):
            uf_s = str(uf).strip()
            if uf_s and uf_s not in unmapped_features:
                unmapped_features.append(uf_s)
        for im in (style_blk.get("inferred_notes") or ()):
            im_s = f"[{s_name}] {str(im).strip()}"
            if im_s not in inferred_mappings:
                inferred_mappings.append(im_s)

        if geom_extracted is None and isinstance(style_blk.get("geometry_metrics"), dict):
            geom_extracted = {"source": s_name, **style_blk["geometry_metrics"]}
        if stroke_ratios_extracted is None and isinstance(style_blk.get("stroke_ratios"), dict):
            stroke_ratios_extracted = {"source": s_name, **style_blk["stroke_ratios"]}
        if leg_bg_mode_extracted is None and style_blk.get("legend_background_mode"):
            leg_bg_mode_extracted = str(style_blk["legend_background_mode"]).strip()
        if fidelity_summary_extracted is None and style_blk.get("style_fidelity_summary") is not None:
            fidelity_summary_extracted = style_blk["style_fidelity_summary"]

        # 2. Typography
        if not typo_locked and style_blk.get("font_family"):
            fam = str(style_blk["font_family"]).strip()
            wt = str(style_blk.get("font_weight") or "regular").strip().lower()
            base_theme["font_family"] = fam
            base_theme["font_weight"] = "bold" if wt == "bold" else "regular"
            is_sans = any(t in fam.lower() for t in ("arial", "helvetica", "calibri", "sans", "yahei", "heiti"))
            base_theme["mathtext_fontset"] = "dejavusans" if is_sans else "stix"
            on_d = base_theme.setdefault("origin_native", {})
            if style_blk.get("axis_title_pt"):
                ax_pt = round(float(style_blk["axis_title_pt"]), 2)
                base_theme["axis_label_size"] = ax_pt
                on_d["axis_title_pt"] = ax_pt
                on_d["dual_y_axis_title_pt"] = ax_pt
            sr_blk = style_blk.get("stroke_ratios") if isinstance(style_blk.get("stroke_ratios"), dict) else {}
            if style_blk.get("tick_label_pt"):
                tk_pt = round(float(style_blk["tick_label_pt"]), 2)
                base_theme["tick_label_size"] = tk_pt
                on_d["tick_label_pt"] = tk_pt
                on_d["inset_tick_label_pt"] = round(max(6.0, tk_pt * 0.72), 2)
                on_d["inset_title_pt"] = round(max(6.5, tk_pt * 0.78), 2)
                tick_label_explicit = True
            elif style_blk.get("axis_title_pt") and sr_blk.get("tick_to_title_font_ratio"):
                tt_r = float(sr_blk["tick_to_title_font_ratio"])
                if 0.25 <= tt_r <= 2.0:
                    tk_pt = round(float(base_theme["axis_label_size"]) * tt_r, 2)
                    base_theme["tick_label_size"] = tk_pt
                    on_d["tick_label_pt"] = tk_pt
                    on_d["inset_tick_label_pt"] = round(max(6.0, tk_pt * 0.72), 2)
                    on_d["inset_title_pt"] = round(max(6.5, tk_pt * 0.78), 2)
            if style_blk.get("legend_pt"):
                lg_pt = round(float(style_blk["legend_pt"]), 2)
                base_theme["title_annot_size"] = lg_pt
                base_theme["callout_font_size"] = lg_pt
                base_theme["bar_value_label_size"] = lg_pt
                on_d["legend_pt"] = lg_pt
                on_d["value_label_pt"] = lg_pt
            extracted_facts["typography"] = {
                "source": s_name,
                "font_family": base_theme["font_family"],
                "font_weight": base_theme["font_weight"],
                "axis_title_pt": base_theme.get("axis_label_size"),
                "tick_label_pt": base_theme.get("tick_label_size"),
                "legend_pt": base_theme.get("title_annot_size"),
            }
            typo_locked = True

        # 3. Axes, Frame & Ticks
        if not axes_locked and style_blk.get("axis_frame"):
            af = "open_l" if str(style_blk["axis_frame"]).lower() == "open_l" else "box"
            td = normalize_tick_direction(style_blk.get("tick_direction"), default="in")
            mir = bool(style_blk.get("mirror_ticks", False)) if af == "box" else False
            min_lin = max(0, int(style_blk.get("minor_ticks_linear", 1)))
            box_lw = round(float(style_blk.get("box_lw_pt") or base_theme["figure_box_linewidth"]), 2)
            raw_ink = str(style_blk.get("ink_color") or "#111111").upper()
            ink = "#111111" if raw_ink in ("#000000", "#010101") else normalize_hex(raw_ink)

            base_theme["axis_frame"] = af
            base_theme["tick_direction"] = td
            base_theme["mirror_ticks"] = mir
            base_theme["tick_top"] = mir
            base_theme["tick_right"] = mir
            base_theme["minor_ticks_linear"] = min_lin
            base_theme["show_minor_ticks"] = bool(min_lin > 0)
            base_theme["minimal_axes"] = bool(min_lin <= 1 and not mir)
            base_theme["figure_box_linewidth"] = box_lw
            base_theme["tick_width"] = box_lw
            base_theme["major_tick_length"] = max(2.4, round(box_lw * 3.2, 2))
            base_theme["minor_tick_length"] = round(base_theme["major_tick_length"] * 0.55, 2) if min_lin > 0 else 0.0
            base_theme["inset_box_linewidth"] = round(max(0.5, box_lw * 0.67), 2)
            base_theme["ink_color"] = ink

            on_d = base_theme.setdefault("origin_native", {})
            on_d["box_linewidth_pt"] = box_lw
            on_d["inset_box_linewidth_pt"] = base_theme["inset_box_linewidth"]

            if isinstance(base_theme.get("axis_tick_matrix"), dict):
                for ak, apol in base_theme["axis_tick_matrix"].items():
                    if not isinstance(apol, dict):
                        continue
                    apol["box_linewidth_pt"] = base_theme["inset_box_linewidth"] if ak == "inset" else box_lw
                    if ak != "inset":
                        if apol.get("x_major") not in (None, "none"):
                            apol["x_major"] = td
                        if apol.get("y_major") not in (None, "none"):
                            apol["y_major"] = td
                        if apol.get("y2_major") not in (None, "none"):
                            apol["y2_major"] = td
                        if "top_ticks" in apol:
                            apol["top_ticks"] = mir
                        if "right_ticks" in apol:
                            apol["right_ticks"] = mir

            extracted_facts["axes"] = {
                "source": s_name,
                "axis_frame": af,
                "tick_direction": td,
                "mirror_ticks": mir,
                "minor_ticks_linear": min_lin,
                "box_lw_pt": box_lw,
                "ink_color": ink,
            }
            axes_locked = True

        # 4. Physical Canvas & Layer Geometry
        if not canvas_locked and isinstance(style_blk.get("canvas_in"), dict):
            cv = style_blk["canvas_in"]
            pw = float(cv.get("page_w_in") or 0.0)
            ph = float(cv.get("page_h_in") or 0.0)
            bl = float(cv.get("box_left_in") or 0.0)
            bt = float(cv.get("box_top_in") or 0.0)
            bw = float(cv.get("box_w_in") or 0.0)
            bh = float(cv.get("box_h_in") or 0.0)
            if pw > 1.0 and ph > 1.0 and bw > 0.5 and bh > 0.5:
                aspect = bw / max(bh, 1e-6)
                if 0.35 <= aspect <= 3.0 and pw <= 16.0:
                    on_d = base_theme.setdefault("origin_native", {})
                    on_d["page_rect_w_in"] = round(pw, 4)
                    on_d["page_rect_h_in"] = round(ph, 4)
                    on_d["box_rect_left_in"] = round(bl, 4)
                    on_d["box_rect_top_in"] = round(bt, 4)
                    on_d["box_rect_w_in"] = round(bw, 4)
                    on_d["box_rect_h_in"] = round(bh, 4)
                    sq_side = round(min(bw, bh), 4)
                    on_d["page_sq_w_in"] = round(pw, 4)
                    on_d["page_sq_h_in"] = round(ph, 4)
                    on_d["box_sq_left_in"] = round(bl + 0.5 * max(0.0, bw - sq_side), 4)
                    on_d["box_sq_top_in"] = round(bt, 4)
                    on_d["box_sq_side_in"] = sq_side
                    extracted_facts["canvas_in"] = {
                        "source": s_name,
                        "page_in": [round(pw, 3), round(ph, 3)],
                        "box_rect_in": [round(bl, 3), round(bt, 3), round(bw, 3), round(bh, 3)],
                    }
                    canvas_locked = True
                else:
                    inferred_mappings.append(
                        f"[{s_name}] Wide/non-standard canvas ({pw:.2f}x{ph:.2f} in, box aspect {aspect:.2f}) "
                        "not forced onto general single-panel preset; kept balanced 4:3 canvas."
                    )
        elif not canvas_locked:
            gm_cand = style_blk.get("geometry_metrics") if isinstance(style_blk.get("geometry_metrics"), dict) else {}
            mp_cand = gm_cand.get("margins_pct") if isinstance(gm_cand.get("margins_pct"), dict) else (
                style_blk.get("margins_pct") if isinstance(style_blk.get("margins_pct"), dict) else None
            )
            if isinstance(mp_cand, dict) and all(k_m in mp_cand and mp_cand[k_m] is not None for k_m in ("left", "right", "top", "bottom")):
                try:
                    ml = float(mp_cand["left"])
                    mr = float(mp_cand["right"])
                    mt = float(mp_cand["top"])
                    mb = float(mp_cand["bottom"])
                except Exception:
                    ml, mr, mt, mb = -1.0, -1.0, -1.0, -1.0
                w_pct_m = 100.0 - ml - mr
                h_pct_m = 100.0 - mt - mb
                if ml >= 0.0 and mr >= 0.0 and mt >= 0.0 and mb >= 0.0 and w_pct_m >= 20.0 and h_pct_m >= 20.0:
                    on_d = base_theme.setdefault("origin_native", {})
                    pw = float(on_d.get("page_rect_w_in") or 8.0)
                    ph = float(on_d.get("page_rect_h_in") or 6.0)
                    bl = pw * (ml / 100.0)
                    bt = ph * (mt / 100.0)
                    bw = pw * (w_pct_m / 100.0)
                    bh = ph * (h_pct_m / 100.0)
                    aspect = bw / max(bh, 1e-6)
                    if 0.35 <= aspect <= 3.0:
                        on_d["box_rect_left_in"] = round(bl, 4)
                        on_d["box_rect_top_in"] = round(bt, 4)
                        on_d["box_rect_w_in"] = round(bw, 4)
                        on_d["box_rect_h_in"] = round(bh, 4)
                        sq_side = round(min(bw, bh), 4)
                        on_d["box_sq_left_in"] = round(bl + 0.5 * max(0.0, bw - sq_side), 4)
                        on_d["box_sq_top_in"] = round(bt, 4)
                        on_d["box_sq_side_in"] = sq_side
                        on_d["margins_pct"] = {
                            "left": round(ml, 2),
                            "right": round(mr, 2),
                            "top": round(mt, 2),
                            "bottom": round(mb, 2),
                        }
                        extracted_facts["margins_pct"] = {"source": s_name, **on_d["margins_pct"]}
                        canvas_locked = True

        # 5. Curve / Symbol Stroke
        if not curve_locked and style_blk.get("curve_lw_pt"):
            clw = round(float(style_blk["curve_lw_pt"]), 2)
            slw = round(max(0.5, clw * 0.56), 2)
            base_theme["curve_linewidth"] = clw
            base_theme["guide_linewidth"] = slw
            base_theme["callout_leader_linewidth"] = slw
            on_d = base_theme.setdefault("origin_native", {})
            on_d["curve_w"] = int(round(clw * 500.0))
            on_d["fit_envelope_w"] = int(round(clw * 500.0))
            on_d["component_w"] = int(round(slw * 500.0))
            on_d["baseline_w"] = int(round(slw * 460.0))
            on_d["guide_w"] = int(round(slw * 500.0))
            if style_blk.get("marker_size_pt"):
                msz = round(float(style_blk["marker_size_pt"]), 2)
                on_d["marker_size_pt"] = msz
                on_d["inset_marker_size_pt"] = round(max(3.0, msz * 0.67), 2)
                marker_size_explicit = True
            extracted_facts["curves"] = {
                "source": s_name,
                "curve_lw_pt": clw,
                "marker_size_pt": on_d.get("marker_size_pt"),
            }
            curve_locked = True

        # 6. Legend Frame & Layout
        if not legend_locked and (
            "legend_box" in style_blk or "legend_layout" in style_blk or "legend_background_mode" in style_blk
        ):
            if "legend_box" in style_blk:
                lbox = bool(style_blk.get("legend_box", False))
            else:
                lbgm = str(style_blk.get("legend_background_mode") or "transparent").strip().lower()
                lbox = lbgm in ("framed_box", "opaque_box", "box", "framed")
            llay = str(style_blk.get("legend_layout") or "auto").strip().lower()
            if llay not in VALID_LEGEND_LAYOUTS:
                llay = "auto"
            base_theme["legend_box"] = lbox
            base_theme["legend_layout"] = llay
            if style_blk.get("legend_style"):
                base_theme["legend_style"] = str(style_blk["legend_style"])
            extracted_facts["legend"] = {
                "source": s_name,
                "legend_box": lbox,
                "legend_layout": llay,
                "legend_style": base_theme.get("legend_style"),
            }
            legend_locked = True

        # 7. Palette (later explicit color-rich sources override monochrome base sources)
        cand_pal = [normalize_hex(c) for c in (style_blk.get("series_palette") or []) if c]
        non_mono = [c for c in cand_pal if c not in ("#000000", "#010101", "#FFFFFF", "#515151")]
        if len(non_mono) >= 2:
            if chosen_palette is None or idx_s > 0:
                chosen_palette = cand_pal
                palette_source_name = s_name
        elif chosen_palette is None and len(cand_pal) >= 1 and idx_s == len(inspected_sources) - 1:
            # Keep default multi-series palette when only a single monochrome black/gray placeholder plot existed
            inferred_mappings.append(
                f"[{s_name}] Source plots had no multi-color cycle ({cand_pal}); retained distinguishable default series_palette (pass a .pal or multi-curve template to override)."
            )

        # 8. Bar & Deconvolution sub-profiles
        if isinstance(style_blk.get("bar_style"), dict) and bar_extracted is None:
            bar_extracted = {"source": s_name, **style_blk["bar_style"]}
        if isinstance(style_blk.get("deconv_colors"), dict) and deconv_extracted is None:
            deconv_extracted = {"source": s_name, **style_blk["deconv_colors"]}

    # Honor stroke_ratios when curve_lw_pt or marker_size_pt were not explicitly bound on plots
    if stroke_ratios_extracted is not None:
        on_sr = base_theme.setdefault("origin_native", {})
        if not curve_locked and stroke_ratios_extracted.get("line_to_box_ratio") is not None:
            try:
                l2b_val = float(stroke_ratios_extracted["line_to_box_ratio"])
            except Exception:
                l2b_val = 0.0
            if 0.25 <= l2b_val <= 8.0:
                clw = round(max(0.4, float(base_theme["figure_box_linewidth"]) * l2b_val), 2)
                slw = round(max(0.5, clw * 0.56), 2)
                base_theme["curve_linewidth"] = clw
                base_theme["guide_linewidth"] = slw
                base_theme["callout_leader_linewidth"] = slw
                on_sr["curve_w"] = int(round(clw * 500.0))
                on_sr["fit_envelope_w"] = int(round(clw * 500.0))
                on_sr["component_w"] = int(round(slw * 500.0))
                on_sr["baseline_w"] = int(round(slw * 460.0))
                on_sr["guide_w"] = int(round(slw * 500.0))
                curve_locked = True
        if not marker_size_explicit and stroke_ratios_extracted.get("symbol_to_line_ratio") is not None:
            try:
                s2l_val = float(stroke_ratios_extracted["symbol_to_line_ratio"])
            except Exception:
                s2l_val = 0.0
            if 0.4 <= s2l_val <= 12.0:
                msz = round(max(2.0, float(base_theme["curve_linewidth"]) * s2l_val), 2)
                on_sr["marker_size_pt"] = msz
                on_sr["inset_marker_size_pt"] = round(max(3.0, msz * 0.67), 2)
        if not tick_label_explicit and stroke_ratios_extracted.get("tick_to_title_font_ratio") is not None:
            try:
                tt_val = float(stroke_ratios_extracted["tick_to_title_font_ratio"])
            except Exception:
                tt_val = 0.0
            if 0.25 <= tt_val <= 2.0:
                tk_pt = round(float(base_theme["axis_label_size"]) * tt_val, 2)
                base_theme["tick_label_size"] = tk_pt
                on_sr["tick_label_pt"] = tk_pt
                on_sr["inset_tick_label_pt"] = round(max(6.0, tk_pt * 0.72), 2)
                on_sr["inset_title_pt"] = round(max(6.5, tk_pt * 0.78), 2)

    if chosen_palette:
        base_theme["series_palette"] = list(chosen_palette)
        extracted_facts["series_palette"] = {"source": palette_source_name, "colors": list(chosen_palette)}

    if bar_extracted is not None:
        gg = base_theme.setdefault("bar_style", {}).setdefault("grouped_gradient", {})
        if "enable_vertical_gradient" in bar_extracted:
            gg["enable_vertical_gradient"] = bool(bar_extracted["enable_vertical_gradient"])
        if bar_extracted.get("edge_color"):
            gg["edge_color"] = normalize_hex(str(bar_extracted["edge_color"]))
        if bar_extracted.get("edge_linewidth_pt") is not None:
            elw = round(float(bar_extracted["edge_linewidth_pt"]), 2)
            gg["edge_linewidth_pt"] = elw
            base_theme.setdefault("origin_native", {})["bar_border_linewidth_pt"] = elw
        if bar_extracted.get("pastel_fill_mix") is not None:
            base_theme.setdefault("origin_native", {})["pastel_fill_mix"] = round(float(bar_extracted["pastel_fill_mix"]), 2)
        gg["value_label_size_pt"] = float(base_theme.get("bar_value_label_size", 14.0))
        extracted_facts["bar_style"] = bar_extracted
    else:
        # Keep bar value label size synced with extracted typography
        gg = base_theme.setdefault("bar_style", {}).setdefault("grouped_gradient", {})
        cp = float(base_theme.get("callout_font_size", 14.0))
        gg["value_label_size_pt"] = cp
        gg["dense_value_label_size_pt"] = max(5.0, round(cp - 1.5, 2)) if cp <= 14.0 else max(6.0, round(cp * 0.75, 2))

    if deconv_extracted is not None:
        dc = base_theme.setdefault("deconv_colors", {})
        for k_dc in ("raw_scatter", "envelope_fit", "baseline", "components"):
            if deconv_extracted.get(k_dc):
                dc[k_dc] = deconv_extracted[k_dc]
        extracted_facts["deconv_colors"] = deconv_extracted

    base_theme["preset_id"] = eff_preset_id
    src_names_str = ", ".join(s["name"] for s in sources_meta)
    base_theme["description"] = f"Extracted from local Origin asset(s): {src_names_str}"

    eff_js: Optional[str] = None
    if journal_spec is not None and journal_spec != "":
        if not isinstance(journal_spec, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", journal_spec):
            raise ValueError(f"Unsupported journal_spec {journal_spec!r}: control characters are not allowed")
        if journal_spec.strip():
            resolved_js, _ = resolve_journal_spec_entry(journal_spec)
            eff_js = resolved_js or _JOURNAL_SPEC_ALIASES.get(journal_spec.strip().lower(), journal_spec.strip())

    eff_pal = list(base_theme.get("series_palette") or _PAIRED_INTERLEAVED)
    on_final = base_theme.get("origin_native") or {}

    pw_fin = max(float(on_final.get("page_rect_w_in") or 8.0), 1e-6)
    ph_fin = max(float(on_final.get("page_rect_h_in") or 6.0), 1e-6)
    bl_fin = float(on_final.get("box_rect_left_in") or 1.40)
    bt_fin = float(on_final.get("box_rect_top_in") or 0.66)
    bw_fin = float(on_final.get("box_rect_w_in") or 6.08)
    bh_fin = float(on_final.get("box_rect_h_in") or 4.44)
    def_margins_pct = {
        "left": round(max(0.0, (bl_fin / pw_fin) * 100.0), 2),
        "right": round(max(0.0, ((pw_fin - bl_fin - bw_fin) / pw_fin) * 100.0), 2),
        "top": round(max(0.0, (bt_fin / ph_fin) * 100.0), 2),
        "bottom": round(max(0.0, ((ph_fin - bt_fin - bh_fin) / ph_fin) * 100.0), 2),
    }
    def_plot_area_ratio = round(max(0.0, min(1.0, (bw_fin * bh_fin) / (pw_fin * ph_fin))), 4)
    def_frame_aspect = round(bw_fin / max(bh_fin, 1e-6), 4)

    raw_gm = geom_extracted if isinstance(geom_extracted, dict) else {}
    raw_mp = raw_gm.get("margins_pct") if isinstance(raw_gm.get("margins_pct"), dict) else {}
    final_margins_pct = {
        "left": round(float(raw_mp.get("left", def_margins_pct["left"])), 2),
        "right": round(float(raw_mp.get("right", def_margins_pct["right"])), 2),
        "top": round(float(raw_mp.get("top", def_margins_pct["top"])), 2),
        "bottom": round(float(raw_mp.get("bottom", def_margins_pct["bottom"])), 2),
    }
    final_geometry_metrics: Dict[str, Any] = {
        "plot_area_ratio": round(
            float(raw_gm["plot_area_ratio"]) if raw_gm.get("plot_area_ratio") is not None else def_plot_area_ratio,
            4,
        ),
        "margins_pct": final_margins_pct,
        "frame_aspect_ratio": round(
            float(raw_gm["frame_aspect_ratio"]) if raw_gm.get("frame_aspect_ratio") is not None else def_frame_aspect,
            4,
        ),
    }

    box_lw_fin = max(float(base_theme.get("figure_box_linewidth") or 1.2), 1e-6)
    curve_lw_fin = max(float(base_theme.get("curve_linewidth") or 2.2), 1e-6)
    marker_sz_fin = float(on_final.get("marker_size_pt", 7.5))
    ax_pt_fin = max(float(base_theme.get("axis_label_size") or 22.0), 1e-6)
    tk_pt_fin = float(base_theme.get("tick_label_size") or 19.0)

    raw_sr = stroke_ratios_extracted if isinstance(stroke_ratios_extracted, dict) else {}
    final_stroke_ratios: Dict[str, float] = {
        "line_to_box_ratio": round(
            float(raw_sr["line_to_box_ratio"])
            if raw_sr.get("line_to_box_ratio") is not None
            else (curve_lw_fin / box_lw_fin),
            4,
        ),
        "symbol_to_line_ratio": round(
            float(raw_sr["symbol_to_line_ratio"])
            if raw_sr.get("symbol_to_line_ratio") is not None
            else (marker_sz_fin / curve_lw_fin),
            4,
        ),
        "tick_to_title_font_ratio": round(
            float(raw_sr["tick_to_title_font_ratio"])
            if raw_sr.get("tick_to_title_font_ratio") is not None
            else (tk_pt_fin / ax_pt_fin),
            4,
        ),
    }

    final_legend_bg_mode = str(
        leg_bg_mode_extracted
        if leg_bg_mode_extracted
        else ("framed_box" if bool(base_theme.get("legend_box", False)) else "transparent")
    )
    if fidelity_summary_extracted is not None:
        final_fidelity_summary: Any = fidelity_summary_extracted
    else:
        final_fidelity_summary = (
            f"{base_theme.get('axis_frame', 'box')} frame ({box_lw_fin:.2f} pt), "
            f"line/box={final_stroke_ratios['line_to_box_ratio']:.2f}, "
            f"plot_area_ratio={final_geometry_metrics['plot_area_ratio']:.3f}, "
            f"{final_legend_bg_mode} legend"
        )

    base_theme["geometry_metrics"] = final_geometry_metrics
    base_theme["stroke_ratios"] = final_stroke_ratios
    base_theme["legend_background_mode"] = final_legend_bg_mode
    base_theme["style_fidelity_summary"] = final_fidelity_summary

    extracted_facts["geometry_metrics"] = final_geometry_metrics
    extracted_facts["stroke_ratios"] = final_stroke_ratios
    extracted_facts["legend_background_mode"] = final_legend_bg_mode
    extracted_facts["style_fidelity_summary"] = final_fidelity_summary

    paper_so: Dict[str, Any] = {
        "typography": {
            "font_family": base_theme["font_family"],
            "font_weight": base_theme["font_weight"],
            "axis_title_pt": float(base_theme["axis_label_size"]),
            "tick_label_pt": float(base_theme["tick_label_size"]),
            "legend_pt": float(base_theme["title_annot_size"]),
            "callout_pt": float(base_theme["callout_font_size"]),
        },
        "axes": {
            "frame": base_theme.get("axis_frame", "box"),
            "tick_direction": base_theme.get("tick_direction", "in"),
            "mirror_ticks": bool(base_theme.get("mirror_ticks", False)),
            "minor_ticks_linear": int(base_theme.get("minor_ticks_linear", 1)),
            "box_lw_pt": float(base_theme["figure_box_linewidth"]),
            "ink_color": base_theme.get("ink_color", "#111111"),
        },
        "colors": {
            "palette": eff_pal,
        },
        "plots": {
            "curve_lw_pt": float(base_theme["curve_linewidth"]),
            "sub_lw_pt": float(base_theme["guide_linewidth"]),
            "marker_size_pt": float(on_final.get("marker_size_pt", 7.5)),
            "bar_border_lw_pt": float(on_final.get("bar_border_linewidth_pt", 1.2)),
        },
        "legend": {
            "box": bool(base_theme.get("legend_box", False)),
            "layout": str(base_theme.get("legend_layout", "auto")),
        },
    }

    paper_style_dict: Dict[str, Any] = {
        "paper_id": eff_paper_id,
        "base_theme": str(style_filename) if style_filename else DEFAULT_STYLE_PRESET,
        "journal_spec": eff_js,
        "color_cycle": eff_pal,
        "style_overrides": paper_so,
        "samples": {},
    }

    # Self-verify generated overrides pass validator cleanly
    _validate_style_overrides_dict(paper_so)

    style_ref_hint = str(style_filename or f"./{eff_preset_id}.json")
    extraction_report = {
        "preset_id": eff_preset_id,
        "paper_id": eff_paper_id,
        "sources": sources_meta,
        "geometry_metrics": final_geometry_metrics,
        "stroke_ratios": final_stroke_ratios,
        "legend_background_mode": final_legend_bg_mode,
        "style_fidelity_summary": final_fidelity_summary,
        "extracted_facts": extracted_facts,
        "inferred_mappings": inferred_mappings,
        "unmapped_template_features": unmapped_features,
        "recommended_usage": {
            "in_task_config": {"style_preset": style_ref_hint},
            "cli_paper_wide": f'--paper-style "./{eff_paper_id}.json"',
        },
    }

    return {
        "style_preset": base_theme,
        "paper_style": paper_style_dict,
        "extraction_report": extraction_report,
    }
