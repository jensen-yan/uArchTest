"""Validate the linked machine code with a reference independent of the generator."""
from pathlib import Path
import re
import subprocess
import sys
from plan import POINTS


def verify(elf):
    text = subprocess.check_output(["objdump", "-dw", elf], text=True)
    chunks = re.split(r"(?m)^([0-9a-f]+) <probe_rob_([0-9]+)>:\n", text)[1:]
    seen = set()
    for addr, name, code in zip(chunks[::3], chunks[1::3], chunks[2::3]):
        start = int(addr, 16)
        n = int(name)
        body = start + 64
        if start % 64 or n in seen:
            raise ValueError(f"bad symbol {name}")
        seen.add(n)
        lines = code.split("\n\n", 1)[0].splitlines()
        blob = bytes.fromhex("".join(l.split("\t")[1] for l in lines))
        fill = ["4d8d5001" if i%58 < 32 else "c5f1d4d0" for i in range(n)]
        ref = bytes.fromhex("488b3f" + "".join(fill) + "488b360faee848ffc90f85")
        ref += (-len(ref)-4).to_bytes(4, "little", signed=True)
        ref += bytes.fromhex("4889f84889f2c5f877c3")
        if blob[64:64+len(ref)] != ref:
            raise ValueError(f"bad loop at {body:#x}, N={n}")
    if seen != set(POINTS):
        raise ValueError(f"missing / extra bodies {seen ^ set(POINTS)}")
    return text


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
    print(f"Verified {len(POINTS)} linked loops including jump targets and endpoint returns.")
