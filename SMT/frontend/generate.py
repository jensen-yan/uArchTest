"""Generate ordinary static x86-64 Linux call chains and instruction-page rings."""

# Each exported entry takes iterations in rdi and its own address in rsi.
# Keep code placement deterministic and separate the two workers' instructions.
def label(name):
    print(f".globl {name}\n{name}:")


def ras(prefix, spacing, flat=False):
    name = "flat" if flat else "ras"
    p = f"{prefix}_{name}"
    for n in range(1, 65):
        print(".balign 64")
        label(f"{p}_{n}")
        if flat:
            # Same number of CALL/RET pairs but only one pending return address.
            for i in range(1, n + 1):
                print(f"call {p}_ret_{i}")
        else:
            print(f"call {p}_ret_{n}")
        print(f"dec %rdi\njnz {p}_{n}\nret")
    for i in range(1, 65):
        print(f".balign {spacing}")
        label(f"{p}_ret_{i}")
        if i > 1 and not flat:
            print(f"call {p}_ret_{i-1}")
        print("ret")


def ring(prefix, stride, rotation, compact=False):
    p = f"{prefix}_{'compact' if compact else 'itlb'}"
    print(".balign 4096")
    origin = f"{p}_origin"
    label(origin)
    for i in range(128):
        # One 64-byte line per jump. Preserve the page offset in the compact
        # control, and space sparse sites by >= 5 pages to avoid 16K coalescing.
        line = (i * 13 + rotation) % 64
        offset = (i // 64 if compact else i * stride) * 4096 + 64 * line
        if compact:
            # .org only moves forwards, lay out compact labels in address order.
            offset = i * 64
            j = (pow(13, -1, 64) * (i - rotation)) % 64 + (i // 64) * 64
        else:
            j = i
        print(f".org {origin}+{offset},0x90")
        label(f"{p}_{j+1}")
        if j:
            print(f".byte 0xe9\n.long {p}_{j} - . - 4")  # jmp rel32
        else:
            print("dec %rdi\njz 1f\njmp *%rsi\n1: ret")
    print(".balign 4096")
    label(p + "_end")


GAPS = (3, 4, 6, 8, 12, 16, 24, 32, 48, 64)
BRANCHES = {
    "jmp": GAPS, "jcc": GAPS, "mix": GAPS, "testcc": GAPS[2:],
    "pair32": tuple(range(4, 32, 4)),
    "pair64": (4, 8, 12, 16, 20, 24, 28, 32, 40, 48, 56, 60),
    "nt": (2,), "alu": (1,),
}


def branch_chain(prefix, kind, gap):
    """128 retired body operations + one loop branch per lap."""
    name = f"{prefix}_{kind}_{gap}"
    # Place the first test branch at 0 or 16 modulo 64, with ZF already clear.
    print(".balign 64\n.fill %d,1,0x90" % (61 if prefix == "a" else 13))
    label(name)
    print("test %rdi,%rdi")
    label(name + "_body")
    for i in range(128):
        if kind == "nt":
            # Untaken, skip the next branch if taken. The last target is the tail.
            print(".byte 0x74,%d" % (0 if i == 127 else 2))
        elif kind == "alu":
            print(f"add $1,%r{8 + i % 4}d")
        else:
            distance = gap
            if kind.startswith("pair") and i % 2:
                distance = int(kind[4:]) - gap
            width = 2
            if kind == "testcc":
                print("test %rdi,%rdi")
                width += 3
            opcode = "0xeb" if kind == "jmp" or (kind == "mix" and i % 2) else "0x75"
            print(f".byte {opcode},{distance - width}\n.fill {distance - width},1,0x90")
    print(f"dec %rdi\njnz {name}_body\nret")


def main():
    print(".text")
    for prefix, spacing, stride, shift in [("a", 32, 5, 3), ("b", 64, 7, 29)]:
        ras(prefix, spacing)
        ras(prefix, spacing, flat=True)
        ring(prefix, stride, shift)
        ring(prefix, stride, shift, compact=True)
    # An additional control keeps 32 return addresses outstanding from the
    # direct call in the C thread wrapper down. No calls at the leaf.
    for i in range(32, 0, -1):
        print(".balign 32")
        label(f"hold_{i}")
        if i > 1:
            print(f"call hold_{i-1}")
        else:
            # Aligned atomic byte load/store have acquire/release ordering on x86.
            print("xor %eax,%eax\nmovb $1,(%rdi)\n1: pause\ninc %rax\ncmpb $0,(%rsi)\nje 1b")
        print("ret")
    for prefix in ("a", "b"):
        for kind, gaps in BRANCHES.items():
            for gap in gaps:
                branch_chain(prefix, kind, gap)
    print('.section .rodata')
    print('.balign 8')
    label("kernels")
    modes = {"ras": range(1, 65), "flat": range(1, 65),
             "itlb": range(1, 129), "compact": range(1, 129), **BRANCHES}
    for prefix in ("a", "b"):
        for mode, values in modes.items():
            for n in range(1, 129):
                target = f"{prefix}_{mode}_{n}" if n in values else "0"
                print(f".quad {target}")
    print('.section .note.GNU-stack,"",@progbits')


if __name__ == "__main__":
    main()
