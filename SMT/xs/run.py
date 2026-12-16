#!/usr/bin/env python3
"""Run a small, deliberately controlled ROB experiment under XS-GEM5 SE."""

import argparse
from collections import deque
import configparser
import csv
from functools import lru_cache
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shlex
from statistics import median
import subprocess
import sys
import tempfile
from typing import NamedTuple


HERE = Path(__file__).resolve().parent


class Case(NamedTuple):
    total: int
    peer: str = "light"
    reserve: tuple = ()  # Empty tuple selects Partitioned.
    tid: int = 0
    serial: bool = False
    hold: int = 8
    width: int = 5


class Load(NamedTuple):
    pc: bytes
    insert: int
    entries: int
    insert_tick: int
    retire: int = -1
    retire_tick: int = -1


CASES = {
    "st160": Case(160, "off"),
    "st320": Case(320, "off"),
    "st352": Case(352, "off"),
    "part320": Case(320),
    "part352": Case(352),
    "fixed176": Case(352, reserve=(176, 176)),
    "fixed72": Case(352, reserve=(72, 72)),
    "borrow": Case(352, reserve=(72, 64)),
    "nohold": Case(352, reserve=(72, 64), hold=0),
    "fixed64": Case(352, reserve=(64, 64)),
    "fixed64_w4": Case(352, reserve=(64, 64), width=4),
    "swap": Case(352, reserve=(72, 64), tid=1),
    "serial": Case(352, serial=True),
    "busy_part": Case(352, "pressure"),
    "busy_fixed72": Case(352, "pressure", (72, 72)),
    "busy_fixed64": Case(352, "pressure", (64, 64)),
    "busy_borrow": Case(352, "pressure", (72, 64)),
}


def check(ok, description):
    if not ok:
        raise ValueError(description)


def refinement(gaps, timing):
    # The bracket is selected only from timing. Only the later analysis
    # consults the ROB's configured capacity and the trace.
    low, high = max(zip(gaps, gaps[1:]), key=lambda p: timing[p[1]] / timing[p[0]])
    if timing[high] / timing[low] < 1.20:
        return []
    return [n for n in range(low - 3, high + 4) if n not in gaps]


