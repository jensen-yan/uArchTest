#!/usr/bin/env python3
"""Probe shared LSQ admission in XS-GEM5 SE with two independent cold reads."""

import argparse
import configparser
from dataclasses import dataclass
import gzip
from itertools import product
import json
import os
from pathlib import Path
import resource
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "xs_recovery"))
from sweep import (PERIOD, REV, capture, check, command as rob_command, image_hash,
                   sha256, snapshot, symbols, write_table)

ITERS, SKIP = 12, 4
MODES = ("half", "fixed", "borrow")
BASE = {"sq": 35, "lq": 66}
LIMIT = {"sq": dict(half=32, fixed=35, borrow=38),
         "lq": dict(half=60, fixed=66, borrow=72)}


@dataclass(frozen=True)
class Case:
    group: str
    n: int
    mode: str

    @property
    def queue(self):
        return self.group[:2]

    @property
    def tid(self):
        return int(self.group.endswith("swap"))

    @property
    def light(self):
        return self.group.endswith("light")

    @property
    def pad(self):
        return 40 - self.n if self.group == "sq-pad" else 0

    @property
    def limit(self):
        mode = "fixed" if self.light and self.mode == "borrow" else self.mode
        return LIMIT[self.queue][mode]

    @property
    def label(self):
        return f"{self.group}-{self.n}-{self.mode}"


def plan(smoke):
    groups = dict(sq=(32, 37, 39), lq=(65, 71)) if smoke else {
        "sq": range(27, 41), "sq-lines": (28, 32, 33, 35, 36, 37, 38, 39),
        "sq-pad": range(27, 39), "sq-light": (32, 35, 37, 39), "sq-swap": (32, 35, 37, 39),
        "lq": (56, 58, 59, 60, 63, 64, 65, 66, 69, 70, 71),
        "lq-light": (64, 65, 70, 71), "lq-swap": (58, 59, 64, 65, 70, 71),
    }
    return [Case(group, n, mode) for group, ns in groups.items()
            for n, mode in product(ns, MODES[1:] if group.endswith("light") else MODES)]


def prepare(args, case):
    out = args.out / case.label
    if not args.recheck:
        out.mkdir()
        for tid in range(2):
            flags = []
            if tid != case.tid:
                flags = ["-DLIGHT" if case.light else "-DPEER",
                         "-Wl,-Ttext-segment=0x40000,-Ttext=0x40c00"]
            elif case.group == "sq-lines":
                flags = ["-DLINES"]
            elif case.queue == "lq":
                flags = ["-DLQ"]
            subprocess.run([
                args.prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none",
                "-march=rv64im_zicsr", "-mabi=lp64", "-I", args.root / "include",
                f"-DITERS={ITERS}", f"-DCOUNT={case.n}", f"-DPAD={case.pad}",
                *flags, HERE / "probe.S", "-o", out / f"t{tid}.elf",
            ], check=True)
    return out


def command(args, case, out, raw):
    params, cmd = rob_command(args, out, 72, 72)
    cmd[2:5] = [str(raw), "--debug-flags=LSQUnit,LSQ,IEW,Rename", "--debug-file=trace.gz"]
    extra = dict(StoreQueueMultiple=1, smtLSQMode="Shared",
                 smtLSQPolicy="Partitioned" if case.mode == "half" else "DynamicBorrowing",
                 smtLQBorrowDonorReserveEntries=54 if case.mode == "fixed" else 48,
                 smtSQBorrowDonorReserveEntries=29 if case.mode == "fixed" else 26)
    cmd.extend(f"--param=system.cpu[0].{k}={v!r}" for k, v in extra.items())
    return {**params, **extra}, cmd


def simulate(args, case, out):
    # Compress the config and statistics, retaining the original order of all
    # trace lines used in the replay. The full simulator dump is temporary.
    with TemporaryDirectory(dir=out) as tmp:
        raw = Path(tmp)
        _, cmd = command(args, case, out, raw)
        with (out / "run.log").open("w") as log:
            subprocess.run(cmd, cwd=raw, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=90)
        for name in ("config.ini", "stats.txt"):
            with gzip.open(out / (name + ".gz"), "wb") as target:
                target.write((raw / name).read_bytes())
        with gzip.open(raw / "trace.gz", "rb") as src, gzip.open(out / "trace.gz", "wb") as dest:
            for line in src:
                if b".lsq.thread" in line:
                    if (b"Inserting " in line or b"Committing head load" in line
                            or b"Completing store" in line or b"Instruction PC" in line
                            or b"was sent " in line or b"LSQUnit::recvTimingResp" in line):
                        dest.write(line)
                elif (b"blockRename:" in line or b"has become full." in line
                      or b"Dispatch: IQ is full" in line or b"LSQ mode set to" in line):
                    dest.write(line)


