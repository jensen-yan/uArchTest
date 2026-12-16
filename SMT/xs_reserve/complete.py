#!/usr/bin/env python3
"""Finish an interrupted reserve sweep and replay its trace files in parallel."""
from argparse import ArgumentParser, Namespace
from concurrent.futures import ProcessPoolExecutor
from itertools import product
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from run_sweep import ROOT, POLICIES, GAPS
sys.path.insert(0, str(ROOT / "xs_recovery"))
import sweep as s

s.POLICIES = POLICIES
s.GAPS = GAPS


def case(job):
    args, name, phase, gap, tid = job
    base, donor = POLICIES[name]
    dest = args.out / f"p{phase}-g{gap}-b{base}-d{donor}-t{tid}"
    ok = dest / "run.log"
    complete = ok.is_file() and "because m5_exit instruction encountered" in ok.read_text()
    if not complete and dest.exists() and not args.readonly:
        # Preserve incomplete logs. A completed case failing the audit is never replaced.
        i = 1
        while dest.with_suffix(f".partial{i}").exists():
            i += 1
        dest.rename(dest.with_suffix(f".partial{i}"))
    args.recheck = args.readonly or complete
    result = s.run_case(args, name, phase, gap, tid)
    return (*result, complete)


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="parent containing recovery/input")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    p.add_argument("--prefix", default="riscv64-linux-gnu-")
    p.add_argument("--readonly", action="store_true", help="do not run missing points")
    p.add_argument("-j", type=int, default=1)
    args = p.parse_args()
    os.environ.pop("XS_ROB_ARB", None)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    s.resource.setrlimit(s.resource.RLIMIT_CORE, (0, 0))
    args.out = args.out.resolve() / "recovery"
    args.binary = args.binary.resolve()
    args.root = args.out / "input"
    with TemporaryDirectory() as tmp:
        snapshot = Namespace(out=Path(tmp), root=args.repo.resolve(), revision=s.REV)
        s.snapshot(snapshot)
        for f in snapshot.root.rglob("*"):
            if f.is_file():
                s.check(f.read_bytes() == (args.root / f.relative_to(snapshot.root)).read_bytes(),
                        f"snapshot changed: {f}")
    images = {}
    reference = json.loads((ROOT / "xs/data/manifest.json").read_text())
    binary_hash = s.sha256(args.binary)
    meta = dict(binary_sha256=binary_hash, same_binary_as_xs=binary_hash == reference["binary_sha256"],
                config_revision=s.REV, config_sha256=s.sha256(args.root / "configs/example/se.py"),
                guest_source_sha256=s.sha256(s.HERE / "recovery.S"),
                compiler=s.capture(args.prefix+"gcc", "--version").splitlines()[0],
                phases=s.PHASES, gaps=GAPS, policies=POLICIES, iterations=s.ITERS,
                skipped=s.WARM, image_sha256=images)
    s.check(meta["config_sha256"] == reference["config_sha256"], "SE script mismatch")
    for app in ("rng", "walk", "walk4", "hash"):
        manifest = json.loads((args.out.parent / app / "manifest.json").read_text())
        s.check(binary_hash == manifest["sha256"][args.binary.name], f"different binary: {app}")
    jobs = [(args, name, phase, gap, tid) for gap, phase, tid, name in
            product(GAPS, s.PHASES, range(2), POLICIES)]
    summaries, events = [], []
    with ProcessPoolExecutor(max_workers=args.j) as pool:
        for summary, rows, hashes, replay in pool.map(case, jobs):
            for label, digest in zip((f"p{summary['phase']}-g{summary['gap']}", "peer"), hashes):
                s.check(images.setdefault(label, digest) == digest, "input mismatch")
            summaries.append(summary)
            events.extend(rows)
            print(len(summaries), "replayed" if replay else "new", summary["policy"],
                  summary["phase"], summary["gap"], summary["tid"], summary["second_ld_in_p50"],
                  summary["finish_retire_p50"], flush=True)
    s.check(s.sha256(args.binary) == binary_hash, "binary changed while running")
    manifest = args.out / "manifest.json"
    if manifest.is_file():
        s.check(json.loads(manifest.read_text()) == json.loads(json.dumps(meta)), "manifest changed")
    s.write_table(args.out / "summary.csv", summaries)
    s.write_table(args.out / "events.csv", events)
    s.write_table(args.out / "by-gap.csv", list(s.grouped(events, GAPS)))
    manifest.write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    main()
