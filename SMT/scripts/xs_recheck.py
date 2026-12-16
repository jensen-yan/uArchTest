"""Rerun the policy and fairness workloads using a specified locally built gem5."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REV = "75a728493db9849fbc2efb26d82d9e2a7af7c9b0"
LONG = ["--pairs", "weight-rng,rng-weight,weight-walk,walk-weight", "--cycles", "262144"]
BATCHES = {
    "fairness": ("xs_fairness", [], ["summary", "arbitration", "examples"]),
    "short": ("xs_policy", [], ["points", "changes"]),
    "long": ("xs_policy", LONG, ["points", "changes"]),
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def diff(old, new):
    with old.open() as a, new.open() as b:
        x, y = list(csv.reader(a)), list(csv.reader(b))
    check(len(x) == len(y) and x[0] == y[0], f"{new}: table shape changed")
    mismatches = [i for i, (u, v) in enumerate(zip(x, y)) if u != v]
    return dict(rows=len(x)-1, changed=len(mismatches), first=mismatches[:4],
                original_sha256=digest(old), rerun_sha256=digest(new))


def fairness_guests(before, after, out):
    # gcc's temporary object name survives as a local FILE symbol. Restore the
    # original name only if it reproduces the ENTIRE recorded ELF byte for byte.
    originals = json.loads((ROOT / "data/xs/guest-names.json").read_text())
    check(set(originals) == {"loop-0.elf", "loop-64.elf"}, "unexpected guests")
    guests = {}
    for guest, name in originals.items():
        blob = (out / guest).read_bytes()
        check(hashlib.sha256(blob).hexdigest() == after[guest], f"{guest}: changed after run")
        match, = re.finditer(rb"\x00(cc[A-Za-z0-9]{6}\.o)\x00", blob)
        start, end = match.span(1)
        restored = blob[:start] + name.encode("ascii") + blob[end:]
        check(hashlib.sha256(restored).hexdigest() == before[guest],
              f"{guest}: ELF differs beyond local object name")
        guests[guest] = dict(rerun_sha256=after[guest], restored_sha256=before[guest],
                             file_symbol_offset=start)
        after[guest] = before[guest]
    return guests


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.home()/"workspace/GEM5_6")
    p.add_argument("--out", type=Path, required=True, help="new output directory")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--batch", choices=BATCHES, required=True)
    p.add_argument("--compare-only", action="store_true")
    args = p.parse_args()
    tool, options, tables = BATCHES[args.batch]
    source = ROOT / tool
    old = source if tool == "xs_fairness" else source/"data"/args.batch
    dst, binary = args.out.resolve(), args.binary.resolve()
    sha = digest(binary)
    if not args.compare_only:
        env = dict(os.environ)
        env.pop("XS_ROB_ARB", None)
        subprocess.run([sys.executable, source/"run.py", "--out", dst, "--binary", binary,
                        "--repo", args.repo, *options], check=True, env=env)
    subprocess.run([sys.executable, source/"analyze.py", dst], check=True)
    a, b = (json.loads((path / "manifest.json").read_text()) for path in (old, dst))
    original = a["sha256"].pop("gem5.opt")
    check(b["sha256"].pop(binary.name) == sha == digest(binary), "binary mismatch")
    guests = fairness_guests(a["sha256"], b["sha256"], dst) if args.batch == "fairness" else {}
    check(a == b and a["config_revision"] == REV, f"{args.batch}: non-binary input changed")
    comparison = {n: diff(old / (n + ".csv"), dst / (n + ".csv")) for n in tables}
    result = dict(batch=args.batch, config_revision=REV, original_binary_sha256=original,
                  binary_sha256=sha, cases=len(a["cases"]) if "cases" in a else
                  len(a["pairs"]) * len(a["policies"]), tables=comparison)
    if guests:
        result["elf_file_symbol_check"] = guests
    (dst / "recheck.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    check(all(r["original_sha256"] == r["rerun_sha256"] for r in comparison.values()),
          f"see {dst}/recheck.json for differences")


if __name__ == "__main__":
    main()
