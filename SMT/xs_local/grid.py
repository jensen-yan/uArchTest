#!/usr/bin/env python3
"""Reproducible pairs and modes for a fixed-reserve sensitivity test."""
import argparse
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
MODES = "orig,local,bucket,lag,rr"


def grid():
    for n in range(152, 217, 2):
        yield f"a{n}-b{n}"
    for n in range(152, 217, 2):
        if n != 192:
            yield f"a{n}-b192"
            yield f"b192-a{n}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    parser.add_argument("-j", type=int, default=1)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    common = ["--binary", args.binary.resolve(), "--modes", MODES, "-j", str(args.j)]
    if not args.check_only:
        subprocess.run([sys.executable, "-B", HERE / "run_local.py", *common,
                        "--out", args.out, "--repo", args.repo, "--pairs", ",".join(grid()),
                        "--policies", "fixed", "--cycles", "65536"], check=True)
    subprocess.run([sys.executable, "-B", HERE / "check_local.py", args.out, *common], check=True)
