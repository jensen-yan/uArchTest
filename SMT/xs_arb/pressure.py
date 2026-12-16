#!/usr/bin/env python3
"""Run pairs of load streams under one or more xs_policy ROB reserves."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import resource
import struct
import subprocess

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("policy_run", HERE.parent / "xs_policy/run.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
check = policy.check


def build(app, out, prefix):
    m = re.fullmatch(r"([ab])(\d{2,3})", app)
    check(m and 32 <= int(m[2]) <= 512, f"invalid workload {app}")
    gap = int(m[2])
    pc = 0x10100 if m[1] == "a" else 0x40c00
    elf = out / (app + ".elf")
    for test in (True, False):
        dst = out / (app + "-check.elf") if test else elf
        subprocess.run([prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none",
                        "-march=rv64im", "-mabi=lp64", f"-DGAP={gap}",
                        f"-Wl,-Ttext-segment={pc & ~0xfff:#x},-Ttext={pc:#x}",
                        "-Wl,-Tdata=0x400000", *(["-DCHECK"] if test else []),
                        HERE / "pressure.S", "-o", dst], check=True)
        nm = subprocess.check_output([prefix + "nm", dst], text=True).splitlines()
        symbols = {l.split()[-1]: int(l.split()[0],16) for l in nm
                   if l.split()[-1] in ("loop", "load_b", "loop_end", "list_a", "list_b")}
        if test:
            actual = subprocess.check_output(["qemu-riscv64", dst], timeout=10)
            check(struct.unpack("<QQ",actual) == tuple(symbols[k]+511*64 for k in ("list_a","list_b")),
                  f"bad end pointer {dst}")
    check(symbols["loop"] == pc + 64 and
          symbols["load_b"] - symbols["loop"] == (gap+1)*4 and
          symbols["loop_end"] - symbols["load_b"] == gap*4, "LD spacing")
    subprocess.run([prefix + "strip", "--strip-all", elf], check=True)
    dump = elf.with_suffix(".bin")
    subprocess.run([prefix + "objcopy", "-O", "binary", "-j", ".text", elf, dump], check=True)
    words = struct.unpack_from(f"<{2 * gap + 2}I", dump.read_bytes(), 64)
    check(words[0] == 0x43403 and words[gap+1] == 0x4b483 and words[-1] & 4095 == 0x6f and
          set(words[1:gap+1] + words[gap+2:-1]) == {0x00628033}, "loop machine code")
    return symbols


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_review")
    p.add_argument("--pairs", default="a192-b192")
    p.add_argument("--policies", default="borrow")
    p.add_argument("--prefix", default="riscv64-linux-gnu-")
    p.add_argument("--warm", type=int, default=8192)
    p.add_argument("--cycles", type=int, default=65536)
    args = p.parse_args()
    check(args.warm >= 4 and args.cycles >= 4 and args.cycles % 4 == 0, "invalid ROI")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    out = args.out.resolve()
    out.mkdir(parents=True)
    binary = args.binary.resolve()
    archive = subprocess.check_output(["git", "-C", args.repo, "archive", policy.REV, "configs"])
    subprocess.run(["tar", "-x", "-C", out], input=archive, check=True)
    pairs = args.pairs.split(",")
    policies = {name: policy.POLICIES[name] for name in args.policies.split(",")}
    apps = sorted({app for pair in pairs for app in pair.split("-")})
    pcs = {app: build(app, out, args.prefix) for app in apps}
    files = [binary, HERE / "pressure.py", HERE / "pressure.S", HERE.parent / "xs_policy/run.py",
             out / "configs/example/se.py", *(out / (app + ".elf") for app in apps)]
    meta = dict(config_revision=policy.REV, ticks=333, warm=args.warm, cycles=args.cycles,
                pairs=pairs, policies=policies, pcs=pcs,
                compiler=subprocess.check_output([args.prefix + "gcc", "--version"],
                                                 text=True).splitlines()[0],
                qemu=subprocess.check_output(["qemu-riscv64", "--version"],
                                             text=True).splitlines()[0],
                sha256={p.name: policy.sha(p) for p in files})
    (out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    for pair in pairs:
        for name in policies:
            policy.simulate(out, binary, pair, name, meta)
            stats = (out / (pair + "-" + name) / "stats.txt").read_text()
            v = dict(re.findall(r"^system\.cpu\.commit\.(\S+)\s+(\d+)\s", stats, re.M))
            retries = int(v["ROBFull::total"]) - int(v["smtRestEntryWhileROBFull::samples"])
            print(pair, name, "retry", retries, "branch misses", v["branchMispredicts::total"],
                  flush=True)
    check(all(policy.sha(f) == meta["sha256"][f.name] for f in files), "inputs changed")


if __name__ == "__main__":
    main()
