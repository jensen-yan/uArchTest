"""Independent byte check of the linked loops, including branch displacement."""
from pathlib import Path
import re
import subprocess
import sys
from plan import POINTS

OPCODES = dict(fp="c5f1d4d0", mask="c5f44ad1", kor="c5f445d1", kmov="c4c17892d0",
               ld="4c8b5210", st="4c894a10", stdep="48897a10", lddep="4c8b5708")


def expected(kind, n):
    if kind == "st8":
        pattern = [bytes.fromhex("4c894a10"), bytes.fromhex("4c894a50")]
        pattern.extend(bytes.fromhex("4c898a") + (64*i+16).to_bytes(4, "little")
                       for i in range(2, 8))
        fill = b"".join(pattern[i%8] for i in range(n))
    else:
        fill = bytes.fromhex(OPCODES[kind])*n
    body = bytes.fromhex("488b3f") + fill + bytes.fromhex("488b360faee848ffc9")
    width = 1 if len(body)+2 <= 128 else 4
    body += bytes.fromhex("75" if width == 1 else "0f85")
    body += (-len(body)-width).to_bytes(width, "little", signed=True)
    return body + bytes.fromhex("4889f84889f2c5f877c3")


def verify_text(text):
    seen = set()
    chunks = re.split(r"(?m)^([0-9a-f]+) <probe_([a-z0-9]+)_([0-9]+)>:\n", text)[1:]
    for addr, kind, length, code in zip(chunks[::4], chunks[1::4], chunks[2::4], chunks[3::4]):
        start, n = int(addr, 16), int(length)
        if start % 64 or (kind, n) in seen:
            raise ValueError(f"bad symbol {kind} {n}")
        seen.add((kind,n))
        lines = code.split("\n\n", 1)[0].splitlines()
        blob = bytes.fromhex("".join(line.split("\t")[1] for line in lines))
        if kind in ("mask", "kor") and blob[41:46] != bytes.fromhex("c4c17892c8"):
            raise ValueError("missing k1 initialization")
        if not blob[64:].startswith(expected(kind, n)):
            raise ValueError(f"bad loop at {start+64:#x}, {kind} {n}")
    wanted = {(k,n) for k,ns in POINTS.items() for n in ns}
    if seen != wanted:
        raise ValueError(f"missing / extra bodies {seen ^ wanted}")
    return len(seen)


def verify(elf):
    text = subprocess.check_output(["objdump", "-dw", elf], text=True)
    verify_text(text)
    return text


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
    print(f"Verified {sum(map(len,POINTS.values()))} linked loops and endpoint returns.")
