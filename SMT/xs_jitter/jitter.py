#!/usr/bin/env python3
"""Generate balanced periodic load spacings and run paired XS SMT replays."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import random
import resource
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "xs_arb"))
import pressure
from run import verify_mode

policy = pressure.policy
check, sha = policy.check, policy.sha
MODES = ("orig", "local", "bucket", "rr")
SEEDS = [(1, 2), (3, 4), (7, 9)]
PAIRS = ("a192-b192", "a184-b192", "b192-a184", "b192-a192")


def schedule():
    """Same program and seed always travel together when TIDs are exchanged."""
    for period, pairs, amplitudes, seeds in [
        (8, PAIRS, (0, 1, 8, 24), SEEDS),
        (16, PAIRS, (0, 1, 8, 24), SEEDS[:2]),
        (8, ("a160-b160", "a176-b176", "a200-b192", "b192-a200"), (0, 1, 8, 24), SEEDS[:1]),
        (2, PAIRS, (0,), []),
    ]:
        for amp in amplitudes:
            for x, y in (seeds if amp else [(0, 0)]):
                for pair in pairs:
                    stock = pair == PAIRS[0] and x in (0, 1)
                    yield dict(pair=pair, k=period, amp=amp, a=x, b=y,
                               modes=[*MODES, *(["stock"] if stock else [])])


def spacing(mean, k, amp, seed):
    if not amp:
        return [mean] * k
    check(k % 4 == 0 and 0 < amp < mean, "unbalanced spacing")
    rng = random.Random(seed)
    # Balance perturbations separately after the s0 and s1 loads.
    x = [amp, -amp] * (k // 4)
    y = x.copy()
    rng.shuffle(x)
    rng.shuffle(y)
    delta = sum(zip(x, y), ())
    check(delta[:k//2] != delta[k//2:] and sum(delta) == 0, "shorter period")
    return [mean + d for d in delta]


def build(out, app, k, amp, seed, prefix):
    pc = 0x10100 if app[0] == "a" else 0x40c00
    mean = int(app[1:])
    gaps = spacing(mean, k, amp, seed)
    stem = f"{app}-k{k}-d{amp}-s{seed}"
    source = out / (stem + ".S")
    elf = source.with_suffix(".elf")
    template = (ROOT / "xs_arb/pressure.S").read_text()
    pre, body = template.split("\nloop:\n")
    _, post = body.split("\nloop_end:\n")
    rounds = 2048 // k
    pre = pre.replace("li s6, 511", f"li s6, {rounds}")
    post = post.replace("bnez s6, loop", "beqz s6, 1f\n    j loop\n1:")
    asm = [pre, "loop:"]
    loads, words = [], []
    for i, gap in enumerate(gaps):
        if i == 1:
            asm.append("load_b:")
        loads.append(pc + 64 + 4 * len(words))
        reg = "s1" if i % 2 else "s0"
        n = gap - int(i == k - 1)  # the backedge counts as a filler
        asm.extend([f"    ld {reg}, 0({reg})", f"    .rept {n}", "    add zero, t0, t1", "    .endr"])
        words.extend([0x4b483 if i % 2 else 0x43403] + [0x00628033] * n)
    asm.extend(["loop_end:", post])
    source.write_text("\n".join(asm))
    for test in (True, False):
        dst = out / (stem + "-check.elf") if test else elf
        subprocess.run([prefix + "gcc", "-nostdlib", "-static", "-Wl,--build-id=none",
                        "-march=rv64im", "-mabi=lp64",
                        f"-Wl,-Ttext-segment={pc & ~0xfff:#x},-Ttext={pc:#x}",
                        "-Wl,-Tdata=0x400000", *(["-DCHECK"] if test else []),
                        source, "-o", dst], cwd=out, check=True)
        nm = subprocess.check_output([prefix + "nm", dst], text=True).splitlines()
        symbols = {l.split()[-1]: int(l.split()[0],16) for l in nm
                   if l.split()[-1] in ("_start","loop","load_b","loop_end","list_a","list_b")}
        check(symbols == dict(_start=pc, loop=pc+64, load_b=loads[1],
                              loop_end=pc+64+4*(k*(mean+1)-1),
                              list_a=0x400000, list_b=0x421000), f"symbols {dst}")
        if test:
            actual = subprocess.check_output(["qemu-riscv64", dst], timeout=10)
            expected = tuple(symbols[key]+(rounds*k//2)*64 for key in ("list_a","list_b"))
            check(struct.unpack("<QQ",actual) == expected, f"bad end pointer {dst}")
    subprocess.run([prefix + "strip", "--strip-all", elf], check=True)
    dump = elf.with_suffix(".bin")
    subprocess.run([prefix + "objcopy", "-O", "binary", "-j", ".text", elf, dump], check=True)
    text = dump.read_bytes()
    code = struct.unpack_from(f"<{k*(mean+1)}I", text, 64)
    j = code[-1]
    offset = ((j >> 31) * -(1 << 20) + (j & 0xff000) + ((j >> 20 & 1) << 11)
              + ((j >> 21 & 1023) << 1))
    check(list(code[:-1]) == words and j & 4095 == 0x6f and offset == -4*len(words),
          f"bad machine code {elf}")
    if k == 2:
        pressure.build(app, out, prefix)
        check(text == (out / (app + ".bin")).read_bytes(), "two-LD reference changed")
    return dict(file=elf.name, mean=mean, gaps=gaps, loads=loads, **symbols, sha256=sha(elf))


def simulate(payload):
    out, binaries, key, mode, case, meta = payload
    base = out / key / mode
    base.mkdir(parents=True)
    (base / "configs").symlink_to(out / "configs", target_is_directory=True)
    for app, guest in case["guests"].items():
        (base / (app + ".elf")).symlink_to(out / "guests" / guest["file"])
    if mode == "stock":
        os.environ.pop("XS_ROB_ARB", None)
    else:
        os.environ["XS_ROB_ARB"] = mode
    binary = binaries["stock" if mode == "stock" else "patched"]
    policy.simulate(base, binary, case["pair"], "fixed", meta)
    verify_mode(base / (case["pair"] + "-fixed"), mode)
    print(key, mode, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--stock", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_review")
    p.add_argument("--prefix", default="riscv64-linux-gnu-")
    p.add_argument("--warm", type=int, default=98304)
    p.add_argument("--cycles", type=int, default=262144)
    p.add_argument("--subset", help="regex selecting case names")
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    check(args.warm >= 4 and args.cycles >= 4096 and args.cycles % 4 == 0, "invalid ROI")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    out = args.out.resolve()
    out.mkdir(parents=True)
    guests = out / "guests"
    guests.mkdir()
    archive = subprocess.check_output(["git", "-C", args.repo, "archive", policy.REV, "configs"])
    subprocess.run(["tar", "-x", "-C", out], input=archive, check=True)
    binaries = dict(patched=args.binary.resolve(), stock=args.stock.resolve())
    sources = [HERE/"jitter.py", ROOT/"xs_arb/pressure.py", ROOT/"xs_arb/pressure.S",
               ROOT/"xs_arb/run.py", ROOT/"xs_policy/run.py", ROOT/"xs_arb/rob-admission.patch",
               ROOT/"xs_local/priority.patch"]
    files = {str(f.relative_to(ROOT)): f for f in sources}
    files.update(binaries, se=out/"configs/example/se.py")
    meta = dict(config_revision=policy.REV, ticks=333, warm=args.warm, cycles=args.cycles,
                policies=dict(fixed=[72,72]), sha256={k:sha(v) for k,v in files.items()},
                compiler=subprocess.check_output([args.prefix+"gcc", "--version"], text=True).splitlines()[0],
                qemu=subprocess.check_output(["qemu-riscv64", "--version"], text=True).splitlines()[0],
                python=sys.version.split()[0])
    built, cases = {}, {}
    import re
    for c in schedule():
        key = "{pair}-k{k}-d{amp}-s{a}_{b}".format(**c)
        if args.subset and not re.search(args.subset, key):
            continue
        cases[key] = c
        c["guests"] = {}
        for app in c["pair"].split("-"):
            params = (app, c["k"], c["amp"], c[app[0]])
            if params not in built:
                built[params] = build(guests, *params, args.prefix)
            c["guests"][app] = built[params]
    check(cases, "empty selection")
    payload = [(out,binaries,key,mode,c,meta) for key,c in cases.items() for mode in c["modes"]]
    print(len(payload), "runs", flush=True)
    (out / "manifest.json").write_text(json.dumps(dict(**meta, cases=cases), indent=2) + "\n")
    with ProcessPoolExecutor(max_workers=args.j) as pool:
        list(pool.map(simulate, payload, chunksize=1))
    check(all(sha(f) == meta["sha256"][k] for k,f in files.items()), "input changed during run")
    (out / "complete").write_text(sha(out/"manifest.json") + "\n")


if __name__ == "__main__":
    main()
