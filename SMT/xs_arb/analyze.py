#!/usr/bin/env python3
"""Check every ROB conflict and compare perf with unchanged input streams."""
import argparse
from collections import Counter, deque
import configparser
import csv
import gzip
import importlib.util
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

from run import HERE, MODES, verify_mode, sha

FAIR = HERE.parent / "xs_fairness"
POLICY = HERE.parent / "xs_policy"
spec = importlib.util.spec_from_file_location("fair", FAIR / "analyze.py")
fair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fair)
check = fair.check
EVENT = re.compile(rb"(\d+): system.cpu.commit: XSARB p0=(\d+) p1=(\d+) "
                   rb"next=([01]) first=([01]) rotate=([01])")


def read(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def write(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def events(dest, meta, mode, policy):
    """Use the full pre-ROI trace when available to seed and audit the RR bit."""
    path = dest / ("rob.gz" if policy else "trace.gz")
    start, end = meta["warm"], meta["warm"] + meta["cycles"]
    turn = 0 if policy or mode == "orig" else None
    prev, total, roi = -1, 0, {}
    with gzip.open(path, "rb") as stream:
        for line in stream:
            if b"XSARB" not in line:
                continue
            match = EVENT.fullmatch(line.strip())
            check(match and mode != "stock", f"unexpected record {line}")
            tick, a, b, pointer, winner, rotate = map(int, match.groups())
            i, remainder = divmod(tick, meta["ticks"])
            check(not remainder and prev < i <= end, f"bad conflict tick {tick} in {dest}")
            check(turn in (None, pointer), f"turn mismatch {i} in {dest}")
            check(rotate == (mode == "rr" or (mode == "tie" and a == b)),
                  f"rotation mismatch {i} in {dest}")
            check(winner == (pointer if rotate else int(b < a)), f"winner mismatch {i} in {dest}")
            turn = (1 - winner) if rotate else pointer
            total += 1
            prev = i
            if start <= i < end:
                roi[i] = (a, b, winner, rotate)
    stats = (dest / "stats.txt").read_text()
    counts = dict(re.findall(r"^system\.cpu\.commit\.(\S+)\s+(\d+)\s", stats, re.M))
    retries = int(counts["ROBFull::total"]) - int(counts["smtRestEntryWhileROBFull::samples"])
    if mode != "stock":
        check(retries == total if policy else retries >= total, f"retry count at {dest}")
    counts = Counter()
    for a, b, winner, rotate in roi.values():
        counts["won0"] += winner == 0
        counts["ties"] += a == b
        counts["ties_won0"] += a == b and winner == 0
        counts["rotations"] += rotate
        counts["different"] += winner != (b < a)
    return roi, dict(run_retries=retries, conflicts=len(roi),
                     **{k: counts[k] for k in ("won0", "ties", "ties_won0", "rotations", "different")})


def arithmetic(base, mode, name, meta):
    params = meta["cases"][name]
    dest = base / name
    verify_mode(dest, mode)
    roi, rec = events(dest, meta, mode, False)
    start, size = meta["warm"], meta["cycles"]
    data = fair.read_trace(dest / "trace.gz", meta["ticks"], start, start + size)
    quarters, last_pc = [[0, 0] for _ in range(4)], [None, None]
    pattern, peak, visible = [], 0, 0
    for i in range(start, start + size):
        c, prev = data[i], data[i-1].end_rob
        used = sum(prev.values()) + len(c.insert)
        peak = max(peak, used)
        check(used <= params["rob"], f"ROB capacity at {i}")
        for tid in (0, 1):
            n = len(c.retire[tid])
            check(prev[tid] + c.insert.count(tid) - n == c.end_rob[tid], f"ROB balance at {i}")
            quarters[(i - start) * 4 // size][tid] += n
            for pc in c.retire[tid]:
                check(0x10000 <= pc < 0x10100 and pc % 4 == 0 and last_pc[tid] in (None, pc),
                      f"non-contiguous PC at {i}")
                last_pc[tid] = 0x10000 + (pc + 4) % 256
        conflict = len(c.rob_active) == 2 and len(set(c.insert)) == 1
        if len(c.rob_active) == 2:
            check(c.insert and sorted(c.rob_active) == [0, 1], f"no dual insert order at {i}")
        pattern.append(str(c.insert[0]) if conflict else "-")
        if mode == "stock":
            continue
        check(conflict == (i in roi), f"missing or extra arbitration event at {i} in {dest}")
        if not conflict:
            continue
        a, b, winner, _ = roi[i]
        check(c.insert[0] == winner and used + 5 > params["rob"], f"actual grant at {i}")
        delayed = data[i + 1]
        for tid, (hold, iq, rob) in delayed.candidates.items():
            check(rob == prev[tid] and (a, b)[tid] == (int(hold == 8) << 48) + 2 * iq + rob,
                  f"IEW feedback at {i}, tid {tid}")
        visible += len(delayed.candidates) == 2
    t0, t1 = (sum(q[tid] for q in quarters) for tid in (0, 1))
    check(min(t0, t1) > 0 and all(sum(q) for q in quarters), f"no progress at {dest}")
    seq = "".join(pattern)
    period = next((seq[:n] for n in range(1, min(32, size // 2) + 1) if seq[n:] == seq[:-n]), "")
    if mode in ("orig", "stock"):
        summary, _, _ = fair.analyze(base, name, params, meta)
        if (start, size) == (4000, 3000):
            prior = next(r for r in read(FAIR / "summary.csv") if r["case"] == name)
            check({k: str(v) for k, v in summary.items()} == prior, f"historical baseline {name}")
    if mode == "stock":
        rec.update(conflicts=len(seq) - seq.count("-"), won0=seq.count("0"),
                   ties="", ties_won0="", rotations="", different="")
    return dict(case=name, mode=mode, cycles=size, t0=t0, t1=t1,
                ipc=round((t0 + t1) / size, 6), pct0=round(100 * t0 / (t0+t1), 3),
                **{f"pct0_q{k+1}": round(100 * a / (a+b), 3)
                   for k, (a, b) in enumerate(quarters)},
                peak_rob=peak, **rec, dual_score_checks=visible, pattern=period)


def kernels(base, mode, meta):
    subprocess.run([sys.executable, "-B", POLICY / "analyze.py", base], check=True)
    rows = read(base / "points.csv")
    archive = {65536: "short", 262144: "long"}.get(meta["cycles"])
    if mode in ("orig", "stock") and meta["warm"] == 8192 and archive:
        prior = read(POLICY / "data" / archive / "points.csv")
        for row in rows:
            if any(r["pair"] == row["pair"] for r in prior):
                check(row in prior, f"historical policy baseline {row}")
    for pair in meta["pairs"]:
        for policy in meta["policies"]:
            name = f"{pair}-{policy}"
            dest = base / name
            verify_mode(dest, mode)
            _, rec = events(dest, meta, mode, True)
            if mode == "stock":
                rec.update(conflicts="", won0="", ties="", ties_won0="", rotations="", different="")
            a, b = [r for r in rows if r["pair"] == pair and r["policy"] == policy]
            yield dict(case=name, mode=mode, cycles=meta["cycles"], t0=int(a["work"]),
                       t1=int(b["work"]), retired=int(a["retired"]) + int(b["retired"]),
                       ipc=a["ipc"], peak_rob=int(a["joint_peak"]), **rec)


def pressure(base, mode, meta, policy="borrow", screen=False):
    """Check actual grant and both retire streams against the two-LD kernels."""
    for app in meta["pcs"]:
        check(sha(base / (app + ".elf")) == meta["sha256"][app + ".elf"], "guest changed")
    for pair in meta["pairs"]:
        dest = base / (pair + "-" + policy)
        limit = 352 - min(meta["policies"][policy])
        verify_mode(dest, mode)
        roi, rec = events(dest, meta, mode, True)
        if mode == "stock":
            rec.update(conflicts="", won0="", ties="", ties_won0="", rotations="", different="")
        symbols = [meta["pcs"][app] for app in pair.split("-")]
        stats = (dest / "stats.txt").read_text()
        values = dict(re.findall(r"^(\S+)\s+(\d+)\s", stats, re.M))
        def count(k):
            return int(values["system.cpu." + k])
        start, cycles = meta["warm"], meta["cycles"]
        end = start + cycles
        check(count("commit.branchMispredicts::total") == 0, f"redirect at {dest}")
        check(stats.count("Begin Simulation Statistics") == 1 and
              int(values["finalTick"]) == int(values["simTicks"]) == end * meta["ticks"],
              "wrong measurement interval")
        queues = [deque(), deque()]
        work, total, retired = ([0, 0] for _ in range(3))
        quarters = [[0, 0] for _ in range(4)]
        pending, next_pc = None, [None, None]
        last_ld, leads, overlaps = [None, None], [[], []], [0, 0]
        peak, grants = 0, Counter()
        with gzip.open(dest / "rob.gz", "rb") as stream:
            for event_id, line in enumerate(stream):
                if b"XSARB" in line:
                    i = int(line.split()[0][:-1]) // meta["ticks"]
                    if i in roi:
                        check(grants[i] and 347 < sum(map(len, queues)) <= 352,
                              f"no actual capacity pressure at {dest} cycle {i}")
                    continue
                if b"Adding inst PC" in line:
                    check(pending is None, "unpaired ROB insertion")
                    pending = int(line.split(b"PC (0x", 1)[1].split(b"=>", 1)[0], 16)
                    continue
                insert = b"Now has " in line
                if not insert and b"Retiring head instruction" not in line:
                    check(b"Squashing instruction PC" not in line and b"Draining squashed" not in line,
                          f"squash at {dest}")
                    continue
                tick, _, who, msg = line.split(maxsplit=3)
                i, rem = divmod(int(tick[:-1]), meta["ticks"])
                check(not rem and i <= end, "bad ROB timestamp")
                tid = int(who[5:-1])
                q, pcs = queues[tid], symbols[tid]
                active = start <= i < end
                if insert:
                    check(pending is not None, "missing PC")
                    q.append((pending, i, event_id))
                    pending = None
                    occupancy = len(q) + len(queues[1-tid])
                    check(len(q) == int(msg.split()[2]) <= limit and occupancy <= 352, "ROB occupancy")
                    if active:
                        peak = max(peak, occupancy)
                    if i in roi:
                        check(roi[i][2] == tid, f"wrong grant at {dest} cycle {i}")
                        grants[i] += 1
                    continue
                pc = int(msg.split(b"PC (0x", 1)[1].split(b"=>", 1)[0], 16)
                check(q and q[0][0] == pc, f"ROB retire at {dest}")
                _, insert_cycle, insert_id = q.popleft()
                ld = pc in (pcs["loop"], pcs["load_b"])
                total[tid] += 1
                work[tid] += ld
                if active:
                    check(pcs["loop"] <= pc <= pcs["loop_end"] and next_pc[tid] in (None, pc),
                          f"loop order at {dest}")
                    next_pc[tid] = pcs["loop"] if pc == pcs["loop_end"] else pc + 4
                    retired[tid] += 1
                    quarters[4 * (i - start) // cycles][tid] += ld
                    if ld:
                        if last_ld[tid]:
                            prior_cycle, prior_id = last_ld[tid]
                            leads[tid].append(prior_cycle - insert_cycle)
                            overlaps[tid] += insert_id < prior_id
                        last_ld[tid] = (i, event_id)
        check(pending is None and grants.keys() == roi.keys() and
              all(0 < n <= 5 for n in grants.values()), "incomplete ROB records")
        for tid in (0, 1):
            check(total[tid] == count(f"commit.instsCommitted::{tid}") and
                  work[tid] == count(f"commit.committedInstType_{tid}::MemRead") < 4096 - 10,
                  f"retirement counters or exhausted cold chain {dest}")
        if not screen:
            check(min(min(q) for q in quarters) > 0, f"one thread not progressing at {dest}")
        check(all(leads), f"too few loads at {dest}")
        if limit == 176:
            check(not rec["run_retries"], f"unexpected dual conflict at {dest}")
        for tid, app in enumerate(pair.split("-")):
            if int(app[1:]) + 2 > limit:
                check(not overlaps[tid], f"impossible LD overlap at {dest} tid {tid}")
        yield dict(case=pair if policy == "borrow" else pair + "-" + policy,
                   policy=policy, mode=mode, cycles=cycles,
                   t0=sum(q[0] for q in quarters), t1=sum(q[1] for q in quarters),
                   retired=sum(retired), ipc=round(sum(retired) / cycles, 6), peak_rob=peak,
                   **rec, overlap0=overlaps[0], overlap1=overlaps[1],
                   lead0=median(leads[0]), lead1=median(leads[1]),
                   **{f"q{k+1}_t{tid}": q[tid] for k,q in enumerate(quarters)
                             for tid in (0,1)}, l3_miss=int(values["system.l3.demandMisses::cpu.data"]),
                   iq_full=count("iew.iqFullEvents"))


def validate_inputs(base, jobs, policy):
    reference = None
    for mode, cmd in jobs.items():
        meta = json.loads((base / mode / "manifest.json").read_text())
        hashes = meta["sha256"].copy()
        binary = Path(cmd[cmd.index("--binary") + 1]).name
        build = hashes.pop(binary)
        if not policy:
            # Unstripped ELF files may contain names of temporary GCC objects.
            for name in ("loop-0.elf", "loop-64.elf"):
                hashes.pop(name)
        config = {}
        for path in sorted((base / mode).glob("*/config.ini")):
            cfg = configparser.ConfigParser(interpolation=None, strict=False)
            cfg.read(path)
            config[path.parent.name] = dict(cfg["system.cpu"])
        inputs = {**meta, "sha256": hashes, "cpu": config}
        if mode == "orig":
            common_build = build
        if mode in ("tie", "rr"):
            check(build == common_build, "patched binary changed between trials")
        if reference is None:
            reference = inputs
        check(reference == inputs, f"configuration or guest mismatch in {mode}")
    return meta


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--stock-pressure", action="store_true",
                   help="analyze a standalone unpatched pressure.py screening run")
    args = p.parse_args()
    out = args.out.resolve()
    spec = json.loads((out / "manifest.json").read_text())
    if args.stock_pressure:
        rows = [r for p in spec["policies"] for r in pressure(out, "stock", spec, p, screen=True)]
        write(out / "screen.csv", rows)
        return
    jobs = spec["jobs"]
    check([m for m in jobs if m != "stock"] == list(MODES), "missing trial")
    policy = spec["suite"] != "fairness"
    meta = validate_inputs(out, jobs, policy)
    rows, baseline = [], {}
    for mode in jobs:
        if spec["suite"] == "pressure":
            for p in meta["policies"]:
                rows.extend(pressure(out / mode, mode, meta, p))
        elif policy:
            rows.extend(kernels(out / mode, mode, meta))
        else:
            for name in meta["cases"]:
                rows.append(arithmetic(out / mode, mode, name, meta))
    for row in rows:
        if row["mode"] == "orig":
            baseline[row["case"]] = row
    for r in rows:
        b = baseline[r["case"]]
        if r["mode"] == "stock" or (not b["run_retries"] and r["mode"] != "orig"):
            for key in ("t0", "t1", "ipc", "peak_rob", "run_retries",
                        "retired" if policy else "pattern"):
                check(r[key] == b[key], f"control diverged on {r['case']} {r['mode']} {key}")
        for key in ("t0", "t1"):
            r[key + "_pct"] = round(100 * (r[key] / b[key] - 1), 5)
        def total(row):
            return row["retired"] if policy else row["t0"] + row["t1"]
        r["ipc_pct"] = round(100 * (total(r) / total(b) - 1), 5)
        print(r["case"], r["mode"], r["t0"], r["t1"], "conflicts", r["conflicts"],
              "ties", r["ties"], "changed", r["different"], flush=True)
    write(out / "summary.csv", rows)


if __name__ == "__main__":
    main()
