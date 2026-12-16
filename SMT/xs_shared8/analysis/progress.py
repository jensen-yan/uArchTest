"""Check each hart's actual progress at warmup and exit for the paired CI runs."""
import argparse
import json
import re
from pathlib import Path
from statistics import median

from compare import check, read_csv, write_csv

RESULT = Path(__file__).resolve().parent.parent / "results"


def collect(src):
    archive = Path(json.loads((src / "audit.json").read_text())["path"])
    rows = {}
    for point, row in read_csv(src / "points.csv").items():
        folder = archive / "spec_all" / point / "m5out"
        cfg = (folder / "config.ini").read_text().splitlines()
        check("warmupInstCount=20000000" in cfg and "max_insts_any_thread=40000000" in cfg,
              f"{point}: unexpected stopping condition")
        warm, roi = (folder / "stats.txt").read_bytes().split(b"Begin Simulation Statistics")[1:]
        def counts(section):
            pairs = re.findall(rb"^system\.cpu\.committedInsts::([01])\s+(\d+)", section, re.M)
            check(len(pairs) == len(dict(pairs)) == 2, f"{point}: missing per-hart counts")
            return [int(dict(pairs)[i]) for i in (b'0', b'1')]
        start, delta = counts(warm), counts(roi)
        end = [x+y for x, y in zip(start, delta)]
        check(delta == [int(row[f"retired_t{i}"]) for i in (0, 1)], f"{point}: inconsistent ROI")
        def lead(nums, threshold):
            check(threshold <= max(nums) < threshold + 32, f"{point}: unexpected endpoint {nums}")
            return "both" if min(nums) >= threshold else str(nums.index(max(nums)))
        cycles = int(row["cycles"])
        rows[point] = dict(warm_leader=lead(start, 20000000), end_leader=lead(end, 40000000),
                           warm_t0=start[0], warm_t1=start[1], roi_t0=delta[0], roi_t1=delta[1],
                           cycles=cycles, insts=sum(delta), ipc=sum(delta)/cycles,
                           ipc_t0=delta[0]/cycles, ipc_t1=delta[1]/cycles)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=RESULT)
    results = parser.parse_args().results
    base, candidate = (collect(results / arm) for arm in ("base", "candidate"))
    check(base.keys() == candidate.keys() and len(base) == 148, "wrong point set")
    rows = {}
    for k, a in base.items():
        b = candidate[k]
        changes = {metric + "_pct": 100*(b[metric]/a[metric]-1)
                   for metric in ("cycles", "insts", "ipc", "ipc_t0", "ipc_t1")}
        rows[k] = {**changes, **{"base_"+n: v for n, v in a.items()},
                   **{"candidate_"+n: v for n, v in b.items()}}
    write_csv(results / "progress.csv", rows, "point")
    pairs = list(rows.values())
    print("Both harts faster / slower:", *(sum(all(sign*r[f"ipc_t{t}_pct"] > 0 for t in (0, 1))
                                                  for r in pairs) for sign in (1, -1)))
    print("Exit leader changed:", sum(r["base_end_leader"] != r["candidate_end_leader"] for r in pairs))
    print("Median abs ROI count change (%):", median(abs(r["insts_pct"]) for r in pairs))
    print("Abs ROI count change above 1%:", sum(abs(r["insts_pct"]) > 1 for r in pairs))
    print("Base IPC above 8:", sum(r["base_ipc"] > 8 for r in pairs))


if __name__ == "__main__":
    main()