def validate(args, case, out):
    log = (out / "run.log").read_text(errors="replace")
    check("because m5_exit instruction encountered" in log, f"wrong exit at {out}")
    actual = shlex.split(next(l for l in log.splitlines() if l.startswith("command line:"))[14:])
    params, cmd = command(args, case, out, actual[2])
    check(actual == cmd and Path(actual[2]).parent == out, f"command mismatch at {out}")
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    with gzip.open(out / "config.ini.gz", "rt") as source:
        cfg.read_file(source)
    for key, value in {**params, "numThreads": 2, "enableDispatchStage": "false", "commitWidth": 8,
                       "smtPregPolicy": "Dynamic", "smtIQPolicy": "Dynamic",
                       "branchPred.smtFTQMode": "Independent", "numPhysIntRegs": 224,
                       "LQEntries": 120, "SQEntries": 64, "RARQEntries": 96, "RAWQEntries": 56,
                       "smtRARQPolicy": "Dynamic", "smtRAWQPolicy": "Dynamic",
                       "SbufferEntries": 16, "SbufferEvictThreshold": 8,
                       "smtLQBorrowBaseReserveEntries": 54, "smtSQBorrowBaseReserveEntries": 29,
                       "smtLQBorrowDonorHoldCycles": 1, "smtSQBorrowDonorHoldCycles": 8,
                       "lsqBorrowDonorSkipRenameGate": "true"}.items():
        section, _, option = ("system.cpu." + key).rpartition(".")
        check(cfg[section][option] == str(value), f"configuration mismatch at {key}")
    check(all(cfg[sec].get("prefetcher", "Null") == "Null" for sec in cfg.sections())
          and int(cfg["system.cpu_clk_domain"]["clock"]) == PERIOD
          and cfg["system.mem_ctrls"]["type"] == "SimpleMemory"
          and cfg["system.mem_ctrls"]["latency"] == "100000", "unexpected simulator setup")
    probe, peer = out / f"t{case.tid}.elf", out / f"t{1-case.tid}.elf"
    sym = symbols(args.prefix, probe)
    data = 0x11000 if case.queue == "lq" else 0x12000
    check(sym["second"] - sym["first"] == 4 * (case.n + case.pad + 1)
          and [sym[k] for k in ("first", "scratch", "list_a", "list_b")]
          == [0x10200, data, data + 4096, data + 8192], "unexpected code or data placement")
    if not case.light:
        check(symbols(args.prefix, peer)["peer_ld"] == 0x40c40, "unexpected peer layout")
    hashes = (image_hash(args.prefix, probe), image_hash(args.prefix, peer))
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=os.environ.get("GEM5_ROOT", Path.home() / "workspace/GEM5_6"))
    parser.add_argument("--binary", type=Path, default=os.environ.get("GEM5_BIN"))
    parser.add_argument("--out", type=Path, required=True, help="fresh simulation path")
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    parser.add_argument("--smoke", action="store_true", help="only 15 points")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--recheck", action="store_true", help="parse existing traces, no simulation")
    action.add_argument("--resume", action="store_true", help="continue after a completed point")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.binary = (args.binary or args.root / "build/RISCV/gem5.opt").resolve()
    args.root = args.root.resolve()
    args.revision = REV
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if args.resume:
        check(not (args.out / "manifest.json").exists(), "use --recheck for a finished run")
        with TemporaryDirectory() as tmp:
            check_input = argparse.Namespace(root=args.root, out=Path(tmp), revision=REV)
            snapshot(check_input)
            for src in check_input.root.rglob("*"):
                if src.is_file():
                    dst = args.out / "input" / src.relative_to(check_input.root)
                    check(src.read_bytes() == dst.read_bytes(), f"changed input {dst}")
    if args.recheck or args.resume:
        args.root = args.out / "input"
    else:
        args.out.mkdir(parents=True)
        snapshot(args)
    parent = json.loads((HERE.parent / "xs/data/manifest.json").read_text())
    config, binary = sha256(args.root / "configs/example/se.py"), sha256(args.binary)
    check(config == parent["config_sha256"], "need the same SE config snapshot as SMT/xs")
    images = {}
    cases = plan(args.smoke)
    meta = dict(binary_sha256=binary, same_binary_as_xs=binary == parent["binary_sha256"],
                config_revision=REV, config_sha256=config, guest_source_sha256=sha256(HERE / "probe.S"),
                compiler=capture(args.prefix + "gcc", "--version").splitlines()[0],
                iterations=ITERS, skipped=SKIP, points=len(cases), smoke=args.smoke, image_sha256=images)
    for case in cases:
        out = args.out / case.label
        existing = args.resume and out.is_dir()
        if not args.recheck and not existing:
            prepare(args, case)
            simulate(args, case, out)
        hashes = validate(args, case, out)
        if existing:
            with TemporaryDirectory() as tmp:
                rebuilt = prepare(argparse.Namespace(**{**vars(args), "out": Path(tmp)}), case)
                check(hashes == tuple(image_hash(args.prefix, rebuilt / f"t{t}.elf")
                                      for t in (case.tid, 1-case.tid)), "changed probe or peer")
        label = f"{case.queue}-n{case.n}-p{case.pad}" + ("-lines" if case.group == "sq-lines" else "")
        for key, digest in zip((label, "light" if case.light else "peer"), hashes):
            check(images.setdefault(key, digest) == digest, "mismatched guest images")
        print(case.label, flush=True)
    manifest = args.out / "manifest.json"
    if args.recheck:
        check(json.loads(manifest.read_text()) == meta, "inputs or sweep points changed")
    else:
        manifest.write_text(json.dumps(meta, indent=2) + "\n")
    from replay import report
    report(args.out, cases)


if __name__ == "__main__":
    main()
