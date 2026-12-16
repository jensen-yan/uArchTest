"""Translate T0 inside one virtual page. Each layout is one 64-byte line."""
import contextlib
import json
from pathlib import Path
import subprocess
import sys

import collect
import kernels
import report

ROOT = kernels.ROOT
OUT = ROOT/"build"
NAMES = ("ccAltA","ccAltB","s32x2n8","s32x3n8")
MOVE = ("t_0_cc","t_0_s32x2n8","t_0_s32x3n8")
KERNELS = kernels.kernels
MEASURE = collect.measure
VARIANTS = range(64,192,8)


def binary(offset):
    return OUT/f"phase{offset}"


def address(label, layout):
    return int(label.split("@")[1]) + 64*layout


def grid(scope):
    for name in NAMES:
        for offset in range(64,128,8):
            if scope == "pilot" and offset >= 96:
                continue
            for peer in ("idle","p1"):
                for group in collect.EVENTS:
                    yield f"{name}@{offset}",peer,group


def measure(cfg, rep, *args, **kwargs):
    collect.BIN = binary(address(cfg[0],rep%2))
    return MEASURE(cfg,rep,*args,**kwargs)


def configure():
    collect.BIN = binary(64)
    collect.grid = report.grid = grid
    collect.SOURCES = report.SOURCES = collect.SOURCES + ("phase.py",)
    collect.index = lambda role,layout,name: kernels.index(role,0,name.split("@")[0])
    collect.work = report.work = lambda name: kernels.work(name.split("@")[0])
    collect.CC = report.CC = {t:kernels.CC[t.split("@")[0]] for t,_,_ in grid("main")
                              if t.split("@")[0] in kernels.CC}
    collect.measure = measure


def build():
    OUT.mkdir(exist_ok=True)
    hashes = {}
    source = OUT/"phase.S"
    obj = OUT/"phase.o"
    subprocess.run(["cc","-O2","-std=gnu11","-Wall","-Wextra","-Werror","-pthread",
                    "-c",ROOT/"delivery.c","-o",obj],check=True)
    for offset in VARIANTS:
        def shifted():
            for sym,role,name,init,base in KERNELS():
                yield sym,role,name,init,offset if sym in MOVE else base
        kernels.kernels = shifted
        with source.open("w") as f, contextlib.redirect_stdout(f):
            kernels.generate()
        subprocess.run(["cc","-no-pie","-Wl,-z,now","-pthread",obj,source,"-o",binary(offset)],
                       check=True)
        pcs = kernels.verify(binary(offset))
        if offset == 64:
            base = pcs
        if any(int(pc,16) != int(base[k],16)+(offset-64 if k in MOVE else 0)
               for k,pc in pcs.items()):
            raise ValueError("unexpected PC change")
        hashes[str(offset)] = {"binary_sha256":collect.digest(binary(offset)),
                                "pcs":{k:pcs[k] for k in MOVE}}
    kernels.kernels = KERNELS
    return hashes


def verify_catalog(meta):
    catalog = meta["variants"]
    report.require(set(catalog)==set(map(str,VARIANTS)), "missing phase variant")
    report.require(meta["binary_sha256"]==catalog["64"]["binary_sha256"],"anchor binary")
    for offset in VARIANTS:
        shifted = catalog[str(offset)]["pcs"]
        report.require(all(int(shifted[s],16)==int(meta["pcs"][s],16)+offset-64 for s in MOVE),
                       "incorrect page offset")


if __name__ == "__main__":
    configure()
    if sys.argv[1:2] == ["--report"]:
        del sys.argv[1]
        verify_catalog(json.loads((Path(sys.argv[1])/"host.json").read_text()))
        report.main()
    else:
        variants = build()
        if sys.argv[1:] != ["--verify"]:
            collect.main()
            path = Path(sys.argv[2])/"host.json"
            meta = dict(json.loads(path.read_text()),variants=variants)
            verify_catalog(meta)
            path.write_text(json.dumps(meta,indent=2)+"\n")
