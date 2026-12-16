#!/usr/bin/env python3
"""Collect completed four-mode runs and compare complete stock/orig traces."""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import re

from analyze import check, read, write
from run import HERE, MODES, sha


def trace_digest(path):
    """Hash the decompressed trace excluding only our added conflict lines."""
    digest = hashlib.sha256()
    with gzip.open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            chunk += stream.readline()
            if b"XSARB" in chunk:
                chunk = re.sub(rb"(?m)^ *[0-9]+: system\.cpu\.commit: XSARB .*\n", b"", chunk)
            digest.update(chunk)
    return digest.hexdigest()


def memory(dest, ticks):
    stats = dict(re.findall(r"^(\S+)\s+(\S+)", (dest / "stats.txt").read_text(), re.M))
    def dcache(field):
        return int(stats["system.cpu.dcache." + field + "::cpu.data"])
    misses = dcache("demandMisses")
    latency = dcache("demandMissLatency")
    check(misses == dcache("demandAccesses"), f"warm data encountered at {dest}")
    return dict(dc_misses=misses, dc_miss_ticks=latency,
                dc_avg_cycles=round(latency / misses / ticks, 5),
                dc_miss_ticks_per_tick=round(latency / int(stats["simTicks"]), 6))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("runs", type=Path, nargs="+")
    args = p.parse_args()
    builds, sources, manifests = {}, {}, {}
    tables = defaultdict(list)
    for base in sorted(args.runs):
        desc = json.loads((base / "manifest.json").read_text())
        suite = desc["suite"]
        check(list(desc["jobs"]) == ["stock", *MODES], "missing control or trial")
        for key, value in desc["sha256"].items():
            check(sha(HERE.parent / key) == value, f"source mismatch for {key}")
            sources[key] = value
        for mode, cmd in desc["jobs"].items():
            meta = json.loads((base / mode / "manifest.json").read_text())
            binary = Path(cmd[cmd.index("--binary") + 1])
            digest = meta["sha256"].pop(binary.name)
            kind = "stock" if mode == "stock" else "patched"
            if kind not in builds:
                check(sha(binary) == digest, f"binary changed at {binary}")
                builds[kind] = digest
            check(builds[kind] == digest, f"inconsistent build at {base}")
            if suite == "fairness":
                for name in ("loop-0.elf", "loop-64.elf"):
                    meta["sha256"].pop(name)  # compare identical text and explicit entry points
            inputs = dict(suite=suite, **meta)
            check(manifests.setdefault(base.name, inputs) == inputs, f"inputs changed at {base}")
        rows = read(base / "summary.csv")
        hashes = {}
        no_contention = {r["case"] for r in rows if r["mode"] == "orig" and not int(r["run_retries"])}
        for row in rows:
            case, mode = row["case"], row["mode"]
            name = case + "-borrow" if row.get("policy") == "borrow" else case
            dest = base / mode / name
            trace = dest / ("trace.gz" if suite == "fairness" else "rob.gz")
            digest = trace_digest(trace)
            if mode in ("stock", "orig") or case in no_contention:
                check(hashes.setdefault(case, digest) == digest, f"trace divergence at {dest}")
            if suite == "pressure":
                row.update(memory(dest, meta["ticks"]))
            tables[suite].append(dict(run=base.name, **row, trace_sha256=digest))
        check(len(rows) == 4 * len(hashes), f"incomplete result at {base}")
        print(base.name, len(rows), "traces verified", flush=True)
    args.out.mkdir(parents=True)
    for name, rows in tables.items():
        write(args.out / (name + ".csv"), rows)
    sources["xs_arb/collect.py"] = sha(HERE / "collect.py")
    bundle = dict(binary_sha256=builds, source_sha256=sources, runs=manifests)
    (args.out / "manifest.json").write_text(json.dumps(bundle, indent=2) + "\n")


if __name__ == "__main__":
    main()
