"""Separate line-internal and line-crossing paths and measure both SMT streams."""
import json
import sys
from pathlib import Path

import collect
import kernels
import phase
import report

ORIGINAL_CHECK = collect.reasons
ORIGINAL_METRICS = report.metrics
LOOKUPS = {"oc_hit": 0x20000038f, "oc_miss": 0x20000048f, "itlb_hit": 0x0794}
EDGES = {"oc_hit": 0x20000038f, "oc_busy": 0x20100038f, "oc_edge": 0x20104038f}
LINE = "s64x2n8"
WIDE_JMP = "s64x2n0"
HALF = "s32x2n8"
JMP = kernels.JUMP


def grid(scope):
    # Keep T1's text stationary, including when T0 moves by a cache line.
    for name, offsets, peers in (
        (LINE, (14,15,16,17,46,47,48,49), ("idle","p1","p768",JMP)),
        (WIDE_JMP, (0,30,31,32,62,63), ("idle","p1",JMP)),
        (HALF, (14,15,16,17), ("idle","p1",JMP)),
        (JMP, (0,), ("idle","away_"+JMP,"p1","p8","p64","p768","alu",
                     kernels.XOR,JMP,"s16x2n5",HALF,LINE))):
        if scope == "pilot":
            offsets = (14,16,48) if name == LINE else offsets[:1]
            peers = ("idle","p1",JMP)
        for off in offsets:
            for peer in peers:
                for group in collect.EVENTS:
                    yield f"{name}@{64+off}", peer, group


def check(row, opts):
    if row["group"] == "rate":
        return ORIGINAL_CHECK(row,opts)
    # Apply the original nonzero check to OC accesses instead of source ops.
    tmp = row.copy()
    for pre in ("","peer_"):
        tmp[pre+"oc"] = row[pre+"oc_hit"]
        tmp[pre+"decoder"] = row.get(pre+"oc_miss",0)
    bad = ORIGINAL_CHECK(tmp,opts)
    if "oc_busy" in row:
        for pre in (("",) if row["peer"] == "idle" else ("","peer_")):
            if not 0 < row[pre+"oc_edge"] <= row[pre+"oc_busy"] <= min(row[pre+"cycles"], row[pre+"oc_hit"]):
                bad.append(pre+"oc_threshold")
    return bad


def metrics(row):
    if row["group"] == "rate":
        return ORIGINAL_METRICS(row)
    d = {}
    for pre in (("",) if row["peer"] == "idle" else ("","peer_")):
        name = collect.other_name(row["target"],row["peer"]) if pre else row["target"]
        n,b = collect.work(name)
        done = row[pre+"done"]
        c = row[pre+"cycles"]
        d[pre+"src_body"] = n*done/c
        for event in collect.EVENTS["src"]:
            d[pre+event+"_per_cycle"] = row[pre+event]/c
            if b:
                d[pre+event+"_per_site"] = row[pre+event]/(b*done)
    return d


def configure(lookup):
    kernels.TARGETS[LINE] = kernels.Loop(64,8,2)
    kernels.TARGETS[WIDE_JMP] = kernels.Loop(64,0,2)
    kernels.NAMES.extend((LINE,WIDE_JMP))
    phase.OUT = kernels.ROOT/"build/windows"
    phase.MOVE = tuple("t_0_"+name for name in (LINE,HALF,JMP,WIDE_JMP))
    phase.VARIANTS = sorted({phase.address(t,i) for t,_,_ in grid("main") for i in (0,1)})
    phase.grid = grid
    phase.configure()
    collect.SOURCES = report.SOURCES = collect.SOURCES + ("windows.py",)
    if lookup:
        collect.EVENTS["src"] = lookup
        collect.reasons = report.reasons = check
        report.metrics = metrics


def build():
    # Keep the historical instrumented sources byte-identical for rechecks.
    phase.OUT.mkdir(parents=True,exist_ok=True)
    phase.ROOT = phase.OUT
    source = (kernels.ROOT/"delivery.c").read_text()
    if source.count("UINT32_MAX") != 1:
        raise ValueError("unexpected argument parser")
    (phase.OUT/"delivery.c").write_text(source.replace("UINT32_MAX","0xfffffffffL"))
    return phase.build()


if __name__ == "__main__":
    lookup = {"--lookups":LOOKUPS, "--edges":EDGES}.get(sys.argv[1])
    if lookup:
        del sys.argv[1]
    configure(lookup)
    if sys.argv[1:2] == ["--report"]:
        del sys.argv[1]
        phase.verify_catalog(json.loads((Path(sys.argv[1])/"host.json").read_text()))
        report.main()
    else:
        variants = build()
        if sys.argv[1:] != ["--verify"]:
            collect.main()
            path = Path(sys.argv[2])/"host.json"
            meta = dict(json.loads(path.read_text()),variants=variants)
            phase.verify_catalog(meta)
            path.write_text(json.dumps(meta,indent=2)+"\n")
