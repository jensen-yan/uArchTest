#!/usr/bin/env python3
"""Run independent processes for each conflict policy using identical guest inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
MODES = ("orig", "local", "bucket", "lag", "gated", "flags", "rr", "tie",
         "burst4", "burst8", "burst16", "burst32")
PAIRS = ("a192-b192", "a184-b192", "b192-a184", "a176-b176", "a200-b192", "b192-a200",
         "a160-b160", "b192-a192")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--binary", required=True, type=Path)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    p.add_argument("--modes", default=",".join(MODES))
    p.add_argument("--pairs", default=",".join(PAIRS))
    p.add_argument("--policies", default="borrow,fixed")
    p.add_argument("--cycles", type=int, default=262144)
    p.add_argument("--warm", type=int, default=8192)
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    modes = args.modes.split(",")
    if len(set(modes)) != len(modes) or not set(modes) <= set(MODES) or "orig" not in modes:
        p.error("Pass unique known modes including orig.")
    args.out.mkdir(parents=True)

    def simulate(mode):
        cmd = [sys.executable, "-B", HERE.parent / "xs_arb/pressure.py",
               "--repo", args.repo, "--binary", args.binary, "--out", args.out / mode,
               "--pairs", args.pairs, "--policies", args.policies,
               "--cycles", str(args.cycles), "--warm", str(args.warm)]
        with (args.out / (mode + ".log")).open("w") as log:
            subprocess.run(cmd, env={**os.environ, "XS_ROB_ARB": mode}, stdout=log,
                           stderr=subprocess.STDOUT, check=True)
        print("finished", mode, flush=True)

    with ThreadPoolExecutor(max_workers=args.j) as pool:
        list(pool.map(simulate, modes))


if __name__ == "__main__":
    main()
