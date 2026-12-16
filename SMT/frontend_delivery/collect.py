"""Collect one sibling pair at a time with reversed directions and quiet checks."""
import argparse
import csv
import hashlib
import json
import os
import platform
import random
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from kernels import ROOT, JUMP, XOR, TARGETS, CC, index, verify, work
from run import snapshot, place, topology

BIN = ROOT / "build/delivery"
PROFILE = ("target", "peer", "group")
FIELDS = ("done", "cpu_ns", "start", "end", "switches", "faults", "roi_ns",
          "enabled", "running", "cycles", "instr")
EVENTS = {"src": {"decoder":0x01aa, "oc":0x02aa, "miss":0xc3},
          "rate": {"taken":0xc4, "dispatch":0x07aa, "ge1":0x010007aa}}
PLACES = ("cpu","sibling","other","other_sib")
SOURCES = ("Makefile","kernels.py","delivery.c","collect.py","../frontend/run.py",
           "../frontend/verify.py","../frontend/generate.py")
ANCHORS = (JUMP,"s16x2n5",XOR)


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def grid(scope):
    for name in [*TARGETS,*CC]:
        if scope == "pilot" and name not in (*ANCHORS,"cc0","cc4","cc8"):
            continue
        peers = ["idle","p1","p768"]
        if name.startswith(("s16x2","s32x2","flat")):
            peers += ["alu","same"]
        if name in ANCHORS:
            peers += ["p8","p64","p384x","away_p1","away_p768"]
            if name != JUMP:
                peers.append(JUMP)
            if name != XOR:
                peers.append(XOR)
        for peer in peers:
            for group in EVENTS:
                yield name,peer,group


def location(peer):
    return "idle" if peer == "idle" else "other" if peer.startswith("away_") else "smt"


def other_name(target, peer):
    return target if peer == "same" else peer.removeprefix("away_")


def laps(name,opts):
    # Aim for at least opts['cycles'] ideal cycles at 1 taken/cycle, 6 ops/cycle.
    n,b = work(name)
    return (opts["cycles"]*6 + max(n,6*b)-1)//max(n,6*b)


def reasons(row, opts):
    bad = []
    loc = location(row["peer"])
    if row["done"] != laps(row["target"],opts) or row["roi_ns"] < opts["min_ns"]:
        bad.append("short")
    if loc == "idle":
        if any(row["peer_" + k] for k in (*FIELDS,*EVENTS[row["group"]])):
            bad.append("active_peer")
    else:
        if row["peer_start"] > row["start"] or row["peer_end"] < row["end"]:
            bad.append("no_bracket")
        if row["peer_roi_ns"] > row["roi_ns"] * (1.01 if loc == "smt" else 1.03):
            bad.append("peer_window")
        if loc == "smt" and abs(row["peer_cycles"]-row["cycles"]) > row["cycles"]*.01:
            bad.append("peer_cycles")
    for pre in (("",) if loc == "idle" else ("", "peer_")):
        def val(key):
            return row[pre+key]
        if val("switches"):
            bad.append(pre+"switch")
        if val("faults"):
            bad.append(pre+"fault")
        if val("enabled") != val("running") or not val("running"):
            bad.append(pre+"pmu")
        if val("roi_ns") != val("end")-val("start") or not val("done") or not val("cycles"):
            bad.append(pre+"no_progress")
        if not 1.2 <= val("cycles") / max(val("roi_ns"),1) <= 5:
            bad.append(pre+"frequency")
        name = other_name(row["target"],row["peer"]) if pre else row["target"]
        count, taken = work(name)
        if abs(val("instr") - val("done") * (count + (4 if pre else 2))) > 256:
            bad.append(pre+"bad_instr")
        if row["group"] == "rate":
            if abs(val("taken") - (val("done") * (taken+1)-1)) > 128:
                bad.append(pre+"bad_taken")
            if not 0 < val("ge1") <= min(val("cycles"), val("dispatch")):
                bad.append(pre+"threshold")
        elif val("oc") + val("decoder") <= 0:
            bad.append(pre+"source")
    for field in PLACES:
        if row[field] is None:
            continue
        if row[field+"_pre_ticks"] or not 0 <= row[field+"_pre"] < row["quiet_ns"]*.015:
            bad.append(field+"_prebusy")
        own = 0
        if field == "cpu":
            own = row["cpu_ns"]
        elif (field == "sibling" and loc == "smt") or field == "other":
            own = row["peer_cpu_ns"]
        if abs(row[field+"_busy"]-own) > (750000 if own else 40000) + row["roi_ns"]*.01:
            bad.append(field+"_busy")
        elif not own and row[field+"_ticks"]:
            bad.append(field+"_busy")
    return bad


