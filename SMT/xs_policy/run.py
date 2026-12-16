#!/usr/bin/env python3
"""Pair application kernels under XS-GEM5 SMT2, changing only ROB reserves."""
import argparse
import configparser
import hashlib
import json
import math
import os
from pathlib import Path
import random
import resource
import struct
import subprocess

HERE = Path(__file__).resolve().parent
REV = "75a728493db9849fbc2efb26d82d9e2a7af7c9b0"
ADDR = 0x400000
STRIDE = 64
N = 32768
SEED = 4427
# Distinct loop PCs for distinct kernels avoid accidental predictor aliasing.
TEXT = dict(weight=0x10100, walk=0x40c00, walk4=0x60800, hash=0x80400, rng=0xa0800)
PAIRS = ["weight-rng", "rng-weight", "weight-walk", "walk-weight", "weight-walk4", "walk4-weight",
         "weight-weight", "walk-walk", "weight-hash"]
POLICIES = dict(half=[176, 176], fixed=[72, 72], borrow=[72, 64], low=[64, 64])


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inputs(out):
    rng = random.Random(SEED)
    values = [rng.random() for _ in range(N)]
    # One 64-byte record per node. Each of the four random rings starts
    # at its own seed and contains exactly N/4 distinct nodes.
    graph = list(range(4, N))
    rng.shuffle(graph)
    nxt = [None] * N
    for seed in range(4):
        ring = [seed] + graph[seed::4]
        for x, y in zip(ring, ring[1:] + ring[:1]):
            nxt[x] = y
    key = rng.randbytes(64)
    (out / "values.bin").write_bytes(b"".join(struct.pack("<d56x", x) for x in values))
    (out / "graph.bin").write_bytes(b"".join(struct.pack("<Q56x", ADDR + x * STRIDE) for x in nxt))
    (out / "key.bin").write_bytes(key)
    return values, nxt, key


