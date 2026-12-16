"""Supplement the 128-site sweeps with short forward/reverse chains and source counters."""
import contextlib
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import run
from verify import check, branch, inspect

ROOT = run.ROOT
BUILD = ROOT / "build"
BINARY = BUILD / "short"
CASES = [(kind, gap, n) for kind in ("jmp", "jnz")
         for gap in (-8, -4, -2, 2, 3, 4, 5, 6, 8)
         for n in (8, 32)] + [(kind, 16, 128) for kind in ("jmp", "jnz")]
SOURCES = ("short.py", "short.c", "frontend.c", "generate.py", "verify.py", "run.py", "analyze.py")


def generate():
    print(".text")
    for idx, (kind, gap, n) in enumerate(CASES):
        for copy in (0, 1):
            label = f"k{idx}_{copy}"
            # Both directions enter once via a rel32 JMP and use the same loop control.
            print(f".balign 4096\n{label}:\ntest %rdi,%rdi\n.byte 0xe9\n.long {label}_0-.-4")
            offset = 64 + copy*528
            print(f".org {label}+{offset - (10 if gap < 0 else 0)},0x90")
            tail = f"{label}_tail:\ndec %rdi\n.byte 0x0f,0x85\n.long {label}_0-.-4\nret"
            if gap < 0:
                print(tail)
            for j in (range(n) if gap > 0 else reversed(range(n))):
                dest = f"{label}_{j+1}" if j+1 < n else f"{label}_tail"
                print(f"{label}_{j}:\n.byte {0xeb if kind=='jmp' else 0x75}, {dest}-.-1")
                print(f".fill {abs(gap)-2},1,0x90")
            if gap > 0:
                print(tail)
    print(".section .rodata\n.balign 8\n.globl short_kernels\nshort_kernels:")
    for idx, _ in enumerate(CASES):
        print(f".quad k{idx}_0,k{idx}_1")
    print(f".globl short_count\nshort_count:\n.long {len(CASES)}")
    print(".globl short_lengths\nshort_lengths:\n.long " + ",".join(str(n) for _,_,n in CASES))
    print('.section .note.GNU-stack,"",@progbits')


def verify():
    symbols, read = inspect(BINARY)
    ptr = symbols["short_kernels"]
    def data(pc, size):
        return int.from_bytes(read(pc, size, ".rodata"),"little")
    assert data(symbols["short_count"],4) == len(CASES)
    for idx,(kind,gap,n) in enumerate(CASES):
        assert data(symbols["short_lengths"]+4*idx,4) == n
        for copy in (0,1):
            label = f"k{idx}_{copy}"
            base = symbols[label]
            assert base % 4096 == 0 and data(ptr,8) == base
            ptr += 8
            low = base + 64 + 528*copy
            first = low + (0 if gap>0 else (n-1)*abs(gap))
            tail = low + (gap*n if gap>0 else -10)
            assert symbols[label+"_tail"] == tail
            branch(read,check(read,base,"4885ff"),"e9",first)
            for j in range(n):
                pc = first + j*gap
                assert pc == symbols[f"{label}_{j}"] and pc//4096 == base//4096
                after = branch(read,pc,"eb" if kind=="jmp" else "75",pc+gap if j+1<n else tail,1)
                check(read,after,"90"*(abs(gap)-2))
            check(read,branch(read,check(read,tail,"48ffcf"),"0f85",first),"c3")
    print(f"Verified {2*len(CASES)} short chains, offsets, direction, pointers and loop control.")


def build():
    BUILD.mkdir(exist_ok=True)
    with (BUILD/"short.S").open("w") as f, contextlib.redirect_stdout(f):
        generate()
    subprocess.run(["cc","-c",BUILD/"short.S","-o",BUILD/"short.o"], check=True)
    subprocess.run(["cc","-O2","-std=gnu11","-Wall","-Wextra","-Werror","-ffunction-sections",
                    "-Wl,--gc-sections,-z,now","-no-pie","-pthread",ROOT/"short.c",BUILD/"short.o",
                    "-o",BINARY], check=True)
    verify()


def grid(name):
    for idx,(_,_,n) in enumerate(CASES):
        for group in (0,1):
            case = str(2*idx + group)
            yield (case,n,"idle",1,"idle",0)
            yield (case,n,case,n,"smt",0)


def measured(*args):
    row = original_measure(*args)
    if row:
        reasons = row["reject"].split("|") if row["reject"] else []
        if row["peer_wall_ns"] > row["roi_ns"] * 1.01:
            reasons.append("peer_window")
        expected = row["iters"] * (row["N"]+1) - 1
        if abs(row["ev2"] - expected) > 128:
            raise ValueError(("taken count", row))
        row["reject"] = "|".join(reasons)
    return row


def hashes():
    return {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in SOURCES}


def collect():
    output = Path(sys.argv[1])
    build()
    run.BIN, run.conditions, run.measure = BINARY, grid, measured
    sys.argv.insert(1, "study")
    run.main()
    host = output/"host.json"
    meta = json.loads(host.read_text())
    meta["sources"] = hashes()
    meta["argv"] = sys.argv[:1] + sys.argv[2:]
    meta["cases"] = CASES
    meta["options"]["name"] = "short"
    host.write_text(json.dumps(meta,indent=2)+"\n")


original_measure = run.measure


if __name__ == "__main__":
    if sys.argv[1:] == ["--verify"]:
        build()
    elif len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit("usage: short.py --verify | output [run.py options]")
    else:
        collect()
