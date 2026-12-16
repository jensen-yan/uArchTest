#!/usr/bin/env python3
"""Run the XS SMT admission study at different starting phases, PCs and memory delays."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import resource
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "xs_arb"))
import pressure

policy = pressure.policy
check, sha = policy.check, policy.sha
PAIRS = ("a192-b192", "a184-b192", "b192-a184")
FLIPS = {"first": 1, **{f"flip{n}": n for n in (2, 4, 8, 16, 64, 256)}}
MODES = ("orig", "rr", "local", *FLIPS)
PADS = (-128, -64, -32, -16, -8, -1, 0, 1, 8, 16, 32, 64, 128)
# delta in *instructions* on T1 relative to T0. Each nonzero case pads one thread.
# 'shift' and 'page' move T1 only, 'swap' exchanges the two text addresses.
def points(suite):
    for pair in PAIRS:
        if suite == "phase":
            for delta in PADS:
                yield pair, delta, 100, "same"
        elif suite == "address":
            for label in ("shift", "page", "swap"):
                yield pair, 0, 100, label
        elif suite == "memory":
            for latency in (60, 80, 120, 140):
                yield pair, 0, latency, "same"
        elif suite == "base":
            yield pair, 0, 100, "same"
        else:
            raise ValueError(suite)


def programs(pair, delta, layout):
    a, b = pair.split("-")
    starts = {"a": 0x10100, "b": 0x40c00}
    x, y = starts[a[0]], starts[b[0]]
    x, y = {"same": (x,y), "swap": (y,x), "shift": (x,y+64),
            "page": (x,y+4096)}[layout]
    return ((a, x, max(-delta, 0)), (b, y, max(delta, 0)))


def build(out, app, pc, n, prefix):
    """Changing e_entry alone selects the number of add x0,x0,x0 before _start."""
    gap = int(app[1:])
    stem = f"{app}-{pc:x}-{n}"
    elf = out / (stem + ".elf")
    check(0 <= n <= 128 and pc % 64 == 0, "bad guest layout")
    entry, text = pc - 4*n, pc - 512
    seg = (text - 0x100) & ~0xfff
    for test in (True, False):
        dst = out / (stem + "-check.elf") if test else elf
        cmd = [prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none", "-march=rv64im",
               "-mabi=lp64", f"-DGAP={gap}", f"-Wl,-Ttext-segment={seg:#x},-Ttext={text:#x}",
               "-Wl,-Tdata=0x400000", f"-Wl,-e,{entry:#x}", *(["-DCHECK"] if test else []),
               HERE / "boot.S", "-o", dst]
        subprocess.run(cmd, check=True)
        nm = subprocess.check_output([prefix + "nm", dst], text=True).splitlines()
        syms = {l.split()[-1]: int(l.split()[0], 16) for l in nm
                if l.split()[-1] in ("_start", "loop", "load_b", "loop_end", "list_a", "list_b")}
        check(syms["_start"] == pc and syms["loop"] == pc+64 and
              syms["load_b"] - syms["loop"] == 4*(gap+1) and
              syms["loop_end"] - syms["load_b"] == 4*gap and
              syms["list_a"] == 0x400000 and syms["list_b"] == 0x421000, f"guest symbols {dst}")
        if test:
            actual = subprocess.check_output(["qemu-riscv64", dst], timeout=10)
            check(struct.unpack("<QQ", actual) == tuple(syms[k]+511*64 for k in ("list_a","list_b")),
                  f"bad end pointer {dst}")
    subprocess.run([prefix + "strip", "--strip-all", elf], check=True)
    dump = elf.with_suffix(".bin")
    subprocess.run([prefix + "objcopy", "-O", "binary", "-j", ".text", elf, dump], check=True)
    code, raw = dump.read_bytes(), elf.read_bytes()
    check(struct.unpack_from("<Q", raw, 24)[0] == entry, "bad ELF entry")
    check(code[:512] == struct.pack("<I", 0x33) * 128, "bad startup padding")
    original = (out / (app + ".bin")).read_bytes()
    offset = 64 if pc != {"a": 0x10100, "b": 0x40c00}[app[0]] else 0
    check(code[512+offset:] == original[offset:], "loop or setup drifted")
    def digest(buf):
        return hashlib.sha256(buf).hexdigest()
    return dict(file=elf.name, sha256=sha(elf), pcs=syms, pad=n, entry=entry,
                loop_sha256=digest(code[576:]), without_entry_sha256=digest(raw[:24]+raw[32:]))


def simulate(payload):
    out, binary, key, mode, meta = payload
    base = out / key / mode
    pair, = meta["pairs"]
    dest = base / (pair + "-borrow")
    dest.mkdir(parents=True)
    for app, guest in meta["guests"].items():
        (base / (app + ".elf")).symlink_to(out / "guests" / guest["file"])
    # Keep xs_policy settings. Only SimpleMemory latency is tunable in this study.
    params = dict(numROBEntries=352, CROB_instPerGroup=1, RobCompressPolicy="none",
                  numRABEntries=0, smtROBPolicy="DynamicBorrowing",
                  smtBorrowBaseReserveEntries=72, smtBorrowDonorReserveEntries=64,
                  smtBorrowDonorHoldCycles=8, decodeWidth=5, renameWidth=5,
                  smtNumFetchTargetThreads=2, smtNumPreDispatchThreads=2,
                  **{"branchPred.smtNumPredictingThreads": 2, "icache.tag_load_read_ports": 4})
    stop = meta["ticks"] * (meta["warm"] + meta["cycles"])
    apps = ";".join(str(base / (name + ".elf")) for name in pair.split("-"))
    cmd = [binary, "-d", dest, "--debug-flags=ROB", "--debug-file=rob.gz",
           out / "configs/example/se.py", "--mem-type=SimpleMemory", "--no-pf",
           "--warmup-insts-no-switch=0", "--maxinsts=0", "--cmd=" + apps, "--smt",
           f"--abs-max-tick={stop}", f'--param=system.mem_ctrls[0].latency="{meta["latency"]}ns"',
           *(f"--param=system.cpu[0].{k}={v!r}" for k, v in params.items())]
    with (dest / "run.log").open("w") as f:
        subprocess.run(cmd, cwd=dest, stdout=f, stderr=subprocess.STDOUT, timeout=300,
                       check=True, env=dict(os.environ, XS_ROB_ARB=mode))
    check(f"Exiting @ tick {stop} because simulate() limit reached" in
          (dest / "run.log").read_text(errors="replace"), f"bad stop in {dest}")
    print(key, mode, flush=True)


def input_hashes(out):
    files = [HERE / k for k in ("phase.py", "boot.S", "first.patch")]
    files += [ROOT / "xs_arb" / k for k in ("pressure.py", "pressure.S", "rob-admission.patch")]
    files += [ROOT / "xs_policy/run.py", ROOT / "xs_local/priority.patch"]
    return dict(source_sha256={str(p.relative_to(ROOT)):sha(p) for p in files},
                se_sha256=sha(out / "configs/example/se.py"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_review")
    p.add_argument("--prefix", default="riscv64-linux-gnu-")
    p.add_argument("--suites", default="phase,address,memory")
    p.add_argument("--cases", type=Path, help="CSV with case,delta,latency,layout,mode columns")
    p.add_argument("--modes", default="orig,rr,local,first")
    p.add_argument("--cycles", type=int, default=65536)
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    check(args.cycles >= 4096 and args.cycles % 4 == 0, "invalid ROI")
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    out, binary = args.out.resolve(), args.binary.resolve()
    cases = {}
    if args.cases:
        import csv
        with args.cases.open() as stream:
            for r in csv.DictReader(stream):
                key = r["case"], int(r["delta"]), int(r["latency"]), r["layout"]
                cases.setdefault(key, []).append(r["mode"])
    else:
        for suite in args.suites.split(","):
            for key in points(suite):
                cases[key] = args.modes.split(",")
    check(cases, "no jobs")
    for (pair, delta, latency, layout), modes in cases.items():
        check(pair in PAIRS and 40 <= latency <= 200 and len(set(modes)) == len(modes) and
              modes[0] == "orig" and set(modes) <= set(MODES), "bad input or duplicate modes")
    out.mkdir(parents=True)
    guests = out / "guests"
    guests.mkdir()
    archive = subprocess.check_output(["git", "-C", args.repo, "archive", policy.REV, "configs"])
    subprocess.run(["tar", "-x", "-C", out], input=archive, check=True)
    info = dict(config_revision=policy.REV, binary_sha256=sha(binary), **input_hashes(out),
                compiler=subprocess.check_output([args.prefix+"gcc", "--version"],
                                                 text=True).splitlines()[0],
                qemu=subprocess.check_output(["qemu-riscv64", "--version"],
                                             text=True).splitlines()[0], points={})
    images, identical, jobs = {}, {}, []
    for (pair, delta, latency, layout), modes in cases.items():
        key = f"{pair}_{delta:+d}_{latency}_{layout}"
        current = {}
        for params in programs(pair, delta, layout):
            app, pc, n = params
            if not (guests / (app + ".bin")).exists():
                pressure.build(app, guests, args.prefix)
            if params not in images:
                im = images[params] = build(guests, *params, args.prefix)
                h = im["without_entry_sha256"]
                check(identical.setdefault((app,pc), h) == h, "ELF changed outside e_entry")
            current[app] = images[params]
        meta = dict(pairs=[pair], delta=delta, latency=latency, layout=layout, modes=modes,
                    ticks=333, warm=8192, cycles=args.cycles, policies={"borrow":[72,64]},
                    pcs={a:g["pcs"] for a,g in current.items()}, guests=current,
                    sha256={a+".elf":g["sha256"] for a,g in current.items()})
        info["points"][key] = meta
        jobs.extend((out, binary, key, mode, meta) for mode in modes)
    (out / "manifest.json").write_text(json.dumps(info, indent=2)+"\n")
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        list(pool.map(simulate, jobs))
    check(sha(binary) == info["binary_sha256"] and
          all(info[key] == v for key,v in input_hashes(out).items()), "simulation inputs changed")


if __name__ == "__main__":
    main()
