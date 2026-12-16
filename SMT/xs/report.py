#!/usr/bin/env python3
"""Check one or more XS ROB sweeps, combine them and draw the comparison."""

import argparse
import csv
import json
from pathlib import Path

from run import CASES, check, refinement


def collect(inputs):
    meta, cases, images, peers = {}, {}, {}, {}
    for root in inputs:
        manifest = json.loads((root / "manifest.json").read_text())
        for key in ("config_revision", "config_sha256", "binary_sha256", "compiler",
                    "guest_source_sha256", "warm", "iters", "latency_ns"):
            check(meta.setdefault(key, manifest[key]) == manifest[key], f"mixed {key}")
        path = root / "rechecked.csv"
        if not path.exists():
            path = root / "points.csv"
        seen = {name: {} for name in manifest["cases"]}
        with path.open() as f:
            for record in csv.DictReader(f):
                row = {k: v if k.endswith("sha256") or k in ("case", "policy")
                       else (float(v) if "." in v else int(v)) for k, v in record.items()}
                name, n = row["case"], row["gap"]
                config = CASES[name]
                row["decode_rename_width"] = config.width
                key = (config.serial, n)
                check(images.setdefault(key, row["image_sha256"]) == row["image_sha256"],
                      f"different test code/data at {name} N={n}")
                check(peers.setdefault(config.peer, row["peer_sha256"]) == row["peer_sha256"],
                      f"different peer at {name} N={n}")
                points = cases.setdefault(name, {})
                check(n not in points, f"duplicate {name} N={n}")
                points[n] = row
                seen[name][n] = row["cycles_per_pair"]
        for name, timing in seen.items():
            expected = set(manifest["gaps"])
            check(expected <= timing.keys(), f"incomplete coarse sweep for {name}")
            if manifest["refine"]:
                expected.update(refinement(manifest["gaps"], timing))
            check(expected == timing.keys(), f"incomplete or extra points for {name}")
    meta["cases"] = {k: sorted(v) for k, v in cases.items()}
    return meta, cases


def chart(path, cases):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"fixed176": "#566677", "fixed72": "#a54a1c",
              "borrow": "#006c75", "serial": "#88739a"}
    labels = {"fixed176": "176 / 176", "fixed72": "72 / 72",
              "borrow": "72 / 64", "serial": "Serial LD, partitioned"}
    plt.rcParams.update({"font.size": 10, "svg.fonttype": "none",
                         "svg.hashsalt": "xs-gem5-rob", "axes.spines.right": False,
                         "axes.spines.top": False, "axes.edgecolor": "#bfc7ce",
                         "text.color": "#233141", "axes.labelcolor": "#233141"})
    fig, axes = plt.subplots(2, 2, figsize=(11.6, 6.1), sharex="col", sharey="row",
                             gridspec_kw={"width_ratios": [1.3, 1]})
    for column, bounds in enumerate(((110, 335), (271.5, 290.5))):
        names = list(labels) if not column else ["fixed72", "borrow"]
        for r, metric in enumerate(("cycles_per_pair", "overlap_pairs")):
            ax = axes[r, column]
            for name in names:
                if r and name == "serial":
                    continue
                points = cases[name]
                xs = sorted(points)
                ys = [points[x][metric] / (points[x]["probe_loads"] - 1)
                      if r else points[x][metric] for x in xs]
                ax.plot(xs, ys, color=colors[name], label=labels[name],
                        marker="o" if column else None, ms=3.5, lw=1.8,
                        linestyle="--" if name == "serial" else "-")
            ax.grid(axis="y", color="#e5e9ed", linewidth=.8)
            ax.set_xlim(*bounds)
            if column:
                ax.set_xticks(range(272, 291, 2))
            else:
                ax.set_xticks(range(112, 333, 32))
            if r:
                ax.set_xlabel("Intervening instructions (N)")
                ax.set_yticks([0, .25, .5, .75, 1], ["0%", "25%", "50%", "75%", "100%"])
            if not column:
                ax.set_ylabel("Adjacent LDs in ROB together" if r else "Cycles per LD pair")
    axes[0, 0].set_title("352 entries, low-occupancy peer", loc="left", fontweight="bold")
    axes[0, 1].set_title("Detail near the 280 and 288 limits", loc="left", fontweight="bold")
    handles, names = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, names, loc="upper center", ncol=4, frameon=False)
    fig.tight_layout(rect=[0, 0, 1, .93], w_pad=1.6)
    fig.savefig(path, metadata={"Date": None})
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    meta, cases = collect(args.inputs)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    with (args.out / "points.csv").open("w", newline="") as f:
        writer = None
        for name, points in cases.items():
            rows = [points[n] for n in sorted(points)]
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
                writer.writeheader()
            writer.writerows(rows)
            print(f"{name:12s} n={len(rows):2d} peak={max(r['peak'] for r in rows):3d}",
                  end=" ")
            if CASES[name].peer != "pressure":
                first = next((r["gap"] for r in rows if r["overlap_pairs"] < r["probe_loads"] - 1), None)
                last = next((r["gap"] for r in reversed(rows) if r["overlap_pairs"]), None)
                print(f"first overlap loss={first}, last nonzero={last}")
            else:
                print()
    if {"fixed176", "fixed72", "borrow", "serial"} <= cases.keys():
        chart(args.out / "rob.svg", cases)


if __name__ == "__main__":
    main()
