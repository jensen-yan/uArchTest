"""Build static, disassemblable x86-64 loops. No run-time code generation."""
from pathlib import Path
import sys

# SysV ABI: rdi/rsi = two independent chains, rdx = hot scratch,
# rcx = iteration count. No stack or auxiliary memory accesses in the loop.
INT = "lea 1(%r8),%r10"
FP = "vpaddq %xmm0,%xmm1,%xmm2"
LOAD = "mov 16(%rdx),%r10"
STORE = "mov %r9,16(%rdx)"
PATTERNS = {
    "rob": [INT] * 32 + [FP] * 26,
    "pair": [INT, FP],  # control: may run into the FP register file
    "mov": ["mov %r8,%r10"],
    "nop": ["nop"],
    "int": [INT],
    "fp": [FP],
    "mask": ["kaddw %k1,%k1,%k2"],
    "kmov": ["kmovw %r8d,%k2"],
    "kor": ["korw %k1,%k1,%k2"],
    "ld": [LOAD],
    "ldmix": [LOAD, "vmovq 16(%rdx),%xmm2"],
    "st": [STORE],
    "ld8": [f"mov {i * 64 + 16}(%rdx),%r10" for i in range(8)],
    "st8": [f"mov %r9,{i * 64 + 16}(%rdx)" for i in range(8)],
    "iq": ["lea 1(%rdi),%r10"],  # source held by the first miss
    "iqadd": ["mov %rdi,%r10", "add %r8,%r10"],
    "iqmul": ["imul $3,%rdi,%r10"],
    "fpiq": ["vpaddq %xmm0,%xmm1,%xmm2"],
    "lddep": ["mov 8(%rdi),%r10"],
    "stdep": ["mov %rdi,16(%rdx)"],
}
# Maxima include both sides of the transition. Additional possible filler
# counts cost static text only. Keep > 1 KiB NOP loops sparse.
MAXIMUM = {"rob": 384, "split": 384, "pair": 360, "mov": 688, "nop": 1344,
           "int": 240, "fp": 224, "mask": 128, "ld": 168, "ld8": 168,
           "st": 100, "st8": 100, "iq": 168, "iqadd": 112, "iqmul": 112,
           "fpiq": 160, "lddep": 144, "stdep": 100,
           "kmov": 88, "kor": 88, "ldmix": 168, "serial": 384}
# The peer's hold loops serialize one miss per burst to vary demand. The
# point n is a programmed burst length, never a claim about occupancy.
HOLD = ("int", "fp", "mask", "ld", "st", "iq", "iqmul", "fpiq", "rob", "lddep", "nop")
WIDE = {
    "add": [f"add %r8,%{r}" for r in ["rax", "r9", "r10", "r11", "rdi", "rsi"]],
    "dep": ["add %r8,%r10"],
    "mul": [f"imul %r8,%{r}" for r in ["rax", "r9", "r10", "r11", "rdi", "rsi"]],
    "muldep": ["imul %r8,%r10"],
    "vadd": [f"vpaddq %ymm0,%ymm1,%ymm{i}" for i in range(2, 10)],
    "fadd": [f"vaddps %ymm0,%ymm1,%ymm{i}" for i in range(2, 10)],
    "fma": [f"vfmadd231ps %ymm0,%ymm1,%ymm{i}" for i in range(2, 14)],
    "loads": [f"mov {i * 64 + 16}(%rdx),%r10" for i in range(8)],
    "stores": [f"mov %r9,{i * 64 + 16}(%rdx)" for i in range(8)],
    "mix": ["add %r8,%rax", "vaddps %ymm0,%ymm1,%ymm2",
            "add %r8,%r9", "vaddps %ymm0,%ymm1,%ymm3",
            "add %r8,%r10", "vaddps %ymm0,%ymm1,%ymm4"],
    "zero": ["xor %r10d,%r10d"],
    "decode": ["xor %eax,%eax"],
    "blend": ["add %r8,%rax", "add %r8,%r9", "vaddps %ymm0,%ymm1,%ymm2",
              "add %r8,%r10", "add %r8,%r11", "vaddps %ymm0,%ymm1,%ymm3"],
    "nops": ["nop"],
    "pause": ["pause"],
    "fence": ["lfence"],
}


def length(kind):
    if kind == "idle":
        return 0
    if kind in ("pause", "fence"):
        return 16
    return 12288 if kind == "decode" else 192


def body(kind, n):
    if kind == "serial":
        return body("rob", n) + ["lfence"]
    if kind == "split":
        return [INT] * (n * 11 // 20) + [FP] * (n - n * 11 // 20)
    seq = PATTERNS[kind]
    if kind == "iqadd":
        return seq * n
    return [seq[i % len(seq)] for i in range(n)]


def kernels():
    for kind, maximum in MAXIMUM.items():
        step = {"nop": 4, "serial": 16}.get(kind, 1)
        for n in range(0, maximum + 1, step):
            fill = body(kind, n)
            if kind == "fpiq":
                fill = ["vmovq %rdi,%xmm0"] + fill
            for hold in (False, True):
                if hold and (kind not in HOLD or n % 4 or n > (672 if kind == "nop" else 168)):
                    continue
                code = ["mov (%rdi),%rdi"] + fill
                if not hold:
                    code += ["mov (%rsi),%rsi"]
                code += ["lfence"]
                yield ("hold_" if hold else "") + kind, n, code
    for kind, seq in WIDE.items():
        n = length(kind)
        yield kind, n, [seq[i % len(seq)] for i in range(n)]


def main(out):
    with (out / "kernels.S").open("w") as asm, (out / "kernels.h").open("w") as h:
        print(".text", file=asm)
        rows = []
        for kind, n, code in kernels():
            name = f"probe_{kind}_{n}"
            print(f".globl {name}\n.type {name},@function\n.p2align 6\n{name}:", file=asm)
            init = ["mov $3,%r8", "mov $5,%r9", "mov $7,%r10", "mov $9,%r11",
                    "mov $1,%eax", "vpxor %ymm0,%ymm0,%ymm0", "vpxor %ymm1,%ymm1,%ymm1"]
            if kind.endswith("mask") or kind == "kor":
                init += ["kmovw %r8d,%k1"]
            if kind == "fma":
                init += [f"vpxor %ymm{i},%ymm{i},%ymm{i}" for i in range(2, 14)]
            print("\n".join(init), file=asm)
            print(".p2align 6\n1:", file=asm)
            print("\n".join(code), file=asm)
            print("dec %rcx\njnz 1b\nmov %rdi,%rax\nmov %rsi,%rdx\nvzeroupper\nret", file=asm)
            print(f".size {name},.-{name}", file=asm)
            print(f"extern kernel_fn {name};", file=h)
            family = "RATE" if kind in WIDE else "HOLD" if kind.startswith("hold_") else "CAPACITY"
            rows.append(f'    {{"{kind}", {n}, {len(code)+2}, {family}, {name}}},')
        print('.section .note.GNU-stack,"",@progbits', file=asm)
        print("static const struct kernel kernels[] = {", *rows, "};", sep="\n", file=h)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
