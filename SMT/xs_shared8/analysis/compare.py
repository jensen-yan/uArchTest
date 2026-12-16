#!/usr/bin/env python3
"""Audit one or compare two complete GCC12 SPEC06 SMT 0.3c archives."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
BASE = Path("/nfs/home/share/gem5_ci/performance_data/gcc12-spec06-smt-0.3c/"
            "20261215_154326_76ca58e81a_smt_idealkmhv3_run545")
REV = "76ca58e81a5d29ded51bc9546f8ab905059829f0"
HIST = {"decode": ("decode.instsDecodedPerCycle", "decode.threadsDecodedPerCycle"),
        "rename": ("rename.instsRenamedPerCycle", "rename.threadsRenamedPerCycle"),
        "dispatch": ("iew.dispDist", "iew.dispatchThreadsPerCycle")}
STALLS = {"rename": "ROBWalk IEWStall ROBFull IQFull LSQFull RegFull SerializeInst BWFull RABFull",
          "iew": "CacheMiss Translation ROBWalk IQFull LSQFull DispBWFull"}
COUNTERS = {"fetch_decode_stalls": "fetch.smtdecodeStalls",
            "decode_blocked": "decode.smtblockedCycles", "decode_not_active": "decode.smtnotactiveCycles",
            "commit_rob_full": "commit.ROBFull",
            **{f"{stage}_{reason}": f"{stage}.smtStallEvents_{reason}"
               for stage, reasons in STALLS.items() for reason in reasons.split()}}
MEANS = {"int_avg": "Int", "fp_avg": "FP", "overall_avg": "overall"}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_csv(path):
    with path.open() as f:
        rows = list(csv.DictReader(f))
    indexed = {row.pop(""): row for row in rows}
    check(len(indexed) == len(rows) > 0, f"{path}: empty or duplicate rows")
    return indexed


def write_csv(path, rows, index="benchmark"):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, [index, *next(iter(rows.values()))], lineterminator="\n")
        writer.writeheader()
        for key, row in rows.items():
            writer.writerow({index: key, **row})


def run(cmd, proc):
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run([sys.executable, "-B", *cmd], cwd=proc, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=env, text=True)
    if result.returncode:
        raise RuntimeError(result.stdout[-3000:])


def inputs(d):
    meta = dict(line.split(": ", 1) for line in (d / "metadata.txt").read_text().splitlines() if ": " in line)
    check(meta["benchmark_type"] == "gcc12-spec06-smt-0.3c" and meta["config_name"] == "smt_idealkmhv3",
          f"{d}: expected gcc12-spec06-smt-0.3c / smt_idealkmhv3")
    if d == BASE:
        check(meta["commit"] == REV and meta["workflow_run_id"] == "49489701267", "baseline identity mismatch")
    cluster = json.loads((d / "cluster.json").read_text())
    expected = {f"{w}_{n}" for w, v in cluster.items() for n in v["points"]}
    check(len(expected) == 148, f"{d}: expected 148 profile points")
    for name in ("passed.lst", "checkpoints.lst"):
        listed = [line.split()[0] for line in (d / name).read_text().splitlines() if line.strip()]
        check(Counter(listed) == Counter(expected), f"{d}: {name} does not match profile")
    check({p.name for p in (d / "spec_all").iterdir() if p.is_dir()} == expected, f"{d}: slice set")
    for name in ("aborted.lst", "failed.lst"):
        check(not (d / name).exists() or not (d / name).read_text().strip(), f"{d}: {name} not empty")
    return meta, expected


def config(path, point):
    cfg = {}
    for line in path.read_text().splitlines():
        if line.startswith("["):
            section = line[1:-1]
        elif "=" in line:
            key, value = line.split("=", 1)
            cfg[f"{section}.{key}"] = value
    cpt = Path(cfg.pop("system.gcpt_file"))
    check(f"{cpt.parent.parent.name}_{cpt.parent.name}" == point, f"{path}: checkpoint mismatch")
    check(cfg["system.cpu.numThreads"] == "2" and cfg["system.cpu.enableDispatchStage"] == "false",
          f"{path}: expected SMT2 direct dispatch")
    return cfg, str(cpt)


def roi_stats(folder):
    check((folder / "completed").is_file() and not (folder / "aborted").exists(), f"{folder}: incomplete")
    log = (folder / "log.txt").read_text(errors="replace")
    check("because a thread reached the max instruction count" in log and
          not re.search(r"\b(?:panic|fatal):", log, flags=re.I), f"{folder}: unexpected simulator exit")
    text = (folder / "m5out/stats.txt").read_bytes().split(b"Begin Simulation Statistics")
    check(len(text) == 3 and all(section.count(b"End Simulation Statistics") == 1 for section in text[1:]),
          f"{folder}: expected warmup + ROI")
    stats = {}
    for k, v in re.findall(rb"^system\.cpu\.(\S+)\s+(\S+)", text[-1], flags=re.M):
        name = k.decode()
        if ".smtLaneSplit::" in name:
            check(name not in stats, f"{folder}: duplicate {name}")
        stats[name] = v
    return stats


def histogram(folder, stats, name, cycles, cap):
    p = name + "::"
    bins = {int(k[len(p):]): int(v) for k, v in stats.items()
            if k.startswith(p) and k[len(p):].isdigit()}
    check(set(range(cap + 1)) <= bins.keys() and all(v >= 0 for v in bins.values()) and
          sum(bins.values()) == int(stats[p + "samples"]) == int(stats[p + "total"]) == cycles and
          int(stats[p + "underflows"]) == int(stats[p + "overflows"]) == 0 and
          max(i for i, n in bins.items() if n) == int(stats[p + "max_value"]) <= cap,
          f"{folder}: bad {name} histogram or exceeded cap {cap}")
    return bins


def point_row(folder, basic, width):
    stats = roi_stats(folder)
    cycles = int(stats["numCycles"])
    retire = [int(stats[f"committedInsts::{tid}"]) for tid in (0, 1)]
    check(cycles == int(basic["cycles"]) > 0 and
          sum(retire) == int(stats["committedInsts::total"]) == int(basic["committedInsts"]) and
          min(retire) > 0, f"{folder}: ROI differs from basic CSV")
    row = {**basic, "retired_t0": retire[0], "retired_t1": retire[1]}
    for stage, names in HIST.items():
        for kind, name, cap, display in zip(("w", "t"), names, (width, 2), (10, 2)):
            bins = histogram(folder, stats, name, cycles, cap)
            for i in range(display + 1):
                row[f"{stage}_{kind}{i}"] = bins.get(i, 0)
        check(row[f"{stage}_w0"] == row[f"{stage}_t0"], f"{folder}: inconsistent {stage} zero bins")
    for metric, name in COUNTERS.items():
        values = [int(stats[f"{name}::{i}"]) for i in (0, 1)]
        check(sum(values) == int(stats[name + "::total"]), f"{folder}: inconsistent {name}")
        for tid, count in enumerate(values):
            row[f"{metric}_tid{tid}"] = count
    return row


def normalized(vals):
    cycles = float(vals["cycles"])
    metrics = {f"retired_t{i}_per_cycle": float(vals[f"retired_t{i}"]) / cycles for i in (0, 1)}
    for stage in HIST:
        for kind, limit in (("w", 10), ("t", 2)):
            counts = [float(vals[f"{stage}_{kind}{i}"]) for i in range(limit + 1)]
            check(math.isclose(sum(counts), cycles), f"{stage}: invalid weighted histogram")
            for i, n in enumerate(counts):
                metrics[f"{stage}_{kind}{i}_pct"] = 100 * n / cycles
            if kind == "w":
                metrics[f"{stage}_mean"] = sum(i * n for i, n in enumerate(counts)) / cycles
                metrics[f"{stage}_gt8_pct"] = 100 * sum(counts[9:]) / cycles
                metrics[f"{stage}_excess8_per_cycle"] = (counts[9] + 2 * counts[10]) / cycles
    for key in COUNTERS:
        metrics[f"{key}_per_kcycle"] = 1000 * sum(float(vals[f"{key}_tid{i}"]) for i in (0, 1)) / cycles
    return metrics


def add_means(metrics, scores):
    keys = list(scores)
    groups = (keys[:keys.index("int_avg")], keys[keys.index("int_avg") + 1:keys.index("fp_avg")],
              list(metrics))
    for key, members in zip(MEANS, groups):
        metrics[key] = {k: sum(metrics[b][k] for b in members) / len(members)
                        for k in next(iter(metrics.values()))}


def analyze(d, out, proc, width):
    meta, expected = inputs(d)
    out.mkdir(exist_ok=True)
    profile = d / "cluster.json"
    with TemporaryDirectory(dir=out) as t:
        temp = Path(t)
        run(["run.py", d, "-j", profile, "--out-dir", temp, "--tag", "basic", "-g", "basic",
             "--jobs", "1"], proc)
        basic = read_csv(temp / "basic.csv")
        check(set(basic) == expected, "gem5_data_proc changed point set")
        points, checkpoints, common = {}, {}, None
        for point in sorted(expected):
            folder = d / "spec_all" / point
            cfg, checkpoints[point] = config(folder / "m5out/config.ini", point)
            if common is None:
                common = cfg
            check(cfg == common, f"{folder}: config differs within run")
            points[point] = point_row(folder, basic[point], width)
        if d == BASE:
            check(all(common[f"system.cpu.{k}"] == v for k, v in {
                "decodeWidth": "5", "renameWidth": "5", "smtNumPreDispatchThreads": "2",
                "smtNumFetchTargetThreads": "2", "smtDecodePolicy": "MultiPriority"}.items()),
                "5+5 baseline configuration mismatch")
        write_csv(out / "points.csv", points, "")
        run(["-m", "simpoint_cpt.compute_weighted", "-r", out / "points.csv", "-j", profile,
             "--out-dir", temp, "-o", temp / "weighted.csv"], proc)
        weighted = read_csv(temp / "weighted.csv")
        scores = read_csv(temp / "basic-score.csv")
        check(set(scores) == set(weighted) | set(MEANS) and len(weighted) == 29,
              f"{d}: benchmark list mismatch")
        check(all(math.isfinite(float(v["score"])) and float(v["score"]) > 0 for v in scores.values()),
              f"{d}: invalid score")
        score_log = (d / "score.txt").read_text()
        for key, title in MEANS.items():
            recorded = re.findall(fr"Estimated {title} score per GHz:\s*([0-9.eE+-]+)", score_log)
            check(recorded and math.isclose(float(recorded[-1]), float(scores[key]["score"]), rel_tol=1e-8),
                  f"{d}: {key} does not reproduce CI score")
        metrics = {b: normalized(v) for b, v in weighted.items()}
        for b in weighted:
            check(math.isclose(float(scores[b]["coverage"]), float(weighted[b]["coverage"])) and
                  float(weighted[b]["coverage"]) > 0, f"{b}: invalid coverage")
        print(f"{d.name}    {len(points)}/148 points, {len(metrics)}/29 benchmarks")
        for key in MEANS:
            print(f"  {key}: {float(scores[key]['score']):.9f}/GHz")
        add_means(metrics, scores)
        write_csv(out / "metrics.csv", metrics)
        write_csv(out / "scores.csv", scores)
        dram = Path(common["system.mem_ctrls.configFile"])
        manifest = {"path": str(d), "metadata": meta, "processor": str(proc),
                    "dram_sha256": sha(dram) if dram.is_file() else None,
                    "processor_sha256": {x: sha(proc / x) for x in
                                         ("run.py", "batch.py", "simpoint_cpt/compute_weighted.py")},
                    "files_sha256": {x: sha(d / x) for x in
                                     ("cluster.json", "checkpoints.lst", "ref-manifest.json", "score.txt")},
                    "slices": len(points), "benchmarks": len(weighted), "max_allowed": width,
                    "observed_max": {s: max(i for i in range(11) if any(
                        r[f"{s}_w{i}"] for r in points.values())) for s in HIST},
                    "cpu": {k: v for k, v in common.items() if k.startswith("system.cpu.") and
                            k.count(".") == 2 and ("Width" in k or "smt" in k or k.endswith("numThreads"))}}
        (out / "audit.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        return scores, metrics, common, checkpoints, manifest


def compare(a, b, out, allowed):
    left, lm, lc, la, li = a
    right, rm, rc, ra, ri = b
    check(la == ra, "different guest checkpoint paths")
    for name in ("cluster.json", "checkpoints.lst", "ref-manifest.json"):
        check(li["files_sha256"][name] == ri["files_sha256"][name], f"different {name}")
    for key in ("benchmark_type", "config_path", "checkpoint_root", "ref_so"):
        check(li["metadata"][key] == ri["metadata"][key], f"different {key}")
    diff = {k: {"base": lc.get(k), "candidate": rc.get(k)}
            for k in sorted(lc.keys() | rc.keys()) if lc.get(k) != rc.get(k)}
    dram = "system.mem_ctrls.configFile"
    if dram in diff and li["dram_sha256"] and li["dram_sha256"] == ri["dram_sha256"]:
        diff[dram]["same_file_content"] = True
    (out / "config-diff.json").write_text(json.dumps(diff, indent=2) + "\n")
    unexpected = [k for k, v in diff.items() if k not in allowed and not v.get("same_file_content")]
    check(not unexpected, f"review config-diff.json before allowing changes: {unexpected}")
    check(set(left) == set(right), "benchmark mismatch")
    changes, delta = {}, {}
    for k in left:
        x, y = left[k], right[k]
        check(x["coverage"] == y["coverage"] and x["ref_time"] == y["ref_time"], f"{k}: score inputs differ")
        changes[k] = {"coverage": x["coverage"], "score_base": x["score"], "score_candidate": y["score"],
                      "score_pct": 100 * (float(y["score"]) / float(x["score"]) - 1),
                      "time_base": x["time"], "time_candidate": y["time"],
                      "time_pct": 100 * (float(y["time"]) / float(x["time"]) - 1) if x["time"] else ""}
        delta[k] = {key: rm[k][key] - lm[k][key] for key in lm[k]}
    write_csv(out / "score-delta.csv", changes)
    write_csv(out / "metrics-delta.csv", delta)
    for k in MEANS:
        print(f"  {k}: {changes[k]['score_pct']:+.6f}%")
    if li["path"] == ri["path"]:
        check(left == right and lm == rm and not diff and
              sha(out / "base/points.csv") == sha(out / "candidate/points.csv"), "failed self-comparison")
        print("Self-comparison passed: identical point counters, scores, histograms and event rates.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", nargs="?", type=Path, default=BASE)
    p.add_argument("candidate", nargs="?", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--proc", type=Path, default=Path(os.environ.get("GEM5_DATA_PROC_HOME")
                                                    or Path.home() / "workspace/gem5_data_proc"))
    p.add_argument("--allow-config", action="append", default=[], help="exact approved section.key, repeatable")
    p.add_argument("--candidate-width", type=int, choices=range(1, 11), default=8)
    args = p.parse_args()
    proc = args.proc.resolve()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    check(not any(out.iterdir()), f"use an empty output directory: {out}")
    a = analyze(args.base.resolve(), out / "base", proc, 10)
    if args.candidate:
        cap = 10 if args.candidate.resolve() == args.base.resolve() else args.candidate_width
        b = analyze(args.candidate.resolve(), out / "candidate", proc, cap)
        compare(a, b, out, args.allow_config)


if __name__ == "__main__":
    main()
