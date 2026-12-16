#!/usr/bin/env python3
"""Replay an example window with Commit logging and compare it to the ROB trace."""

import argparse
import csv
import gzip
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

from sweep import PERIOD, POLICIES, check, command, sha256, write_table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="completed sweep including phase 16, gap 66")
    parser.add_argument("--binary", type=Path, default=os.environ.get("GEM5_BIN"))
    parser.add_argument("--input", type=Path, help="same external snapshot if passed to sweep.py")
    parser.add_argument("--recheck", action="store_true", help="read the existing Commit trace only")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.root = (args.input or args.out / "input").resolve()
    root = Path(os.environ.get("GEM5_ROOT", Path.home() / "workspace/GEM5_6"))
    args.binary = (args.binary or root / "build/RISCV/gem5.opt").resolve()
    meta = json.loads((args.out / "manifest.json").read_text())
    check(sha256(args.binary) == meta["binary_sha256"], "binary changed")
    check(sha256(args.root / "configs/example/se.py") == meta["config_sha256"], "config changed")
    with (args.out / "events.csv").open() as f:
        event = next(row for row in csv.DictReader(f)
                     if (row["policy"], row["phase"], row["gap"], row["tid"], row["turn"])
                     == ("borrow", "16", "66", "0", "12"))
    start = int(event["gate_cycle"])
    end = int(event["second_ld_in"])
    original = args.out / "p16-g66-b72-d64-t0"
    target = args.out / "commit-audit"
    _, cmd = command(args, original, *POLICIES["borrow"])
    cmd[2:4] = [str(target), "--debug-flags=Commit,ROB",
                f"--debug-start={(start - 1) * PERIOD}", f"--debug-end={(start + end + 1) * PERIOD}"]
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if not args.recheck:
        target.mkdir(exist_ok=True)
        with (target / "run.log").open("w") as log:
            subprocess.run(cmd, check=True, stdout=log, stderr=subprocess.STDOUT, cwd=target, timeout=90)
    text = (target / "run.log").read_text(errors="replace")
    check("because m5_exit instruction encountered" in text, "unexpected audit exit")
    actual = shlex.split(next(l for l in text.splitlines() if l.startswith("command line:"))[14:])
    check(actual == cmd, "audit command mismatch")
    data = [dict(offset=i, block=-1, robblock=-1, active=-1,
                 inserted=0, own_retired=0, peer_retired=0) for i in range(end + 1)]
    with gzip.open(target / "rob.log.gz", "rt") as stream:
        for line in stream:
            if not line.lstrip()[:1].isdigit():
                continue
            offset = int(line.split(":")[0]) // PERIOD - start
            if not 0 <= offset <= end:
                continue
            row = data[offset]
            flags = re.search(r"Thread 0: block (\d) robblock (\d) active (\d)", line)
            if flags:
                row["block"], row["robblock"], row["active"] = map(int, flags.groups())
            if "[tid:0] Now has " in line:
                row["inserted"] += 1
            for t, field in enumerate(["own_retired", "peer_retired"]):
                if f"[tid:{t}] Retiring head instruction," in line:
                    row[field] += 1
    check(all(r["block"] >= 0 for r in data), "missing Commit log")
    check(next(r["offset"] for r in data if r["peer_retired"]) == int(event["first_peer_exit"]),
          "peer exit time mismatch")
    begin = int(event["gap_start"])
    resume = begin + int(event["longest_gap"])
    check(data[begin]["inserted"] and data[resume]["inserted"], "admission boundaries disagree")
    stalled = data[begin + 1:resume]
    check(all(r["block"] and not r["robblock"] and not r["inserted"] for r in stalled),
          "gap includes a cycle without Commit blocking")
    print(f"{len(stalled)} consecutive blocked cycles, admission resumes at +{resume}")
    write_table(args.out / "commit-audit.csv", data)


if __name__ == "__main__":
    main()
