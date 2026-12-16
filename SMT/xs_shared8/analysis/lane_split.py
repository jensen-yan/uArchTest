#!/usr/bin/env python3
"""Check and weight lane splits from one shared-8 SPEC06 SMT 0.3c archive."""
import argparse
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from compare import (HIST, MEANS, add_means, check, config, histogram, inputs, read_csv,
                     roi_stats, run, sha, write_csv)

PAIRS = [(a, b) for a in range(9) for b in range(9 - a)]
REQUIRED = {"system.cpu.smtSharedPreDispatch": "true",
            "system.cpu.decodeWidth": "8", "system.cpu.renameWidth": "8"}


def split(folder, stats, stage, cycles):
    widths, threads = HIST[stage]
    prefix = widths.split(".")[0] + ".smtLaneSplit::"
    counts = {}
    for name, value in stats.items():
        if not name.startswith(prefix) or name == prefix + "total":
            continue
        suffix = name[len(prefix):]
        check(suffix.isdigit() and int(suffix) <= 80, f"{folder}: invalid {name}")
        a, b = divmod(int(suffix), 9)
        n = int(value)
        check((a, b) not in counts and n >= 0 and (not n or 0 < a + b <= 8),
              f"{folder}: invalid {name} = {n} for {a}+{b}")
        counts[a, b] = n
    busy = sum(counts.values())
    check(0 <= busy <= cycles and cycles > 0 and int(stats.get(prefix + "total", busy)) == busy,
          f"{folder}: bad {stage} nonempty cycle count")
    counts[0, 0] = cycles - busy
    projected = ([0] * 9, [0] * 3)
    for (a, b), n in counts.items():
        if n:
            projected[0][a + b] += n
            projected[1][(a > 0) + (b > 0)] += n
    for name, bins in zip((widths, threads), projected):
        observed = histogram(folder, stats, name, cycles, len(bins) - 1)
        for i, n in enumerate(bins):
            check(n == observed[i], f"{folder}: {name}::{i} = {observed[i]}, lane split gives {n}")
    return {f"{stage}_{a}_{b}": counts.get((a, b), 0) for a, b in PAIRS}


def normalized(row):
    cycles = float(row["cycles"])
    result = {}
    for stage in HIST:
        bins = {(a, b): float(row[f"{stage}_{a}_{b}"]) for a, b in PAIRS}
        check(cycles > 0 and math.isclose(sum(bins.values()), cycles), f"bad weighted {stage} count")
        result[f"{stage}_4_4_pct"] = 100 * bins[4, 4] / cycles
        for a, b in ((8, 0), (7, 1), (6, 2), (5, 3)):
            result[f"{stage}_{a}_{b}_pct"] = 100 * (bins[a, b] + bins[b, a]) / cycles
        for k in (4, 5):
            over = [(a, b, n) for (a, b), n in bins.items() if max(a, b) > k]
            result[f"{stage}_gt{k}_pct"] = 100 * sum(n for a, b, n in over) / cycles
            result[f"{stage}_both_gt{k}_pct"] = 100 * sum(n for a, b, n in over if a and b) / cycles
            result[f"{stage}_excess{k}_per_cycle"] = sum(
                (max(0, a - k) + max(0, b - k)) * n for a, b, n in over) / cycles
    return result


def analyze(d, out, proc):
    meta, expected = inputs(d)
    profile = d / "cluster.json"
    points, common = {}, None
    for point in sorted(expected):
        folder = d / "spec_all" / point
        cfg, _ = config(folder / "m5out/config.ini", point)
        if common is None:
            check(REQUIRED.items() <= cfg.items(), f"{folder}: expected shared-8 configuration")
            common = cfg
        check(cfg == common, f"{folder}: config differs within run")
        stats = roi_stats(folder)
        cycles = int(stats["numCycles"])
        insts = int(stats["committedInsts::total"])
        check(cycles > 0 and insts > 0, f"{folder}: empty ROI")
        workload, number = point.rsplit("_", 1)
        row = dict(bmk=workload.split("_", 1)[0], workload=workload, point=number,
                   cycles=cycles, ipc=insts / cycles)
        for stage in HIST:
            row.update(split(folder, stats, stage, cycles))
        points[point] = row
    write_csv(out / "points.csv", points, "")
    with TemporaryDirectory(dir=out) as t:
        scores_file = Path(t) / "scores.csv"
        # Use the processor's SPEC06 INT/FP grouping, as in compare.py.
        run(["-m", "simpoint_cpt.compute_weighted", "-r", out / "points.csv", "-j", profile,
             "--out-dir", t, "-o", out / "weighted.csv", "-s", scores_file], proc)
        scores = read_csv(scores_file)
    weighted = read_csv(out / "weighted.csv")
    check(set(weighted) == {r["bmk"] for r in points.values()} and len(weighted) == 29
          and set(scores) == set(weighted) | set(MEANS), "benchmark list mismatch")
    metrics = {b: normalized(row) for b, row in weighted.items()}
    add_means(metrics, scores)
    write_csv(out / "metrics.csv", metrics)
    audit = {"path": str(d), "metadata": meta, "processor": str(proc),
             "processor_sha256": sha(proc / "simpoint_cpt/compute_weighted.py"),
             "cluster_sha256": sha(profile), "slices": len(points), "benchmarks": len(weighted),
             "cpu": REQUIRED}
    (out / "audit.json").write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n")
    print(f"{d.name}: {len(points)} points, {len(weighted)} benchmarks. Overall averages:")
    for stage in HIST:
        print(stage, " ".join(f"{k[len(stage) + 1:]}={v:.6f}"
                              for k, v in metrics["overall_avg"].items() if k.startswith(stage + "_")))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("candidate", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--proc", type=Path, default=Path(os.environ.get("GEM5_DATA_PROC_HOME")
                                                    or Path.home() / "workspace/gem5_data_proc"))
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    check(not any(out.iterdir()), f"use an empty output directory: {out}")
    analyze(args.candidate.resolve(), out, args.proc.resolve())


if __name__ == "__main__":
    main()
