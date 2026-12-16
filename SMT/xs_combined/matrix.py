#!/usr/bin/env python3
"""Replay selected XS probes as SE resources approach the SMT preset."""

import argparse
import gzip
from itertools import product
import json
import os
from pathlib import Path
import resource
import shlex
import subprocess
import sys
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "xs_lsq"))
import run_lsq as lsq
import sweep as recovery
import run as rob
from run import check, sha256

BINARY = "500999f5b308dc819d9e2c54c4a1148f5df4bbe98fda9dfbd44b5d96f0726699"
PROFILES = ("se", "sq1", "shared", "queues", "ftq", "rab", "aligned")
# Use the three actual preset functions. The extra option is only to satisfy
# the FS parser. No FS system, restorer or checkpoint is loaded.
PRESET = """
import smt_idealkmhv3 as preset
saved = sys.argv
try:
    sys.argv = saved[:1] + ["--generic-rv-cpt=/dev/null", "--mem-type=SimpleMemory",
                            "--caches", "--l2cache", "--l3cache"]
    ideal = preset.xiangshan_system_init(smt=True)
finally:
    sys.argv = saved
ideal.bp_type = "DecoupledBPUWithBTB"
assert ideal.smt and not ideal.enable_spmt and not ideal.ruby and not ideal.classic_l2
assert ideal.l2_slices == 4 and ideal.caches and ideal.l2cache and ideal.l3cache
preset.setSharedLSQParams(ideal, system)
preset.setDualFrontendProbeParams(system, ruby=ideal.ruby)
preset.setTidPartitionedPredictorParams(system)
"""


class Test(NamedTuple):
    kind: str
    n: int
    mode: str
    profile: str

    @property
    def label(self):
        return f"{self.kind}-{self.n}-{self.mode}-{self.profile}"

    @property
    def is_lsq(self):
        return self.kind in ("lq", "sq")

    @property
    def case(self):
        # A single fixed reserve has the same ceiling on the tested queue.
        return lsq.Case(self.kind, self.n, "fixed" if self.mode == "target" else self.mode)


def matrix():
    for profile in PROFILES:
        for n in (192, 280):
            yield Test("rob", n, "borrow", profile)
        if profile not in ("queues", "aligned"):
            continue
        for n, mode in product((192, 280), ("part352", "fixed72")):
            yield Test("rob", n, mode, profile)
        for phase, mode in product((16, 36), ("fixed72", "borrow")):
            yield Test("recovery", phase, mode, profile)
        for kind, ns in (("lq", (65, 70)), ("sq", (32, 37, 39))):
            for n, mode in product(ns, lsq.MODES):
                yield Test(kind, n, mode, profile)
    for kind, ns in (("lq", (65, 70)), ("sq", (32, 37, 39))):
        for n in ns:
            yield Test(kind, n, "target", "aligned")


def configure(args):
    target = args.out / "input"
    if not args.recheck and not args.resume:
        args.out.mkdir(parents=True)
        target.mkdir()
        archive = subprocess.check_output([
            "git", "-C", args.root, "archive", recovery.REV,
            "configs", "include", "util/solver", "util/xs_scripts",
        ])
        subprocess.run(["tar", "-x", "-C", target], input=archive, check=True)
    args.root = target
    cfg = target / "configs/example"
    needle = "root = Root(full_system = False, system = system)"
    source = (cfg / "se.py").read_text()
    check(source.count(needle) == 1, "SE hook changed")
    derived = source.replace(needle, PRESET + "\n" + needle)
    if not args.resume and not args.recheck:
        (cfg / "se_combined.py").write_text(derived)
    check((cfg / "se_combined.py").read_text() == derived, "derived configuration changed")
    digest = sha256(args.binary)
    check(digest == args.expect, "unexpected simulator, check --binary and --expect")
    files = ["configs/example/" + f + ".py" for f in (
        "se", "se_combined", "smt_idealkmhv3", "idealkmhv3")] + ["configs/common/xiangshan.py"]
    meta = dict(binary_sha256=digest, config_revision=recovery.REV,
                config_sha256={f: sha256(target / f) for f in files},
                compiler=rob.capture(args.prefix + "gcc", "--version").splitlines()[0],
                guest_sources={f: sha256(HERE.parent / f) for f in (
                    "xs/window.S", "xs_recovery/recovery.S", "xs_lsq/probe.S")},
                tests=[t.label for t in matrix()])
    path = args.out / "manifest.json"
    if args.resume or args.recheck:
        check(json.loads(path.read_text()) == meta, "changed inputs or plan")
    else:
        path.write_text(json.dumps(meta, indent=2) + "\n")


