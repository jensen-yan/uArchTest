#!/usr/bin/env python3
"""Run the isolated Commit ROB admission probe with the existing SMT2 suites."""
import argparse
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

HERE = Path(__file__).resolve().parent
MODES = ("orig", "tie", "rr")
CASES = "rob25,rob25_skip0,rob25_skip1,rob32,rob40,large_reserve"
TAG = "XS_ROB_ARB_v1="


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_mode(directory, mode):
    log = (directory / "run.log").read_text(errors="replace")
    tags = re.findall(TAG + r"(\S+)", log)
    if tags != ([] if mode == "stock" else [mode]):
        raise ValueError(f"wrong simulator mode {directory}, saw {tags}, expected {mode}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_review")
    p.add_argument("--binary", type=Path, required=True, help="patched gem5.opt")
    p.add_argument("--reference-binary", type=Path, help="also run an unpatched gem5.opt")
    p.add_argument("--suite", choices=("fairness", "policy", "pressure"), default="fairness")
    p.add_argument("--cases", default=CASES)
    p.add_argument("--pairs")
    p.add_argument("--policies", default="borrow")
    p.add_argument("--prefix", default="riscv64-linux-gnu-")
    p.add_argument("--warm", type=int)
    p.add_argument("--cycles", type=int)
    p.add_argument("--dry-run", action="store_true", help="only display commands")
    args = p.parse_args()
    out = args.out.resolve()
    pressure = args.suite == "pressure"
    suite = HERE.parent / ("xs_policy" if pressure else "xs_" + args.suite)
    runner = HERE / "pressure.py" if pressure else suite / "run.py"
    modes = (["stock"] if args.reference_binary else []) + list(MODES)
    jobs = {}
    for mode in modes:
        binary = (args.reference_binary if mode == "stock" else args.binary).resolve()
        cmd = [sys.executable, "-B", runner, "--out", out / mode,
               "--repo", args.repo.resolve(), "--binary", binary, "--prefix", args.prefix]
        if args.suite == "fairness":
            cmd += ["--cases", args.cases]
        elif pressure:
            cmd += ["--pairs", args.pairs or "a192-b192", "--policies", args.policies]
        else:
            cmd += ["--pairs", args.pairs or "weight-rng,rng-weight", "--policies", args.policies]
        for key in ("warm", "cycles"):
            if getattr(args, key) is not None:
                cmd += ["--" + key, getattr(args, key)]
        jobs[mode] = list(map(str, cmd))
        env = ["env", "-u", "XS_ROB_ARB"] if mode == "stock" else ["env", "XS_ROB_ARB=" + mode]
        print(shlex.join(env + jobs[mode]), flush=True)
    report = [sys.executable, "-B", str(HERE / "analyze.py"), str(out)]
    if args.dry_run:
        print(shlex.join(report))
        return
    for path, expected in ((args.binary, True), (args.reference_binary, False)):
        if path:
            with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as image:
                if (image.find(TAG.encode()) >= 0) != expected:
                    p.error(f"{path} does not look like the expected build (patched={expected})")
    out.mkdir(parents=True)
    files = [HERE / s for s in ("run.py", "analyze.py", "rob-admission.patch")] + [
        suite / "run.py", HERE / "pressure.py" if pressure else suite / "analyze.py"]
    inputs = {str(f.relative_to(HERE.parent)): sha(f) for f in files}
    meta = dict(suite=args.suite, jobs=jobs, sha256=inputs)
    (out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    for mode, cmd in jobs.items():
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("XS_ROB_ARB", None)
        if mode != "stock":
            env["XS_ROB_ARB"] = mode
        subprocess.run(cmd, check=True, env=env)
        for log in (out / mode).glob("*/run.log"):
            verify_mode(log.parent, mode)
    if any(sha(HERE.parent / k) != value for k, value in inputs.items()):
        raise ValueError("scripts or patch changed during the run")
    subprocess.run(report, check=True)


if __name__ == "__main__":
    main()