def verify(name, out, data):
    values, nxt, key = data
    b = subprocess.check_output(["qemu-riscv64", out / f"{name}-check.elf"], timeout=15)
    if name == "weight":
        result = 0.0
        for i in range(1, 1022):
            j = (i * 2053) % N
            x = j / N
            result += (x * (1 - x)) ** 2 * values[j]
        check(math.isclose(struct.unpack("<d", b)[0], result, rel_tol=1e-13), "weight sum")
    elif name == "rng":
        result = pow(16807, 1021 * 16, 2147483647)
        check(struct.unpack("<Q", b)[0] == result, "Park-Miller sequence")
    elif name == "hash":
        result = 0xcbf29ce484222325
        for x in key * 1021:
            result = (result ^ x) * 0x100000001b3 & ((1 << 64) - 1)
        check(struct.unpack("<Q", b)[0] == result, "hash digest")
    else:
        chains = 1 if name == "walk" else 4
        pos = list(range(chains))
        for _ in range(1021 * 32 // chains):
            pos = [nxt[x] for x in pos]
        check(b == b"".join(struct.pack("<Q", ADDR + x * STRIDE) for x in pos), "walk pointer")


def build(name, out, data, prefix):
    for test in (True, False):
        path = out / (f"{name}-check.elf" if test else f"{name}.elf")
        subprocess.run([prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none",
                        "-march=rv64imafd", "-mabi=lp64d", f"-D{name.upper()}",
                        f"-Wl,-Ttext-segment={TEXT[name] & ~0xfff:#x},-Ttext={TEXT[name]:#x}",
                        f"-Wl,-Tdata={ADDR:#x}", *(["-DCHECK"] if test else []),
                        HERE / "kernels.S", "-o", path], cwd=out, check=True)
    verify(name, out, data)
    syms = subprocess.check_output([prefix + "nm", path], text=True).splitlines()
    pcs = {s.split()[-1]: int(s.split()[0], 16) for s in syms
           if s.split()[-1] in ("loop", "done_work", "loop_end", "table")}
    check(pcs.pop("table") == ADDR, "table address")
    length = (pcs["loop_end"] - pcs["loop"]) // 4 + 1
    check(length == dict(weight=12, hash=193).get(name, 33), f"{name} loop length")
    # Remove linker-generated temporary object names from the image hash.
    subprocess.run([prefix + "strip", "--strip-all", path], check=True)
    return pcs


def simulate(out, binary, pair, policy, meta):
    dest = out / (pair + "-" + policy)
    dest.mkdir()
    base, donor = meta["policies"][policy]
    params = dict(numROBEntries=352, CROB_instPerGroup=1, RobCompressPolicy="none",
                  numRABEntries=0, smtROBPolicy="DynamicBorrowing",
                  smtBorrowBaseReserveEntries=base, smtBorrowDonorReserveEntries=donor,
                  smtBorrowDonorHoldCycles=8, decodeWidth=5, renameWidth=5,
                  smtNumFetchTargetThreads=2, smtNumPreDispatchThreads=2,
                  **{"branchPred.smtNumPredictingThreads": 2, "icache.tag_load_read_ports": 4})
    stop = meta["ticks"] * (meta["warm"] + meta["cycles"])
    programs = ";".join(str(out / (name + ".elf")) for name in pair.split("-"))
    cmd = [binary, "-d", dest, "--debug-flags=ROB", "--debug-file=rob.gz",
           out / "configs/example/se.py", "--mem-type=SimpleMemory", "--no-pf",
           "--warmup-insts-no-switch=0", "--maxinsts=0", "--cmd=" + programs, "--smt",
           f"--abs-max-tick={stop}", '--param=system.mem_ctrls[0].latency="100ns"',
           *(f"--param=system.cpu[0].{k}={v!r}" for k, v in params.items())]
    with (dest / "run.log").open("w") as f:
        subprocess.run(cmd, cwd=dest, stdout=f, stderr=subprocess.STDOUT,
                       timeout=300, check=True)
    check(f"Exiting @ tick {stop} because simulate() limit reached" in
          (dest / "run.log").read_text(errors="replace"), f"bad stop in {dest}")
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.read(dest / "config.ini")
    for key, value in {**params, "numThreads": 2, "numPhysIntRegs": 224,
                       "numPhysFloatRegs": 256, "smtLSQPolicy": "Partitioned",
                       "smtLSQMode": "Independent", "smtIQPolicy": "Dynamic",
                       "smtPregPolicy": "Dynamic", "smtDecodePolicy": "MultiPriority",
                       "LQEntries": 120, "SQEntries": 64, "commitWidth": 8,
                       "enableDispatchStage": "false"}.items():
        section, _, option = ("system.cpu." + key).rpartition(".")
        check(config[section][option] == str(value), f"config mismatch for {key}")
    check(config["system.cpu_clk_domain"].getint("clock") == meta["ticks"], "CPU clock")
    check(config["system.mem_ctrls"].getint("latency") == 100000 and
          config["system.mem_ctrls"]["type"] == "SimpleMemory", "memory configuration")
    check(all(config[s].get("prefetcher", "Null") == "Null" for s in config), "prefetcher")
    print(pair, policy, "finished", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    parser.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--prefix", default="riscv64-linux-gnu-")
    parser.add_argument("--pairs", default=",".join(PAIRS))
    parser.add_argument("--policies", default=",".join(POLICIES))
    parser.add_argument("--warm", type=int, default=8192)
    parser.add_argument("--cycles", type=int, default=65536)
    args = parser.parse_args()
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    out = args.out.resolve()
    out.mkdir(parents=True)
    binary = (args.binary or args.repo / "build/RISCV/gem5.opt").resolve()
    check(args.warm > 0 and args.cycles > 0 and args.cycles % 4 == 0, "invalid ROI")
    pairs = args.pairs.split(",")
    policies = {k: POLICIES[k] for k in args.policies.split(",")}
    archive = subprocess.check_output(["git", "-C", args.repo, "archive", REV, "configs"])
    subprocess.run(["tar", "-x", "-C", out], input=archive, check=True)
    data = inputs(out)
    apps = sorted({name for pair in pairs for name in pair.split("-")})
    pcs = {app: build(app, out, data, args.prefix) for app in apps}
    files = [binary, HERE / "run.py", HERE / "kernels.S", out / "configs/example/se.py",
             *sorted(out.glob("*.bin")), *(out / (name + ".elf") for name in apps)]
    meta = dict(config_revision=REV, ticks=333, warm=args.warm, cycles=args.cycles,
                pairs=pairs, policies=policies, pcs=pcs, seed=SEED,
                compiler=subprocess.check_output([args.prefix + "gcc", "--version"],
                                                 text=True).splitlines()[0],
                qemu=subprocess.check_output(["qemu-riscv64", "--version"],
                                             text=True).splitlines()[0],
                sha256={p.name: sha(p) for p in files})
    (out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    for pair in pairs:
        for policy in policies:
            simulate(out, binary, pair, policy, meta)
    check(all(sha(p) == meta["sha256"][p.name] for p in files), "inputs changed during run")


if __name__ == "__main__":
    main()
