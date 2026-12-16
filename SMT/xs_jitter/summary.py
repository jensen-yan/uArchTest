#!/usr/bin/env python3
"""Group measured work deltas by program family and spacing amplitude."""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from statistics import median

from jitter import PAIRS, MODES, check, schedule, sha
from mixed import mixed_schedule
from check import write


def load(root, plan):
    meta = json.loads((root/"manifest.json").read_text())
    check(not meta["partial"] and sha(root/"points.csv")==meta["points_sha256"]
          and sha(root/"guests.csv")==meta["guests_sha256"], "unverified results")
    with (root/"points.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    expected = [("{pair}-k{k}-d{amp}-s{a}_{b}".format(**c),m)
                for c in plan() for m in c["modes"]]
    check([(r["case"],r["mode"]) for r in rows]==expected, "incomplete suite")
    return rows, meta


def group(rows):
    by = defaultdict(list)
    for r in rows:
        if r["mode"] in ("stock","orig") or r["k"]=="2":
            continue
        pair = r["pair"]
        family = ("192/192" if pair in (PAIRS[0],PAIRS[3]) else "184/192" if pair in PAIRS
                  else "controls")
        for f in (family, "core" if family!="controls" else pair):
            by[f, int(r["amp"]), r["mode"]].append(r)
    groups = []
    for (family, amp, mode), data in sorted(by.items()):
        values = [float(r["work_pct"]) for r in data]
        worst = min(data,key=lambda r:float(r["work_pct"]))
        best = max(data,key=lambda r:float(r["work_pct"]))
        out = dict(family=family,amp=amp,mode=mode,count=len(data),
                   min_pct=min(values),median_pct=round(median(values),5),max_pct=max(values),
                   gt10=sum(v>10 for v in values),lt_m10=sum(v<-10 for v in values),
                   min_case=worst["case"],max_case=best["case"])
        for cls in ("short","long"):
            def total(field):
                return sum(int(r[field+str(t)]) for r in data for t in (0,1))
            n = total(cls)
            out[cls+"_same_pct"] = round(100*total(cls+"_same")/n,4) if n else ""
        groups.append(out)
    return groups


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    args = p.parse_args()
    main, a = load(args.data/"main", schedule)
    extra, b = load(args.data/"mixed", mixed_schedule)
    for k in ("warm","cycles","config_revision","policies","analysis_sha256"):
        check(a[k]==b[k],"different settings")
    for k,v in a["sha256"].items():
        check(b["sha256"][k]==v, "different build")
    rows = main+extra
    cold = defaultdict(set)
    for r in rows:
        cold[r["pair"],r["k"]].add(r["ic_misses"])
    check(all(len(v)==1 for v in cold.values()),"icache miss totals vary")
    groups = group(rows)
    write(args.data/"summary.csv",groups)
    for row in groups:
        if row["family"] in ("core","controls","192/192","184/192"):
            print(*(row[k] for k in ("family","amp","mode","count","min_pct","median_pct","max_pct",
                                      "gt10","lt_m10","short_same_pct","long_same_pct")))
    print("first lap maxima",*(max(int(r[f"first_lap{t}"]) for r in rows) for t in (0,1)))
    print("max |work - ipc| in percentage points",
          max(abs(float(r["work_pct"])-float(r["retired_pct"])) for r in rows))
    print("max |weighted - ipc| in percentage points",
          max(abs(float(r["weighted_pct"])-float(r["retired_pct"])) for r in rows))


if __name__ == "__main__":
    main()
