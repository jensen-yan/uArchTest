"""Check actual instructions at each loop back edge in the linked executable."""
import re
from functools import lru_cache
from pathlib import Path
import subprocess

from experiments import PLANS, binary, tail_kernels
from generate import kernels


@lru_cache(maxsize=None)
def canonical(insn):
    # objdump uses hex immediates/displacements, the generator uses decimal.
    return re.sub(r"0x[0-9a-f]+", lambda m: str(int(m[0], 16)),
                  " ".join(insn.split()))


def check_body(name, instructions, wanted):
    if not instructions or instructions[-1][1] != "ret":
        raise ValueError(f"{name}: no ret")
    branch = instructions[-5][1].split()
    if branch[0] != "jne" or instructions[-6][1] != "dec %rcx":
        raise ValueError(f"{name}: missing counted loop")
    target = int(branch[1], 16)
    if target % 64:
        raise ValueError(f"{name}: back edge does not target a 64B boundary")
    actual = [s for pc, s in instructions[:-6] if pc >= target]
    if (len(actual) != len(wanted) or instructions[-6 - len(wanted)][0] != target
            or actual != [canonical(s) for s in wanted]):
        mismatches = [(i, a, b) for i, (a, b) in enumerate(zip(actual, wanted))
                      if a != canonical(b)]
        raise ValueError(f"{name}: length {len(actual)} vs {len(wanted)}, "
                         f"mismatches {mismatches[:3]}")


def verify(path, tail=False):
    source = tail_kernels if tail else kernels
    expected = {f"probe_{kind}_{n}": body for kind, n, body in source()}
    for plan, factory in PLANS.items():
        if (plan == "rob_tail") != tail:
            continue
        for case in factory():
            for k, n in [(case.kind, case.n), (case.peer, case.m)]:
                if k != "idle" and f"probe_{k}_{n}" not in expected:
                    raise ValueError(f"{factory.__name__}: no such kernel {k} {n}")
    count = len(expected)
    label = re.compile(r"^[0-9a-f]+ <(probe_[a-z0-9_]+)>:$")
    name = None
    with subprocess.Popen(["objdump", "-d", "-w", "--no-show-raw-insn", str(path)],
                          stdout=subprocess.PIPE, text=True) as stream:
        for line in stream.stdout:
            if name is None:
                match = label.match(line)
                if match:
                    name, instructions = match[1], []
                continue
            addr, _, op = line.strip().partition(":")
            instructions.append((int(addr, 16), canonical(op)))
            if op.strip() == "ret":
                check_body(name, instructions, expected.pop(name))
                name = None
    if stream.returncode or expected:
        raise ValueError(f"ELF verification incomplete, {len(expected)} missing")
    return count


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    for name in ("rob", "rob_tail"):
        checked = verify(root / binary(name), name == "rob_tail")
        print(f"Verified {checked} linked loops and planned names in {binary(name)}.")
