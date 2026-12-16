#!/usr/bin/env python3
"""Pin both workers, rotate placements on noise, and save each sample's controls."""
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

from generate import BRANCHES

ROOT = Path(__file__).resolve().parent
BIN = ROOT / "build/frontend"
SYS = Path("/sys/devices/system/cpu")
RAW = ("cycles", "instr", "ev1", "ev2", "brmiss", "enabled", "running", "roi_ns",
       "switches", "peer_switches", "cpu_ns", "peer_ns", "peer_loops", "peer_wall_ns")
CONDITIONS = ("test", "N", "peer", "M", "location", "same_va")


def snapshot():
    # Per-CPU schedstat runtimes can lag for a long-running task. Also screen
    # pre-existing work in /proc/stat over an interval longer than a user tick.
    ns = {int(v[0][3:]): int(v[7]) for l in Path("/proc/schedstat").read_text().splitlines()
          if l.startswith("cpu") for v in [l.split()]}
    ticks = {int(v[0][3:]): sum(int(v[i]) for i in (1, 2, 3, 6, 7, 8))
             for l in Path("/proc/stat").read_text().splitlines()
             if l.startswith("cpu") and l[3].isdigit() for v in [l.split()]}
    return ns, ticks


def topology(socket):
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        path = SYS / f"cpu{cpu}"
        if int((path / "topology/physical_package_id").read_text()) != socket:
            continue
        bits = int((path / "topology/thread_siblings").read_text().replace(",", ""), 16)
        pair = tuple(i for i in range(bits.bit_length()) if bits & (1 << i))
        if len(pair) == 2 and set(pair) <= os.sched_getaffinity(0):
            cores[pair] = int((path / "cache/index3/id").read_text())
    if not cores:
        raise ValueError("No complete sibling pair")
    return cores


def conditions(name):
    if name in ("study", "smoke", "branches"):
        for kind, gaps in BRANCHES.items():
            if kind == "alu":
                continue
            for gap in gaps:
                representative = gap == 16 or kind == "nt"
                if name == "smoke" and not representative:
                    continue
                yield (kind, gap, "idle", 1, "idle", 0)
                yield (kind, gap, kind, gap, "smt", 0)
                if representative:
                    yield (kind, gap, kind, gap, "other", 0)
                    yield (kind, gap, kind, gap, "smt", 1)
                    yield (kind, gap, "pause", 1, "smt", 0)
                    yield (kind, gap, "alu", 1, "smt", 0)
                    if kind != "nt":
                        yield (kind, gap, "nt", 2, "smt", 0)
        if name == "branches":
            return
    if name == "study":
        for n in (8, 15, 16, 17, 24, 28, 30, 31, 32, 33, 34, 35, 36, 40, 48, 56, 64):
            yield ("ras", n, "idle", 1, "idle", 0)
            for m in (32, 48):
                yield ("ras", n, "ras", m, "smt", 0)
        for n in (16, 24, 31, 32, 33, 34, 40, 48, 64):
            yield ("ras", n, "pause", 1, "smt", 0)
            yield ("ras", n, "hold", 32, "smt", 0)
            yield ("ras", n, "ras", 48, "other", 0)
            yield ("flat", n, "ras", 48, "smt", 0)
            yield ("ras", n, "ras", n, "smt", 1)
        for m in (0, 8, 16, 24, 32, 40, 48, 56, 64):
            # Keep both sides of the candidate N + M = 64 boundary.
            ns = set(range(8, 81, 8)) | {96} | {64 - m + k for k in (-4, -2, -1, 0, 1, 2, 4)}
            if m >= 40:
                ns.update(range(8, 29))
            for n in sorted(ns):
                if n >= 4:
                    if m:
                        yield ("itlb", n, "itlb", m, "smt", 0)
                    else:
                        yield ("itlb", n, "idle", 1, "idle", 0)
        for n in (16, 24, 31, 32, 33, 36, 40, 48, 56, 60, 62, 63, 64, 65, 66, 72, 80, 96):
            yield ("itlb", n, "pause", 1, "smt", 0)
            yield ("itlb", n, "itlb", 32, "other", 0)
            yield ("itlb", n, "compact", 32, "smt", 0)
            yield ("itlb", n, "itlb", n, "smt", 1)
            yield ("compact", n, "itlb", 32, "smt", 0)
    elif name == "smoke":
        for n in (32, 33):
            yield ("ras", n, "ras", 32, "smt", 0)
            yield ("ras", n, "hold", 32, "smt", 0)
        for n in (24, 48, 64, 72):
            yield ("itlb", n, "itlb", 32, "smt", 0)
            yield ("itlb", n, "idle", 1, "idle", 0)
        yield ("flat", 64, "ras", 48, "smt", 0)
        yield ("compact", 64, "itlb", 32, "smt", 0)
        yield ("itlb", 48, "itlb", 32, "other", 0)
    else:
        raise ValueError(name)


