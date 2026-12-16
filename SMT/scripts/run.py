#!/usr/bin/env python3
"""Run one physical-core experiment at a time, keeping rejected rows too."""
import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import subprocess
import sys
import time

from experiments import PLANS, extra_sources, binary

ROOT = Path(__file__).resolve().parents[1]
SYS = Path("/sys/devices/system/cpu")
PROBE = ROOT / "build/probe"


def stamp():
    return datetime.now(timezone.utc).isoformat()


def cpu_list(spec):
    out = []
    for span in spec.strip().split(","):
        lo, _, hi = span.partition("-")
        out.extend(range(int(lo), int(hi or lo) + 1))
    return out


def topology(socket, cores):
    allowed = os.sched_getaffinity(0)
    result = []
    for cpu in sorted(allowed):
        base = SYS / f"cpu{cpu}"
        if int((base / "topology/physical_package_id").read_text()) != socket:
            continue
        sib = sorted(cpu_list((base / "topology/thread_siblings_list").read_text()))
        if len(sib) != 2 or cpu != sib[0] or sib[1] not in allowed:
            continue
        if cores and cpu not in cores:
            continue
        llc = (base / "cache/index3/shared_cpu_list").read_text().strip()
        result.append((sib, llc))
    return result


def snapshot():
    with open("/proc/schedstat") as s:
        return {int(f[0][3:]): int(f[7]) for line in s if line.startswith("cpu")
                for f in [line.split()]}


def ticks():
    # schedstat may account a runnable task only when it finally switches
    # out. CPU time in /proc/stat keeps ticking during that interval.
    with open("/proc/stat") as s:
        return {int(f[0][3:]): sum(map(int, f[1:4] + f[6:9])) for line in s
                if line.startswith("cpu") and line[3].isdigit() for f in [line.split()]}


def usage():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return round((r.ru_utime + r.ru_stime) * 1e9)


def pick(allowed, other, direction, rng, pre_ms, prefer=None, used=()):
    # Keep both contexts idle before starting. For cross-core controls keep
    # all four idle, and use two distinct cores from the same L3 domain.
    a, j = snapshot(), ticks()
    start = time.monotonic_ns()
    time.sleep(pre_ms / 1000)
    b, k = snapshot(), ticks()
    interval = time.monotonic_ns() - start
    pre = {i: b[i] - a[i] for pair, _ in allowed for i in pair}
    quiet = [(p, llc) for p, llc in allowed if
             all(pre[i] < interval * .015 and j[i] == k[i] for i in p)]
    rng.shuffle(quiet)
    quiet.sort(key=lambda x: (x[0][0] != prefer, x[1] in used))
    for p, llc in quiet:
        q = next((k for k, l in quiet if l == llc and k != p), None) if other else p
        if q:
            cpus = sorted(set(p + q))
            return dict(cpu=p[direction], peer_cpu=q[1 - direction], llc=llc,
                        pre_ns={i: pre[i] for i in cpus}, pre_elapsed_ns=interval,
                        pre_ticks={i: k[i] - j[i] for i in cpus},
                        quiet=len(quiet))
    return None


def reject(row, min_ghz):
    if row.get("error"):
        return ["exec"]
    data = row["sample"]
    a = data["a"]
    b = data.get("b")
    reasons = []
    if b and (a["start_ns"] < b["start_ns"] or a["end_ns"] > b["end_ns"]):
        reasons.append("bracket")
    if b and b["ring_len"] and b["iters"] >= b["ring_len"]:
        reasons.append("peer_wrap")
    if row["mode"] != "rate" and abs(a["insns"] - a["body_insns"] * a["iters"]) > 2000:
        reasons.append("body")
    # Kernel accounting, process startup and pthread teardown extend beyond
    # the instrumented threads. Give only the main CPU the remaining budget.
    extra = max(0, row["child_ns"] - sum(w["cpu_ns"] for w in data.values()))
    for key, w in data.items():
        elapsed = w["end_ns"] - w["start_ns"]
        if w["enabled"] != w["running"] or not w["cycles"]:
            reasons.append(key + "_pmu")
        if w["faults"]:
            reasons.append(key + "_fault")
        if w["switches"]:
            reasons.append(key + "_switch")
        if elapsed < 1 or not min_ghz <= w["cycles"] / elapsed <= 5:
            reasons.append(key + "_freq")
        if elapsed - w["roi_cpu_ns"] > elapsed * .01 + 30000:
            reasons.append(key + "_offcpu")
        if b and key == "b" and row["mode"] == "rate":
            if elapsed > 1.01 * (a["end_ns"] - a["start_ns"]):
                reasons.append("duration")
    for cpu, total in row["busy_ns"].items():
        active = [w for w in data.values() if w["cpu"] == int(cpu)]
        own = sum(w["cpu_ns"] for w in active)
        if int(cpu) == a["cpu"]:
            own += extra
        # /proc/schedstat includes the enclosing process, not just the ROI.
        tolerance = (200000 if active else 40000) + row["wall_ns"] * .01
        if total - own > tolerance:
            reasons.append("busy" if active else "sibling")
        if not active and row["busy_ticks"][cpu]:
            reasons.append("sibling_ticks")
    return reasons


