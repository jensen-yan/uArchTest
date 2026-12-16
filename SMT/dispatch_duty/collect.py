"""Control the sibling's demand while keeping the target's binary fixed."""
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

from streams import BASE, SLOTS, STREAMS

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent/"frontend"))
from run import snapshot, place, topology

BIN = ROOT / "build/duty"
PROFILE = ("op", "n", "pattern", "location", "group")
FIELDS = ("done", "cpu_ns", "start", "end", "switches", "faults", "roi_ns",
          "enabled", "running", "cycles", "instr")
EVENTS = {"rate": ("dispatch", "ge1", "rise1"), "src": ("decoder", "oc", "ge6")}
PLACES = ("cpu", "sibling", "other", "other_sib")
SOURCES = ("Makefile", "duty.c", "streams.py", "collect.py", "../frontend/run.py",
           "../frontend/generate.py", "../frontend/verify.py")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def grid():
    for group in EVENTS:
        yield ("idle", 0, "none", "idle", group)
        for spec in STREAMS:
            op, n, pattern = spec
            yield (*spec, "smt", group)
            if (spec == BASE or pattern == "flat" or
                    (op in ("fence", "pause") and n in (12, 384) and pattern == "even") or
                    (op == "add" and n in (384, 768) and pattern == "even")):
                yield (*spec, "other", group)


def laps(op, n, opts):
    # Long runs of PAUSE can leave a full slow lap after the stop notification.
    return opts["laps"] * (2 if op == "pause" and n >= 96 else 1)


def reasons(row, opts):
    bad = []
    loc = row["location"]
    if row["done"] != laps(row["op"], row["n"], opts) or row["roi_ns"] < opts["min_ns"]:
        bad.append("short")
    if loc == "idle":
        if any(row["peer_" + k] for k in FIELDS + EVENTS[row["group"]]):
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
        if val("roi_ns") != val("end") - val("start") or not val("done") or not val("cycles"):
            bad.append(pre+"no_progress")
        if not 2.7 <= val("cycles") / max(val("roi_ns"),1) <= 5:
            bad.append(pre+"frequency")
        if abs(val("instr") - val("done") * (SLOTS + 4)) > 256:
            bad.append(pre+"bad_instr")
        if row["group"] == "rate":
            if not (0 <= val("rise1") <= val("ge1") <= val("cycles") and
                    0 < val("ge1") <= val("dispatch") and val("rise1") <= val("cycles")-val("ge1")+2):
                bad.append(pre+"threshold")
        elif not (0 <= val("ge6") <= val("cycles") and val("oc") + val("decoder") > 0):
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
        threshold = (750000 if own else 40000) + row["roi_ns"]*.01
        if abs(row[field+"_busy"]-own) > threshold or (not own and row[field+"_ticks"]):
            bad.append(field+"_busy")
    return bad


def measure(cfg, rep, attempt, opts, cores, rng, swap, fixed=None):
    op, n, pattern, loc, group = cfg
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
    target = layout*len(STREAMS)
    peer = -1 if loc == "idle" else (1-layout)*len(STREAMS) + STREAMS.index((op, n, pattern))
    cmd = [BIN, cpu, other if loc == "other" else sibling, target, peer, laps(op, n, opts), int(group=="src")]
    stamp = datetime.now(timezone.utc).isoformat()
    output = subprocess.check_output(list(map(str,cmd)), text=True, timeout=3)
    c, tc = snapshot()
    row = dict(zip(PROFILE,cfg), utc=stamp, rep=rep, attempt=attempt, layout=layout,
               swap=swap, quiet_ns=interval)
    for prefix in ("","peer_"):
        row.update({prefix+k: None for k in FIELDS+EVENTS["rate"]+EVENTS["src"]})
    fields = [p+k for p in ("","peer_") for k in FIELDS+EVENTS[group]]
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
    p.add_argument("output", type=Path)
    p.add_argument("--socket", type=int, default=1)
    p.add_argument("--exclude", nargs="*", type=int, default=[124,125,126,130,131,133])
    p.add_argument("--laps", type=int, default=49152)
    p.add_argument("--min-ns", type=int, default=1000000)
    p.add_argument("--quiet-ms", type=int, default=20)
    p.add_argument("--reps", type=int, default=4)
    p.add_argument("--seed", type=int, default=12538)
    p.add_argument("--attempts", type=int, default=100)
    args = p.parse_args()
    if (args.laps < 1 or args.reps < 2 or args.reps % 2 or
            args.quiet_ms < 1000/os.sysconf("SC_CLK_TCK") or args.min_ns < 1):
        p.error("need positive laps/min-ns, an even number of reps and >=1 tick quiet interval")
    opts = {**vars(args), "output":str(args.output)}
    cores = {k:v for k,v in topology(args.socket).items() if set(k).isdisjoint(args.exclude)}
    if not cores:
        p.error("No eligible cores")
    args.output.mkdir(parents=True,exist_ok=False)
    meta = dict(utc=datetime.now(timezone.utc).isoformat(), argv=sys.argv, options=opts,
                hostname=platform.node(), kernel=platform.release(),
                cpuinfo=next(c for c in Path("/proc/cpuinfo").read_text().split("\n\n")
                             if c and int(c.splitlines()[0].split(":")[-1]) == min(cores)[0]),
                topology={f"{a},{b}": llc for (a,b),llc in cores.items()},
                binary_sha256=digest(BIN), sources={name:digest(ROOT/name) for name in SOURCES},
                compiler=subprocess.check_output(["cc","--version"],text=True).splitlines()[0],
                nmi_watchdog=Path("/proc/sys/kernel/nmi_watchdog").read_text().strip())
    (args.output/"host.json").write_text(json.dumps(meta,indent=2)+"\n")
    configs = list(grid())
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