def measure(cfg, rep, attempt, opts, cores, rng, swap, fixed=None):
    target,peer,group = cfg
    loc = location(peer)
    a, ta = snapshot()
    start = time.monotonic_ns()
    time.sleep(opts["quiet_ms"]/1000)
    b, tb = snapshot()
    interval = time.monotonic_ns()-start
    quiet = {c for c in b if ta[c] == tb[c] and 0 <= b[c] - a[c] < interval*.015}
    cpus = fixed or place(cores, quiet, swap, loc, rng)
    if not cpus or not set(cpus)-{None} <= quiet:
        return None
    cpu, sibling, other, _ = cpus
    layout = rep % 2
    peer_idx = -1 if loc == "idle" else index("p",1-layout,other_name(target,peer))
    cmd = [BIN, cpu, other if loc == "other" else sibling, index("t", layout, target),
           peer_idx, laps(target,opts), CC.get(target,0), *EVENTS[group].values()]
    stamp = datetime.now(timezone.utc).isoformat()
    output = subprocess.check_output(list(map(str,cmd)), text=True, timeout=3)
    c, tc = snapshot()
    row = dict(zip(PROFILE,cfg), utc=stamp, rep=rep, attempt=attempt, layout=layout,
               swap=swap, quiet_ns=interval)
    for prefix in ("","peer_"):
        row.update({prefix+k:None for k in (*FIELDS,*EVENTS["src"],*EVENTS["rate"])})
    fields = [p+k for p in ("","peer_") for k in (*FIELDS,*EVENTS[group])]
    row.update(zip(fields, map(int, output.strip().split(",")), strict=True))
    for field, i in zip(PLACES,cpus):
        row[field] = i
        row[field+"_pre"] = None if i is None else b[i]-a[i]
        row[field+"_pre_ticks"] = None if i is None else tb[i]-ta[i]
        row[field+"_busy"] = None if i is None else c[i]-b[i]
        row[field+"_ticks"] = None if i is None else tc[i]-tb[i]
    row["reject"] = "|".join(reasons(row,opts))
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scope",choices=["pilot","main"])
    p.add_argument("output",type=Path)
    p.add_argument("--socket",type=int,default=1)
    p.add_argument("--control",type=int,default=295)
    p.add_argument("--exclude",nargs="*",type=int,default=[])
    p.add_argument("--cycles",type=int,default=8000000)
    p.add_argument("--min-ns",type=int,default=1000000)
    p.add_argument("--quiet-ms",type=int,default=20)
    p.add_argument("--reps",type=int,default=4)
    p.add_argument("--seed",type=int,default=43570)
    p.add_argument("--attempts",type=int,default=150)
    args = p.parse_args()
    if (args.cycles < 1 or args.reps < 2 or args.reps%2 or args.attempts <= 0 or
            args.quiet_ms < 1000/os.sysconf("SC_CLK_TCK") or args.min_ns < 1):
        p.error("positive cycles/min-ns/attempts, even reps and >=1 tick quiet interval required")
    opts = {**vars(args), "output":str(args.output)}
    cores = {k:v for k,v in topology(args.socket).items()
             if set(k).isdisjoint([*args.exclude,args.control])}
    if not cores:
        p.error("no eligible cores")
    os.sched_setaffinity(0,{args.control})
    pcs = verify(BIN)
    args.output.mkdir(parents=True,exist_ok=False)
    meta = dict(utc=datetime.now(timezone.utc).isoformat(), argv=sys.argv, options=opts,
                hostname=platform.node(), kernel=platform.release(), pcs=pcs, events=EVENTS,
                cpuinfo=next(c for c in Path("/proc/cpuinfo").read_text().split("\n\n")
                             if c and int(c.splitlines()[0].split(":")[-1]) == min(cores)[0]),
                topology={f"{a},{b}": llc for (a,b),llc in cores.items()},
                binary_sha256=digest(BIN), sources={name:digest(ROOT/name) for name in SOURCES},
                compiler=subprocess.check_output(["cc","--version"],text=True).splitlines()[0],
                nmi_watchdog=Path("/proc/sys/kernel/nmi_watchdog").read_text().strip())
    (args.output/"host.json").write_text(json.dumps(meta,indent=2)+"\n")
    configs = list(grid(args.scope))
    rng = random.Random(args.seed)
    print(f"{len(configs)} configurations x {args.reps} reversed pairs",flush=True)
    writer = None
    with (args.output/"raw.csv").open("x",newline="") as f:
        for rep in range(args.reps):
            rng.shuffle(configs)
            for cfg in configs:
                for attempt in range(1,args.attempts+1):
                    swap = rng.randrange(2)
                    first = measure(cfg,rep,attempt,opts,cores,rng,swap)
                    if first is None:
                        continue
                    if writer is None:
                        writer = csv.DictWriter(f,fieldnames=first,lineterminator="\n")
                        writer.writeheader()
                    if first["reject"]:
                        writer.writerow(first)
                        f.flush()
                        continue
                    reverse = (first["sibling"],first["cpu"],first["other_sib"],first["other"])
                    second = measure(cfg,rep,attempt,opts,cores,rng,1-swap,reverse)
                    if not second or second["reject"]:
                        first["reject"] = "unpaired"
                    writer.writerow(first)
                    if second:
                        writer.writerow(second)
                    f.flush()
                    if not first["reject"]:
                        break
                else:
                    raise RuntimeError(("no clean pair",cfg))
            print(f"Completed round {rep+1}",flush=True)


if __name__ == "__main__":
    main()
