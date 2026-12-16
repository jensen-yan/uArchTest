"""Generate and verify equal-length streams with six direct-linked blocks."""
from pathlib import Path
import sys

# A 4K-stride chain uses the same page offset in all six blocks.
# The corresponding control shifts that offset by 512 B at each jump.
# Both access six pages, fit the same number of lines, and differ only in PCs
# and branch displacements. Two copies never share a code line.
SHAPES = {"small": (4096, 120), "main": (4096, 248), "wide": (8192, 248)}
BLOCKS = 6
NAMES = [(shape, kind) for shape in SHAPES for kind in ("aligned", "shifted")]
NAMES.extend([("short", "flat"), ("long", "flat")])


def offsets(shape, kind, copy):
    if kind == "flat":
        return [copy * 512]
    step, _ = SHAPES[shape]
    if kind == "aligned":
        return [step*j + copy*512 for j in range(BLOCKS)]
    return [step*j + 1024 + 512*(5-j if copy else j) for j in range(BLOCKS)]


def count(shape):
    return SHAPES[shape][1] if shape in SHAPES else {"short": 256, "long": 12288}[shape]


def geometry(name):
    shape, kind = name
    blocks = 1 if kind == "flat" else BLOCKS
    return blocks * count(shape), blocks - 1


def generate():
    print('.text')
    names = []
    for copy in (0, 1):
        for shape, kind in NAMES:
            name = f"body_{copy}_{shape}_{kind}"
            names.append(name)
            print(f".p2align 13\n{name}_start:")
            for j, offset in enumerate(offsets(shape, kind, copy)):
                print(f".org {name}_start + {offset},0x90")
                print(f"{name}:" if j == 0 else "1:")
                print(f".rept {count(shape)}\nxor %eax,%eax\n.endr")
                if kind != "flat" and j + 1 < BLOCKS:
                    print("jmp 1f")
            print(f"""
dec %edi
jz 2f
cmpb $0, (%rsi)
je {name}
2:
mov %edi, %eax
ret""")
    print('.section .rodata\n.p2align 3\n.globl kernels\nkernels:')
    for name in names:
        print(f'.quad {name}')
    print('.section .note.GNU-stack,"",@progbits')


def verify(binary):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'frontend'))
    from verify import inspect, branch, check
    symbols, read = inspect(binary)
    table = symbols['kernels']
    lines = set()
    for copy in (0, 1):
        for shape, kind in NAMES:
            name = f"body_{copy}_{shape}_{kind}"
            base = symbols[name+'_start']
            pc = symbols[name]
            if int.from_bytes(read(table, 8, '.rodata'), 'little') != pc or base % 8192:
                raise ValueError((name, "wrong address or alignment"))
            table += 8
            positions = [base+offset for offset in offsets(shape, kind, copy)]
            if pc != positions[0]:
                raise ValueError((name, "wrong entry"))
            for i, addr in enumerate(positions):
                end = check(read, addr, "31c0"*count(shape))
                if i + 1 < len(positions):
                    done = branch(read, end, "e9", positions[i+1])
                else:
                    test = check(read, end, "ffcf7409803e00")
                    done = branch(read, test, "0f84", pc)
                    done = check(read, done, "89f8c3")
                block_lines = set(range(addr//64, (done-1)//64+1))
                if block_lines & lines or addr % 64:
                    raise ValueError((name, "overlap or unaligned"))
                lines.update(block_lines)
                if kind != "flat" and (addr//4096 != (done-1)//4096 or
                                       len(block_lines) != (count(shape)+8)//32):
                    raise ValueError((name, "wrong line or page count"))
    print(f'Checked all {2 * len(NAMES)} streams, pointers, offsets, branches and cache lines.')


if __name__ == "__main__":
    verify(sys.argv[1]) if len(sys.argv) > 1 else generate()