def place(cores, idle, swap, location, rng):
    choices = [pair for pair in cores if all(i in idle for i in pair)]
    rng.shuffle(choices)
    for pair in choices:
        cpu, sibling = pair[::(-1 if swap else 1)]
        if location != "other":
            return cpu, sibling, None, None
        others = [p for p in choices if cores[p] == cores[pair] and p != pair]
        if others:
            return cpu, sibling, *others[0][::(-1 if swap else 1)]
    return None


def measure(cfg, rep, attempt, args, cores, rng, layout, swap, fixed):
    test, n, peer, m, location, same_va = cfg
    a, ta = snapshot()
    t0 = time.monotonic_ns()
    time.sleep(args.quiet_ms / 1000)
    b, tb = snapshot()
    quiet_ns = time.monotonic_ns() - t0
    quiet_cpus = {i for i in b if ta[i] == tb[i] and 0 <= b[i] - a[i] < quiet_ns * 0.015 + 100000}
    placement = fixed or place(cores, quiet_cpus, swap, location, rng)
    if not placement or not set(placement) - {None} <= quiet_cpus:
        return None
    cpu, sibling, other, other_sib = placement
    peer_cpu = other if location == "other" else sibling
    iters = args.ops // (128 if test in BRANCHES else n)
    command = [BIN, cpu, peer_cpu, layout, test, n, peer, m, same_va, iters]
    stamp = datetime.now(timezone.utc).isoformat()
    start = time.monotonic_ns()
    metrics = subprocess.check_output(list(map(str, command)), text=True, timeout=3)
    c, tc = snapshot()
    end = time.monotonic_ns()
    row = dict(zip(CONDITIONS, cfg))
    row.update(utc=stamp, rep=rep, attempt=attempt, layout=layout, swap=swap,
               cpu=cpu, sibling=sibling, other=other, other_sib=other_sib,
               iters=iters, quiet_ns=quiet_ns, wall_ns=end-start)
    row.update(zip(RAW, map(int, metrics.strip().split(",")), strict=True))
    reject = []
    for key, i in zip(("cpu", "sibling", "other", "other_sib"), placement):
        busy = own = None
        if i is not None:
            busy = c[i] - b[i]
            own = row["cpu_ns"] if i == cpu else row["peer_ns"] if i == peer_cpu else 0
            if (abs(busy - own) > (800000 if own else 50000) + .01*row["roi_ns"]
                    or (not own and tc[i] != tb[i])):
                reject.append(key + "_busy")
        row[key + "_pre"] = None if i is None else b[i] - a[i]
        row[key + "_pre_ticks"] = None if i is None else tb[i] - ta[i]
        row[key + "_busy"] = busy
        row[key + "_ticks"] = None if i is None else tc[i] - tb[i]
    if row["switches"] or row["peer_switches"]:
        reject.append("descheduled")
    if row["running"] != row["enabled"] or row["running"] == 0:
        reject.append("pmu")
    if row["roi_ns"] < args.min_ns:
        reject.append("too_short")
    if test in ("ras", "flat"):
        # A single measurement call returns to C after completing all the nested calls.
        if not 1 <= row["ev1"] - n * iters <= 5:
            raise ValueError(("RET count mismatch", row))
        expected = (2*n + 2) * iters
    elif test in BRANCHES:
        # Exactly 128 body branches plus a JNZ each lap. The loop falls
        # through once. TestCC also retires one TEST instruction per site.
        expected = (258 if test == "testcc" else 130) * iters
        taken = (1 if test == "nt" else 129) * iters - 1
        if abs(row["ev1"] - 129*iters) > 128 or abs(row["ev2"] - taken) > 128:
            raise ValueError(("branch count mismatch", row))
        if peer in BRANCHES and row["peer_wall_ns"] > 1.01 * row["roi_ns"]:
            reject.append("peer_window")
    else:
        expected = (n + 2) * iters
    if abs(row["instr"] - expected) > 256:
        raise ValueError(("instruction count mismatch", row))
    row["reject"] = "|".join(reject)
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("name", choices=("smoke", "study", "branches"))
    p.add_argument("output", type=Path)
    p.add_argument("--socket", type=int, default=1)
    p.add_argument("--ops", type=int, default=8000000)
    p.add_argument("--quiet-ms", type=int, default=20)
    p.add_argument("--min-ns", type=int, default=1000000)
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--seed", type=int, default=971)
    p.add_argument("--exclude", type=int, nargs="*", default=[], help="skip cores containing these CPUs")
    args = p.parse_args()
    if args.ops < 128 or args.reps < 1 or args.quiet_ms < 1000 / os.sysconf("SC_CLK_TCK"):
        p.error("positive repetitions, >=128 ops and >=1 tick quiet interval required")
    cores = {k: v for k, v in topology(args.socket).items() if set(k).isdisjoint(args.exclude)}
    if not cores:
        p.error("No eligible sibling pair")
    rng = random.Random(args.seed)
    args.output.mkdir(parents=True, exist_ok=False)
    meta = dict(utc=datetime.now(timezone.utc).isoformat(), argv=sys.argv,
                options={**vars(args), "output": str(args.output)},
                hostname=platform.node(), kernel=platform.release(),
                cpuinfo=next(c for c in Path("/proc/cpuinfo").read_text().split("\n\n")
                             if c and int(c.splitlines()[0].split(":")[-1]) == min(cores)[0]),
                topology={f"{a},{b}": llc for (a,b),llc in cores.items()},
                binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                sources={f.name:hashlib.sha256(f.read_bytes()).hexdigest()
                         for f in (ROOT/"frontend.c", ROOT/"generate.py", ROOT/"Makefile", ROOT/"run.py")},
                compiler=subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
                nmi_watchdog=Path("/proc/sys/kernel/nmi_watchdog").read_text().strip())
    (args.output / "host.json").write_text(json.dumps(meta, indent=2) + "\n")
    cfgs = list(conditions(args.name))
    writer = None
    print(f"{len(cfgs)} points x {args.reps} repetitions", flush=True)
    with (args.output / "raw.csv").open("x", newline="") as f:
        for rep in range(args.reps):
            rng.shuffle(cfgs)
            for cfg in cfgs:
                layout = rep % 2
                # A repetition consists of a matched pair on the same physical
                # core. Reverse the target CPU and (if present) the peer CPU.
                for attempt in range(1, 81):
                    swap = rng.randrange(2)
                    row = measure(cfg, rep, attempt, args, cores, rng, layout, swap, None)
                    if not row:
                        continue
                    if not writer:
                        writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                        writer.writeheader()
                    if row["reject"]:
                        writer.writerow(row)
                        continue
                    reverse = (row["sibling"], row["cpu"], row["other_sib"], row["other"])
                    rev = measure(cfg, rep, attempt, args, cores, rng, layout, 1-swap, reverse)
                    if not rev or rev["reject"]:
                        row["reject"] = "unpaired"
                    writer.writerow(row)
                    if rev:
                        writer.writerow(rev)
                    f.flush()
                    if not row["reject"]:
                        break
                else:
                    raise RuntimeError(("too many busy samples", cfg))
            print(f"Completed round {rep + 1}", flush=True)


if __name__ == "__main__":
    main()
