"""Replay all sampling gates, validate case coverage, and archive the raw log."""
from collections import Counter
from dataclasses import asdict
from functools import lru_cache
import argparse
import gzip
import json
from pathlib import Path
import statistics as stats

from experiments import PLANS, binary, extra_sources, tail_kernels
import dense  # register the follow-up scan
from generate import kernels
from run import ROOT, digest, reject


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_text(path):
    if path.exists():
        return path.read_text()
    with gzip.open(str(path) + ".gz", "rt") as stream:
        return stream.read()


@lru_cache(maxsize=2)
def counts(tail=False):
    return {(k, n): len(code) + 2 for k, n, code in (tail_kernels if tail else kernels)()}


def check_placement(row, topo, reverse):
    a, b = row["cpu"], row["peer_cpu"]
    p, llc = topo[a]
    q, other = topo[b]
    require(a == p[reverse] and b == q[1 - reverse], "wrong direction")
    require(llc == other == row["llc"] and (p != q) == (row["place"] == "other"),
            "wrong sharing domain")
    for key in ("pre_ns", "pre_ticks", "busy_ns", "busy_ticks"):
        require(set(row[key]) == set(map(str, p + q)), "incomplete occupancy data")
    for i in row["pre_ns"]:
        require(row["pre_ticks"][i] == 0 and
                0 <= row["pre_ns"][i] < row["pre_elapsed_ns"] * .015, "precheck")


def check_counters(row, tail=False):
    sample = row["sample"]
    require(set(sample) == ({"a"} if row["peer"] == "idle" else {"a", "b"}),
            "missing worker")
    for k, w in sample.items():
        expected = (row["cpu"], row["kind"], row["n"]) if k == "a" else (
            row["peer_cpu"], row["peer"], row["m"])
        require((w["cpu"], w["kind"], w["n"]) == expected, "wrong worker")
        require(w["body_insns"] == counts(tail)[expected[1:]], "wrong body length")
        if k == "a" and row["mode"] != "rate":
            require(w["iters"] == row["size"], "wrong count")
        if k == "a" and row["mode"] == "rate":
            require(w["end_ns"] - w["start_ns"] >= row["size"] * 1000, "short duration")
        require(w["iters"] > 0 and w["running"] > 0 and
                w["insns"] >= w["body_insns"] * w["iters"] - 64,
                "short PMU interval")
        ring = 0
        if w["kind"].startswith("hold_"):
            ring = row["size"] * 8
        elif k == "a" and row["mode"] == "cold":
            ring = row["size"] * 2
        require(w["ring_len"] == ring, "wrong ring length")


def audit(folder, check_sources=True, check_binary=False, partial=False):
    # Never silently prefer an unverified plaintext copy to archived bytes.
    receipt = None
    if (folder / "audit.json").exists():
        receipt = json.loads((folder / "audit.json").read_text())
        hashes = receipt.pop("archive_sha256")
        require(set(hashes) == {"manifest.json.gz", "samples.jsonl.gz"}, "archive names")
        for name, value in hashes.items():
            require(not (folder / name[:-3]).exists(), "ambiguous plaintext copy")
            require(digest(folder / name) == value, f"{name} archive hash mismatch")
    cfg = json.loads(read_text(folder / "manifest.json"))
    cases = cfg["cases"]
    require(cases == [asdict(c) for c in PLANS[cfg["plan"]]()], "plan differs from manifest")
    if check_sources:
        for name in ("native/probe.c", "native/generate.py", *extra_sources(cfg["plan"])):
            require(digest(ROOT / name) == cfg["sha256"][name], f"{name} changed")
    if check_binary:
        name = binary(cfg["plan"])
        require(digest(ROOT / name) == cfg["sha256"][name],
                "binary differs from original")
    topo = {i: (pair, llc) for pair, llc in cfg["topology"] for i in pair}
    require(len(topo) == 2 * len(cfg["topology"]) and
            all(len(pair) == 2 and pair[0] < pair[1] for pair, _ in cfg["topology"]),
            "invalid topology")
    require(cfg["controller"] not in topo, "controller overlaps measured cores")
    rows, reasons, tries = {}, Counter(), Counter()
    sizes = dict(cold=cfg["pairs"], hot=cfg["hot_pairs"], rate=cfg["us"])
    for line_number, line in enumerate(read_text(folder / "samples.jsonl").splitlines(), 1):
        x = json.loads(line)
        idx, rep = key = x["case"], x["repeat"]
        context = f"{folder} line {line_number} case {idx} repeat {rep}"
        try:
            require(0 <= idx < len(cases) and 0 <= rep < cfg["repeats"], "out of bounds")
            require(cases[idx].items() <= x.items(), "case mismatch")
            require(x["size"] == sizes[x["mode"]] and x["direction"] == rep % 2,
                    "size or direction")
            seed = (cfg["seed"] + 1000003 * (rep // 2 * 2) + 6323 * idx) % (2 ** 31)
            require(x["seed"] == seed, "wrong chain seed")
            tries[key] += 1
            require(tries[key] == x["attempt"] and key not in rows, "duplicate/attempt")
            check_placement(x, topo, rep % 2)
            require(x["reject"] == reject(x, cfg["min_ghz"]), "gate mismatch")
            if x["reject"]:
                reasons.update(x["reject"])
                continue
            check_counters(x, cfg["plan"] == "rob_tail")
            rows[key] = x
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(f"{context}: {e}") from e
    total = len(cases) * cfg["repeats"]
    require(rows, "empty log")
    require(partial or len(rows) == total, f"incomplete {len(rows)}/{total}")
    swap = [(topo[x["cpu"]][0] == topo[rows[idx, rep - 1]["cpu"]][0])
            for (idx, rep), x in rows.items() if rep % 2 and (idx, rep - 1) in rows]
    freq = [w["cycles"] / (w["end_ns"] - w["start_ns"])
            for x in rows.values() for w in x["sample"].values()]
    summary = dict(plan=cfg["plan"], host=cfg["host"], started=cfg["started"],
                   last=max(x["utc"] for x in rows.values()), cases=len(cases),
                   repeats=cfg["repeats"], expected=total, accepted=len(rows),
                   attempts=sum(tries.values()), reject_flags=dict(reasons),
                   target_cores=len({topo[x["cpu"]][0][0] for x in rows.values()}),
                   llcs=len({x["llc"] for x in rows.values()}),
                   same_core_swaps=sum(swap), swap_pairs=len(swap),
                   ghz_min_med_max=[round(v, 5) for v in (min(freq), stats.median(freq), max(freq))],
                   sha256=cfg["sha256"])
    if receipt is not None:
        require(summary == receipt, "audit receipt mismatch")
    return summary, list(rows.values())


def export(folder, dest, summary):
    # Raw rows include every rejected attempt. Keep the manifest's full case
    # list so that an archived experiment is interpretable without plans.py.
    dest.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for basename in ("manifest.json", "samples.jsonl"):
        output = dest / (basename + ".gz")
        output.write_bytes(gzip.compress(read_text(folder / basename).encode(),
                                         compresslevel=6, mtime=0))
        hashes[output.name] = digest(output)
    summary = dict(**summary, archive_sha256=hashes)
    (dest / "audit.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--export", type=Path, help="write one subdirectory per plan")
    parser.add_argument("--check-binary", action="store_true")
    args = parser.parse_args()
    for folder in args.folders:
        summary, _ = audit(folder, check_binary=args.check_binary)
        if args.export:
            export(folder, args.export / summary["plan"], summary)
        print(json.dumps(summary))
