#!/usr/bin/env python3
"""Run a small mixed-period control using exactly the main cycle and build settings."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import resource
import subprocess

from jitter import HERE, ROOT, MODES, PAIRS, SEEDS, build, check, sha, simulate


def mixed_schedule():
    for amp in (0,1,8,24):
        for a,b in (SEEDS[:2] if amp else [(0,0)]):
            pairs = PAIRS if a in (0,1) else ("a192-b192","b192-a192")
            for pair in pairs:
                modes = [*MODES]
                if pair==PAIRS[0] and a in (0,1):
                    modes.append("stock")
                yield dict(pair=pair, k="12x16", amp=amp, a=a, b=b, modes=modes)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("main_run", type=Path, help="main run with matching configuration")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--stock", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--prefix", default="riscv64-linux-gnu-")
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    src, out = args.main_run.resolve(), args.out.resolve()
    out.mkdir(parents=True)
    guests = out/"guests"
    guests.mkdir()
    (out/"configs").symlink_to(src/"configs", target_is_directory=True)
    meta = json.loads((src/"manifest.json").read_text())
    meta.pop("cases")
    meta["sha256"]["xs_jitter/mixed.py"] = sha(HERE/"mixed.py")
    binaries = dict(patched=args.binary.resolve(), stock=args.stock.resolve())
    files = {k:ROOT/k for k in meta["sha256"]}
    files.update(binaries, se=out/"configs/example/se.py")
    check(all(sha(f)==meta["sha256"][k] for k,f in files.items()), "inputs differ from main run")
    for key, exe in (("compiler",args.prefix+"gcc"),("qemu","qemu-riscv64")):
        check(subprocess.check_output([exe, "--version"], text=True).splitlines()[0]==meta[key],
              "guest tools changed")
    built, cases = {}, {}
    for c in mixed_schedule():
        key = "{pair}-k{k}-d{amp}-s{a}_{b}".format(**c)
        cases[key] = c
        c["guests"] = {}
        for app in c["pair"].split("-"):
            params = app, (12 if app[0]=="a" else 16), c["amp"], c[app[0]]
            if params not in built:
                built[params] = build(guests, *params, args.prefix)
                if app[0]=="b":
                    g = built[params]
                    check(sha(src/"guests"/g["file"])==g["sha256"], "K16 reference guest changed")
            c["guests"][app] = built[params]
    payload = [(out,binaries,key,mode,c,meta) for key,c in cases.items() for mode in c["modes"]]
    print(len(payload), "runs", flush=True)
    (out/"manifest.json").write_text(json.dumps(dict(**meta, cases=cases), indent=2)+"\n")
    with ProcessPoolExecutor(max_workers=args.j) as pool:
        list(pool.map(simulate, payload, chunksize=1))
    check(all(sha(f)==meta["sha256"][k] for k,f in files.items()), "input changed during run")
    (out/"complete").write_text(sha(out/"manifest.json")+"\n")


if __name__ == "__main__":
    main()
