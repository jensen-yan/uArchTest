"""Run matched, reversed Zen 4 instruction-source controls on quiet cores."""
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

from kernels import NAMES, geometry

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent/"frontend"))
from run import snapshot, place, topology

BIN = ROOT/"build/decode"
PROFILE = ("shape", "target", "peer", "location", "cmask")
PLACES = ("cpu", "sibling", "other", "other_sib")
COUNTERS = ("done", "cpu_ns", "roi_ns", "switches", "enabled", "running", "cycles",
            "instr", "decoder", "oc", "extra")
RAW = COUNTERS + tuple("peer_" + c for c in COUNTERS)
SOURCES = ("Makefile", "decode.c", "kernels.py", "campaign.py", "../frontend/run.py",
           "../frontend/generate.py")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def grid():
    for shape, target in NAMES:
        for mask in range(8 if shape == "main" else 1):
            yield shape, target, "idle", "idle", mask
            for peer in ([target] if target == "flat" else ["aligned", "shifted"]):
                yield shape, target, peer, "smt", mask
                if mask == 0:
                    yield shape, target, peer, "other", mask


def reasons(row, opts):
    """Recheck numerical quality against the recorded intervals."""
    reject = []
    n, jumps = geometry((row["shape"], row["target"]))
    if row["roi_ns"] < opts["min_ns"]:
        reject.append("too_short")
    if row["done"] != opts["ops"] // n:
        reject.append("bad_length")
    if row["location"] == "idle":
        if any(row["peer_" + key] for key in COUNTERS):
            reject.append("active_peer")
    else:
        limit = 1.01 if row["location"] == "smt" else 1.05
        if not row["roi_ns"] <= row["peer_roi_ns"] <= row["roi_ns"] * limit:
            reject.append("peer_window")
        if row["location"] == "smt" and abs(row["peer_cycles"]-row["cycles"]) > 0.01*row["cycles"]:
            reject.append("unequal_cycles")
    for prefix in ([""] if row["location"] == "idle" else ["", "peer_"]):
        if row[prefix+"switches"]:
            reject.append(prefix+"descheduled")
        if row[prefix+"enabled"] != row[prefix+"running"] or not row[prefix+"running"]:
            reject.append(prefix+"pmu")
        if row[prefix+"cycles"] <= 0 or row[prefix+"done"] <= 0 or row[prefix+"cpu_ns"] <= 0:
            reject.append(prefix+"no_progress")
        # One iteration has five direct jumps on six-block streams,
        # plus DEC, JZ, CMP and JE. The last target lap skips two of these.
        expected = (n+jumps+4) * row[prefix+"done"]
        if abs(row[prefix+"instr"] - expected) > 256:
            reject.append(prefix+"bad_instr")
        if row[prefix+"decoder"] + row[prefix+"oc"] == 0:
            reject.append(prefix+"no_source")
    for field in PLACES:
        if row[field] is None:
            continue
        if row[field+"_pre_ticks"] or not 0 <= row[field+"_pre"] < row["quiet_ns"]*0.015+100000:
            reject.append(field+"_prebusy")
        own = 0
        if field == "cpu":
            own = row["cpu_ns"]
        elif (field == "sibling" and row["location"] == "smt") or field == "other":
            own = row["peer_cpu_ns"]
        tolerance = (800000 if own else 50000) + 0.01 * row["roi_ns"]
        if abs(row[field+"_busy"] - own) > tolerance or (not own and row[field+"_ticks"]):
            reject.append(field+"_busy")
    return reject


