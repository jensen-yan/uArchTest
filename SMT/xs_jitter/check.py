#!/usr/bin/env python3
"""Audit the jitter traces and publish compact per-run and per-guest tables."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
from pathlib import Path
import re
import resource
import subprocess

from jitter import HERE, ROOT, check, policy, schedule, sha, spacing, verify_mode
from mixed import mixed_schedule


def write(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def replay(job):
    base, key, mode, case, meta, fingerprint = job
    root = base / key / mode
    dest = root / (case["pair"] + "-fixed")
    verify_mode(dest, mode)
    cfg = (dest / "config.ini").read_text()
    digest = hashlib.sha256(cfg.replace(str(root)+"/", "./").encode()).hexdigest()
    cmd = [base / "replay", dest / "rob.gz", mode]
    cmd.extend(str(meta[k]) for k in ("warm","cycles","ticks"))
    means, periods = [], []
    for t, app in enumerate(case["pair"].split("-")):
        g = case["guests"][app]
        guest = root / (app+".elf")
        check(guest.resolve() == base/"guests"/g["file"] and sha(guest) == g["sha256"],
              "guest file changed")
        check(f"[system.cpu.workload{t}]\ntype=Process\ncmd={guest}\n" in cfg, "wrong guest order")
        k = case["k"]
        if k=="12x16":
            k = 12 if app[0]=="a" else 16
        periods.append(k)
        check(g["gaps"] == spacing(int(app[1:]), k, case["amp"], case[app[0]]) and
              g["mean"] == int(app[1:]) and len(g["loads"]) == k, "spacing sequence")
        pcs = g["loads"] + [g["loop_end"]+4]
        check([(q-p)//4-1 for p,q in zip(pcs, pcs[1:])] == g["gaps"], "spacing PCs")
        cmd.extend(map(str, [g["_start"], g["loop_end"], g["mean"], k,
                            *sum(zip(g["loads"],g["gaps"]),())]))
        means.append(g["mean"])
    cache = dest/"replay.json"
    hashes = [fingerprint, mode, key, sha(dest/"rob.gz"), sha(dest/"stats.txt"), digest]
    if cache.exists():
        cached = json.loads(cache.read_text())
        if cached["hashes"] == hashes:
            return cached["row"]
    info = json.loads(subprocess.check_output(cmd, timeout=90))
    stats = (dest / "stats.txt").read_text()
    values = dict(re.findall(r"^(\S+)\s+(\d+)\s", stats, re.M))

    def count(key):
        return int(values["system.cpu." + key])

    end = (meta["warm"]+meta["cycles"])*meta["ticks"]
    check(stats.count("Begin Simulation Statistics") == 1 and
          int(values["finalTick"]) == int(values["simTicks"]) == end, "measurement window")
    check(not count("commit.branchMispredicts::total"), f"misprediction {dest}")
    retries = count("commit.ROBFull::total") - count("commit.smtRestEntryWhileROBFull::samples")
    if mode == "stock":
        check(not info["run_retries"], "unexpected instrumentation")
        info.update(run_retries=retries, conflicts="", won0="", rotations="", different="")
    else:
        check(retries == info["run_retries"], "missing or extra conflict")
    for t in (0,1):
        check(count(f"commit.committedInstType_{t}::MemRead") == info[f"all_ld{t}"] and
              count(f"commit.instsCommitted::{t}") == info[f"all_inst{t}"] and
              count(f"commit.branches::{t}") == info[f"all_br{t}"], f"retire count {dest}")
        check((info[f"all_inst{t}"]-7)//(periods[t]*(means[t]+1)) == info[f"all_br{t}"]-1,
              f"loop branch count {dest}")
    # Independently check that every data demand access missed at each level.
    caches = ["cpu.dcache", "l3", *(f"l2_wrappers.slices{x}.inner_cache" for x in range(4))]
    for cache_name in caches:
        hits = [int(values[f"system.{cache_name}.demand{x}::cpu.data"]) for x in ("Accesses","Misses")]
        check(hits[0] == hits[1] > 0, f"data hit in {cache_name} {dest}")
    dc = count("dcache.demandMisses::cpu.data")
    l3 = int(values["system.l3.demandMisses::cpu.data"])
    check(0 <= dc-info["all_ld0"]-info["all_ld1"] <= 6 and 0 <= dc-l3 <= 6,
          f"data miss count {dest}")
    work = info["t0"] + info["t1"]
    retired = info["inst0"] + info["inst1"]
    weighted = sum(info[f"t{t}"] * (means[t]+1) for t in (0,1))
    check(abs(weighted-retired) <= 2*sum(means), "instruction/work accounting")
    row = dict(case=key, pair=case["pair"], k=case["k"], amp=case["amp"], a=case["a"], b=case["b"],
               mode=mode, warm=meta["warm"], cycles=meta["cycles"], work=work, retired=retired,
               ipc=round(retired/meta["cycles"], 7), weighted=weighted, **info,
               branch_misses=0, ic_misses=count("icache.demandMisses::cpu.inst"), dc_misses=dc,
               l3_misses=l3, dc_miss_ticks=count("dcache.demandMissLatency::cpu.data"),
               config_sha256=digest)
    temp = cache.with_suffix(".part")
    temp.write_text(json.dumps(dict(hashes=hashes, row=row)))
    temp.replace(cache)
    print(key, mode, row["t0"], row["t1"], flush=True)
    return row


def compare(rows):
    refs = {r["case"]: r for r in rows if r["mode"]=="orig"}
    for r in rows:
        b = refs[r["case"]]
        check(r["config_sha256"] == b["config_sha256"], "config changed across modes")
        if r["mode"]=="stock" or not b["run_retries"]:
            for field in r.keys() - {"mode","conflicts","won0","rotations","different"}:
                check(r[field]==b[field], f"unexpected divergence {r['case']} {field}")
        for k in ("work","t0","t1","retired","weighted"):
            r[k+"_pct"] = round(100*(r[k]/b[k]-1), 5)
        for i in range(1,5):
            def q(row):
                return row[f"q{i}_t0"] + row[f"q{i}_t1"]
            r[f"q{i}_pct"] = round(100*(q(r)/q(b)-1), 5)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--partial", action="store_true", help="development only, skip unfinished cases")
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))
    base = args.run.resolve()
    meta = json.loads((base/"manifest.json").read_text())
    check(meta["config_revision"]==policy.REV and meta["policies"]==dict(fixed=[72,72]) and
          meta["ticks"]==333, "configuration")
    if not args.partial:
        check((base/"complete").read_text().strip()==sha(base/"manifest.json"), "incomplete run")
    for name, expected in meta["sha256"].items():
        if name not in ("stock","patched"):
            path = base/"configs/example/se.py" if name=="se" else ROOT/name
            check(sha(path)==expected, f"source changed {path}")
    subprocess.run(["g++", "-std=c++20", "-Wall", "-Wextra", "-O3", HERE/"replay.cc",
                    "-o", base/"replay", "-lcrypto", "-lz"], check=True)
    sources = {p.name:sha(p) for p in (HERE/"check.py", HERE/"replay.cc")}
    fingerprint = sha(base/"manifest.json") + "".join(sources.values())
    jobs, guests = [], {}
    cases = meta.pop("cases")
    generator = mixed_schedule if "xs_jitter/mixed.py" in meta["sha256"] else schedule
    plans = {"{pair}-k{k}-d{amp}-s{a}_{b}".format(**c): c for c in generator()}
    for key, c in cases.items():
        check({k:v for k,v in c.items() if k!="guests"} == plans[key], "case changed")
        if args.partial and not all((base/key/m/(c["pair"]+"-fixed")/"stats.txt").is_file() and
                                    "because simulate() limit reached" in
                                    (base/key/m/(c["pair"]+"-fixed")/"run.log").read_text()
                                    for m in c["modes"]):
            continue
        jobs.extend((base,key,m,c,meta,fingerprint) for m in c["modes"])
        for g in c["guests"].values():
            check(guests.setdefault(g["file"], g) == g, "inconsistent guest")
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        rows = list(pool.map(replay, jobs))
    compare(rows)
    args.out.mkdir(parents=True, exist_ok=args.partial)
    write(args.out/"points.csv", rows)
    write(args.out/"guests.csv", [{**g, "loads":" ".join(map(hex,g["loads"])),
                                   "gaps":" ".join(map(str,g["gaps"]))} for g in guests.values()])
    info = dict(**meta, partial=args.partial, checked_runs=len(rows), guests=len(guests),
                cases=sum(r["mode"]=="orig" for r in rows), stock=sum(r["mode"]=="stock" for r in rows),
                analysis_sha256=sources, raw_manifest_sha256=sha(base/"manifest.json"),
                points_sha256=sha(args.out/"points.csv"), guests_sha256=sha(args.out/"guests.csv"))
    (args.out/"manifest.json").write_text(json.dumps(info, indent=2)+"\n")
    print(info, flush=True)


if __name__ == "__main__":
    main()
