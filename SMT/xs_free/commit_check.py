#!/usr/bin/env python3
"""Check two initial Commit decisions against the original ROB-only traces."""
import argparse
import csv
import gzip
from itertools import groupby
import json
import os
from pathlib import Path
import re
import resource
import shlex
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "xs_recovery"))
from sweep import PERIOD, REV, WIDTH, check, command, sha256, write_table

CASES = [("r144", 8, 160, 0, 14), ("r72", 36, 160, 1, 11)]
KEY = ("policy", "phase", "gap", "tid", "turn")


def run(args, meta, key, event):
    p, phase, n, tid, turn = key
    base, donor = meta["policies"][p]
    stem = f"p{phase}-g{n}-b{base}-d{donor}-t{tid}"
    original = args.raw / stem
    target = args.out / stem
    left = int(event["gate_cycle"]) + int(event["gap_start"])
    right = left + int(event["longest_gap"])
    cfg = (original / "config.ini").read_text().splitlines()
    check(all(setting in cfg for setting in (
        "numROBEntries=352", "RobCompressPolicy=none", "renameWidth=5", "renameToROBDelay=1",
        "smtNumPreDispatchThreads=2", "enableDispatchStage=false")), "unexpected pipeline parameters")
    _, cmd = command(args, original, base, donor)
    cmd[2:4] = [str(target), "--debug-flags=Commit,ROB,Rename,IEW",
                f"--debug-start={(left - 2) * PERIOD}", f"--debug-end={(right + 2) * PERIOD}"]
    if not args.recheck:
        target.mkdir(parents=True)
        with (target / "run.log").open("w") as f:
            subprocess.run(cmd, check=True, stdout=f, stderr=subprocess.STDOUT, cwd=target, timeout=90)
    text = (target / "run.log").read_text(errors="replace")
    check("because m5_exit instruction encountered" in text, "bad exit")
    check(shlex.split(next(l for l in text.splitlines() if l.startswith("command line:"))[14:]) == cmd,
          "different simulator arguments")
    with gzip.open(target / "rob.log.gz", "rb") as f:
        lines = f.read().splitlines()
    def in_window(line):
        return b"system.cpu.rob:" in line and left * PERIOD <= int(line.split(b":")[0]) <= right * PERIOD
    with gzip.open(original / "rob.log.gz", "rb") as f:
        old = [l.rstrip(b"\n") for l in f if in_window(l)]
    check(old and old == [l for l in lines if in_window(l)], "ROB logs diverged")
    # Both samples have the probe's last insertion at the end of its cycle.
    last = next(line for line in reversed(old) if int(line.split(b":")[0]) == left * PERIOD
                and b"Now has " in line)
    check(f"[tid:{tid}] Now has {event['gap_own']} instructions.".encode() in last,
          "peer inserted later in start cycle")
    print(stem, turn, left, right, len(old), "ROB records checked", flush=True)
    return summarize(lines, left, right, key, event)