def measure(cfg, rep, attempt, opts, cores, rng, swap, fixed=None):
    shape, target, peer, loc, mask = cfg
    a, ta = snapshot()
    t0 = time.monotonic_ns()
    time.sleep(opts["quiet_ms"]/1000)
    b, tb = snapshot()
    quiet_ns = time.monotonic_ns() - t0
    quiet = {c for c in b if ta[c] == tb[c] and 0 <= b[c] - a[c] < quiet_ns * 0.015 + 100000}
    cpus = fixed or place(cores, quiet, swap, loc, rng)
    if not cpus or not set(cpus) - {None} <= quiet:
        return None
    cpu, sib, other, _ = cpus
    layout = rep % 2
    n, _ = geometry((shape, target))
    index = NAMES.index((shape, target)) + layout*len(NAMES)
    second = -1 if peer == "idle" else NAMES.index((shape, peer)) + (1-layout)*len(NAMES)
    cmd = [BIN, cpu, other if loc == "other" else sib, index, second, opts["ops"]//n, mask]
    stamp = datetime.now(timezone.utc).isoformat()
    out = subprocess.check_output(list(map(str, cmd)), text=True, timeout=3)
    c, tc = snapshot()
    row = dict(zip(PROFILE, cfg))
    row.update(utc=stamp, rep=rep, attempt=attempt, layout=layout, swap=swap, quiet_ns=quiet_ns)
    row.update(zip(RAW, map(int, out.strip().split(",")), strict=True))
    for field, i in zip(PLACES, cpus):
        row[field] = i
        row[field+"_pre"] = None if i is None else b[i]-a[i]
        row[field+"_pre_ticks"] = None if i is None else tb[i]-ta[i]
        row[field+"_busy"] = None if i is None else c[i]-b[i]
        row[field+"_ticks"] = None if i is None else tc[i]-tb[i]
    row["reject"] = "|".join(reasons(row, opts))
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--socket", type=int, default=1)
    p.add_argument("--exclude", nargs="*", type=int, default=[124,125,126])
    p.add_argument("--ops", type=int, default=32000000)
    p.add_argument("--quiet-ms", type=int, default=20)
    p.add_argument("--min-ns", type=int, default=1000000)
    p.add_argument("--reps", type=int, default=8)
    p.add_argument("--seed", type=int, default=441)
    p.add_argument("--attempts", type=int, default=200)
    args = p.parse_args()
    if args.ops < 12288 or args.reps < 2 or args.reps % 2 or args.quiet_ms < 1000/os.sysconf("SC_CLK_TCK"):
        p.error("need >=12288 ops, positive even reps, and >=1 tick quiet interval")
    opts = {**vars(args), "output": str(args.output)}
    cores = {k:v for k,v in topology(args.socket).items() if set(k).isdisjoint(args.exclude)}
    if not cores:
        p.error("No eligible cores")
    args.output.mkdir(parents=True, exist_ok=False)
    raw_path = args.output/"raw.csv"
    meta = dict(utc=datetime.now(timezone.utc).isoformat(), argv=sys.argv, options=opts,
                hostname=platform.node(), kernel=platform.release(),
                cpuinfo=next(c for c in Path("/proc/cpuinfo").read_text().split("\n\n")
                             if c and int(c.splitlines()[0].split(":")[-1]) == min(cores)[0]),
                topology={f"{a},{b}": llc for (a,b),llc in cores.items()},
                binary_sha256=digest(BIN), sources={name:digest(ROOT/name) for name in SOURCES},
                compiler=subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
                nmi_watchdog=Path("/proc/sys/kernel/nmi_watchdog").read_text().strip())
    (args.output/"host.json").write_text(json.dumps(meta, indent=2)+"\n")
    configs = list(grid())
    print(f"{len(configs)} conditions x {args.reps} reversed pairs", flush=True)
    rng = random.Random(args.seed)
    writer = None
    with raw_path.open("x", newline="") as out:
        for rep in range(args.reps):
            rng.shuffle(configs)
            for cfg in configs:
                for attempt in range(1, opts["attempts"]+1):
                    swap = rng.randrange(2)
                    first = measure(cfg, rep, attempt, opts, cores, rng, swap)
                    if first is None:
                        continue
                    if writer is None:
                        writer = csv.DictWriter(out, fieldnames=first, lineterminator="\n")
                        writer.writeheader()
                    if first["reject"]:
                        writer.writerow(first)
                        continue
                    reverse = (first["sibling"], first["cpu"], first["other_sib"], first["other"])
                    second = measure(cfg, rep, attempt, opts, cores, rng, 1-swap, reverse)
                    if not second or second["reject"]:
                        first["reject"] = "unpaired"
                    writer.writerow(first)
                    if second:
                        writer.writerow(second)
                    out.flush()
                    if not first["reject"]:
                        break
                else:
                    raise RuntimeError(("too many busy samples", cfg))
            print(f"Completed round {rep+1}", flush=True)


if __name__ == "__main__":
    main()
