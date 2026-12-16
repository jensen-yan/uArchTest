#!/usr/bin/env python3
"""Reconstruct the exceptions to the last-insert ROB free-space snapshot."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "xs_recovery"))
from sweep import CAPACITY, PERIOD, REV, WIDTH, check, measure, symbols, write_table

FIELDS = ("policy", "phase", "gap", "tid", "turn", "gate_cycle", "gap_start",
          "longest_gap", "gap_own", "gap_peer", "gap_free")
CHANGE = re.compile(rb"^ *(\d+): system.cpu.rob: \[tid:(\d)\] "
                    rb"(Now has (\d+) instructions\.|Retiring head instruction,|"
                    rb"Squashing instruction PC|Draining squashed head instruction,)", re.M)


def trace(data, event):
    """Start immediately after the last own insertion. Preserve within-cycle order."""
    row = {k: event[k] for k in FIELDS}
    tid, peer = row["tid"], 1 - row["tid"]
    left = row["gate_cycle"] + row["gap_start"]
    resume = row["longest_gap"]
    release = event["peer_free_delay"]
    check(row["gap_start"] > 0 and resume == release + 1, "unexpected gap boundaries")
    # Search within the measured cycle, independently of PC or phase.
    key = f"{left * PERIOD}: system.cpu.rob: [tid:{tid}] Now has {row['gap_own']} instructions."
    start = data.index(key.encode()) + len(key)
    check(data[data.rfind(b"\n", 0, start) + 1:start].strip() == key.encode(), "ambiguous starting row")
    used = [0, 0]
    used[tid], used[peer] = row["gap_own"], row["gap_peer"]
    free = [row["gap_free"]] * (resume + 1)
    peer_add = Counter()
    retired = Counter()
    peer_first = own_add = 0
    pre_resume_free = None
    for m in CHANGE.finditer(data, start):
        tick, who, action, occupancy = m.groups()
        cycle, rem = divmod(int(tick), PERIOD)
        delta = cycle - left
        if delta > resume:
            break
        check(not rem and delta >= 0, "clock mismatch")
        who = int(who)
        if occupancy:
            check(used[who] + 1 == int(occupancy), "bad occupancy")
            if who == tid:
                check(delta == resume, "own instruction inserted inside gap")
                if not own_add:
                    pre_resume_free = CAPACITY - sum(used)
                own_add += 1
            elif delta == resume and not own_add:
                peer_first += 1
            used[who] += 1
            if who == peer:
                peer_add[delta] += 1
        else:
            check(action == b"Retiring head instruction,", "squash inside gap")
            check(delta >= release and (delta == resume or who == peer), "unexpected retirement")
            used[who] -= 1
            retired[delta, who] += 1
        free[delta] = CAPACITY - sum(used)
        check(0 <= free[delta] <= CAPACITY, "invalid global occupancy")
    # The retiring cycle's allocation is checked separately to avoid inferring a
    # shortage from a net count after the first retirement.
    check(own_add and retired[release, peer] and not peer_add[release], "missing release or resume")
    for i in range(1, release):
        if not peer_add[i]:
            free[i] = free[i - 1]
    check(free[0] == row["gap_free"] - peer_add[0], "same-cycle delta mismatch")
    check(all(free[i] == free[i-1] - peer_add[i] for i in range(1, release)), "unexpected delta")
    check(free[release] == free[release-1] + retired[release, peer], "unexpected release")
    check(pre_resume_free == free[release] - peer_first, "unknown change before readmission")
    first_low = next(i for i in range(release) if free[i] < WIDTH)
    check(all(f == free[first_low] for f in free[first_low:release]), "occupancy changed while waiting")
    row.update(peer_add_same=peer_add[0], peer_add_later=sum(peer_add[i] for i in range(1, release)),
               **{f"free_end_{i}": free[i] for i in range(4)},
               first_below_5=first_low, peer_before_release=CAPACITY - row["gap_own"] - free[release-1],
               free_before_release=free[release-1], peer_free_delay=release,
               low_at_admission_cycles=release-first_low,
               peer_retired=retired[release, peer], free_after_release=free[release],
               peer_before_own_at_resume=peer_first, free_before_own_at_resume=pre_resume_free,
               own_inserted_at_resume=own_add, second_after_resume=event["second_ld_in"]-row["gap_start"]-resume,
               second_ld_in=event["second_ld_in"], finish_retire=event["finish_retire"])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=HERE.parent / "runs/reserve/recovery")
    parser.add_argument("--out", type=Path, default=HERE / "events.csv")
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    args = parser.parse_args()
    meta = json.loads((args.raw / "manifest.json").read_text())
    check(meta["config_revision"] == REV, "different config snapshot")
    cases = defaultdict(list)
    counts = Counter()
    with (args.raw / "events.csv").open() as f:
        for row in csv.DictReader(f):
            e = {k: v if k == "policy" else int(v) for k, v in row.items()}
            counts["all"] += 1
            if e["longest_gap"] < 20:
                continue
            check(e["readmit_after_peer_free"] == 1, "unexpected peer release")
            counts["long"] += 1
            if e["gap_free"] >= WIDTH:
                cases[e["policy"], e["phase"], e["gap"], e["tid"]].append(e)
    rows = []
    for (policy, phase, gap, tid), events in cases.items():
        base, donor = meta["policies"][policy]
        out = args.raw / f"p{phase}-g{gap}-b{base}-d{donor}-t{tid}"
        # Recompute selected events from both ROB queues first. This checks
        # retirement order, PCs, absolute cycle numbers and the starting state.
        sym = symbols(args.prefix, out / f"t{tid}.elf")
        original = {r["turn"]: r for r in measure(out, sym, gap, tid, donor)}
        data = gzip.decompress((out / "rob.log.gz").read_bytes())
        for e in events:
            check(all(e[k] == v for k, v in original[e["turn"]].items()), "event mismatch")
            check(e["gap_peer"] >= base, "peer reserve could further limit the probe")
            rows.append(trace(data, e))
    check(len({tuple(r[k] for k in FIELDS[:5]) for r in rows}) == len(rows), "duplicate event")
    write_table(args.out, rows)
    print(dict(counts), len(cases), "traces", len(rows), "events")
    print(Counter((r["peer_add_same"], r["peer_add_later"], r["first_below_5"]) for r in rows))


if __name__ == "__main__":
    main()
