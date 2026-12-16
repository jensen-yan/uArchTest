#!/usr/bin/env python3
"""Replay every conflict, then reuse the independent ROB retirement audit."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path
import re
import sys

from run_local import HERE, MODES

ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "xs_arb"))
import analyze as arb
from analyze import check, read, write
from collect import memory, trace_digest
from run import sha

EVENT = re.compile(arb.EVENT.pattern + rb" u0=(\d+) u1=(\d+) lag0=(\d+) lag1=(\d+) burst=(\d+)")


def decide(mode, p, used, lag, turn, count):
    """Model only a cycle on which one of the two ready groups cannot fit."""
    if mode == "orig":
        return int(p[1] < p[0]), False
    if mode.startswith("burst"):
        return turn, count == int(mode[5:]) - 1
    flags = [x >> 48 for x in p]
    costs = {"tie": p, "rr": (0, 0), "local": used, "lag": lag, "flags": flags,
             "bucket": [n // 16 for n in used],
             "gated": list(zip(flags, used))}[mode]
    if costs[0] == costs[1]:
        return turn, True
    return int(costs[1] < costs[0]), False


def events(dest, meta, mode, policy):
    """Check continuous state from cycle zero, including the warm-up interval."""
    turns = burst = total = 0
    start = meta["warm"]
    end = start + meta["cycles"]
    roi, counters = {}, Counter()
    occupancy = [0, 0]
    granted = [0, 0]
    grant_tick, prev = -1, -1
    with gzip.open(dest / "rob.gz", "rb") as stream:
        for line in stream:
            if b"Now has " in line:
                tick, _, tid, _, _, now, _ = line.split()
                if tick != grant_tick:
                    grant_tick = tick
                    granted = [0, 0]
                t = int(tid[5:-1])
                occupancy[t] = int(now)
                granted[t] += 1
            elif b"Retiring head instruction" in line:
                occupancy[int(line.split(maxsplit=3)[2][5:-1])] -= 1
            elif b"XSARB" in line:
                match = EVENT.fullmatch(line.strip())
                check(match, f"invalid XSARB {line}")
                tick, a, b, turn, first, rotate, u, v, l0, l1, run = map(int, match.groups())
                cycle, remainder = divmod(tick, meta["ticks"])
                check(not remainder and prev < cycle <= end, f"invalid conflict at {dest}")
                check((turn, run) == (turns, burst), f"pointer history at {dest} {cycle}")
                check(tick == int(grant_tick[:-1]) and 1 <= granted[first] <= 5 and
                      not granted[1-first] and 347 < sum(occupancy) <= 352 and
                      [n - k for n, k in zip(occupancy, granted)] == [u, v],
                      f"pre-allocation snapshot at {dest} {cycle}")
                check((first, rotate) == decide(mode, (a,b), (u,v), (l0,l1), turn, burst),
                      f"priority mismatch at {dest} {cycle}")
                if mode.startswith("burst"):
                    burst = 0 if rotate else burst + 1
                if rotate:
                    turns = 1 - first
                prev, total = cycle, total + 1
                if start <= cycle < end:
                    roi[cycle] = a, b, first, rotate
                    counters.update(won0=int(first == 0), ties=int(a == b),
                                    ties_won0=int(a == b and first == 0), rotations=rotate,
                                    different=int(first != (b < a)), equal_rob=int(u == v),
                                    equal_bucket=int(u // 16 == v // 16),
                                    unequal_flags=int(a >> 48 != b >> 48),
                                    lag_changed=int((u,v) != (l0,l1)),
                                    agreement_local=int((u < v) == (a < b) and
                                                        (u > v) == (a > b)))
    stats = (dest / "stats.txt").read_text()
    vals = dict(re.findall(r"^system\.cpu\.commit\.(\S+)\s+(\d+)\s", stats, re.M))
    retries = int(vals["ROBFull::total"]) - int(vals["smtRestEntryWhileROBFull::samples"])
    check(retries == total, f"incomplete conflict trace {dest}")
    keys = ("won0", "ties", "ties_won0", "rotations", "different", "equal_rob",
            "equal_bucket", "unequal_flags", "lag_changed", "agreement_local")
    return roi, dict(run_retries=total, conflicts=len(roi), **{k: counters[k] for k in keys})


def audit_case(payload):
    base, mode, meta, pair, policy, fingerprint = payload
    dest = base / mode / f"{pair}-{policy}"
    cache = dest / "replay.json"
    if fingerprint:
        verify = [fingerprint, mode, pair, policy]
        verify.extend(sha(dest / f) for f in ("rob.gz", "stats.txt", "config.ini", "run.log"))
        if cache.exists():
            old = json.loads(cache.read_text())
            if old["key"] == verify:
                return old["row"]
    arb.events = events
    row, = arb.pressure(base / mode, mode, dict(meta, pairs=[pair]), policy)
    row.update(memory(dest, meta["ticks"]), trace_sha256=trace_digest(dest / "rob.gz"))
    if fingerprint:
        temp = cache.with_suffix(".part")
        temp.write_text(json.dumps(dict(key=verify, row=row)))
        temp.replace(cache)
    return row


def compare(rows, prior):
    baseline = {r["case"]: r for r in rows if r["mode"] == "orig"}
    matched = 0
    for r in rows:
        b = baseline[r["case"]]
        for k in ("ipc", "t0", "t1"):
            r[k + "_pct"] = round(100 * (r[k] / b[k] - 1), 5)
        if b["run_retries"] == 0:
            check(r["trace_sha256"] == b["trace_sha256"], "changed without contention")
        for old in prior:
            if all(str(r[k]) == old[k] for k in ("case", "mode", "cycles", "policy")):
                for k in r.keys() & old.keys() - {"ipc_pct", "t0_pct", "t1_pct"}:
                    check(str(r[k]) == old[k], f"old run mismatch {r['case']} {r['mode']} {k}")
                matched += 1
        if r["mode"] == "orig":
            check(not r["different"], "original winner disagrees with priority")
    return matched


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("-j", type=int, default=1)
    p.add_argument("--modes", default=",".join(MODES))
    p.add_argument("--cache", action="store_true", help="resume completed replays with matching input hashes")
    args = p.parse_args()
    out, modes = args.out.resolve(), args.modes.split(",")
    check(modes[0] == "orig" and len(set(modes)) == len(modes) and
          set(modes) <= set(MODES), "invalid mode list")
    jobs = {m: ["--binary", str(args.binary)] for m in modes}
    meta = arb.validate_inputs(out, jobs, True)
    check(meta["sha256"][args.binary.name] == sha(args.binary), "binary mismatch")
    for mode in modes:
        current = json.loads((out / mode / "manifest.json").read_text())
        check(meta == current, "manifest mismatch")
    files = [HERE / k for k in ("run_local.py", "check_local.py", "priority.patch")]
    files += [ROOT / "xs_arb" / k for k in ("pressure.py", "pressure.S", "run.py", "analyze.py",
                                          "collect.py", "rob-admission.patch")]
    files += [ROOT / "xs_policy/run.py"]
    for path in files[-7:-5] + files[-1:]:
        check(sha(path) == meta["sha256"][path.name], f"input changed {path}")
    fingerprint = ""
    if args.cache:
        for mode in modes:
            for app in meta["pcs"]:
                check(sha(out / mode / (app + ".elf")) == meta["sha256"][app + ".elf"], "guest changed")
        fingerprint = sha(out / "orig/manifest.json") + "".join(map(sha, files))
    payload = [(out, mode, meta, pair, pol, fingerprint) for mode in modes for pair in meta["pairs"]
               for pol in meta["policies"]]
    with ProcessPoolExecutor(max_workers=args.j) as pool:
        rows = []
        for rec in pool.map(audit_case, payload):
            rows.append(rec)
            print(rec["mode"], rec["case"], rec["t0"], rec["t1"], rec["ipc"], flush=True)
    prior = read(ROOT / "xs_arb/data/pressure.csv") if meta["warm"] == 8192 else []
    matched = compare(rows, prior)
    write(out / "points.csv", rows)
    info = dict(inputs=meta, modes=modes, checked_cases=len(rows), prior_matches=matched,
                points_sha256=sha(out / "points.csv"),
                source_sha256={str(f.relative_to(ROOT)):sha(f) for f in files})
    (out / "inputs.json").write_text(json.dumps(info, indent=2) + "\n")
    print("cross-checked", matched, "of", len(rows))


if __name__ == "__main__":
    main()
