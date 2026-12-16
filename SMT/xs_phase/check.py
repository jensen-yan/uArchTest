#!/usr/bin/env python3
"""Verify the complete XS ROB execution, delayed entry, and one-shot arbitration changes."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import configparser
import gzip
import hashlib
import json
from pathlib import Path
import re
from phase import HERE, ROOT, FLIPS, check, input_hashes, sha

import analyze as arb
from collect import memory, trace_digest

EVENT = re.compile(arb.EVENT.pattern + rb" u0=(\d+) u1=(\d+) lag0=(\d+) lag1=(\d+) burst=(\d+)")
CONFIG = dict(numThreads=2, numROBEntries=352, CROB_instPerGroup=1, RobCompressPolicy="none",
              numRABEntries=0, smtROBPolicy="DynamicBorrowing", smtBorrowBaseReserveEntries=72,
              smtBorrowDonorReserveEntries=64, smtBorrowDonorHoldCycles=8, decodeWidth=5,
              renameWidth=5, smtNumFetchTargetThreads=2, smtNumPreDispatchThreads=2,
              numPhysIntRegs=224, numPhysFloatRegs=256, smtLSQPolicy="Partitioned",
              smtLSQMode="Independent", smtIQPolicy="Dynamic", smtPregPolicy="Dynamic",
              smtDecodePolicy="MultiPriority", LQEntries=120, SQEntries=64, commitWidth=8,
              enableDispatchStage="false", **{"branchPred.smtNumPredictingThreads": 2,
                                            "icache.tag_load_read_ports": 4})


def config(dest, meta):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    c.read(dest / "config.ini")
    for key, value in CONFIG.items():
        section, _, option = ("system.cpu." + key).rpartition(".")
        check(c[section][option] == str(value), f"config mismatch for {key}")
    check(c["system.cpu_clk_domain"].getint("clock") == meta["ticks"], "CPU clock")
    check(c["system.mem_ctrls"].getint("latency") == meta["latency"]*1000 and
          c["system.mem_ctrls"]["type"] == "SimpleMemory", "memory configuration")
    check(all(c[s].get("prefetcher", "Null") == "Null" for s in c), "prefetcher")
    for t, app in enumerate(meta["pairs"][0].split("-")):
        check(c[f"system.cpu.workload{t}"]["cmd"] == str(dest.parent / (app+".elf")), "wrong guest")
    return hashlib.sha256(json.dumps(dict(c["system.cpu"]), sort_keys=True).encode()).hexdigest()


def events(dest, meta, mode, policy):
    """Replay winner and pointer from boot. Compare the exact pre-flip ROB prefix to orig."""
    ticks, start = meta["ticks"], meta["warm"]
    end = start + meta["cycles"]
    target = FLIPS.get(mode, 0)
    checkpoints = {FLIPS[m] for m in meta["modes"] if m in FLIPS} if mode=="orig" else {target}
    stats = (dest / "stats.txt").read_text()
    counts = dict(re.findall(r"^system\.cpu\.commit\.(\S+)\s+(\d+)\s", stats, re.M))
    retries = int(counts["ROBFull::total"]) - int(counts["smtRestEntryWhileROBFull::samples"])
    trace = gzip.decompress((dest / "rob.gz").read_bytes())
    first = []
    for t, app in enumerate(meta["pairs"][0].split("-")):
        guest = meta["guests"][app]
        pcs = guest["pcs"]
        pc = pcs["loop"]
        n = guest["pad"]
        token = f"Adding inst PC ({pc:#x}=>".encode()
        i = trace.index(token)
        cycle, rem = divmod(int(trace[trace.rfind(b"\n",0,i)+1:i].split(b":")[0]), ticks)
        check(not rem, "LD alignment")
        first.append(cycle)
        # Check every actually inserted prefix PC, not just the ELF's declared entry.
        prior = re.findall(rb"Adding inst PC \(0x([0-9a-f]+)=>.*\n.*\[tid:"+str(t).encode()+
                           rb"\] Now has ", trace[:i])
        check([int(p,16) for p in prior] == list(range(guest["entry"], pcs["_start"]+28, 4))
              and len(prior) == n+7, f"wrong startup {dest}, T{t}")
    turn, total, prev, changed = 0, 0, -1, 0
    roi, certs, counters = {}, {}, Counter()
    cursor = 0
    while (pos := trace.find(b"XSARB", cursor)) != -1:
        head, cursor = trace.rfind(b"\n", 0, pos)+1, trace.index(b"\n", pos)+1
        match = EVENT.fullmatch(trace[head:cursor].strip())
        check(match, "bad arbitration record")
        tick, a, b, pointer, winner, rotate, u, v, l0, l1, burst = map(int, match.groups())
        i, remainder = divmod(tick, ticks)
        total += 1
        check(not remainder and prev < i <= end, f"bad conflict timestamp {dest}")
        check(turn == pointer and not burst, f"pointer changed at {dest} cycle {i}")
        expected = int(b < a)
        if mode == "local":
            expected = turn if u == v else int(v < u)
        elif mode == "rr":
            expected = turn
        elif target == total:
            expected = 1 - expected
        check(winner == expected and rotate == (mode=="rr" or (mode=="local" and u==v)),
              f"wrong decision at {dest} cycle {i}")
        if rotate:
            turn = 1 - winner
        if total == 1:
            first_conflict, first_winner = i, winner
        if total in checkpoints:
            # Every event before this tick is included, including any older XSARB records.
            prefix, tick_tag = head, str(tick).encode()+b": "
            while prefix:
                earlier = trace.rfind(b"\n", 0, prefix-1)+1
                if not trace[earlier:prefix].lstrip().startswith(tick_tag):
                    break
                prefix = earlier
            grants = re.findall(rb"\[tid:(\d)\] Now has (\d+) instructions", trace[prefix:head])
            check(1 <= len(grants) <= 5 and all(int(tid) == winner and
                  int(now) == (u,v)[winner]+k for k,(tid,now) in enumerate(grants,1)),
                  "no pre-flip grant")
            certs[total] = dict(cycle=i, p0=a, p1=b, used0=u, used1=v, winner=winner,
                                before_sha256=hashlib.sha256(memoryview(trace)[:prefix]).hexdigest())
        changed += winner != (b < a)
        if start <= i < end:
            roi[i] = a, b, winner, rotate
            counters.update(won0=int(winner == 0), ties=int(a == b),
                            ties_won0=int(a == b and winner == 0), rotations=rotate,
                            different=int(winner != (b < a)))
        prev = i
    check(retries == total, f"incomplete retry log {dest}")
    if target or mode == "orig":
        check(changed == int(bool(target) and total >= target), "extra winner change")
    meta["certificates"] = certs
    return roi, dict(ld0=first[0], ld1=first[1], skew=first[1]-first[0],
                     first_cycle=first_conflict if total else "", first_win=first_winner if total else "",
                     run_retries=total, run_different=changed, conflicts=len(roi),
                     **{k:counters[k] for k in ("won0","ties","ties_won0","rotations","different")})


def audit(payload):
    base, key, mode, meta = payload
    out = base / key / mode
    dest = out / (meta["pairs"][0]+"-borrow")
    arb.events = events
    row, = arb.pressure(out, mode, meta)
    row = dict(delta=meta["delta"], latency=meta["latency"], layout=meta["layout"], **row,
               **memory(dest, meta["ticks"]), trace_sha256=trace_digest(dest / "rob.gz"))
    return key, row, meta["certificates"], config(dest, meta)


def collate(results, prior):
    reference, checks, points = {}, [], []
    matched = 0
    for key, r, certs, cfg in results:
        mode = r["mode"]
        if mode == "orig":
            reference[key] = r, certs, cfg
        b, saved, cpu = reference[key]
        check(cfg == cpu, "CPU config changed")
        check((r["ld0"], r["ld1"]) == (b["ld0"], b["ld1"]), f"LD entry mismatch {key}")
        if mode in FLIPS:
            n = FLIPS[mode]
            if n <= b["run_retries"]:
                x, y = saved[n], certs[n]
                check(dict(x,winner=1-x["winner"]) == y, f"prefix or flip differs at {key} {n}")
                checks.append(dict(case=r["case"],cycles=r["cycles"],delta=r["delta"],
                                   latency=r["latency"], layout=r["layout"], mode=mode,
                                   nth=n, orig_win=x["winner"], **y))
            else:
                check(r["trace_sha256"] == b["trace_sha256"], "target not reached")
        for k in ("t0","t1","retired"):
            label = "ipc" if k=="retired" else k
            r[label+"_pct"] = round(100 * (r[k]/b[k]-1), 5)
        if not r["delta"] and r["latency"] == 100 and r["layout"] == "same":
            old = prior.get((r["case"],mode,r["cycles"]))
            if old:
                for k in r.keys() & old.keys():
                    check(str(r[k]) == old[k], f"baseline mismatch {key} {mode} {k}")
                matched += 1
        print(key, mode, r["skew"], r["t0"], r["t1"], r["ipc_pct"], flush=True)
        points.append(r)
    return points, checks, matched


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--binary", required=True, type=Path)
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    prior = {(r["case"], r["mode"], int(r["cycles"])):r
             for r in arb.read(ROOT/"xs_arb/data/pressure.csv") if r["policy"]=="borrow"}
    binary_hash = sha(args.binary)
    infos, rows, certs, comparisons = {}, [], [], 0
    with ProcessPoolExecutor(max_workers=args.j) as pool:
        for base in args.runs:
            base = base.resolve()
            meta = json.loads((base/"manifest.json").read_text())
            check(binary_hash == meta["binary_sha256"] and
                  all(meta[k] == v for k,v in input_hashes(base).items()), "input signature mismatch")
            jobs = [(base, key, m, v.copy()) for key,v in meta["points"].items() for m in v["modes"]]
            pts, cert, matched = collate(pool.map(audit,jobs), prior)
            rows.extend(pts)
            certs.extend(cert)
            comparisons += matched
            infos[base.name] = meta
    args.out.mkdir(parents=True)
    arb.write(args.out / "points.csv", rows)
    if certs:
        arb.write(args.out / "flips.csv", certs)
    files = [HERE / "check.py", *(ROOT / "xs_arb" / name for name in ("analyze.py","run.py","collect.py"))]
    summary = dict(baseline_matches=comparisons, validated_flips=len(certs),
                   analysis_sha256={str(f.relative_to(ROOT)):sha(f) for f in files},
                   csv_sha256={f.name:sha(f) for f in args.out.glob("*.csv")}, runs=infos)
    (args.out/"manifest.json").write_text(json.dumps(summary,indent=2)+"\n")
    print(len(rows), "runs,", comparisons, "prior matches,", len(certs), "validated flips")


if __name__ == "__main__":
    main()
