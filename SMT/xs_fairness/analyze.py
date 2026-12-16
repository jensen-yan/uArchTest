#!/usr/bin/env python3
"""Reconstruct contention from XS-GEM5 SE Fetch/Rename/Commit traces."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path
import re


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


class Cycle:
    def __init__(self):
        self.candidates = {}
        self.fetch = []
        self.rename_active = []
        self.rename = []
        self.recheck = []
        self.rob_active = []
        self.insert = []
        self.retire = [[], []]
        self.end_rob = {}

    def parse(self, msg):
        if b" block=" in msg:
            tid, block, mem, hold, throttle, lsq, iq, rob = map(int, re.findall(rb"\d+", msg))
            check(not (block or mem or lsq) and 0 <= hold <= 8 and throttle == (hold > 0),
                  f"unexpected pressure or throttle signal {msg}")
            check(tid not in self.candidates, "duplicate Fetch candidate")
            self.candidates[tid] = (hold, iq, rob)
        elif b"select Unstalled" in msg:
            self.fetch.append(int(msg[-3:-2]))
        elif b"blockRename: " in msg and b"active: 1" in msg:
            self.rename_active.append(int(msg[5:6]))
        elif b"Processing [tid:" in msg:
            self.rename.append(int(msg[-3:-2]))
        elif b"Cannot rename" in msg and self.rename:
            check(b"IntRegClass physical registers is 5, but only" in msg, msg)
            self.recheck.append(tuple(map(int, re.findall(rb"\d+", msg))))
        elif b"robblock " in msg and b"active 1" in msg:
            self.rob_active.append(int(msg[7:8]))
        elif b"Inserting PC" in msg:
            self.insert.append(int(msg[5:6]))
        elif b"Committing instruction with PC " in msg:
            self.retire[int(msg[5:6])].append(int(msg.split(b"(0x")[1].split(b"=>")[0], 16))
        elif b"ROB has " in msg and b" free entries." in msg:
            tid, count, _ = map(int, re.findall(rb"\d+", msg))
            self.end_rob[tid] = count
        elif b"squashed, skipping." in msg or b"Retiring squashed instruction" in msg:
            raise ValueError(f"unexpected squash in steady-state trace {msg}")

    def ranks(self, frontend):
        if len(self.candidates) < 2:
            return None
        # BaseLine with no memory operations. Both throttled restores the
        # original counters at Fetch. Only a fresh stall reloads hold to 8.
        if frontend:
            return [(hold > 0, iq, rob) for hold, iq, rob in self.candidates.values()]
        return [(hold == 8, 2 * iq + rob) for hold, iq, rob in self.candidates.values()]


def read_trace(path, ticks, start, stop):
    data = defaultdict(Cycle)
    with gzip.open(path, "rb") as stream:
        for line in stream:
            if b": system.cpu." not in line:
                continue
            tick, unit, msg = line.split(b" ", 2)
            if unit not in (b"system.cpu.commit:", b"system.cpu.fetch:", b"system.cpu.rename:"):
                continue
            cycle, remainder = divmod(int(tick[:-1]), ticks)
            if not remainder and start - 1 <= cycle <= stop:
                data[cycle].parse(msg)
    check(len(data) == stop - start + 2, f"incomplete trace at {path}")
    for i in range(start - 1, stop + 1):
        c = data[i]
        check(len(c.end_rob) == 2, f"missing ROB record at {i}")
        check(list(c.candidates) == sorted(c.fetch), f"candidate mismatch at {i}")
    return data


def record(counter, first, conflict, ranks, unshifted=None):
    counter["dual"] += 1
    counter["first0"] += first == 0
    if conflict:
        counter["conflict"] += 1
        counter["won0"] += first == 0
    if unshifted:
        counter["same_tick_seen"] += 1
        counter["same_tick_wrong"] += (unshifted[1] < unshifted[0]) != first
    if ranks:
        counter["visible"] += 1
        counter["mp_wrong"] += (ranks[1] < ranks[0]) != first
        if ranks[0] == ranks[1]:
            counter["tie"] += 1
            counter["tie_first0"] += first == 0
            counter["tie_conflict"] += conflict
        else:
            counter["nontie_first1"] += first == 1


def analyze(out, name, params, meta):
    start, size = meta["warm"], meta["cycles"]
    data = read_trace(out / name / "trace.gz", meta["ticks"], start, start + size)
    stages = {stage: Counter() for stage in ("fetch", "rename", "rob")}
    quarters = [[0, 0] for _ in range(4)]
    last_pc = [None, None]
    peak = above8 = peak_rob = 0
    examples = {}
    rob_wins = ["-"] * size
    for i in range(start, start + size):
        c = data[i]
        prev = data[i - 1].end_rob
        # Fetch(i+1) and Rename/ROB-insert(i) use IEW(i-1). Confirm the
        # association using post-retirement occupancy from Commit(i-1).
        delayed = data[i + 1]
        for tid, (_, _, used) in delayed.candidates.items():
            check(used == prev[tid], f"IEW/Commit ROB alignment at {name} cycle {i}")
        for tid in (0, 1):
            count = len(c.retire[tid])
            quarters[4 * (i - start) // size][tid] += count
            check(prev[tid] + c.insert.count(tid) - count == c.end_rob[tid],
                  f"ROB balance mismatch {name} cycle {i}")
            for pc in c.retire[tid]:
                check(0x10000 <= pc < 0x10100 and pc % 4 == 0 and (
                    last_pc[tid] is None or pc == 0x10000 + (last_pc[tid] + 4) % 256),
                    f"non-contiguous retired PC {name} cycle {i}")
                last_pc[tid] = pc
        total = sum(map(len, c.retire))
        peak = max(peak, total)
        above8 += total > 8
        peak_rob = max(peak_rob, sum(prev.values()) + len(c.insert))
        if len(c.fetch) == 2:
            record(stages["fetch"], c.fetch[0], False, c.ranks(True))
        for stage, active, order in (
                ("rename", c.rename_active, c.rename),
                ("rob", c.rob_active, list(dict.fromkeys(c.insert)))):
            if len(active) != 2:
                continue
            check(sorted(active) == [0, 1] and order and set(order) <= {0, 1},
                  f"missing or duplicate {stage} contender")
            first = order[0]
            conflict = len(order) == 1
            available = ""
            if stage == "rename":
                check(len(c.recheck) == int(conflict), f"bad PRF retry {i}")
                if conflict:
                    loser, demand, available = c.recheck[0]
                    check(loser == 1 - first and 0 <= available < demand == 5, f"PRF count {i}")
            elif conflict:
                available = params["rob"] - sum(prev.values())
                check(0 < len(c.insert) <= available < len(c.insert) + 5,
                      f"unexpected ROB conflict {i}")
                rob_wins[i - start] = str(first)
            ranks = delayed.ranks(False)
            record(stages[stage], first, conflict, ranks, c.ranks(False))
            if conflict and ranks:
                kind = "tie" if ranks[0] == ranks[1] else f"wins{first}"
                examples.setdefault((stage, kind), dict(
                    case=name, stage=stage, cycle=i, winner=first, kind=kind,
                    free_before_rob_or_after_prf=available,
                    inserted_if_rob=len(c.insert) if stage == "rob" else "",
                    hold0=delayed.candidates[0][0], iq0=delayed.candidates[0][1], rob0=prev[0],
                    hold1=delayed.candidates[1][0], iq1=delayed.candidates[1][1], rob1=prev[1]))

    for stage, counter in stages.items():
        if stage != "fetch" or not params["rr"]:
            check(not counter["mp_wrong"], f"{name} {stage}: predicted order mismatch")
    commits = [sum(q[tid] for q in quarters) for tid in (0, 1)]
    check(min(commits) > 0 and peak_rob <= params["rob"], f"{name} progress/occupancy")
    stats = (out / name / "stats.txt").read_text()
    values = dict(re.findall(r"^system.cpu.(\S+)\s+(\d+)\s", stats, re.M))
    check(all(not int(values[f"commit.committedInstType_{tid}::{kind}"])
              for tid in (0, 1) for kind in ("MemRead", "MemWrite")), "data memory operation")
    full = int(values["commit.ROBFull::total"])
    sampled = int(values["commit.smtRestEntryWhileROBFull::samples"])
    check(full - sampled >= stages["rob"]["conflict"], f"unaccounted ROB retries {name}")
    pattern = "".join(rob_wins)
    # Only report a short period if it matches every cycle of the ROI.
    period = next((pattern[:n] for n in range(1, min(32, size // 2) + 1)
                   if pattern[n:] == pattern[:-n]), "")
    summary = dict(case=name, cycles=size, t0=commits[0], t1=commits[1],
                   ipc=round(sum(commits) / size, 4), pct0=round(100 * commits[0] / sum(commits), 3),
                   **{f"pct0_q{k+1}": round(100 * a / (a+b), 3)
                      for k, (a, b) in enumerate(quarters)},
                   peak_commit=peak, over8=above8, peak_rob=peak_rob,
                   rob_conflict_pattern=period,
                   run_rob_full=full, run_rob_full_sampled=sampled,
                   run_reg_full=int(values["rename.fullRegistersEvents::total"]),
                   run_iq_full=int(values["iew.iqFullEvents"]))
    keys = ("dual first0 conflict won0 visible tie tie_first0 tie_conflict nontie_first1 "
            "mp_wrong same_tick_seen same_tick_wrong").split()
    rows = [dict(case=name, stage=stage, **{k: counts[k] for k in keys})
            for stage, counts in stages.items()]
    return summary, rows, list(examples.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="run.py output directory")
    args = parser.parse_args()
    meta = json.loads((args.out / "manifest.json").read_text())
    results = {"summary": [], "arbitration": [], "examples": []}
    for name, params in meta["cases"].items():
        summary, rows, examples = analyze(args.out, name, params, meta)
        print(name, "T0 %", summary["pct0"], "IPC", summary["ipc"], flush=True)
        results["summary"].append(summary)
        results["arbitration"].extend(rows)
        results["examples"].extend(examples)
    for filename, rows in results.items():
        if rows:
            with (args.out / f"{filename}.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, rows[0].keys(), lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)


if __name__ == "__main__":
    main()
