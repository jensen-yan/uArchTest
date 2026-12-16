"""Optional same-toolchain check against the originally measured binaries."""
import gzip
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent


def main():
    for name in ("activation","state","dose","phase","prefix","period"):
        folder = ROOT/("data" if name=="activation" else name+"_data")
        expected = json.loads((folder/"host.json").read_text())["binary_sha256"]
        elf = ROOT/"build"/name
        actual = hashlib.sha256(elf.read_bytes()).hexdigest()
        if expected!=actual:
            raise ValueError(f"{name} ELF SHA-256: expected {expected}, got {actual}")
        with gzip.open(folder/"objdump.txt.gz","rb") as archived:
            old = archived.read().splitlines()
        current = subprocess.check_output(["objdump","-dw",elf]).splitlines()
        # The second line carries the absolute path, which may have changed.
        if old[2:]!=current[2:]:
            raise ValueError(f"{name}: disassembly differs")
        print(f"{name}: matching ELF and disassembly ({actual})")


if __name__=="__main__":
    main()
