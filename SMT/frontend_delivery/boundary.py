"""Shift a short JMP one byte at a time across a 32-byte boundary."""
import json
from pathlib import Path
import sys

import collect
import phase
import report

OFFSETS = {"s32x2n8": range(13,18), "s32x3n8": range(5,10)}


def grid(scope):
    for t,offsets in OFFSETS.items():
        for off in offsets:
            for peer in ("idle","p1","p768"):
                if peer == "p768" and scope == "pilot":
                    continue
                for group in collect.EVENTS:
                    yield f"{t}@{64+off}",peer,group


def configure():
    phase.OUT = phase.ROOT/"build/boundary"
    phase.OUT.mkdir(parents=True,exist_ok=True)
    phase.MOVE = tuple("t_0_"+name for name in OFFSETS)
    phase.VARIANTS = [64]+sorted({base+off for base in (64,128)
                                  for offsets in OFFSETS.values() for off in offsets})
    phase.grid = grid
    phase.configure()
    collect.SOURCES = report.SOURCES = collect.SOURCES + ("boundary.py",)


if __name__ == "__main__":
    configure()
    if sys.argv[1:2] == ["--report"]:
        del sys.argv[1]
        phase.verify_catalog(json.loads((Path(sys.argv[1])/"host.json").read_text()))
        report.main()
    else:
        variants = phase.build()
        if sys.argv[1:] != ["--verify"]:
            collect.main()
            path = Path(sys.argv[2])/"host.json"
            meta = dict(json.loads(path.read_text()),variants=variants)
            phase.verify_catalog(meta)
            path.write_text(json.dumps(meta,indent=2)+"\n")
