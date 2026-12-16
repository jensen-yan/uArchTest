#!/usr/bin/env python3
"""Measure transient ROB admission and useful completion after a serialized stall."""

import argparse
from bisect import bisect_right
from collections import deque
import configparser
import csv
import gzip
from itertools import product
import json
import os
from pathlib import Path
import re
import resource
import shlex
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "xs"))
from run import capture, check, image_hash, sha256, snapshot

REV = "75a728493db9849fbc2efb26d82d9e2a7af7c9b0"
POLICIES = dict(half=(176, 176), fixed72=(72, 72), fixed64=(64, 64), borrow=(72, 64))
PHASES = (8, 16, 24, 36)
GAPS = (48, 66, 80)
ITERS = 32
WARM = 8
PERIOD = 333
CAPACITY = 352
WIDTH = 5


class Event(NamedTuple):
    index: int
    cycle: int
    pc: int
    own: int
    peer: int


def symbols(prefix, path):
    return {v[2]: int(v[0], 16) for line in capture(prefix + "nm", path).splitlines()
            if len(v := line.split()) == 3}


def build(args, out, phase, gap, tid):
    out.mkdir()
    for thread in range(2):
        cmd = [args.prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none",
               "-march=rv64im_zicsr", "-mabi=lp64", "-I", args.root / "include",
               f"-DGAP={gap}", f"-DPHASE={phase}", f"-DITERS={ITERS}",
               HERE / "recovery.S", "-o", out / f"t{thread}.elf"]
        if thread != tid:
            cmd += ["-DPEER", "-Wl,-Ttext-segment=0x40000,-Ttext=0x40c00"]
        subprocess.run(cmd, check=True)


def command(args, out, base, donor):
    params = {
        "numROBEntries": CAPACITY, "CROB_instPerGroup": 1,
        "RobCompressPolicy": "none", "numRABEntries": 0,
        "smtROBPolicy": "DynamicBorrowing", "smtBorrowBaseReserveEntries": base,
        "smtBorrowDonorReserveEntries": donor, "smtBorrowDonorHoldCycles": 8,
        "decodeWidth": WIDTH, "renameWidth": WIDTH, "smtNumFetchTargetThreads": 2,
        "smtNumPreDispatchThreads": 2, "branchPred.smtNumPredictingThreads": 2,
        "icache.tag_load_read_ports": 4,
    }
    cmd = [
        str(args.binary), "-d", str(out), "--debug-flags=ROB", "--debug-file=rob.log.gz",
        str(args.root / "configs/example/se.py"), "--mem-type=SimpleMemory", "--no-pf",
        "--warmup-insts-no-switch=0", "--maxinsts=0", f"--cmd={out}/t0.elf;{out}/t1.elf",
        '--param=system.mem_ctrls[0].latency="100ns"', "--smt",
        *(f"--param=system.cpu[0].{key}={value!r}" for key, value in params.items()),
    ]
    return params, cmd


def replay(out, tid, limit):
    """Maintain both ROB queues and pair committed instructions with their inserts."""
    queues = [deque(), deque()]
    committed, inserts, peer_exits = [], [], []
    own, peer = queues[tid], queues[1 - tid]
    with gzip.open(out / "rob.log.gz", "rb") as stream:
        for index, line in enumerate(stream):
            if b"Adding inst PC" in line:
                pc = int(line.split(b"(0x", 1)[1].split(b"=>", 1)[0], 16)
                continue
            entering = b"Now has " in line
            tail = b"Squashing instruction PC" in line
            retiring = b"Retiring head instruction," in line
            if not (entering or tail or retiring or b"Draining squashed head instruction," in line):
                continue
            tick, _, tag, rest = line.split(maxsplit=3)
            cycle, rem = divmod(int(tick[:-1]), PERIOD)
            check(not rem, "event off CPU clock")
            who = int(tag[5:-1])
            queue = queues[who]
            if entering:
                e = Event(index, cycle, pc, len(own) + (tid == who), len(peer) + (tid != who))
                queue.append(e)
                check(len(queue) == int(rest.split()[2]) and len(queue) <= limit
                      and len(own) + len(peer) <= CAPACITY, "unexpected ROB occupancy")
                if who == tid:
                    inserts.append(e)
            else:
                ins = queue.pop() if tail else queue.popleft()
                check(ins.pc == int(rest.split(b"(0x", 1)[1].split(b"=>", 1)[0], 16),
                      "out-of-order ROB event")
                if who != tid:
                    peer_exits.append((index, cycle))
                elif retiring:
                    committed.append((ins, Event(index, cycle, ins.pc, len(own), len(peer))))
    return committed, inserts, peer_exits


