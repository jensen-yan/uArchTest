"""Audit the short-chain recordings. Combine two PMU groups at the same PCs."""
import argparse
import csv
import gzip
import json
from pathlib import Path
from statistics import median
from unittest.mock import patch

import analyze
from analyze import require
import short


def dataset(source, check_sources=False):
    with patch.object(analyze, "conditions", short.grid):
        groups, audit, meta, raw = analyze.read_dataset(source)
    require(meta["options"]["name"] == "short", "wrong archive")
    require([tuple(x) for x in meta["cases"]] == short.CASES, "different layout")
    exclude = set(meta["options"]["exclude"])
    require(all(exclude.isdisjoint(map(int, pair.split(","))) for pair in meta["topology"]),
            "excluded pair")
    if check_sources:
        require(meta["sources"] == short.hashes(), "recording source changed")
    for group in groups.values():
        for row in group:
            n, laps = int(row["N"]), int(row["iters"])
            require(abs(int(row["ev2"]) - (n+1)*laps + 1) <= 128, "wrong taken count")
            require(0 <= int(row["brmiss"]) <= int(row["ev2"]), "bad misprediction count")
            require(int(row["ev1"]) >= 0, "negative source count")
            require(int(row["peer_wall_ns"]) <= int(row["roi_ns"]) * 1.01, "peer window")
            require(int(row["peer_loops"]) % (4096//n) == 0, "partial peer batch")
    if (source/"audit.json").exists():
        require(json.loads((source/"audit.json").read_text()) == audit, "audit mismatch")
    return groups, audit, meta, raw


def metrics(row):
    n, laps, cycles = (int(row[k]) for k in ("N","iters","cycles"))
    sites = n*laps
    taken = (n+1)*laps - 1
    values = dict(body=sites/cycles, with_loop=taken/cycles, pmu_taken=int(row["ev2"])/cycles,
                  miss_per_million=int(row["brmiss"])*1e6/taken)
    if row["location"] == "smt":
        ratio = int(row["peer_wall_ns"])/int(row["roi_ns"])
        peer = int(row["peer_loops"])
        values["core_body"] = (sites + n*peer/ratio)/cycles
        # Each completed peer batch has one final untaken backedge.
        peer_taken = (n+1)*peer - peer//(4096//n)
        values["core_with_loop"] = (taken + peer_taken/ratio)/cycles
    return values


def summary(groups):
    for idx,(kind,gap,n) in enumerate(short.CASES):
        for loc in ("idle","smt"):
            def samples(flag):
                case = str(2*idx + flag)
                key = (case,n,"idle",1,loc,0) if loc=="idle" else (case,n,case,n,loc,0)
                return groups[key]
            oc, dec = samples(0), samples(1)
            row = dict(kind=kind, gap=gap, n=n, location=loc, samples=len(oc)+len(dec))
            both = oc+dec
            rates = [metrics(r) for r in both]
            for field in rates[0]:
                vals = [r[field] for r in rates]
                row[field] = median(vals)
                if field in ("with_loop","pmu_taken","core_with_loop"):
                    row[field+"_min"] = min(vals)
                    row[field+"_max"] = max(vals)
            for sub in ("layout","swap"):
                for i in ("0","1"):
                    row["with_loop_"+sub+i] = median(v["with_loop"] for r,v in zip(both,rates)
                                                      if r[sub] == i)
            for layout in (None, "0", "1"):
                suffix = "" if layout is None else "_layout"+layout
                for key,group in (("oc",oc),("decoder",dec)):
                    selected = [r for r in group if layout is None or r["layout"] == layout]
                    row[key+"_per_taken"+suffix] = median(int(r["ev1"])/((n+1)*int(r["iters"])-1)
                                                           for r in selected)
                    row[key+"_with_loop"+suffix] = median(metrics(r)["with_loop"] for r in selected)
                o, d = row["oc_per_taken"+suffix], row["decoder_per_taken"+suffix]
                row["oc_fraction"+suffix] = o/(o+d)
            yield row


def export(dest, source, rows, audit, raw):
    dest.mkdir(parents=True, exist_ok=False)
    (dest/"raw.csv.gz").write_bytes(gzip.compress(raw,mtime=0))
    (dest/"audit.json").write_text(json.dumps(audit,indent=2)+"\n")
    (dest/"host.json").write_bytes((source/"host.json").read_bytes())
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with (dest/"summary.csv").open("w",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=fields,lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k:f"{v:.10g}" if isinstance(v,float) else v for k,v in r.items()})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path)
    p.add_argument("--check-sources",action="store_true")
    p.add_argument("--export",type=Path)
    args = p.parse_args()
    groups,audit,meta,raw = dataset(args.input,args.check_sources)
    rows = list(summary(groups))
    if args.export:
        export(args.export,args.input,rows,audit,raw)
    print(json.dumps(audit,indent=2))
