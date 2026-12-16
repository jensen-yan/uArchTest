#!/usr/bin/env python3
"""Replay ROB events and count completed work over a shared time interval."""
import argparse
from collections import deque
import csv
import gzip
import json
from pathlib import Path
import re

from run import check, sha


def is_work(app, pcs, pc):
    begin, end = pcs["loop"], pcs["loop_end"]
    if not begin <= pc < end:
        return False
    if app == "weight":
        return pc == pcs["done_work"]
    if app == "rng":
        return (pc - begin) % 8 == 4  # one remainder per generated value
    if app == "hash":
        return (pc - begin) % 12 == 8  # the multiply completes a byte
    return True  # each committed pointer load follows one edge


def analyze(out, meta, pair, policy):
    apps = pair.split("-")
    base, donor = meta["policies"][policy]
    dest = out / f"{pair}-{policy}"
    period, warm, cycles = meta["ticks"], meta["warm"], meta["cycles"]
    start, stop = warm * period, (warm + cycles) * period
    stats = (dest / "stats.txt").read_text()
    values = dict(re.findall(r"^(\S+)\s+(\d+)\s", stats, re.M))
    check(stats.count("Begin Simulation Statistics") == 1 and
          int(values["finalTick"]) == stop == int(values["simTicks"]), "wrong time interval")
    check(int(values["system.cpu.commit.branchMispredicts::total"]) == 0, "unexpected redirect")
    queues = [deque(), deque()]
    work = [[0] * 4 for _ in apps]
    run_work, run_retired, retired, peak, above176, above280, warm280, inserts, high_cycles = (
        [0, 0] for _ in range(9))
    last_pc, pending = [None, None], None
    last_tick = joint = 0
    first_high = [None, None]
    with gzip.open(dest / "rob.gz", "rb") as stream:
        for line in stream:
            if b"Adding inst PC" in line:
                check(pending is None, "missing ROB insertion count")
                pending = int(line.split(b"PC (0x", 1)[1].split(b"=>", 1)[0], 16)
                continue
            insert = b"Now has " in line
            retire = b"Retiring head instruction" in line
            if not insert and not retire:
                check(b"Squashing instruction PC" not in line and
                      b"Draining squashed" not in line, f"squash at {dest}")
                continue
            tick, _, who, msg = line.split(maxsplit=3)
            tick, tid = int(tick[:-1]), int(who[5:-1])
            check(last_tick <= tick <= stop and tick % period == 0, "unexpected ROB timestamp")
            if tick != last_tick and tick > start:
                elapsed = (tick - max(last_tick, start)) // period
                for t in range(2):
                    high_cycles[t] += elapsed * (len(queues[t]) > 280)
                    peak[t] = max(peak[t], len(queues[t]))
                joint = max(joint, sum(map(len, queues)))
            last_tick = tick
            q = queues[tid]
            in_roi = start <= tick < stop
            if insert:
                check(pending is not None, "missing PC")
                q.append(pending)
                pending = None
                used = len(q)
                check(used == int(msg.split()[2]) and used <= 352 - min(base, donor)
                      and used + len(queues[1 - tid]) <= 352, f"impossible occupancy at {dest}")
                if tick < start:
                    warm280[tid] += used > 280
                if in_roi:
                    inserts[tid] += 1
                    above176[tid] += used > 176
                    above280[tid] += used > 280
                    if used > 280 and first_high[tid] is None:
                        first_high[tid] = tick // period
                    peak[tid] = max(peak[tid], used)
                    joint = max(joint, used + len(queues[1 - tid]))
                continue
            pc = int(msg.split(b"PC (0x", 1)[1].split(b"=>", 1)[0], 16)
            check(q and q.popleft() == pc, f"ROB order at {dest}")
            app, pcs = apps[tid], meta["pcs"][apps[tid]]
            completed = is_work(app, pcs, pc)
            run_work[tid] += completed
            run_retired[tid] += 1
            if in_roi:
                begin, end = pcs["loop"], pcs["loop_end"]
                check(begin <= pc <= end and (pc - begin) % 4 == 0 and
                      (last_pc[tid] is None or last_pc[tid] == pc), f"loop PC at {dest}")
                last_pc[tid] = begin if pc == end else pc + 4
                retired[tid] += 1
                work[tid][4 * (tick - start) // (stop - start)] += completed
    check(pending is None and last_tick > start, "truncated trace")
    rows = []
    for tid, app in enumerate(apps):
        high_cycles[tid] += (stop - last_tick) // period * (len(queues[tid]) > 280)
        def count(key):
            return int(values["system.cpu." + key])
        op = dict(weight="FloatMultAcc", rng="IntDiv", hash="IntMult").get(app, "MemRead")
        check(run_work[tid] == count(f"commit.committedInstType_{tid}::{op}") and
              run_retired[tid] == count(f"commit.instsCommitted::{tid}") and
              min(work[tid]) > 0, f"progress or stats mismatch {dest} {app}")
        rows.append(dict(pair=pair, policy=policy, tid=tid, kernel=app, cycles=cycles,
                         work=sum(work[tid]), **{f"q{k+1}": n for k, n in enumerate(work[tid])},
                         retired=retired[tid], ipc=round(sum(retired) / cycles, 6),
                         peak=peak[tid], joint_peak=joint, inserts=inserts[tid],
                         above176=above176[tid], above280=above280[tid],
                         end_above280_cycles=high_cycles[tid], first_above280=first_high[tid],
                         warm_above280=warm280[tid],
                         run_donor_changes=count(f"commit.ROBBorrowingStateChange::{tid}"),
                         run_rob_full=count(f"commit.ROBFull::{tid}"),
                         run_iq_full=count("iew.iqFullEvents"),
                         run_l3_miss=int(values["system.l3.demandMisses::cpu.data"])))
    return rows


def compare(pair, results):
    for old, new in (("half", "fixed"), ("fixed", "borrow"), ("borrow", "low")):
        if old not in results or new not in results:
            continue
        before, after = results[old], results[new]
        delta = [100 * (a["work"] / b["work"] - 1) for a, b in zip(after, before)]
        ipc = 100 * (sum(a["retired"] for a in after) / sum(b["retired"] for b in before) - 1)
        yield dict(pair=pair, baseline=old, variant=new, t0_pct=round(delta[0], 4),
                   t1_pct=round(delta[1], 4), mean_pct=round(sum(delta) / 2, 4),
                   worst_pct=round(min(delta), 4), total_ipc_pct=round(ipc, 4))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    meta = json.loads((args.out / "manifest.json").read_text())
    for app in meta["pcs"]:
        check(sha(args.out / (app + ".elf")) == meta["sha256"][app + ".elf"], "guest changed")
    points, changes = [], []
    for pair in meta["pairs"]:
        results = {}
        for policy in meta["policies"]:
            results[policy] = analyze(args.out, meta, pair, policy)
            points.extend(results[policy])
        changes.extend(compare(pair, results))
        print(pair, [(k, *(x["work"] for x in v)) for k, v in results.items()], flush=True)
    for name, rows in (("points", points), ("changes", changes)):
        if rows:
            with (args.out / f"{name}.csv").open("w", newline="") as f:
                writer = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)


if __name__ == "__main__":
    main()
