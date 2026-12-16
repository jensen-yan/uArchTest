"""Hold T1 at copy zero and replace the source group with empty-slot attribution."""
import subprocess
import sys

import collect
import kernels
import report

ROOT = collect.ROOT
ORIGINAL_CHECK = collect.reasons
SLOT_EVENTS = {"fe":0x1000001a0, "be":0x100001ea0, "smt":0x1000060a0}
INCLUDE = (*collect.ANCHORS, "cc0", "cc4", "cc8", "ccAltA", "ccAltB", "ccRunA",
           "ccRunB", "s32x2n8", "s32x3n8")


def grid(scope):
    for name in INCLUDE:
        if scope == "pilot" and name not in (*collect.ANCHORS,"ccAltA","ccAltB"):
            continue
        peers = ["idle","p1","p768"]
        if name in collect.ANCHORS:
            peers += ["alu","same"]
        for peer in peers:
            for group in collect.EVENTS:
                yield name,peer,group


def check(row, opts):
    if row["group"] == "rate":
        return ORIGINAL_CHECK(row,opts)
    # Reuse the non-empty source check on the sum of lost-slot sources.
    # Raw files always keep their own event names, never aliased values.
    inputs = row.copy()
    for prefix in ("","peer_"):
        inputs[prefix+"oc"] = row[prefix+"fe"]
        inputs[prefix+"decoder"] = row[prefix+"smt"] + row[prefix+"be"]
    return ORIGINAL_CHECK(inputs,opts)


def configure():
    collect.index = lambda role,layout,name: kernels.index(role,0 if role=="p" else layout,name)
    collect.grid = report.grid = grid
    collect.reasons = report.reasons = check
    collect.BIN = ROOT/"build/slots"
    collect.SOURCES = report.SOURCES = collect.SOURCES + ("slots.py",)
    collect.EVENTS["src"] = SLOT_EVENTS


def build():
    subprocess.run(["make","build/streams.S"],check=True,cwd=ROOT)
    # The original binary's argv parser only accepts 32-bit raw events.
    source = (ROOT/"delivery.c").read_text()
    if source.count("UINT32_MAX") != 1:
        raise ValueError("unexpected argv parser")
    path = ROOT/"build/slots.c"
    path.write_text(source.replace("UINT32_MAX","0xfffffffffL"))
    subprocess.run(["cc","-O2","-std=gnu11","-Wall","-Wextra","-Werror","-no-pie",
                    "-Wl,-z,now","-pthread",path,ROOT/"build/streams.S","-o",collect.BIN],
                   check=True)
    kernels.verify(collect.BIN)


if __name__ == "__main__":
    configure()
    if sys.argv[1:2] == ["--report"]:
        del sys.argv[1]
        report.main()
    else:
        build()
        if sys.argv[1:] != ["--verify"]:
            collect.main()
