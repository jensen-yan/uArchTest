"""Matched Op Cache streams. Each cell consists of a two- and a three-byte instruction."""
from pathlib import Path
import sys

CELLS = 384
SLOTS = 2 * CELLS
BASE = ("zero", 0, "even")
SHAPES = {
    "pause": (1, 4, 12, 24, 48, 96, 192, 384),
    "fence": (1, 4, 12, 24, 48, 96, 192, 384),
    "add": (96, 192, 256, 320, 384, 512, 768),
}
# Match the number and addresses of every slot, including both loop branches.
STREAMS = ([BASE] + [(op, n, "even") for op, levels in SHAPES.items() for n in levels]
           + [(op, n, "block") for op, n in
              (("pause", 12), ("pause", 48), ("fence", 12), ("fence", 48),
               ("add", 192), ("add", 384))]
           + [("pause", SLOTS, "flat"), ("fence", SLOTS, "flat")])
XOR2, XOR3 = "31c0", "4531c0"        # xor %eax,%eax / xor %r8d,%r8d
ADD2, ADD3 = "01ca", "83c201"        # add %ecx,%edx / add $1,%edx
PAUSE, FENCE = "f390", "0faee8"
INIT = "b901000000ba01000000"         # ECX = EDX = 1 once before the loop


def body(spec):
    op, n, pattern = spec
    if pattern == "flat":
        return [PAUSE if op == "pause" else FENCE] * SLOTS
    code = [XOR2, XOR3] * CELLS
    sites = SLOTS if op == "add" else CELLS
    for j in range(n):
        i = (j * sites // n if pattern == "even" else j)
        if op == "add":
            code[i] = ADD3 if i % 2 else ADD2
        elif op == "pause":
            code[2*i] = PAUSE
        else:
            code[2*i+1] = FENCE
    return code


def generate():
    print(".text")
    names = []
    for copy in (0, 1):
        for index, spec in enumerate(STREAMS):
            name = f"work_{copy}_{index}"
            names.append(name)
            print(f".p2align 12\n.space {54+copy*512},0x90\n{name}:")
            print(".byte " + ",".join(map(str, bytes.fromhex(INIT))))
            print(f"{name}_loop:")
            for insn in body(spec):
                print(".byte " + ",".join(map(str, bytes.fromhex(insn))))
            print(f"""dec %edi
jz 2f
cmpb $0,(%rsi)
je {name}_loop
2:
mov %edi,%eax
ret""")
    print('.section .rodata\n.p2align 3\n.globl kernels\nkernels:')
    for name in names:
        print(f'.quad {name}')
    print(f'.globl nkernels\nnkernels:\n.long {len(names)}')
    print('.section .note.GNU-stack,"",@progbits')


def verify(binary):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"frontend"))
    from verify import inspect, check, branch
    symbols, read = inspect(binary)
    table = symbols["kernels"]
    occupied = set()
    for copy in (0, 1):
        for index, spec in enumerate(STREAMS):
            name = f"work_{copy}_{index}"
            pc = symbols[name]
            loop = check(read, pc, INIT)
            if (loop != symbols[name+"_loop"] or loop % 4096 != 64 + copy*512 or
                    int.from_bytes(read(table, 8, ".rodata"), "little") != pc):
                raise ValueError((name, "entry/offset mismatch"))
            table += 8
            code = body(spec)
            op, n, pattern = spec
            if len(code) != SLOTS or sum(i not in (XOR2, XOR3) for i in code) != n:
                raise ValueError((name, "length/density mismatch"))
            if pattern != "flat" and any(len(v) != 4 + 2*(i % 2) for i,v in enumerate(code)):
                raise ValueError((name, "changed slot alignment"))
            pos = check(read, loop, "".join(code) + "ffcf7409803e00")
            ret = branch(read, pos, "0f84", loop)
            end = check(read, ret, "89f8c3")
            lines = set(range(pc//64, (end-1)//64+1))
            if lines & occupied or pc//4096 != (end-1)//4096:
                raise ValueError((name, "page overlap"))
            occupied.update(lines)
    if int.from_bytes(read(symbols["nkernels"], 4, ".rodata"), "little") != 2 * len(STREAMS):
        raise ValueError("table length")
    print(f"Verified {2 * len(STREAMS)} linked streams, offsets, work counts and backedges.")


if __name__ == "__main__":
    verify(sys.argv[1]) if len(sys.argv) > 1 else generate()
