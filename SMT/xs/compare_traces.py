#!/usr/bin/env python3
"""Check the saved XS traces and CPU stats in two SE sweep directories."""
import argparse
from collections import Counter
import csv
import gzip
import hashlib
import json
from pathlib import Path


def paths(root):
    points, binaries = {}, set()
    if (root / "raw").exists():
        batches = [(folder.name.split("-", 1)[0], folder)
                   for folder in (root / "raw").iterdir() if folder.is_dir()]
        batches += [(name, root / "data" / name) for name in ("recovery", "lsq")]
    else:
        # Original runs used the individual driver directories in the READMEs.
        batches = [("rob", root / key)
                   for key in ("base", "light", "at280", "alt", "pressure")]
        batches += [(tag, root / tag) for tag in ("long", "matched", "fastmem", "recovery")]
        batches.append(("lsq", root / "lsq-main"))
    for tag, folder in batches:
        binaries.add(json.loads((folder / "manifest.json").read_text())["binary_sha256"])
        for path in folder.glob("*/run.log"):
            if tag == "recovery" and not path.parent.name.startswith(("p", "commit-audit")):
                continue
            key = f"{tag}/{path.parent.name}"
            if key in points:
                raise ValueError(f"duplicate run {key}")
            points[key] = path.parent
    if len(binaries) != 1:
        raise ValueError(f"expected one binary under {root}")
    return points, binaries.pop()


def cpu_stats(path):
    data = {}
    with (gzip.open(path / "stats.txt.gz", "rb") if (path / "stats.txt.gz").exists()
          else (path / "stats.txt").open("rb")) as stream:
        for line in stream:
            if line.startswith(b"system.cpu."):
                key, *values = line.partition(b"#")[0].split()
                if key in data or not values:
                    raise ValueError(f"invalid statistic {key} at {path}")
                data[key] = values
    if not data:
        raise ValueError(f"no CPU stats at {path}")
    return data


def trace_hash(path):
    digest = hashlib.sha256()
    with gzip.open(path, "rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def compare(root, other):
    (a, src_sha), (b, dst_sha) = paths(root), paths(other)
    if a.keys() != b.keys() or len(a) != 830:
        raise ValueError(f"expected 830 matching runs, got {len(a)}, {len(b)}")
    out = dict(runs=len(a), original_binary_sha256=src_sha, binary_sha256=dst_sha,
               trace_changes=[], matching_cpu_stats=0,
               changed=Counter(), removed=Counter(), added={}, groups=Counter())
    trace_a, trace_b = hashlib.sha256(), hashlib.sha256()
    differences = []
    for i, key in enumerate(sorted(a), 1):
        tag = key.split("/")[0]
        out["groups"][tag] += 1
        name = "trace.gz" if tag == "lsq" else "rob.log.gz"
        old, new = a[key] / name, b[key] / name
        old_digest = trace_hash(old)
        new_digest = old_digest if old.read_bytes() == new.read_bytes() else trace_hash(new)
        if old_digest != new_digest:
            out["trace_changes"].append(key)
        for digest, value in ((trace_a, old_digest), (trace_b, new_digest)):
            digest.update(f"{key} {value}\n".encode())
        x, y = cpu_stats(a[key]), cpu_stats(b[key])
        for field in x:
            if field not in y:
                continue
            if x[field] == y[field]:
                out["matching_cpu_stats"] += 1
            else:
                out["changed"][field.decode()] += 1
                differences.append((key, field.decode(), b" ".join(x[field]).decode(),
                                    b" ".join(y[field]).decode()))
        out["removed"].update(field.decode() for field in x.keys() - y.keys())
        for field in sorted(y.keys() - x.keys()):
            out["added"].setdefault(field.decode(), Counter())[b" ".join(y[field]).decode()] += 1
        if i % 100 == 0:
            print(out["groups"], flush=True)
    out.update(original_trace_sha256=trace_a.hexdigest(), rerun_trace_sha256=trace_b.hexdigest())
    out["runs_with_cpu_changes"] = len({row[0] for row in differences})
    return out, differences


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("rerun", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--differences", type=Path, help="CSV of all changed common CPU statistics")
    args = parser.parse_args()
    report, changes = compare(args.original, args.rerun)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if args.differences:
        with args.differences.open("w", newline="") as output:
            writer = csv.writer(output, lineterminator="\n")
            writer.writerow(("run", "stat", "original", "rerun"))
            writer.writerows(changes)
    if report["changed"] or report["removed"] or report["trace_changes"]:
        raise SystemExit(f"differences found, inspect {args.out}")
