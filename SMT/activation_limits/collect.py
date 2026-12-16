"""Measure both target directions with the same kernel, shuffle and retry complete pairs."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import subprocess
import sys
import time
from plan import schedule
from quality import reject
from verify import verify

ROOT = Path(__file__).resolve().parent
BIN = ROOT / "build/activation"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent / "scripts"))
from run import topology, pick, usage, snapshot, ticks, stamp


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def one(setup, case, seed, rep, attempt):
    cpu, sibling = setup["cpu"], setup["peer_cpu"]
    order, n, group, kind = case
    before, ticks0, start_cpu = snapshot(), ticks(), usage()
    start = time.monotonic_ns()
    args = [BIN, cpu, sibling, n, order, group, seed, kind]
    s = subprocess.check_output(list(map(str, args)), text=True, timeout=5)
    wall = time.monotonic_ns() - start
    child, after, ticks1 = usage() - start_cpu, snapshot(), ticks()
    row = dict(**setup, utc=stamp(), kind=kind, n=n, order=order, group=group, seed=seed, rep=rep,
               attempt=attempt, wall_ns=wall, child_ns=child, sample=json.loads(s),
               busy_ns=[after[i] - before[i] for i in (cpu,sibling)],
               busy_ticks=[ticks1[i] - ticks0[i] for i in (cpu,sibling)])
    row["reject"] = reject(row)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--seed", type=int, default=678192)
    p.add_argument("--cores", type=int, nargs="+", default=list(range(96,103)))
    p.add_argument("--control", type=int, default=103)
    args = p.parse_args()
    pool = topology(1, args.cores)
    if args.reps < 1 or not pool or args.control not in os.sched_getaffinity(0) or any(
            args.control in pair for pair, _ in pool):
        p.error("need eligible socket 1 sibling pairs and a separate controller")
    os.sched_setaffinity(0, {args.control})
    cpuinfo = next(block for block in Path("/proc/cpuinfo").read_text().split("\n\n")
                   if block and int(block.splitlines()[0].split(":")[-1]) == pool[0][0][0])
    model = {k.strip():v.strip() for line in cpuinfo.splitlines() if ":" in line
             for k,v in [line.split(":",1)]}
    if (model["vendor_id"], model["cpu family"], model["model"]) != ("AuthenticAMD","25","17"):
        p.error("raw events validated only on AMD family 19h model 11h")
    rng = random.Random(args.seed)
    cases = list(schedule(args.smoke))
    out = args.out
    out.mkdir(parents=True, exist_ok=False)
    sources = ["activation.patch", "../activation/activation.c", "Makefile", "plan.py", "quality.py", "collect.py", "verify.py",
               "../native/generate.py", "../native/probe.c", "../scripts/run.py"]
    manifest = dict(utc=stamp(), argv=sys.argv, reps=args.reps, seed=args.seed,
                    controller=args.control, socket=1, pool=pool, smoke=args.smoke,
                    hostname=platform.node(), kernel=platform.release(), cpuinfo=cpuinfo,
                    compiler=subprocess.check_output(["cc","--version"],text=True).splitlines()[0],
                    nmi_watchdog=Path("/proc/sys/kernel/nmi_watchdog").read_text().strip(),
                    source_sha256={k:digest(ROOT/k) for k in sources}, binary_sha256=digest(BIN),
                    pre_ms=20, ticks_per_sec=os.sysconf("SC_CLK_TCK"))
    (out / "host.json").write_text(json.dumps(manifest, indent=2)+"\n")
    with gzip.open(out / "objdump.txt.gz", "wt") as f:
        f.write(verify(BIN))
    used = {}
    count = 0
    with gzip.open(out / "samples.jsonl.gz", "xt") as f:
        for rep in range(args.reps):
            rng.shuffle(cases)
            for case in cases:
                seed = rng.randrange(1, 2**31)
                previous = used.setdefault(case, set())
                for attempt in range(1,101):
                    d = rng.randrange(2)
                    unused = [entry for entry in pool if entry[0][0] not in previous]
                    setup = pick(unused if unused and attempt <= 2 else pool, False, d, rng, 20)
                    if not setup:
                        continue
                    a = one(setup, case, seed, rep, attempt)
                    rows = [a]
                    if not a["reject"]:
                        same = [entry for entry in pool if a["cpu"] in entry[0]]
                        reverse = pick(same, False, 1-d, rng, 20)
                        if reverse:
                            rows.append(one(reverse, case, seed, rep, attempt))
                        if not reverse or rows[-1]["reject"]:
                            a["reject"] = ["unpaired"]
                    for r in rows:
                        f.write(json.dumps(r, separators=(",", ":"))+"\n")
                    f.flush()
                    count += len(rows)
                    if not a["reject"]:
                        previous.add(min(a["cpu"],a["peer_cpu"]))
                        break
                else:
                    raise RuntimeError(f"no clean pair for {case}")
            print(f"Round {rep+1}, {2*len(cases)*(rep+1)} accepted of {count}", flush=True)
    if manifest["binary_sha256"] != digest(BIN) or any(
            digest(ROOT/k) != v for k,v in manifest["source_sha256"].items()):
        raise ValueError("probe sources or binary changed during acquisition")


if __name__ == "__main__":
    main()