def measure(out, sym, gap, tid, donor):
    committed, inserts, peer_exits = replay(out, tid, CAPACITY - donor)
    indices = [e.index for e in inserts]
    def between(start, end):
        return inserts[bisect_right(indices, start.index):bisect_right(indices, end.index)]
    starts = [i for i, (ins, _) in enumerate(committed) if ins.pc == sym["gate"]]
    check(len(starts) == ITERS, "wrong number of recoveries")
    result = []
    for turn, idx in enumerate(starts, 1):
        if turn <= WARM:
            continue
        _, gate = committed[idx]
        pause_in, pause = next(pair for pair in reversed(committed[:idx])
                               if pair[0].pc == sym["pause_ld"])
        block = committed[idx + 1:idx + gap + 5]
        check([a.pc for a, _ in block] == list(range(sym["first"], sym["finish"] + 4, 4)),
              "recovery block interrupted")
        first = block[0][0]
        second = block[-3][0]
        finish = block[-1][1]
        check(first.index > pause.index and gate.index < second.index, "unexpected gate placement")
        prior = inserts[bisect_right(indices, pause.index) - 1]
        after_pause = between(pause, first)
        active = between(gate, second)
        check(active and after_pause and active == [a for a, _ in block[:-2] if a.index > gate.index],
              "unexpected speculative inserts in work block")
        # Include the gate itself as the left edge of the first admission interval.
        left, right = max(zip([gate] + active, active), key=lambda p: p[1].cycle - p[0].cycle)
        release = bisect_right(peer_exits, (left.index, left.cycle))
        next_exit = peer_exits[release] if release < len(peer_exits) else None
        freed = bool(next_exit and next_exit[0] < right.index)
        peer_progress = bisect_right(peer_exits, (gate.index, gate.cycle))
        peer_delay = (peer_exits[peer_progress][1] - gate.cycle
                      if peer_progress < len(peer_exits) else -1)
        result.append(dict(
            turn=turn, gate_cycle=gate.cycle,
            pause_residence=pause.cycle - pause_in.cycle,
            no_insert_before_pause_retire=pause.cycle - prior.cycle,
            first_after_pause=after_pause[0].cycle - pause.cycle,
            peer_at_pause=pause.peer, own_at_pause=pause.own,
            peer_at_gate=gate.peer, own_at_gate=gate.own,
            first_peer_exit=peer_delay,
            near_cap=int(gate.peer >= CAPACITY - donor - (WIDTH - 1)),
            above_280=int(gate.peer > 280),
            first_ld_in=first.cycle - gate.cycle,
            first_after_gate=active[0].cycle - gate.cycle,
            second_ld_in=second.cycle - gate.cycle,
            second_ld_own=second.own, second_ld_peer=second.peer,
            finish_retire=finish.cycle - gate.cycle,
            longest_gap=right.cycle - left.cycle,
            gap_own=left.own, gap_peer=left.peer, gap_free=CAPACITY - left.own - left.peer,
            gap_start=left.cycle - gate.cycle,
            peer_free_delay=next_exit[1] - left.cycle if freed else -1,
            readmit_after_peer_free=right.cycle - next_exit[1] if freed else -1,
        ))
    return result


