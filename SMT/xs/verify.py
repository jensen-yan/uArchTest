#!/usr/bin/env python3
"""Repeat the published SE points with a pinned executable and compare every CSV."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from itertools import groupby
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys

from run import check, sha256

HERE = Path(__file__).resolve().parent
REV = "75a728493db9849fbc2efb26d82d9e2a7af7c9b0"
ROB = {k: HERE / "data" / sub for k, sub in
       (("rob", ""), ("long", "long"), ("matched", "matched"), ("fastmem", "fastmem"))}
BASELINE = {**ROB, "recovery": HERE.parent / "xs_recovery", "lsq": HERE.parent / "xs_lsq"}
TABLES = {**{k: ["points.csv"] for k in ROB},
          "recovery": ["summary.csv", "by-gap.csv", "events.csv", "commit-audit.csv"],
          "lsq": ["points.csv", "events.csv", "gate-audit.csv"]}


def metadata(folder):
    return json.loads((folder / "manifest.json").read_text())


def batches():
    # Replay the old *list* of points, independent of any new timing cliff.
    # Group adjacent cases sharing N to preserve the report's row order.
    for tag, folder in ROB.items():
        old = metadata(folder)
        for gaps, group in groupby(old["cases"].items(), key=lambda item: item[1]):
            names = [name for name, _ in group]
            yield tag, tag + "-" + names[0], len(gaps) * len(names), [
                (HERE / "run.py", "--revision", REV, "--cases", ",".join(names),
                 "--gaps", ",".join(map(str, gaps)), "--iters", str(old["iters"]),
                 "--warm", str(old["warm"]), "--latency", str(old["latency_ns"]))]
    recovery = BASELINE["recovery"]
    yield "recovery", "recovery", 96, [(recovery / "sweep.py",), (recovery / "audit.py",)]
    yield "lsq", "lsq", 181, [(BASELINE["lsq"] / "run_lsq.py",)]


def command(cpu, log, *args):
    with log.open("a") as stream:
        subprocess.run(["taskset", "-c", str(cpu), "nice", "-n", "8", sys.executable,
                        "-B", *args], stdout=stream, stderr=subprocess.STDOUT, check=True)


def worker(args, queue, cpu):
    while True:
        try:
            tag, label, count, commands = queue.get_nowait()
        except Empty:
            return
        log = args.out / (label + ".log")
        folder = args.out / ("raw" if tag in ROB else "data") / label
        print(f"CPU {cpu} starting {label} ({count} points), see {log}", flush=True)
        if not args.recheck:
            for cmd in commands:
                command(cpu, log, *cmd, "--out", folder, "--binary", args.binary)
        hashes = {f: sha256(folder / f) for f in TABLES[tag]}
        for cmd in commands:
            command(cpu, log, *cmd, "--out", folder, "--binary", args.binary, "--recheck")
        for name, digest in hashes.items():
            target = "rechecked.csv" if tag in ROB else name
            check(sha256(folder / target) == digest, f"non-repeatable log replay in {label}/{name}")
        print(f"CPU {cpu} checked {label}", flush=True)


def compare(data, binary):
    record = dict(config_revision=REV, original_binary_sha256=metadata(ROB["rob"])["binary_sha256"],
                  binary_sha256=binary, inputs={}, tables={})
    for tag, old_dir in BASELINE.items():
        new_dir = data / tag
        old, new = metadata(old_dir), metadata(new_dir)
        check(old.pop("binary_sha256") == record["original_binary_sha256"], "mixed original binaries")
        check(new.pop("binary_sha256") == binary, f"mixed rerun binaries in {tag}")
        if tag not in ROB:
            check(old.pop("same_binary_as_xs") and
                  new.pop("same_binary_as_xs") == (binary == record["original_binary_sha256"]),
                  f"wrong binary flag in {tag}")
        check(old == new and new["config_revision"] == REV, f"different experiment inputs in {tag}")
        record["inputs"][tag] = dict(original_manifest_sha256=sha256(old_dir / "manifest.json"),
                                     rerun_manifest_sha256=sha256(new_dir / "manifest.json"))
        for name in TABLES[tag]:
            key = f"{tag}/{name}"
            with (old_dir / name).open() as f, (new_dir / name).open() as g:
                x, y = list(csv.reader(f)), list(csv.reader(g))
            check(x[0] == y[0] and len(x) == len(y), f"layout mismatch in {key}")
            fields = {k: sum(a[i] != b[i] for a, b in zip(x[1:], y[1:])) for i, k in enumerate(x[0])}
            record["tables"][key] = dict(rows=len(x) - 1, columns=len(x[0]),
                changed_rows=sum(a != b for a, b in zip(x, y)),
                changed_fields={k: v for k, v in fields.items() if v},
                original_sha256=sha256(old_dir / name), rerun_sha256=sha256(new_dir / name))
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="fresh work directory for all raw and derived results")
    parser.add_argument("--binary", type=Path, help="separate immutable gem5.opt build")
    parser.add_argument("--expect", help="optional expected SHA-256 of --binary")
    parser.add_argument("--cpus", help="comma-separated, one worker per selected logical CPU")
    parser.add_argument("--plan", action="store_true", help="list batches without running any commands")
    parser.add_argument("--recheck", action="store_true", help="reparse logs and compare, no simulation")
    args = parser.parse_args()
    jobs = list(batches())
    if args.plan:
        for tag, label, count, _ in jobs:
            print(tag, label, count)
        print("total", sum(job[2] for job in jobs), "points plus one Commit replay")
        return
    if not all((args.binary, args.out, args.cpus)):
        parser.error("need --binary, --out and --cpus")
    cpus = list(map(int, args.cpus.split(",")))
    check(len(cpus) == len(set(cpus)) and set(cpus) <= os.sched_getaffinity(0), "invalid CPU list")
    args.binary = args.binary.resolve(strict=True)
    args.out = args.out.resolve()
    binary = sha256(args.binary)
    check(not args.expect or binary == args.expect, "unexpected executable hash")
    if not args.recheck:
        args.out.mkdir(parents=True)
    check(args.out.is_dir(), "missing output directory")
    os.environ.update(MPLCONFIGDIR=str(args.out / "mpl"), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    queue = Queue()
    for job in sorted(jobs, key=lambda j: -j[2]):
        queue.put(job)
    with ThreadPoolExecutor(max_workers=len(cpus)) as pool:
        tasks = [pool.submit(worker, args, queue, cpu) for cpu in cpus]
        for task in tasks:
            task.result()
    data = args.out / "data"
    for tag in ROB:
        inputs = [args.out / "raw" / name for topic, name, _, _ in jobs if topic == tag]
        command(cpus[0], args.out / "report.log", HERE / "report.py", "--out", data / tag, *inputs)
    check(sha256(args.binary) == binary, "executable changed during verification")
    record = compare(data, binary)
    record["points"] = sum(job[2] for job in jobs)
    record["commit_replays"] = 1
    logs = [*args.out.glob("raw/*/*/run.log"), *data.glob("recovery/*/run.log"),
            *data.glob("lsq/*/run.log")]
    check(len(logs) == record["points"] + record["commit_replays"], "missing or extra runs")
    for path in logs:
        text = path.read_text(errors="replace")
        for key in ("gem5 compiled", "gem5 version"):
            value = next(line[len(key):].strip() for line in text.splitlines() if line.startswith(key))
            check(record.setdefault(key, value) == value, f"inconsistent {key} in {path}")
    (args.out / "verification.json").write_text(json.dumps(record, indent=2) + "\n")
    for key, item in record["tables"].items():
        print(key, item["rows"], "rows,", item["changed_rows"], "changed", item["changed_fields"])
    check(all(r["original_sha256"] == r["rerun_sha256"] for r in record["tables"].values()),
          "output changed, inspect verification.json and data/")


if __name__ == "__main__":
    main()