def guests(args, t, out):
    if t.kind == "rob":
        if not out.exists():
            out.mkdir()
        return [rob.guest(args, "probe", t.n), rob.guest(args, "light", 192)]
    if not out.exists():
        if t.is_lsq:
            opts = argparse.Namespace(**{**vars(args), "out": out.parent})
            opts.out.mkdir(exist_ok=True)
            check(lsq.prepare(opts, t.case) == out, "LSQ output path mismatch")
        else:
            recovery.build(args, out, t.n, 66, 0)
    return [out / f"t{tid}.elf" for tid in range(2)]


def command(args, t, out, images):
    params, cmd = recovery.command(args, out, 72, 72 if t.mode == "fixed72" else 64)
    cmd = [x for x in cmd if not x.startswith(("--cmd=", "--param=system.cpu"))]
    cmd += ["--cmd=" + ";".join(map(str, images))]
    if t.is_lsq:
        cmd[3:5] = ["--debug-flags=LSQUnit,LSQ,IEW,Rename", "--debug-file=all.gz"]
    # Override only the selected policy after the preset functions.
    expected = dict(params, smtLSQMode="Independent", smtLSQPolicy="Partitioned",
                    StoreQueueMultiple=2, smtLQBorrowDonorReserveEntries=48,
                    smtSQBorrowDonorReserveEntries=26)
    expected["branchPred.smtFTQMode"] = "Independent"
    if t.mode == "part352":
        expected["smtROBPolicy"] = "Partitioned"
    level = PROFILES.index(t.profile)
    if level >= 1:
        expected["StoreQueueMultiple"] = 1
    if level >= 2:
        expected["smtLSQMode"] = "Shared"
    if level >= 3 and t.mode != "half":
        expected["smtLSQPolicy"] = "DynamicBorrowing"
    if level >= 4:
        expected["branchPred.smtFTQMode"] = "Shared"
    if level >= 5:
        expected["numRABEntries"] = 352
    if t.mode == "fixed":
        expected.update(smtLQBorrowDonorReserveEntries=54, smtSQBorrowDonorReserveEntries=29)
    target = f"smt{t.kind.upper()}BorrowDonorReserveEntries"
    if t.mode == "target":
        expected[target] = 54 if t.kind == "lq" else 29
    overrides = expected
    if t.profile == "aligned":
        cmd[5] = str(args.root / "configs/example/se_combined.py")
        keys = {"part352": ["smtROBPolicy"], "fixed72": ["smtBorrowDonorReserveEntries"],
                "half": ["smtLSQPolicy"], "borrow": [], "target": [target],
                "fixed": ["smtLQBorrowDonorReserveEntries", "smtSQBorrowDonorReserveEntries"]}
        overrides = {key: expected[key] for key in keys[t.mode]}
    cmd.extend(f"--param=system.cpu[0].{k}={v!r}" for k, v in overrides.items())
    return cmd, expected


def compress_lsq(out):
    with (out / "stats.txt").open("rb") as inp, gzip.open(out / "stats.txt.gz", "wb") as gz:
        gz.write(inp.read())
    keep = (b"Inserting ", b"Committing head load", b"Completing store", b"Instruction PC",
            b"was sent ", b"LSQUnit::recvTimingResp")
    other = (b"blockRename:", b"has become full.", b"Dispatch: IQ is full", b"LSQ mode set to")
    with gzip.open(out / "all.gz", "rb") as inp, gzip.open(out / "trace.gz", "wb") as gz:
        for line in inp:
            if any(pattern in line for pattern in (keep if b".lsq.thread" in line else other)):
                gz.write(line)


def run(args, test):
    folder = "target" if test.mode == "target" else test.profile
    out = args.out / folder / test.case.label if test.is_lsq else args.out / test.label
    done = (out / "completed").exists()
    check(done or not args.recheck, f"unfinished point {test.label}")
    images = guests(args, test, out)
    cmd, expected = command(args, test, out, images)
    if not done:
        with (out / "run.log").open("w") as log:
            subprocess.run(cmd, cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
        if test.is_lsq:
            compress_lsq(out)
    log = (out / "run.log").read_text(errors="replace")
    actual = shlex.split(next(l for l in log.splitlines() if l.startswith("command line:"))[14:])
    check("because m5_exit instruction encountered" in log and actual == cmd, f"bad run at {out}")
    if not done:
        (out / "completed").touch()
    return out, images, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=os.environ.get("GEM5_ROOT", Path.home() / "workspace/GEM5_6"))
    parser.add_argument("--binary", type=Path, default=HERE.parent / "runs/vanilla-75a7284.opt")
    parser.add_argument("--expect", default=BINARY, help="expected SHA-256 of the simulator binary")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--recheck", action="store_true")
    action.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    args.root, args.binary, args.out = args.root.resolve(), args.binary.resolve(), args.out.resolve()
    args.iters, args.warm = 96, 24
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    configure(args)
    points = {}
    for test in matrix():
        print(test.label, flush=True)
        points[test] = run(args, test)
    from summarize import report
    report(args, points)


if __name__ == "__main__":
    main()
