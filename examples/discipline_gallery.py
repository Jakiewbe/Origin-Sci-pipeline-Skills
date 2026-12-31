"""Thirteen synthetic teaching examples. Write portable configs first, optionally render with Origin."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "origin-sci-pipeline" / "scripts"))
import origin_theme as ot
import run_pipeline as rp


def _values(a):
    return np.round(a, 6).tolist()


def _lines(x_label, y_label, x, curves):
    return {
        "mode": "chart_grammar", "x_label": x_label, "y_label": y_label,
        "layers": [{"layer_id": "curves", "mark": "line_scatter", "series": [
            {"name": name, "x": _values(x), "y": _values(y), "marker_style": "none",
             "line_style": ("solid", "dashed", "dashdot")[i]}
            for i, (name, y) in enumerate(curves)
        ]}],
    }


def _drain_current(vg, vd):
    """Illustrative long-channel NMOS, Vth = 0.5 V, beta = 0.55 mA/V²."""
    overdrive = np.maximum(vg - 0.5, 0.0)
    channel_drop = np.minimum(vd, overdrive)
    return 0.55 * channel_drop * (overdrive - channel_drop / 2) * (1 + 0.035 * vd)


def configurations():
    """Illustrative curves only. No measured or patient data."""
    configs = {}
    # Preserve acquisition order through the potential reversal.
    forward = np.linspace(-0.5, 0.8, 131)
    potential = np.r_[forward, forward[-2::-1]]
    direction = np.r_[np.ones(131), -np.ones(130)]
    configs["electrochem"] = _lines(
        "Potential (V vs. Ag/AgCl)", "Current (mA)", potential, [
            (f"{rate} mV/s", direction * (0.045 * rate / 10 + np.sqrt(rate / 10)
             * np.exp(-((potential - 0.12 - direction * 0.16) / 0.14) ** 2)))
            for rate in (10, 25, 50)
        ])
    configs["electrochem"]["x_axis"] = {"limits": [-0.625, 0.875], "major_step": 0.25}
    shift = np.linspace(1050, 1800, 301)
    def raman(amp):
        intensity = amp / (1 + ((shift - 1350) / 48) ** 2) + 0.94 / (1 + ((shift - 1580) / 38) ** 2)
        return intensity / intensity.max()

    configs["spectroscopy"] = _lines(
        "Raman shift (cm^{-1})", "Normalized intensity", shift, [
            (name, raman(amp))
            for name, amp in (("Untreated", 0.74), ("Annealed", 0.37))
        ])
    strain = np.linspace(0, 12, 121)
    configs["mechanics"] = _lines(
        "Engineering strain (%)", "Engineering stress (MPa)", strain, [
            (name, np.minimum(1200 * strain, limit + slope * strain - 0.52 * strain ** 2))
            for name, limit, slope in (("Alloy A", 220, 12), ("Alloy B", 350, 10))
        ])
    configs["mechanics"].update(legend_style="interior_top", y1_axis={"limits": [-25, 500]})
    wl = np.arange(380., 781., 2.)
    configs["photonics"] = {
        "mode": "dual_x_optical_spectrum", "x_label": "Wavelength (nm)",
        "y_label": "Normalized intensity", "x_limits": [380, 780],
        "linked_top_x": {"label": "Photon energy (eV)", "formula": "1239.84193/x", "major_step": 0.5},
        "series": [{"name": name, "x": _values(wl), "y": _values(np.exp(-((wl - pos) / width) ** 2))}
                   for name, pos, width in (("Absorption", 456, 37), ("Emission", 552, 54))],
    }
    day = np.arange(1., 366., 7.)
    configs["ecology"] = _lines(
        "Day of year", "Leaf area index", day, [
            (name, 0.3 + height * np.exp(-((day - center) / 80) ** 2))
            for name, height, center in (("Forest", 4.6, 190), ("Grassland", 2.9, 145))
        ])
    configs["ecology"]["x_axis"] = {"limits": [1, 365], "major_step": 60}
    conc = np.geomspace(0.1, 10000, 12)
    configs["pharmacology"] = {
        "mode": "dose_response_4pl", "x_label": "Concentration (nM)", "y_label": "Viability (%)",
        "show_ic50_guides": True, "series": [
            {"name": name, "x": _values(conc),
             "y": _values(5 + 95 / (1 + (conc / midpoint) ** 1.15) + 0.7 * np.sin(np.arange(12)))}
            for name, midpoint in (("Drug A", 11), ("Drug B", 180))
        ],
    }
    depth = np.arange(0., 101., 2.)
    bed = np.exp(-((depth - 46) / 12) ** 2)
    configs["geoscience"] = {
        "mode": "multi_track_profile", "depth_invert": True, "depth_label": "Depth (m)",
        "depth_limits": [0, 100], "tracks": [
            {"name": name, "x_label": label, "depth": _values(depth), "x": _values(x),
             "marker_style": "none"}
            for name, label, x in (
                ("Gamma", "GR (API)", 62 + 32 * bed + 6 * np.sin(depth / 4)),
                ("Density", "Density (g/cm^{3})", 2.6 - 0.24 * bed + 0.04 * np.cos(depth / 3)),
                ("Porosity", "Porosity (%)", 12 + 9 * bed + 1.6 * np.sin(depth / 6)),
            )
        ],
    }
    reference = np.linspace(1, 24, 52)
    configs["machine_learning"] = {
        "mode": "parity_residual_plot", "x_label": "Reference (MPa)", "y_label": "Prediction (MPa)",
        "obs_name": "Prediction", "fit_name": "Identity", "residual_label": "Error (MPa)",
        "show_metrics": True,
        "x": _values(reference), "y": _values(reference + np.random.default_rng(46).normal(0, 0.85, len(reference))),
        "y_fit": _values(reference),
    }
    configs["biomedicine"] = {
        "mode": "stat_violin_raincloud", "y_label": "Normalized biomarker (a.u.)",
        "show_stats": True, "groups": {
            "Control": [1.02, 0.94, 1.11, 0.98, 1.07, 0.91, 1.03, 1.00],
            "Treatment A": [1.38, 1.51, 1.44, 1.62, 1.55, 1.47, 1.58, 1.41],
            "Treatment B": [1.18, 1.25, 1.31, 1.22, 1.28, 1.35, 1.20, 1.27],
        },
    }
    rng = np.random.default_rng(117)
    labels = np.repeat([0, 1], 220)
    configs["ai_classification"] = {
        "mode": "roc_pr_curve", "curve_kind": "roc", "show_optimal_point": False,
        "fill_top_model": True, "fill_alpha": 0.14,
        "x_label": "False-positive rate", "y_label": "True-positive rate",
        "x_limits": [-0.05, 1.1], "y_limits": [-0.05, 1.1],
        "models": [
            {"name": name, "y_true": labels.tolist(),
             "line_style": "solid" if name == "Ensemble" else "dashed",
             "y_score": _values(1 / (1 + np.exp(-rng.normal((labels - 0.5) * separation, 1))))}
            for name, separation in (("Ensemble", 1.95), ("Baseline", 0.90))
        ],
    }
    configs["environment"] = {
        "mode": "matrix_heatmap", "x_label": "", "y_label": "Pollutant", "z_label": "Z-score",
        "color_scheme": "diverging_blue_white_red", "center_zero": True,
        "show_value_labels": True, "value_format": ".2f",
        "series": [{"name": "z_score", "matrix_x": ["Spring", "Summer", "Autumn", "Winter"],
                    "matrix_y": ["PM2.5", "NO₂", "O₃", "SO₂"],
                    "matrix_z": [[-0.4, 1.2, 0.6, -0.8], [0.2, 1.5, 0.4, -0.5],
                                 [-0.7, -1.1, 1.8, 0.4], [0.5, 0.8, -0.2, -0.9]]}],
    }
    configs["chemical_engineering"] = {
        "mode": "ternary_diagram", "component_labels": ["A (wt%)", "B (wt%)", "C (wt%)"],
        "series": [
            {"name": "Single phase", "role": "control", "a": [70, 62, 55, 48], "b": [15, 22, 25, 32],
             "c": [15, 16, 20, 20], "marker_style": "circle", "marker_size_pt": 15},
            {"name": "Two phase", "role": "pulse", "a": [25, 20, 15], "b": [45, 50, 55],
             "c": [30, 30, 30], "marker_style": "triangle_up", "marker_size_pt": 17},
        ],
    }
    voltage = np.linspace(0, 4, 161)
    transfer = _lines("Gate voltage (V)", "Drain current (mA)", voltage, [
        (f"Vd = {vd} V", _drain_current(voltage, vd)) for vd in (0.5, 1, 3)
    ])
    output = _lines("Drain voltage (V)", "", voltage, [
        (f"Vg = {vg} V", _drain_current(vg, voltage)) for vg in (2, 3, 4)
    ])
    panels = []
    for i, panel in enumerate((transfer, output)):
        panel.pop("mode")
        panel.update(panel_id=("transfer", "output")[i], tag="ab"[i], col=i, row=0,
                     x_axis={"limits": [0, 4], "major_step": 1},
                     y1_axis={"limits": [-0.2, 5.0], "major_step": 1},
                     legend_style="corner_upper_left")
        panel["layers"][0]["layer_id"] = panel["panel_id"]
        panels.append(panel)
    configs["semiconductor"] = {"mode": "chart_grammar", "nrows": 1, "ncols": 2, "panels": panels}
    return {name: {**cfg, "style_preset": "style_" + name, "title": "Synthetic_" + name,
                   "output_dir": "./out_" + name, "locale": "en",
                   "export": {"formats": ["tif"], "dpi": 300, "crop": "page", "build_opju": True}}
            for name, cfg in configs.items()}


def preview_from_export(directory, name, cfg):
    """Read only the native TIFF produced from this example's current config."""
    from PIL import Image

    saved = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    if saved != cfg:
        raise ValueError(f"{name}: render configuration is stale")
    result = json.loads((directory / f"{name}.result.json").read_text(encoding="utf-8"))
    if result.get("status") != "success" or result.get("execution_mode") != "origin_native":
        raise ValueError(f"{name}: expected a successful native render")
    with Image.open(directory / cfg["output_dir"] / (cfg["title"] + ".tif")) as image:
        image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        return image.convert("RGB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New output directory, or existing renders for --check-previews")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--render", action="store_true", help="Run Origin after validating every config")
    action.add_argument("--check-previews", action="store_true", help="Compare current README images with native exports")
    parser.add_argument("--only", nargs="+", choices=[s.removeprefix("style_") for s in ot.DISCIPLINE_STYLES])
    args = parser.parse_args()
    if args.check_previews:
        from PIL import Image

        for name, cfg in configurations().items():
            if args.only and name not in args.only:
                continue
            expected = preview_from_export(args.out, name, cfg)
            with Image.open(ROOT / "assets" / "gallery" / "disciplines" / f"{name}.png") as actual:
                if actual.size != expected.size or actual.convert("RGB").tobytes() != expected.tobytes():
                    raise ValueError(f"{name}: README image does not match the native export")
            print("Matched", name)
        return
    args.out.mkdir(parents=True, exist_ok=False)
    jobs = []
    configs = configurations()
    for name, cfg in configs.items():
        if args.only and name not in args.only:
            continue
        path = args.out / (name + ".json")
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        check = rp.cmd_validate_config(path)
        if check["status"] != "valid":
            raise ValueError(check)
        print("Validated", path, flush=True)
        jobs.append(path)
    if args.render:
        for path in jobs:
            result = rp.cmd_run_config(path, skip_origin=False)
            path.with_suffix(".result.json").write_text(json.dumps(result, default=str), encoding="utf-8")
            if (result.get("status") != "success" or result.get("execution_mode") != "origin_native"
                    or not result.get("opju") or not Path(result["opju"]).stat().st_size):
                raise RuntimeError(f"Check {path.stem}.result.json")
            preview_from_export(args.out, path.stem, configs[path.stem]).save(path.with_suffix(".png"))
            print("Rendered", result["opju"], flush=True)


if __name__ == "__main__":
    main()
