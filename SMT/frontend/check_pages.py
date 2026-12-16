#!/usr/bin/env python3
"""Read the probe's own kernel page accounting in short, separate sanity runs."""
import argparse
import hashlib
import json
import random
import re
import subprocess
import time
from pathlib import Path

from run import BIN, place, snapshot, topology
from verify import inspect


def check(layout, cores):
    symbols, _ = inspect(BIN)
    label = ("b" if layout else "a") + "_itlb"
    addresses = [symbols[f"{label}_{n}"] for n in range(1, 97)]
    for attempt in range(10):
        pre, t0 = snapshot()
        time.sleep(.03)
        post, t1 = snapshot()
        quiet = {i for i in pre if t0[i] == t1[i] and 0 <= post[i] - pre[i] < 100000}
        pair = place(cores, quiet, 0, "idle", random.Random(135 + attempt))
        if not pair:
            continue
        cmd = [BIN, *pair[:2], layout, "itlb", 96, "idle", 1, 0, 1500000]
        with subprocess.Popen(list(map(str, cmd)), stdout=subprocess.PIPE, text=True) as process:
            maps = Path(f"/proc/{process.pid}/smaps")
            captured = None
            while process.poll() is None:
                time.sleep(.004)
                try:
                    smaps = maps.read_text()
                except (ProcessLookupError, FileNotFoundError):
                    break
                for vm in re.split(r"(?=^[0-9a-f]+-[0-9a-f]+ )", smaps, flags=re.M):
                    if not vm:
                        continue
                    header, *lines = vm.splitlines()
                    low, high = (int(x, 16) for x in header.split()[0].split("-"))
                    if low > min(addresses) or high <= max(addresses) or "r-x" not in header:
                        continue
                    keys = ("KernelPageSize", "MMUPageSize", "FilePmdMapped", "AnonHugePages",
                            "THPeligible", "VmFlags", "Rss")
                    fields = {k: v.strip() for k, v in (l.split(":", 1) for l in lines) if k in keys}
                    if "nh" not in fields["VmFlags"].split() or int(fields["Rss"].split()[0]) < 96*4:
                        continue
                    if (fields["KernelPageSize"] != "4 kB" or fields["MMUPageSize"] != "4 kB"
                            or fields["FilePmdMapped"] != "0 kB" or fields["AnonHugePages"] != "0 kB"):
                        raise ValueError((label, fields))
                    captured = dict(kernel=label, range=header.split()[0], samples=len(addresses),
                                    cpu=pair[0], sibling=pair[1], fields=fields)
                    break
                if captured:
                    break
            _, _ = process.communicate(timeout=3)
            if process.returncode:
                raise RuntimeError("probe failed")
            if captured:
                return captured
    raise RuntimeError(f"could not check {label}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=int, default=1)
    parser.add_argument("--exclude", type=int, nargs="*", default=[])
    opts = parser.parse_args()
    cores = {k: v for k, v in topology(opts.socket).items() if set(k).isdisjoint(opts.exclude)}
    print(json.dumps(dict(binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                          layouts=[check(i, cores) for i in (0, 1)]), indent=2))


if __name__ == "__main__":
    main()
