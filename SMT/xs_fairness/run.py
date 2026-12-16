#!/usr/bin/env python3
"""Collect fixed-time XS-GEM5 SMT2 traces. Run analyze.py on the result."""
import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
from typing import NamedTuple


HERE = Path(__file__).resolve().parent
REV = "75a728493db9849fbc2efb26d82d9e2a7af7c9b0"
TICKS = 500  # 2 GHz, gem5's 1 ps tick


class Case(NamedTuple):
    rob: int = 352
    preg: int = 224
    rr: bool = False
    skip_tid: int = -1
    base: int = 0
    donor: int = 0


CASES = {
    "large": Case(),
    "rob25": Case(25),
    "rob32": Case(32),
    "rob40": Case(40),
    "preg86": Case(preg=86),
    "rob25_rr": Case(25, rr=True),
    "preg86_rr": Case(preg=86, rr=True),
    "rob25_skip0": Case(25, skip_tid=0),
    "rob25_skip1": Case(25, skip_tid=1),
    "large_reserve": Case(base=72, donor=64),
}


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def build_guests(out, prefix):
    guests = []
    for offset in (0, 64):
        guest = out / f"loop-{offset}.elf"
        entry = 0x10000 + offset
        subprocess.run([
            prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none",
            "-Wl,-Ttext=0x10000", f"-Wl,-e,{entry:#x}", "-march=rv64im",
            "-mabi=lp64", HERE / "loop.S", "-o", guest,
        ], check=True)
        subprocess.run([prefix + "objcopy", "-O", "binary", "-j", ".text",
                        guest, guest.with_suffix(".bin")], check=True)
        if int.from_bytes(guest.read_bytes()[24:32], "little") != entry:
            raise ValueError("unexpected ELF64 entry point")
        guests.append(guest)
    code, shifted = [p.with_suffix(".bin").read_bytes() for p in guests]
    if code != shifted or len(code) != 64 * 4:
        raise ValueError("loop text geometry changed")
    return guests


def simulate(binary, out, name, case, guests, warm, cycles):
    dest = out / name
    dest.mkdir()
    params = {
        "numROBEntries": case.rob, "numPhysIntRegs": case.preg,
        "CROB_instPerGroup": 1, "RobCompressPolicy": "none", "numRABEntries": 0,
        "smtROBPolicy": "DynamicBorrowing", "smtBorrowBaseReserveEntries": case.base,
        "smtBorrowDonorReserveEntries": case.donor, "smtBorrowDonorHoldCycles": 8,
        "smtDecodePolicy": "RoundRobin" if case.rr else "MultiPriority",
        "smtBorrowThrottleCycles": 8, "iewToFetchDelay": 2,
        "smtNumFetchTargetThreads": 2, "smtNumPreDispatchThreads": 2,
        "branchPred.smtNumPredictingThreads": 2, "icache.tag_load_read_ports": 4,
        "decodeWidth": 5, "renameWidth": 5,
    }
    programs = [str(guests[int(tid == case.skip_tid)]) for tid in (0, 1)]
    end = TICKS * (warm + cycles)
    cmd = [
        binary, "-d", dest, "--debug-flags=Fetch,Rename,Commit",
        "--debug-file=trace.gz", f"--debug-start={TICKS * (warm - 1)}",
        out / "configs/example/se.py", "--mem-type=SimpleMemory", "--no-pf",
        "--warmup-insts-no-switch=0", "--maxinsts=0", "--cmd=" + ";".join(programs),
        "--cpu-clock=2GHz", f"--abs-max-tick={end}", "--smt",
        *(f"--param=system.cpu[0].{k}={v!r}" for k, v in params.items()),
    ]
    with (dest / "run.log").open("w") as log:
        subprocess.run(cmd, cwd=dest, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=180)
    if f"Exiting @ tick {end} because simulate() limit reached" not in (
            dest / "run.log").read_text(errors="replace"):
        raise ValueError(f"{name} terminated early")
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.read(dest / "config.ini")
    check = {**params, "numThreads": 2, "commitWidth": 8, "smtPregPolicy": "Dynamic",
             "smtFetchBlockPolicy": "BaseLine", "enableDispatchStage": "false",
             "enableMoveElimination": "false", "enableConstantFolding": "false",
             "iewToRenameDelay": 1, "iewToCommitDelay": 1, "smtIQPolicy": "Dynamic",
             "clk_domain": "system.cpu_clk_domain"}
    for key, value in check.items():
        section, _, option = ("system.cpu." + key).rpartition(".")
        if config[section][option] != str(value):
            raise ValueError(f"{name}: config.ini {key} mismatch")
    if config["system.cpu_clk_domain"].getint("clock") != TICKS:
        raise ValueError("unexpected tick scale")
    print(f"{name} complete", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="a new directory")
    parser.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    parser.add_argument("--cases", default=",".join(CASES))
    parser.add_argument("--warm", type=int, default=4000)
    parser.add_argument("--cycles", type=int, default=3000)
    args = parser.parse_args()
    cases = {name: CASES[name] for name in args.cases.split(",")}
    if args.warm < 2 or args.cycles < 4 or args.cycles % 4:
        parser.error("warm >= 2 and cycles must be a positive multiple of 4")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    out = args.out.resolve()
    out.mkdir(parents=True)
    binary = (args.binary or args.repo / "build/RISCV/gem5.opt").resolve()
    with (out / "configs.tar").open("wb") as archive:
        subprocess.run(["git", "-C", args.repo, "archive", REV, "configs"],
                       stdout=archive, check=True)
    subprocess.run(["tar", "-xf", "configs.tar"], cwd=out, check=True)
    guests = build_guests(out, args.prefix)
    files = [binary, HERE / "run.py", HERE / "loop.S", out / "configs/example/se.py",
             *guests, guests[0].with_suffix(".bin")]
    meta = dict(config_revision=REV, compiler=subprocess.check_output(
        [args.prefix + "gcc", "--version"], text=True).splitlines()[0],
        sha256={p.name: sha(p) for p in files}, ticks=TICKS, warm=args.warm,
        cycles=args.cycles, cases={name: case._asdict() for name, case in cases.items()})
    (out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    for name, case in cases.items():
        simulate(binary, out, name, case, guests, args.warm, args.cycles)
    if any(sha(p) != meta["sha256"][p.name] for p in files):
        raise ValueError("input changed during the run")


if __name__ == "__main__":
    main()
