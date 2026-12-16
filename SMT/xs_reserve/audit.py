#!/usr/bin/env python3
"""Check all reserve points and regenerate every recovery group from events."""
import argparse
from collections import defaultdict
import csv
import gzip
import hashlib
from itertools import product
import json
from pathlib import Path
from statistics import median
import sys

from run_sweep import APPS, GAPS, POLICIES, ROOT
sys.path.insert(0, str(ROOT / "xs_recovery"))
import sweep  # noqa: E402

HERE = Path(__file__).resolve().parent
MAPPING = {"half": "r176", "fixed": "r72", "fixed72": "r72",
           "low": "r64", "fixed64": "r64", "borrow": "borrow"}


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def rows(path):
    if not path.exists() and path.with_suffix(".csv.gz").is_file():
        path = path.with_suffix(".csv.gz")
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as f:
        return list(csv.DictReader(f))


def matched(path, table, keys):
    indexed = {tuple(r[k] for k in keys): r for r in table}
    require(len(indexed) == len(table), f"duplicate {keys}")
    prior = rows(path)
    for row in prior:
        row["policy"] = MAPPING[row["policy"]]
        key = tuple(row[k] for k in keys)
        require(row == indexed[key], f"{path} mismatch {key}")
    return len(prior)


def audit(root):
    apps = []
    rec = root / "recovery"
    m = json.loads((rec / "manifest.json").read_text())
    policies = {k: list(v) for k, v in POLICIES.items()}
    require(m["policies"] == policies and m["phases"] == list(sweep.PHASES)
            and m["gaps"] == list(GAPS) and m["iterations"] == sweep.ITERS
            and m["skipped"] == sweep.WARM and m["config_revision"] == sweep.REV,
            "recovery experiment dimensions changed")
    require(set(m["image_sha256"]) ==
            {f"p{p}-g{g}" for p, g in product(sweep.PHASES, GAPS)} | {"peer"},
            "missing recovery image hashes")
    require(m["guest_source_sha256"] == hashlib.sha256(
        (ROOT / "xs_recovery/recovery.S").read_bytes()).hexdigest(), "recovery guest changed")
    same = {}
    for app in APPS:
        meta = json.loads((root / app / "manifest.json").read_text())
        pairs = [f"weight-{app}", f"{app}-weight"]
        require(meta["policies"] == policies and meta["pairs"] == pairs and
                (meta["warm"], meta["cycles"], meta["ticks"]) == (8192, 262144, 333) and
                meta["config_revision"] == sweep.REV and m["binary_sha256"] in meta["sha256"].values()
                and meta["sha256"]["se.py"] == m["config_sha256"], f"inputs changed for {app}")
        for k, v in meta["sha256"].items():
            require(same.setdefault(k, v) == v, f"different inputs for {k}")
        points = rows(root / app / "points.csv")
        expected = set(product(pairs, POLICIES, (0, 1)))
        for r in points:
            pair, name, tid = r["pair"], r["policy"], int(r["tid"])
            expected.remove((pair, name, tid))
            require(r["kernel"] == pair.split("-")[tid] and int(r["cycles"]) == meta["cycles"]
                    and sum(int(r["q" + str(i)]) for i in range(1, 5)) == int(r["work"]) > 0
                    and int(r["peak"]) <= sweep.CAPACITY - POLICIES[name][1]
                    and int(r["joint_peak"]) <= sweep.CAPACITY, f"invalid work or capacity {r}")
        require(not expected, f"missing {app} cases")
        apps.extend(points)

    events, summaries, by_gap = (rows(rec / (stem + ".csv")) for stem in ("events", "summary", "by-gap"))
    cross = [
        matched(ROOT / "xs_policy/data/long/points.csv", apps, ["pair", "policy", "tid"]),
        matched(ROOT / "xs_recovery/events.csv", events, ["gap", "policy", "tid", "phase", "turn"]),
        matched(ROOT / "xs_recovery/summary.csv", summaries, ["gap", "policy", "tid", "phase"]),
        matched(ROOT / "xs_recovery/by-gap.csv", by_gap, ["gap", "policy"]),
    ]
    require(cross == [32, 2304, 96, 12], "missing baseline rows")
    grouped = defaultdict(list)
    ints = []
    timing = ("first_after_pause", "first_after_gate", "second_ld_in", "finish_retire", "longest_gap")
    for row in events:
        r = {k: int(v) if k != "policy" else v for k, v in row.items()}
        require(r["gap_free"] == sweep.CAPACITY - r["gap_own"] - r["gap_peer"] >= 0,
                f"capacity mismatch {r}")
        require(0 < r["first_after_gate"] <= r["second_ld_in"] < r["finish_retire"] and
                0 <= r["gap_start"] < r["gap_start"] + r["longest_gap"] <= r["second_ld_in"]
                and (r["peer_free_delay"] < 0 or
                     r["longest_gap"] == r["peer_free_delay"] + r["readmit_after_peer_free"]),
                f"invalid event ordering {r}")
        grouped[r["gap"], r["phase"], r["tid"], r["policy"]].append(r)
        ints.append(r)
    required = set(product(GAPS, sweep.PHASES, range(2), POLICIES))
    require(set(grouped) == required, "incomplete recovery sweep")
    for s in summaries:
        key = int(s["gap"]), int(s["phase"]), int(s["tid"]), s["policy"]
        ev = grouped.pop(key)
        require([r["turn"] for r in ev] == list(range(sweep.WARM + 1, sweep.ITERS + 1)) and
                len(ev) == int(s["events"]), f"incomplete turns {key}")
        for k in timing:
            require(median(r[k] for r in ev) == float(s[k + "_p50"]), f"bad {k} {key}")
        for k in ("near_cap", "above_280"):
            require(sum(r[k] for r in ev) == int(s[k]), f"bad count {k} {key}")
    require(not grouped, "incomplete summaries")
    sweep.POLICIES = POLICIES
    recomputed = [{k: str(v) for k, v in row.items()} for row in sweep.grouped(ints, GAPS)]
    require(recomputed == by_gap, "by-gap mismatch")
    print(f"verified {len(apps)//2} work pairs, {len(summaries)} runs, {len(events)} events, "
          f"{len(by_gap)} aggregates, {sum(cross)} baseline rows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", nargs="?", type=Path, default=HERE / "data")
    audit(parser.parse_args().data)
