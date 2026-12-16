"""Run a small matched-encoding intervention with the exact primary measurement protocol."""
import contextlib
from collections import Counter
import subprocess
import sys

import collect
import report
import streams

ROOT = collect.ROOT
ORIGINAL = streams.body
CASES = [("add", n, kind) for n in (192, 384) for kind in ("block", "pairs")]


def paired_body(spec):
    op, n, kind = spec
    if kind != "pairs":
        return ORIGINAL(spec)
    code = ORIGINAL(streams.BASE)
    for j in range(n//2):
        slot = 2 * (j * streams.CELLS // (n//2))
        code[slot:slot+2] = [streams.ADD2, streams.ADD3]
    grouped = ORIGINAL((op, n, "block"))
    if Counter(code) != Counter(grouped) or list(map(len,code)) != list(map(len,grouped)):
        raise ValueError("opcode or geometry mismatch")
    return code


def grid():
    for spec in CASES:
        for group in collect.EVENTS:
            yield (*spec, "smt", group)


def configure():
    # Restrict the existing generator, runner, and validator to this 2x2 matrix.
    # No files from the primary experiment are changed.
    streams.STREAMS = collect.STREAMS = [streams.BASE] + CASES
    streams.body = paired_body
    collect.grid = report.grid = grid
    collect.BIN = ROOT/"build/matched"
    collect.SOURCES = report.SOURCES = collect.SOURCES + ("matched.py",)


def build():
    out = collect.BIN.parent
    out.mkdir(exist_ok=True)
    asm = out/"matched.S"
    obj = out/"matched.o"
    with asm.open("w") as f, contextlib.redirect_stdout(f):
        streams.generate()
    subprocess.run(["cc", "-c", asm, "-o", obj], check=True)
    subprocess.run(["cc", "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                    "-no-pie", "-Wl,-z,now", "-pthread", ROOT/"duty.c", obj,
                    "-o", collect.BIN], check=True)
    streams.verify(collect.BIN)


if __name__ == "__main__":
    configure()
    if sys.argv[1:2] == ["--report"]:
        del sys.argv[1]
        report.main()
    else:
        build()
        if sys.argv[1:] != ["--verify"]:
            collect.main()