def capture(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def sha256(path):
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def snapshot(args):
    """Use a pinned config tree, independent of the prebuilt simulator."""
    revision = capture("git", "-C", args.root, "rev-parse", "--verify",
                       args.revision + "^{commit}")
    target = args.out / "input"
    target.mkdir()
    archive = subprocess.check_output(["git", "-C", args.root, "archive", revision,
                                       "configs", "include"])
    subprocess.run(["tar", "-x", "-C", target], input=archive, check=True)
    args.root = target
    return revision


def guest(args, kind, gap):
    path = args.out / f"{kind}-{gap}.elf"
    if not path.is_file():
        check(not args.recheck, f"missing guest {path}")
        # The unpartitioned SE predictor can alias when two different loops
        # start at the same virtual PC in different address spaces.
        layout = (["-Wl,-Ttext-segment=0x40000,-Ttext=0x40c00"]
                  if kind == "pressure" else [])
        subprocess.run([
            args.prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none", *layout,
            "-march=rv64im_zicsr", "-mabi=lp64", "-I", args.root / "include",
            f"-DGAP={gap}", f"-DITERS={args.iters}", f"-DWARM={args.warm}",
            f"-D{kind.upper()}", HERE / "window.S", "-o", path,
        ], check=True)
    return path


@lru_cache(maxsize=None)
def image_hash(prefix, elf):
    # GCC's temporary object name in .symtab varies across equivalent links.
    with tempfile.TemporaryDirectory() as tmp:
        image = Path(tmp) / "image.bin"
        subprocess.run([prefix + "objcopy", "-O", "binary", "-j", ".text",
                        "-j", ".data", elf, image], check=True)
        return sha256(image)


def load_pcs(args, elf, gap):
    symbols = capture(args.prefix + "nm", elf).splitlines()
    addresses = [int(line.split()[0], 16) for line in symbols
                 if line.endswith((" load_a", " load_b"))]
    check(len(addresses) == 2 and addresses[1] - addresses[0] == (gap + 1) * 4,
          f"unexpected load spacing in {elf}")
    return [f"(0x{pc:x}=>".encode() for pc in addresses]


def occupancy(path, start, pcs, tid, nloads, gap, total, base, period):
    """Replay ROB insert, retire and squash events in simulator order."""
    peaks = [0, 0]
    used = [0, 0]
    pending = deque()
    committed = []
    above_base = [0, 0]
    joint_peak = inserts = 0
    pc = None
    with gzip.open(path, "rb") as log:
        for event, line in enumerate(log):
            if b"Adding inst PC" in line:
                pc = line.split(b" PC ", 1)[1].split(b"=>", 1)[0] + b"=>"
            elif b"Now has " in line:
                tick, _, who, _, _, count, _ = line.split()
                thread = int(who[5:-1])
                used[thread] += 1
                check(used[thread] == int(count), "inconsistent ROB history")
                now = int(tick[:-1])
                if now < start:
                    continue
                peaks[thread] = max(peaks[thread], used[thread])
                joint_peak = max(joint_peak, sum(used))
                if base and used[thread] > total - base:
                    above_base[thread] += 1
                if thread == tid and pc in pcs:
                    inserts += 1
                    pending.append(Load(pc, event, used[tid], now))
            elif (b"Retiring head instruction," in line
                  or b"Squashing instruction PC" in line
                  or b"Draining squashed head instruction," in line):
                tick, _, who, _ = line.split(maxsplit=3)
                thread = int(who[5:-1])
                used[thread] -= 1
                if thread != tid or int(tick[:-1]) < start:
                    continue
                pc_out = line.split(b" PC ", 1)[1].split(b"=>", 1)[0] + b"=>"
                if pc_out in pcs:
                    ld = pending.pop() if b"Squashing" in line else pending.popleft()
                    check(ld.pc == pc_out, "unexpected LD leaving ROB")
                    if b"Retiring" in line:
                        committed.append(ld._replace(retire=event, retire_tick=int(tick[:-1])))
    check(len(committed) == nloads and all(ld.pc == pcs[i % 2]
          for i, ld in enumerate(committed)), "missing or reordered committed LDs")
    # Entry events can precede retirement even for a data-dependent LD.
    overlaps = sum(curr.insert < prev.retire for prev, curr in zip(committed, committed[1:]))
    # Signed lead of this LD's ROB entry over the preceding LD's retirement.
    lead = [(prev.retire_tick - curr.insert_tick) / period
            for prev, curr in zip(committed, committed[1:])]
    check(overlaps == sum(ld.entries >= gap + 2 for ld in committed[1:]),
          "LD overlap disagrees with instruction spacing")
    check(joint_peak <= total, "joint occupancy exceeds ROB size")
    return dict(peak=peaks[tid], peer_peak=peaks[1 - tid], joint_peak=joint_peak,
                overlap_pairs=overlaps, extra_load_inserts=inserts - nloads,
                median_lead_cycles=median(lead),
                above_base_inserts=above_base[tid], peer_above_base_inserts=above_base[1 - tid])


def run(args, name, gap):
    case = CASES[name]
    out = args.out / f"{name}-{gap}"
    if not args.recheck:
        out.mkdir()
    probe = guest(args, "serial" if case.serial else "probe", gap)
    elfs = [str(probe)]
    if case.peer != "off":
        elfs.insert(1 - case.tid, str(guest(args, case.peer, 192)))
    if case.peer == "pressure":
        peer_pc = load_pcs(args, elfs[1 - case.tid], 192)
        check(peer_pc[0] == b"(0x40c40=>", "unexpected pressure peer layout")
    threads = len(elfs)
    base, donor = case.reserve or (72, 64)
    params = {
        "numROBEntries": case.total, "CROB_instPerGroup": 1,
        "RobCompressPolicy": "none", "numRABEntries": 0,
        "smtROBPolicy": "DynamicBorrowing" if case.reserve else "Partitioned",
        "smtBorrowBaseReserveEntries": base, "smtBorrowDonorReserveEntries": donor,
        "smtBorrowDonorHoldCycles": case.hold, "decodeWidth": case.width,
        "renameWidth": case.width,
        "smtNumFetchTargetThreads": threads, "smtNumPreDispatchThreads": threads,
        "branchPred.smtNumPredictingThreads": threads, "icache.tag_load_read_ports": 4,
    }
    cmd = [
        args.binary, "-d", out, "--debug-flags=ROB", "--debug-file=rob.log.gz",
        args.root / "configs/example/se.py", "--mem-type=SimpleMemory", "--no-pf",
        "--warmup-insts-no-switch=0", "--maxinsts=0", "--cmd=" + ";".join(elfs),
        f'--param=system.mem_ctrls[0].latency="{args.latency}ns"',
        *(["--smt"] if threads == 2 else []),
        *(f"--param=system.cpu[0].{k}={v!r}" for k, v in params.items()),
    ]
    if not args.recheck:
        with (out / "run.log").open("w") as log:
            subprocess.run(cmd, cwd=out, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=90)
    msg = (out / "run.log").read_text(errors="replace")
    check("because m5_exit instruction encountered" in msg, f"wrong exit at {out}")
    actual = shlex.split(next(l for l in msg.splitlines() if l.startswith("command line:"))[14:])
    check(actual == list(map(str, cmd)), f"command mismatch at {out}")
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.read(out / "config.ini")
    for key, value in {**params, "numThreads": threads,
                       "enableDispatchStage": "false", "commitWidth": 8,
                       "smtLSQMode": "Independent", "smtPregPolicy": "Dynamic",
                       "smtIQPolicy": "Dynamic", "branchPred.smtFTQMode": "Independent",
                       "numPhysIntRegs": 224, "LQEntries": 120, "SQEntries": 64}.items():
        section, _, option = ("system.cpu." + key).rpartition(".")
        check(config[section][option] == str(value), f"configuration mismatch at {key}")
    check(all(config[sec].get("prefetcher", "Null") == "Null" for sec in config.sections()),
          "unexpected prefetcher")
    check(config["system.cpu_clk_domain"]["clock"] == "333", "unexpected CPU clock")
    check(config["system.mem_ctrls"]["type"] == "SimpleMemory"
          and int(config["system.mem_ctrls"]["latency"]) == 1000 * args.latency,
          "wrong memory type or latency")
    stats = (out / "stats.txt").read_text()
    check(stats.count("Begin Simulation Statistics") == 1, "ambiguous ROI")
    s = dict(re.findall(r"^(\S+)\s+([\d.]+)\s", stats, re.M))

    def count(key, tid=case.tid):
        return int(s["system.cpu." + key + (f"::{tid}" if threads == 2 else "")])

    def reads(tid):
        return int(s[f"system.cpu.commit.committedInstType_{tid}::MemRead"])

    insts = count("commit.instsCommitted")
    loads = reads(case.tid)
    check(insts == args.iters * 2 * (gap + 1) + 3 and loads == 2 * args.iters,
          f"wrong guest instruction or load count at {out}")
    peer_insts = count("commit.instsCommitted", 1 - case.tid) if threads == 2 else 0
    peer_loads = reads(1 - case.tid) if threads == 2 else 0
    check(threads == 1 or peer_insts > 0, "peer made no progress")
    if case.peer == "pressure":
        check(0 < peer_loads < 8 * (args.iters + args.warm), "invalid pressure workload")
    l3 = int(s["system.l3.demandMisses::cpu.data"])
    check(abs(l3 - loads - peer_loads) <= 6, f"unexpected L3 misses at {out}")
    l3_miss_ticks = int(s["system.l3.demandMissLatency::cpu.data"])
    sim_ticks = int(s["simTicks"])
    cycles = int(s["system.cpu.numCycles"])
    mispred = count("commit.branchMispredicts")
    peer_mispred = count("commit.branchMispredicts", 1 - case.tid) if threads == 2 else 0
    check(mispred <= 5 and peer_mispred <= 5, f"branch interference at {out}")
    occ = occupancy(out / "rob.log.gz", int(s["finalTick"]) - sim_ticks,
                    load_pcs(args, probe, gap), case.tid, loads, gap, case.total,
                    base if case.reserve else 0, int(config["system.cpu_clk_domain"]["clock"]))
    limit = case.total - (donor if case.hold else base) if case.reserve else case.total // threads
    check(0 < occ["peak"] <= limit and occ["peer_peak"] <= limit,
          f"impossible ROB occupancy at {out}")
    return dict(case=name, gap=gap, threads=threads, probe_tid=case.tid,
                total=case.total, policy=params["smtROBPolicy"], base=base, donor=donor,
                hold=case.hold, cycles=cycles, cycles_per_pair=round(cycles / args.iters, 4),
                probe_insts=insts, peer_insts=peer_insts, probe_loads=loads,
                peer_loads=peer_loads, l3_data_misses=l3,
                l3_miss_ticks=l3_miss_ticks, sim_ticks=sim_ticks,
                l3_miss_concurrency=round(l3_miss_ticks / sim_ticks, 5),
                mispred=mispred, peer_mispred=peer_mispred, **occ,
                rob_full=count("commit.ROBFull"), reg_full=count("rename.fullRegistersEvents"),
                iq_full=int(s["system.cpu.iew.iqFullEvents"]),
                lsq_full=int(s["system.cpu.iew.lsqFullEvents"]),
                peer_state_changes=(count("commit.ROBBorrowingStateChange", 1 - case.tid)
                                    if threads == 2 else 0),
                image_sha256=image_hash(args.prefix, probe),
                peer_sha256=image_hash(args.prefix, elfs[1 - case.tid]) if threads == 2 else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=os.environ.get(
        "GEM5_ROOT", Path.home() / "workspace/GEM5_6"))
    parser.add_argument("--binary", type=Path, default=os.environ.get("GEM5_BIN"))
    parser.add_argument("--revision", default="HEAD",
                        help="git revision for configs/ and include/, independent of --binary")
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    parser.add_argument("--out", type=Path, required=True, help="fresh output directory")
    parser.add_argument("--recheck", action="store_true",
                        help="reparse --out from its manifest without running gem5")
    parser.add_argument("--cases", default="st320,part320,part352,fixed72,borrow,serial",
                        help="all or comma-separated names: " + ", ".join(CASES))
    parser.add_argument("--gaps", help="comma-separated N values, disables refinement")
    parser.add_argument("--iters", type=int, default=96)
    parser.add_argument("--warm", type=int, default=24)
    parser.add_argument("--latency", type=int, default=100, help="SimpleMemory ns")
    args = parser.parse_args()
    args.root = args.root.resolve()
    args.binary = (args.binary or args.root / "build/RISCV/gem5.opt").resolve()
    args.out = args.out.resolve()
    if args.recheck:
        meta = json.loads((args.out / "manifest.json").read_text())
        args.binary = Path(meta["binary"])
        args.root = args.out / "input"
        args.iters, args.warm, args.latency = meta["iters"], meta["warm"], meta["latency_ns"]
        args.cases = ",".join(meta["cases"])
        args.gaps = None if meta["refine"] else ",".join(map(str, meta["gaps"]))
        check(sha256(args.root / "configs/example/se.py") == meta["config_sha256"],
              "configuration source changed")
    cases = list(CASES) if args.cases == "all" else args.cases.split(",")
    gaps = (sorted(set(map(int, args.gaps.split(",")))) if args.gaps
            else list(range(112, 385, 16)))
    check(2 <= min(gaps) <= max(gaps) <= 480, "need 2 <= N <= 480 for one branch")
    check(args.iters >= 16 and args.warm >= 4 and args.latency > 0, "invalid run length")
    check(len(cases) == len(set(cases)) and set(cases) <= CASES.keys(), "invalid cases")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if not args.recheck:
        args.out.mkdir(parents=True)
        root = args.root
        revision = snapshot(args)
        meta = dict(argv=sys.argv, root=str(root), binary=str(args.binary),
                    binary_sha256=sha256(args.binary), guest_source_sha256=sha256(HERE / "window.S"),
                    compiler=capture(args.prefix + "gcc", "--version").splitlines()[0],
                    config_sha256=sha256(args.root / "configs/example/se.py"),
                    config_revision=revision,
                    warm=args.warm, iters=args.iters, latency_ns=args.latency,
                    cases=cases, gaps=gaps, refine=not args.gaps)
        (args.out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    csv_out = args.out / ("rechecked.csv" if args.recheck else "points.csv")
    with csv_out.open("w", newline="") as f:
        writer = None
        for name in cases:
            rows = {}
            points = list(gaps)
            while points:
                for gap in points:
                    row = run(args, name, gap)
                    if writer is None:
                        writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                        writer.writeheader()
                    writer.writerow(row)
                    f.flush()
                    rows[gap] = row["cycles_per_pair"]
                    print(f"{name:12} N={gap:3} cycles/pair={rows[gap]:7.2f} "
                          f"peak={row['peak']:3} peer={row['peer_peak']:3}", flush=True)
                if args.gaps or len(rows) > len(gaps):
                    break
                points = refinement(gaps, rows)
    check((args.recheck or sha256(args.binary) == meta["binary_sha256"])
          and sha256(HERE / "window.S") == meta["guest_source_sha256"],
          "simulator or guest source changed during run")
    print(csv_out)


if __name__ == "__main__":
    main()