def run_one(case, setup, size, seed, min_ghz, warm_ms):
    args = [setup["cpu"], case.kind, case.n, setup["peer_cpu"], case.peer,
            case.m, case.pmu, case.mode, size, seed, warm_ms]
    cpus = setup["pre_ns"].keys()
    before, pre_ticks = snapshot(), ticks()
    initial = usage()
    start = time.monotonic_ns()
    r = subprocess.run([str(PROBE), *map(str, args)], capture_output=True,
                       text=True, timeout=15)
    wall = time.monotonic_ns() - start
    child = usage() - initial
    after, post_ticks = snapshot(), ticks()
    row = dict(**asdict(case), **setup, size=size, seed=seed, utc=stamp(),
               busy_ns={i: after[i] - before[i] for i in cpus},
               busy_ticks={i: post_ticks[i] - pre_ticks[i] for i in cpus},
               wall_ns=wall, child_ns=child)
    if r.returncode:
        row["error"] = r.stderr.strip() or f"exit {r.returncode}"
    else:
        row["sample"] = json.loads(r.stdout)
    row["reject"] = reject(row, min_ghz)
    return row


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_logs(out):
    with (out / "samples.jsonl").open("rb") as src, gzip.open(
            out / "samples.jsonl.gz", "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst)


def main():
    global PROBE
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("plan", choices=PLANS)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--socket", type=int, default=0)
    p.add_argument("--cores", help="first sibling IDs only, e.g. 8-15,24-31")
    p.add_argument("--repeats", type=int, default=8, help="alternates target sibling")
    p.add_argument("--seed", type=int, default=40973)
    p.add_argument("--pairs", type=int, default=32768)
    p.add_argument("--hot-pairs", type=int, default=262144)
    p.add_argument("--us", type=int, default=16000)
    p.add_argument("--min-ghz", type=float, default=3.0)
    p.add_argument("--pre-ms", type=float, default=20)
    p.add_argument("--warm-ms", type=int, default=60)
    p.add_argument("--attempts", type=int, default=40)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    PROBE = ROOT / binary(args.plan)
    if min(args.repeats, args.pairs, args.hot_pairs, args.us, args.attempts, args.pre_ms) <= 0:
        p.error("all sizes and counts must be positive")
    cases = list(PLANS[args.plan]())
    if len(cases) != len(set(cases)) or not cases:
        raise ValueError("empty or duplicate conditions")
    topo = topology(args.socket, cpu_list(args.cores) if args.cores else None)
    if not topo:
        p.error("no eligible SMT pairs")
    # Keep the Python process and its child before pinning off measured cores.
    control = min(os.sched_getaffinity(0) - {i for pair, _ in topo for i in pair},
                  default=topo[0][0][0])
    if control not in topo[0][0] and not args.cores and len(topo) > 3:
        control = topo[0][0][0]
    pool = [(pair, llc) for pair, llc in topo if control not in pair]
    if not pool or (any(c.place == "other" for c in cases) and
                    max(Counter(llc for _, llc in pool).values()) < 2):
        p.error("need a separate controller CPU, and 2 cores per L3 for other-core runs")
    os.sched_setaffinity(0, {control})
    cpuinfo = dict(line.split(":", 1) for line in Path("/proc/cpuinfo").read_text()
                   .split("\n\n")[0].splitlines() if ":" in line)
    info = {k.strip(): v.strip() for k, v in cpuinfo.items()}
    if (info["vendor_id"], info["cpu family"], info["model"]) != ("AuthenticAMD", "25", "17"):
        p.error("raw events are validated here only for AMD family 19h model 11h")
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    cfg = dict(plan=args.plan, repeats=args.repeats, pairs=args.pairs,
               hot_pairs=args.hot_pairs, us=args.us, socket=args.socket,
               min_ghz=args.min_ghz, pre_ms=args.pre_ms, warm_ms=args.warm_ms,
               ticks_per_sec=os.sysconf("SC_CLK_TCK"), seed=args.seed, controller=control,
               host=platform.node(), kernel=platform.release(), topology=pool,
               cpu={k: info[k] for k in ("model name", "cpu family", "model", "stepping", "microcode")},
               cases=[asdict(c) for c in cases],
               sha256={str(f.relative_to(ROOT)): digest(f) for f in
                       [PROBE, ROOT / "native/generate.py", ROOT / "native/probe.c",
                        *(ROOT / f for f in extra_sources(args.plan))]})
    log = out / "samples.jsonl"
    meta = out / "manifest.json"
    done = set()
    attempts = Counter()
    placed = {}
    if args.resume and meta.exists():
        old = json.loads(meta.read_text())
        for k, v in cfg.items():
            if old[k] != json.loads(json.dumps(v)):
                raise ValueError(f"experiment changed: {k}")
        if log.exists():
            for line in log.open():
                x = json.loads(line)
                key = (x["repeat"], x["case"])
                attempts[key] += 1
                if not x["reject"]:
                    done.add(key)
                    placed[key] = (x["cpu"], x["llc"])
    else:
        if log.exists() or meta.exists():
            p.error("output exists, use a new directory or --resume")
        meta.write_text(json.dumps(dict(**cfg, started=stamp(), command=sys.argv,
                                        cc=subprocess.check_output(["cc", "--version"], text=True).splitlines()[0]),
                                   indent=2) + "\n")
    total = len(cases) * args.repeats
    print(f"{args.plan}: {total} children over {len(pool)} eligible physical cores", flush=True)
    rejected = Counter()
    started = time.monotonic()
    sizes = {"cold": args.pairs, "hot": args.hot_pairs, "rate": args.us}
    with log.open("a", buffering=1) as stream:
        for base in range(0, args.repeats, 2):
            rng = random.Random(args.seed + base)
            order = list(range(len(cases)))
            rng.shuffle(order)
            paired = [(idx, rep) for idx in order for rep in range(
                base, min(args.repeats, base + 2))]
            for idx, rep in paired:
                case = cases[idx]
                key = rep, idx
                if key in done:
                    continue
                seed = (args.seed + 1000003 * base + 6323 * idx) % (2**31)
                prefer = placed.get((base, idx), (None,))[0]
                used = {placed[(r, idx)][1] for r in range(base) if (r, idx) in placed}
                for t in range(args.attempts):
                    setup = pick(pool, case.place == "other", rep % 2, rng, args.pre_ms,
                                 prefer, used)
                    if not setup:
                        time.sleep(.1)
                        continue
                    attempts[key] += 1
                    row = run_one(case, setup, sizes[case.mode], seed, args.min_ghz, args.warm_ms)
                    row.update(repeat=rep, case=idx, attempt=attempts[key], direction=rep % 2)
                    print(json.dumps(row, separators=(",", ":")), file=stream)
                    if not row["reject"]:
                        done.add(key)
                        placed[key] = (row["cpu"], row["llc"])
                        break
                    rejected.update(row["reject"])
                    if row.get("error") and "Cannot schedule" not in row["error"]:
                        raise RuntimeError(row["error"])
                else:
                    raise RuntimeError(f"No usable sample {key} {case}, {rejected}, use --resume")
                if len(done) % 250 == 0 or len(done) == total:
                    print(f"{len(done)}/{total} accepted after {time.monotonic()-started:.1f}s, "
                          f"reject flags {dict(rejected)}", flush=True)
    if any(digest(ROOT / f) != value for f, value in cfg["sha256"].items()):
        raise RuntimeError("probe or inputs changed during run")
    copy_logs(out)


if __name__ == "__main__":
    main()
