"""Build a synthetic, relocatable paper in a new folder. No Origin needed."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def build_paper(root: Path):
    root.mkdir(parents=True, exist_ok=False)

    def write(name, value):
        path = root / name
        path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf8")
        return path

    def digest(name):
        return hashlib.sha256((root / name).read_bytes()).hexdigest()

    samples = {
        "ref": dict(canonical_name="Reference", aliases=["Bare", "R"], color="#185F95",
                    line_style="solid", marker_style="circle_solid"),
        "mod": dict(canonical_name="Coated", aliases=["Film", "C"], color="#BC4C21",
                    line_style="dashed", marker_style="square"),
    }
    preset = "style_arial_clean"
    journal = "nature_single_89mm"
    style = dict(paper_id="CellDemo", base_theme=preset, journal_spec=journal, samples=samples)
    write("paper_style.json", style)
    source = "discharge.csv"
    with (root / source).open("w", newline="", encoding="utf8") as stream:
        rows = csv.writer(stream)
        rows.writerow(["capacity", "voltage", "material"])
        for name, values in (("Bare", [4.1, 3.85, 3.72, 3.62, 3.55, 3.43, 3.21, 2.7]),
                             ("Film", [4.15, 3.96, 3.83, 3.75, 3.69, 3.62, 3.52, 3.27])):
            rows.writerows((20*i, v, name) for i, v in enumerate(values))
    f1 = dict(mode="chart_grammar", data=dict(source=source, x="capacity", y="voltage",
              x_unit="mAh/g", y_unit="V", group="material", mark="line_scatter"),
              legend_style="interior_top")
    f2 = dict(mode="bar_grouped_gradient", categories=["0.2 C", "1 C", "2 C"],
              y_label="Capacity (mAh/g)", show_value_labels=False, meta={"error_type": "SD"},
              series=[dict(name="R", values=[148, 124, 98], y_err=[4, 6, 5]),
                      dict(name="C", values=[160, 145, 127], y_err=[3, 4, 5])])
    panels = []
    for i, (label, a, b) in enumerate([
        ("Capacity (mAh/g)", [148, 141, 135, 128, 120], [160, 157, 154, 150, 147]),
        ("Resistance (Ohm)", [14, 19, 25, 32, 41], [11, 13, 16, 19, 22]),
    ]):
        panels.append(dict(panel_id="ab"[i], tag="AB"[i], row=0, col=i, x_label="Cycle", y_label=label,
                           legend_style="interior_top" if not i else "none",
                           layers=[dict(layer_id="trend", mark="line_scatter",
                                        series=[dict(name=k, x=[1, 25, 50, 75, 100], y=y)
                                                for k, y in (("Bare", a), ("Film", b))])]))
    f3 = dict(mode="chart_grammar", ncols=2, nrows=1, panels=panels)
    base = dict(paper_style="paper_style.json", journal_spec=journal, sample_registry=samples,
                style_preset=preset, figures=[])
    for index, cfg in enumerate((f1, f2, f3), 1):
        fid = f"Fig{index}"
        cfg.update(title=fid, style_preset=preset, journal_spec=journal, paper_style="paper_style.json",
                   output_dir=f"out/{fid}", export=dict(formats=["tif"], dpi=300, crop="page", build_opju=True))
        path = write(fid + ".json", cfg)
        entry = dict(figure_id=fid, source=path.name, page=fid, kind=cfg["mode"],
                     source_sha256=digest(path.name), style_preset=preset)
        if index == 1:
            entry["data_sha256"] = {source: digest(source)}
        base["figures"].append(entry)
    manifest = write("paper_manifest.json", base)
    # Separate fixtures keep the valid case and its inputs intact.
    bad = json.loads(json.dumps(base))
    bad["sample_registry"]["mod"]["aliases"].append("R")
    write("ambiguous.json", bad)
    changed = json.loads(json.dumps(base))
    item = changed["figures"][1]
    bars = json.loads((root / item["source"]).read_text(encoding="utf8"))
    bars["series"][0]["color"] = "#AA2288"
    item["source"] = write("wrong_color.json", bars).name
    item["source_sha256"] = digest(item["source"])
    write("inconsistent.json", changed)
    drift = json.loads(json.dumps(base))
    drift["figures"][0]["data_sha256"][source] = hashlib.sha256(
        (root / source).read_bytes().replace(b"3.85", b"3.88")).hexdigest()
    write("drift.json", drift)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(build_paper(parser.parse_args().directory))
