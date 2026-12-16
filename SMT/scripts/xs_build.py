#!/usr/bin/env python3
"""Build the XS-GEM5 control and ordered instrumentation variants in a new directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "data/xs/builds.json").read_text())
FILE = "src/cpu/o3/commit.cc"


def sha(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.home() / "workspace/GEM5_6")
    p.add_argument("--out", type=Path, required=True, help="new output path")
    p.add_argument("--check-only", action="store_true", help="only export and verify patched source")
    p.add_argument("--through", choices=[s["name"] for s in SPEC["stages"]], default="phase")
    p.add_argument("-j", type=int, default=4)
    args = p.parse_args()
    if args.j < 1:
        p.error("nonpositive job count")
    rev = SPEC["revision"]
    git = ["git", "-C", args.repo.resolve()]
    tree = subprocess.check_output([*git, "rev-parse", rev + "^{tree}"], text=True).strip()
    if tree != SPEC["tree"]:
        raise ValueError("unexpected source tree")
    out = args.out.resolve()
    out.mkdir(parents=True)
    src = out / "source"
    src.mkdir()
    with subprocess.Popen([*git, "archive", rev, *([FILE] if args.check_only else [])],
                          stdout=subprocess.PIPE) as archive:
        subprocess.run(["tar", "-xf", "-", "-C", src], stdin=archive.stdout, check=True)
        if archive.wait():
            raise ValueError("git archive failed")
    tmp = out / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), CC="gcc", CXX="g++")
    report = dict(revision=rev, tree=tree, stages=[])
    for stage in SPEC["stages"]:
        name = stage["name"]
        if "patch" in stage:
            with (ROOT / stage["patch"]).open("rb") as patch:
                subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", FILE],
                               cwd=src, stdin=patch, check=True)
        digest = sha(src / FILE)
        if digest != stage["commit_cc"]:
            raise ValueError(f"{name}: commit.cc mismatch")
        print(name, digest, flush=True)
        result = dict(name=name, commit_cc=digest)
        if not args.check_only:
            exe = "build/RISCV/gem5.opt"
            with (out / (name + ".log")).open("w") as log:
                subprocess.run(["scons", exe, f"-j{args.j}", "--linker=gold", "--ignore-style"],
                               cwd=src, stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
            saved = out / (name + "-" + rev[:7] + ".opt")
            shutil.copy2(src / exe, saved)
            result.update(file=saved.name, built_elf=sha(saved))
        report["stages"].append(result)
        (out / "run.json").write_text(json.dumps(report, indent=2) + "\n")
        if name == args.through:
            break


if __name__ == "__main__":
    main()
