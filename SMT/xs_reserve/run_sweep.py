#!/usr/bin/env python3
"""Extend the two existing SE experiments with a common reserve grid."""
import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
RESERVES = (64, 68, 72, 76, 80, 96, 112, 128, 144, 160, 176)
POLICIES = {**{f"r{x}": (x, x) for x in RESERVES}, "borrow": (72, 64)}
APPS = ("rng", "walk", "walk4", "hash")
# Include gaps from the original recovery run, the transition around 72, and
# larger bursts. Both TIDs and the same four pause phases are run for each.
GAPS = (48, 60, 62, 64, 66, 68, 70, 72, 76, 80, 88, 92, 96, 112, 128, 144, 160, 168)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("batch", choices=(*APPS, "recovery"))
    p.add_argument("--out", type=Path, required=True, help="common output parent")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    p.add_argument("--recheck", action="store_true", help="analyze existing traces")
    args = p.parse_args()
    os.environ.pop("XS_ROB_ARB", None)
    out = args.out.resolve() / args.batch
    common = ["--binary", str(args.binary.resolve()), "--out", str(out)]
    # These two standalone drivers each import a different module named 'run'.
    # Keep one batch per interpreter so that their imports cannot shadow each other.
    if args.batch == "recovery":
        sys.path.insert(0, str(ROOT / "xs_recovery"))
        import sweep
        sweep.POLICIES = POLICIES
        sweep.GAPS = GAPS
        sys.argv = ["sweep.py", *common, "--root", str(args.repo.resolve())]
        if args.recheck:
            sys.argv.append("--recheck")
        sweep.main()
    else:
        sys.path.insert(0, str(ROOT / "xs_policy"))
        import run
        import analyze
        if not args.recheck:
            run.POLICIES = POLICIES
            sys.argv = ["run.py", *common, "--repo", str(args.repo.resolve()), "--cycles", "262144",
                        "--pairs", f"weight-{args.batch},{args.batch}-weight"]
            run.main()
        sys.argv = ["analyze.py", str(out)]
        analyze.main()


if __name__ == "__main__":
    main()