def summarize(lines, left, right, key, event):
    """Keep both Commit's first check and the actual insertions after arbitration."""
    own = key[3]
    rows = [dict(own_insert=0, peer_insert=0, peer_retire=0, own_retire=0,
                 own_iq_or_bw=0, own_renamed_sn=[], own_inserted_sn=[])
            for _ in range(right - left + 1)]
    for line in lines:
        if not line.lstrip()[:1].isdigit():
            continue
        tick = int(line.split(b":", 1)[0])
        offset = tick // PERIOD - left
        if not 0 <= offset < len(rows):
            continue
        row = rows[offset]
        decision = re.search(rb"system.cpu.commit: Thread (\d): block (\d) robblock (\d) active (\d)", line)
        if decision:
            t, block, robblock, active = map(int, decision.groups())
            prefix = "own" if t == own else "peer"
            check(prefix + "_block" not in row and not robblock, "duplicate or squash")
            row[prefix + "_block"] = block
            row[prefix + "_active"] = active
        for t in (0, 1):
            prefix = "own" if t == own else "peer"
            tag = f"[tid:{t}] ".encode()
            if tag + b"Now has " in line:
                row[prefix + "_insert"] += 1
            elif tag + b"Retiring head instruction," in line:
                row[prefix + "_retire"] += 1
            if t != own or tag not in line:
                continue
            if b"Dispatch: IQ is full or bwFull." in line:
                row["own_iq_or_bw"] += 1
            if b"blockRename:" in line:
                row["block_rename"] = int(line.split(b"blockRename: ")[1][:1])
            for match, field in ((b"Renaming instruction with PC", "own_renamed_sn"),
                                 (b"Inserting PC", "own_inserted_sn")):
                if match in line:
                    row[field].append(int(line.split(b"[sn:")[1].split(b"]")[0]))
    check(rows[0]["own_insert"] == rows[-1]["own_insert"] == WIDTH and
          not any(r["own_insert"] for r in rows[1:-1]), "wrong insertion interval")
    check(rows[-2]["peer_retire"] == 8 and not any(r["peer_retire"] for r in rows[:-2])
          and not any(r["own_retire"] for r in rows[:-1]), "different retirements")
    renamed = [(i, r["own_renamed_sn"]) for i, r in enumerate(rows[:-1]) if r["own_renamed_sn"]]
    check(len(renamed) == 1 and renamed[0][1] == rows[-1]["own_inserted_sn"],
          "waiting bundle did not match resumed instructions")
    check(all(r["own_iq_or_bw"] and r["block_rename"] for r in rows[:renamed[0][0]]),
          "unexplained delay before rename")
    check(all(not r["own_block"] and not r["own_active"] for r in rows[1:renamed[0][0]+1]),
          "early candidate before rename")
    free = int(event["gap_free"]) + rows[0]["own_insert"] + rows[0]["peer_insert"]
    for r in rows:
        check(all(k in r for k in ("own_block", "peer_block", "block_rename")), "missing control data")
        check(len(r["own_inserted_sn"]) == r["own_insert"], "missing sequence number")
        for k in ("own_inserted_sn", "own_renamed_sn"):
            r[k] = " ".join(map(str, r[k]))
        r["free_begin"] = free
        free -= r["own_insert"] + r["peer_insert"]
        r["free_after_alloc"] = free
        free += r["own_retire"] + r["peer_retire"]
        r["free_end"] = free
    low = [r for r in rows[1:-1] if r["free_begin"] < WIDTH]
    check(low and all(r["own_block"] and not r["own_active"] for r in low), "not blocked while low")
    check(rows[renamed[0][0]+1]["own_block"] or
          (rows[1]["own_active"] and rows[1]["peer_active"] and
           rows[1]["peer_insert"] == WIDTH and rows[1]["free_after_alloc"] < WIDTH),
          "unexpected initial admission")
    # Consecutive runs have identical per-cycle states, including both decisions.
    result = []
    offset = 0
    for state, group in groupby(rows):
        count = sum(1 for _ in group)
        result.append(dict(**dict(zip(KEY, key)), start=offset, end=offset + count - 1,
                           cycles=count, **state))
        offset += count
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=HERE.parent / "runs/reserve/recovery")
    parser.add_argument("--binary", type=Path, default=HERE.parent / "runs/vanilla-75a7284.opt")
    parser.add_argument("--out", type=Path, default=HERE / "runs")
    parser.add_argument("--recheck", action="store_true", help="read existing Commit traces only")
    args = parser.parse_args()
    args.raw, args.binary, args.out = args.raw.resolve(), args.binary.resolve(), args.out.resolve()
    args.root = args.raw / "input"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ.pop("XS_ROB_ARB", None)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    meta = json.loads((args.raw / "manifest.json").read_text())
    check(sha256(args.binary) == meta["binary_sha256"] and meta["config_revision"] == REV,
          "wrong simulator or configuration")
    check(sha256(args.root / "configs/example/se.py") == meta["config_sha256"], "wrong se.py")
    with (args.raw / "events.csv").open() as f:
        events = {tuple(r[k] if k == "policy" else int(r[k]) for k in KEY): r for r in csv.DictReader(f)}
    rows = [r for key in CASES for r in run(args, meta, key, events[key])]
    write_table(args.out / "commit.csv", rows)


if __name__ == "__main__":
    main()