def run_case(args, name, phase, gap, tid):
    base, donor = POLICIES[name]
    out = args.out / f"p{phase}-g{gap}-b{base}-d{donor}-t{tid}"
    params, cmd = command(args, out, base, donor)
    if not args.recheck:
        build(args, out, phase, gap, tid)
        with (out / "run.log").open("w") as log:
            subprocess.run(cmd, cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=90)
    text = (out / "run.log").read_text(errors="replace")
    check("because m5_exit instruction encountered" in text, f"unexpected exit at {out}")
    actual = shlex.split(next(l for l in text.splitlines() if l.startswith("command line:"))[14:])
    check(actual == cmd, f"command mismatch at {out}")
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.read(out / "config.ini")
    for key, value in {**params, "numThreads": 2, "enableDispatchStage": "false", "commitWidth": 8,
                       "smtLSQMode": "Independent", "smtPregPolicy": "Dynamic",
                       "smtIQPolicy": "Dynamic", "branchPred.smtFTQMode": "Independent",
                       "numPhysIntRegs": 224, "LQEntries": 120, "SQEntries": 64}.items():
        section, _, option = ("system.cpu." + key).rpartition(".")
        check(cfg[section][option] == str(value), f"configuration mismatch at {key}")
    check(all(cfg[sec].get("prefetcher", "Null") == "Null" for sec in cfg.sections())
          and int(cfg["system.cpu_clk_domain"]["clock"]) == PERIOD
          and cfg["system.mem_ctrls"]["type"] == "SimpleMemory"
          and cfg["system.mem_ctrls"]["latency"] == "100000", "unexpected simulator setup")
    probe, peer = out / f"t{tid}.elf", out / f"t{1 - tid}.elf"
    sym = symbols(args.prefix, probe)
    check(sym["second"] - sym["first"] == 4 * (gap + 1)
          and sym["gate"] == 0x10208 and symbols(args.prefix, peer)["peer_ld"] == 0x40c40,
          "unexpected code placement")
    s = dict(re.findall(r"^(\S+)\s+(\d+)\s", (out / "stats.txt").read_text(), re.M))
    def count(key):
        return int(s["system.cpu." + key])
    reads = [count(f"commit.committedInstType_{i}::MemRead") for i in range(2)]
    check(reads[tid] == ITERS * 3 and 0 < reads[1 - tid] < ITERS * 8
          and abs(int(s["system.l3.demandMisses::cpu.data"]) - sum(reads)) <= 4, "bad load count")
    info = dict(policy=name, phase=phase, gap=gap, tid=tid)
    rows = measure(out, sym, gap, tid, donor)
    summary = dict(**info, events=len(rows), mispred=count(f"commit.branchMispredicts::{tid}"),
                   peer_mispred=count(f"commit.branchMispredicts::{1-tid}"),
                   iq_full=count("iew.iqFullEvents"), lsq_full=count("iew.lsqFullEvents"),
                   reg_full=count("rename.fullRegistersEvents::total"),
                   peer_loads=reads[1 - tid], near_cap=sum(r["near_cap"] for r in rows),
                   above_280=sum(r["above_280"] for r in rows),
                   **{k + "_p50": median(r[k] for r in rows)
                      for k in ("first_after_pause", "first_after_gate", "second_ld_in",
                                "finish_retire", "longest_gap")})
    hashes = (image_hash(args.prefix, probe), image_hash(args.prefix, peer))
    return summary, [dict(**info, **r) for r in rows], hashes


