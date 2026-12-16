#!/usr/bin/env python3
"""Recheck measured rows, summarize matched sweeps and optionally archive raw data."""
import argparse
import csv
import gzip
import hashlib
import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median, quantiles

from run import BRANCHES, CONDITIONS, ROOT, conditions


def require(condition, why):
    if not condition:
        raise ValueError(why)


def validate(row, options, cores):
    def v(name):
        return int(row[name])

    test, n, peer, m, loc, same = config(row)
    a, b = v("cpu"), v("sibling")
    ab = tuple(sorted((a, b)))
    require(ab in cores and ab[v("swap")] == a, "invalid target placement")
    other = None
    if loc == "other":
        other = v("other")
        cd = tuple(sorted((other, v("other_sib"))))
        require(cd != ab and cores[cd] == cores[ab] and cd[v("swap")] == other,
                "cross-core control is not on a distinct core in this LLC")
    else:
        require(not row["other"] and not row["other_sib"], "unexpected extra CPUs")
    require(v("layout") == v("rep") % 2, "unbalanced code layout")
    require(v("quiet_ns") >= options["quiet_ms"] * 1000000, "quiet interval too short")
    require(v("roi_ns") >= options["min_ns"], "timed interval too short")
    require(v("switches") == v("peer_switches") == 0, "context switch in accepted row")
    require(v("running") == v("enabled") > 0, "multiplexed event group")
    require(v("cycles") > 0 and v("cpu_ns") > 0, "missing target progress")
    if loc == "idle":
        require(v("peer_ns") == v("peer_wall_ns") == v("peer_loops") == 0, "idle peer active")
    else:
        require(v("peer_wall_ns") >= v("roi_ns") and v("peer_loops") > 0 and v("peer_ns") > 0,
                "missing peer progress")
    for field in ("cpu", "sibling", "other", "other_sib"):
        if not row[field]:
            continue
        require(v(field + "_pre_ticks") == 0, "nonzero pre-run ticks")
        require(0 <= v(field + "_pre") < 0.015 * v("quiet_ns") + 100000, "busy before run")
        own = 0
        if field == "cpu":
            own = v("cpu_ns")
        if (field == "sibling" and loc == "smt") or field == "other":
            own = v("peer_ns")
        budget = (800000 if own else 50000) + 0.01 * v("roi_ns")
        require(abs(v(field + "_busy") - own) <= budget, f"unexplained runtime on {field}")
        if not own:
            require(v(field + "_ticks") == 0, f"busy tick on {field}")
    iters = v("iters")
    require(iters == options["ops"] // (128 if test in BRANCHES else n), "bad iteration count")
    if test in ("ras", "flat"):
        require(1 <= v("ev1") - n * iters <= 5, "bad near RET count")
        expected = (2*n + 2) * iters
    elif test in BRANCHES:
        expected = (258 if test == "testcc" else 130) * iters
        require(abs(v("ev1") - 129*iters) <= 128, "bad branch count")
        taken = iters * (1 if test == "nt" else 129) - 1
        require(abs(v("ev2") - taken) <= 128, "bad taken count")
        if peer in BRANCHES:
            require(v("peer_wall_ns") <= 1.01 * v("roi_ns"), "peer window > 101% ROI")
    else:
        expected = (n + 2) * iters
    require(abs(v("instr") - expected) <= 256, "bad instruction count")


def config(row):
    return (row["test"], int(row["N"]), row["peer"], int(row["M"]),
            row["location"], int(row["same_va"]))


def read_dataset(source):
    meta = json.loads((source / "host.json").read_text())
    opts = meta["options"]
    cores = {tuple(map(int, k.split(","))): v for k, v in meta["topology"].items()}
    if (source / "raw.csv").is_file():
        raw = (source / "raw.csv").read_bytes()
    else:
        raw = gzip.decompress((source / "raw.csv.gz").read_bytes())
    rows = list(csv.DictReader(raw.decode().splitlines()))
    groups = defaultdict(list)
    pairs = defaultdict(list)
    rejects = Counter()
    for i, row in enumerate(rows, start=2):
        cfg = config(row)
        if row["reject"]:
            rejects.update(row["reject"].split("|"))
            continue
        try:
            validate(row, opts, cores)
        except (ValueError, KeyError) as exc:
            raise ValueError(f"row {i} {cfg} failed validation") from exc
        groups[cfg].append(row)
        pairs[cfg, int(row["rep"])].append(row)
    grid = set(conditions(opts["name"]))
    require(set(groups) == grid, f"unexpected grid, {len(set(groups) ^ grid)} mismatches")
    require(len(pairs) == len(grid) * opts["reps"], "wrong repetition count")
    for cfg in grid:
        for r in range(opts["reps"]):
            samples = pairs[cfg, r]
            require(len(samples) == 2, f"missing or duplicate pair {cfg} round {r}")
            x, y = samples
            require(x["attempt"] == y["attempt"] and x["swap"] != y["swap"] and
                    x["cpu"] == y["sibling"] and x["sibling"] == y["cpu"] and
                    x["other"] == y["other_sib"] and x["other_sib"] == y["other"],
                    f"unmatched pair {cfg} round {r}")
    count = sum(map(len, groups.values()))
    audit = dict(launched=len(rows), accepted=count, rejected=len(rows) - count,
                 rejection_tags=dict(sorted(rejects.items())), configs=len(groups),
                 matched_pairs=len(pairs), observed_cores=len(
                     {min(int(r["cpu"]), int(r["sibling"])) for g in groups.values() for r in g}),
                 raw_sha256=hashlib.sha256(raw).hexdigest())
    return groups, audit, meta, raw


def metrics(row):
    def v(key):
        return int(row[key])

    test, n, peer, m, loc, same = config(row)
    iters, cycles = v("iters"), v("cycles")
    sites = (128 if test in BRANCHES else n) * iters
    values = dict(cycles_per_site=cycles/sites, brmiss_per_million=v("brmiss")*1e6/sites)
    if test in ("ras", "flat"):
        values["primary"] = v("ev2") / iters
    elif test in BRANCHES:
        values["primary"] = sites / cycles
        values["taken_per_cycle"] = v("ev2") / cycles
        if test == peer and loc == "smt":
            values["window_ratio"] = v("peer_wall_ns") / v("roi_ns")
            values["core_body_per_cycle"] = (sites + 128*v("peer_loops") / values["window_ratio"]) / cycles
    else:
        values["primary"] = (v("ev1") + v("ev2")) / sites
        values["l2_miss_per_million"] = v("ev2") * 1e6 / sites
    return values


def summarize(samples):
    extracted = [metrics(r) for r in samples]
    result = {"samples": len(samples)}
    for field in extracted[0]:
        values = [x[field] for x in extracted]
        result[field] = median(values)
        if field == "primary":
            q1, _, q3 = quantiles(values, method="inclusive")
            result.update(q1=q1, q3=q3, minimum=min(values), maximum=max(values))
            for key in ("swap", "layout"):
                for choice in ("0", "1"):
                    selected = [v for r, v in zip(samples, values) if r[key] == choice]
                    if selected:
                        result[key + choice] = median(selected)
    return result


def export(dest, summary, audit):
    fields = list(CONDITIONS) + list(dict.fromkeys(k for data in summary.values() for k in data))
    with (dest / "summary.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for cfg, data in sorted(summary.items()):
            writer.writerow({**dict(zip(CONDITIONS, cfg)), **{k: f"{v:.9g}" for k, v in data.items()}})
    (dest / "audit.json").write_text(json.dumps(audit, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--export", type=Path, help="new output directory for raw.gz, metadata and summary")
    parser.add_argument("--check-sources", action="store_true", help="require measured source hashes")
    args = parser.parse_args()
    groups, audit, meta, raw = read_dataset(args.input)
    if args.check_sources:
        for name, expected in meta["sources"].items():
            require(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == expected,
                    f"source changed since recording: {name}")
    summary = {cfg: summarize(samples) for cfg, samples in groups.items()}
    if args.export:
        args.export.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(args.input / "host.json", args.export / "host.json")
        (args.export / "raw.csv.gz").write_bytes(gzip.compress(raw, mtime=0))
        export(args.export, summary, audit)
    print(json.dumps(audit, indent=2))


if __name__ == "__main__":
    main()
