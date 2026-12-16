#!/usr/bin/env python3
"""Check the *linked* executable, including every call target and jump displacement."""
import subprocess
import sys
from pathlib import Path

from generate import BRANCHES


def inspect(binary):
    image = Path(binary).read_bytes()

    def output(*cmd):
        return subprocess.check_output([*cmd, binary], text=True)

    symbols = {v[2]: int(v[0], 16) for line in output("nm", "-n").splitlines()
               if len(v := line.split()) == 3 and v[1] in ("T", "R", "t")}
    sections = {v[1]: int(v[5], 16) - int(v[3], 16)
                for line in output("objdump", "-h").splitlines()
                if len(v := line.split()) >= 7 and v[1] in (".text", ".rodata")}

    def read(addr, count, section=".text"):
        offset = sections[section] + addr
        return image[offset:offset + count]

    return symbols, read


def check(read, addr, opcode):
    expected = bytes.fromhex(opcode)
    got = read(addr, len(expected))
    if got != expected:
        raise ValueError(f"{addr:#x}: got {got.hex()}, expected {opcode}")
    return addr + len(expected)


def branch(read, addr, opcode, target, size=4):
    base = check(read, addr, opcode)
    dest = base + size + int.from_bytes(read(base, size), "little", signed=True)
    if dest != target:
        raise ValueError(f"{addr:#x}: branch to {dest:#x}, expected {target:#x}")
    return base + size


def verify(binary):
    symbols, read = inspect(binary)
    table = symbols["kernels"]
    pages = set()
    for prefix, spacing, stride, shift in (("a", 32, 5, 3), ("b", 64, 7, 29)):
        for kind in ("ras", "flat", "itlb", "compact", *BRANCHES):
            p = f"{prefix}_{kind}"
            for n in range(1, 129):
                addr = symbols.get(f"{p}_{n}", 0)
                pointer = int.from_bytes(read(table, 8, ".rodata"), "little")
                if addr != pointer:
                    raise ValueError(f"bad kernel table entry for {p}_{n}")
                table += 8
                if kind in BRANCHES:
                    if n not in BRANCHES[kind]:
                        if addr:
                            raise ValueError(f"unexpected branch code {p}_{n}")
                        continue
                    body = check(read, addr, "48 85 ff")
                    if body % 64 != (0 if prefix == "a" else 16):
                        raise ValueError(f"bad branch alignment {p}_{n}")
                    pc = body
                    for j in range(128):
                        if kind == "nt":
                            pc = branch(read, pc, "74", pc + (2 if j == 127 else 4), 1)
                        elif kind == "alu":
                            pc = check(read, pc, f"41 83 {0xc0 + j % 4:02x} 01")
                        else:
                            size = int(kind[4:]) - n if kind.startswith("pair") and j % 2 else n
                            dest = pc + size
                            if kind == "testcc":
                                pc = check(read, pc, "48 85 ff")
                            code = "eb" if kind == "jmp" or (kind == "mix" and j % 2) else "75"
                            pc = branch(read, pc, code, dest, 1)
                            pc = check(read, pc, "90" * (dest - pc))
                    pc = check(read, pc, "48 ff cf")
                    pc = branch(read, pc, "0f 85", body)
                    check(read, pc, "c3")
                elif kind in ("ras", "flat"):
                    if n > 64:
                        if addr:
                            raise ValueError(f"unexpected kernel {p}_{n}")
                        continue
                    pc = addr
                    for k in (range(1, n + 1) if kind == "flat" else (n,)):
                        pc = branch(read, pc, "e8", symbols[f"{p}_ret_{k}"])
                    pc = check(read, pc, "48 ff cf")
                    if read(pc, 1) == b"\x75":
                        pc = branch(read, pc, "75", addr, 1)
                    else:
                        pc = branch(read, pc, "0f 85", addr)
                    check(read, pc, "c3")
                    pc = symbols[f"{p}_ret_{n}"]
                    if pc != symbols[f"{p}_ret_1"] + spacing * (n-1):
                        raise ValueError(f"call spacing mismatch {p}_{n}")
                    if kind == "ras" and n > 1:
                        pc = branch(read, pc, "e8", symbols[f"{p}_ret_{n-1}"])
                    check(read, pc, "c3")
                else:
                    origin, end = symbols[p + "_origin"], symbols[p + "_end"]
                    page = (n-1) * stride if kind == "itlb" else (n-1) // 64
                    offset = ((n-1) * 13 + shift) % 64 * 64
                    if (origin % 4096 or end % 4096 or addr + 8 > end or
                            addr != origin + 4096 * page + offset):
                        raise ValueError(f"bad page or line placement {p}_{n}")
                    if kind == "itlb":
                        if addr // 16384 in pages:
                            raise ValueError(f"16-KiB overlap: {p}_{n}")
                        pages.add(addr // 16384)
                    if n > 1:
                        branch(read, addr, "e9", symbols[f"{p}_{n-1}"])
                    else:
                        check(read, addr, "48 ff cf 74 02 ff e6 c3")
    for n in range(2, 33):
        pc = branch(read, symbols[f"hold_{n}"], "e8", symbols[f"hold_{n-1}"])
        check(read, pc, "c3")
    check(read, symbols["hold_1"], "31 c0 c6 07 01 f3 90 48 ff c0 80 3e 00 74 f6 c3")
    count = 2 * sum(map(len, BRANCHES.values()))
    print(f"Validated 256 call chains, 512 jump sites, the held stack, {count} branch/ALU chains and all kernel pointers.")


if __name__ == "__main__":
    verify(sys.argv[1])