def write_table(path, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def grouped(events, gaps):
    for gap, name in product(gaps, POLICIES):
        rows = [r for r in events if r["gap"] == gap and r["policy"] == name]
        long = [r for r in rows if r["longest_gap"] >= 20]
        yield dict(gap=gap, policy=name, events=len(rows),
                   peer_near_cap=sum(r["near_cap"] for r in rows),
                   peer_above_280=sum(r["above_280"] for r in rows),
                   long_gaps=len(long),
                   long_with_fewer_than_5_free=sum(r["gap_free"] < WIDTH for r in long),
                   long_resume_next_cycle=sum(r["readmit_after_peer_free"] == 1 for r in long),
                   **{k + "_p50": median(r[k] for r in rows)
                      for k in ("first_after_pause", "first_after_gate", "second_ld_in",
                                "finish_retire")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=os.environ.get("GEM5_ROOT", Path.home() / "workspace/GEM5_6"))
    parser.add_argument("--binary", type=Path, default=os.environ.get("GEM5_BIN"))
    parser.add_argument("--out", type=Path, required=True, help="fresh simulation path")
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    parser.add_argument("--recheck", action="store_true", help="replay raw runs under --out")
    parser.add_argument("--input", type=Path, help="existing pinned configs/ and include/ directory")
    parser.add_argument("--phases", default=",".join(map(str, PHASES)))
    parser.add_argument("--gaps", default=",".join(map(str, GAPS)))
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.binary = (args.binary or args.root / "build/RISCV/gem5.opt").resolve()
    args.root = args.root.resolve()
    args.revision = REV
    args.phases, args.gaps = (list(map(int, x.split(","))) for x in (args.phases, args.gaps))
    check(set(args.phases) <= set(PHASES) and set(args.gaps) <= set(GAPS), "unknown sweep points")
    check(len(set(args.phases)) == len(args.phases) and len(set(args.gaps)) == len(args.gaps),
          "duplicate sweep points")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if not args.recheck:
        args.out.mkdir(parents=True)
    if args.input:
        repo = args.root
        args.root = args.input.resolve()
        # Validate the whole snapshot before labelling an external tree with REV.
        with TemporaryDirectory() as tmp:
            source = argparse.Namespace(root=repo, out=Path(tmp), revision=REV)
            snapshot(source)
            for src in source.root.rglob("*"):
                if src.is_file():
                    check(src.read_bytes() == (args.root / src.relative_to(source.root)).read_bytes(),
                          f"unexpected input: {src.relative_to(source.root)}")
    elif args.recheck:
        args.root = args.out / "input"
    else:
        snapshot(args)
    parent = json.loads((HERE.parent / "xs/data/manifest.json").read_text())
    config = sha256(args.root / "configs/example/se.py")
    binary = sha256(args.binary)
    check(config == parent["config_sha256"], "need the same SE configuration as SMT/xs")
    images = {}
    meta = dict(binary_sha256=binary, same_binary_as_xs=binary == parent["binary_sha256"],
                config_revision=REV, config_sha256=config,
                guest_source_sha256=sha256(HERE / "recovery.S"),
                compiler=capture(args.prefix + "gcc", "--version").splitlines()[0],
                phases=args.phases, gaps=args.gaps, policies=POLICIES,
                iterations=ITERS, skipped=WARM, image_sha256=images)
    summaries, events = [], []
    for gap, phase, tid, name in product(args.gaps, args.phases, range(2), POLICIES):
        summary, rows, hashes = run_case(args, name, phase, gap, tid)
        for label, digest in zip((f"p{phase}-g{gap}", "peer"), hashes):
            check(images.setdefault(label, digest) == digest, "input mismatch")
        summaries.append(summary)
        events.extend(rows)
        print(name, phase, gap, tid, summary["near_cap"], summary["second_ld_in_p50"],
              summary["finish_retire_p50"], flush=True)
    manifest = args.out / "manifest.json"
    if args.recheck and manifest.is_file():
        check(json.loads(manifest.read_text()) == json.loads(json.dumps(meta)),
              "inputs or sweep points differ from original manifest")
    write_table(args.out / "summary.csv", summaries)
    write_table(args.out / "events.csv", events)
    write_table(args.out / "by-gap.csv", list(grouped(events, args.gaps)))
    manifest.write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    main()
