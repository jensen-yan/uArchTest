"""Validate and summarize the PMU logs, including matched placements and widths."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path
import shutil
from statistics import median, quantiles

from campaign import PROFILE, ROOT, SOURCES, digest, geometry, grid, reasons


def require(ok, error):
    if not ok:
        raise ValueError(error)


def parse(row):
    string_fields = {"shape", "target", "peer", "location", "utc", "reject"}
    return {k: v if k in string_fields else int(v) if v else None for k, v in row.items()}


def validate(row, cores, opts):
    require(row["layout"] == row["rep"] % 2 and row["swap"] in (0, 1), "layout or swap")
    direction = -1 if row["swap"] else 1
    pair = (row["cpu"], row["sibling"])[::direction]
    require(pair in cores, "wrong sibling pairing")
    if row["location"] == "other":
        other = (row["other"], row["other_sib"])[::direction]
        require(pair != other and cores.get(other) == cores[pair], "wrong other-core placement")
    else:
        require(row["other"] is None and row["other_sib"] is None, "unexpected other core")
    require(row["quiet_ns"] >= opts["quiet_ms"]*1e6, "quiet interval")
    expected = "|".join(reasons(row, opts))
    if row["reject"] == "unpaired":
        require(not expected, "invalid first half")
    else:
        require(row["reject"] == expected, "wrong accept/reject tag")
    if not row["reject"]:
        for pre in ([""] if row["location"] == "idle" else ["", "peer_"]):
            require(row[pre+"decoder"] >= 0 and row[pre+"oc"] >= 0 and
                    row[pre+"extra"] >= 0, "negative PMU value")
            if row["cmask"]:
                require(row[pre+"extra"] <= row[pre+"cycles"], "impossible threshold count")


def dataset(source, check_sources=False, edge=False):
    meta = json.loads((source/"host.json").read_text())
    opts = meta["options"]
    if edge:
        from edge import grid as conditions, SOURCES as sources
    else:
        conditions, sources = grid, SOURCES
    require(set(meta["sources"]) == set(sources), "source set changed or wrong --edge mode")
    if check_sources:
        for name in sources:
            require(digest(ROOT/name) == meta["sources"][name], "source mismatch "+name)
    cores = {tuple(map(int, pair.split(","))):llc for pair,llc in meta["topology"].items()}
    require(all(set(pair).isdisjoint(opts["exclude"]) for pair in cores), "excluded CPU in pool")
    raw = ((source/"raw.csv").read_bytes() if (source/"raw.csv").exists()
           else gzip.decompress((source/"raw.csv.gz").read_bytes()))
    groups = defaultdict(list)
    pairs = defaultdict(list)
    rejects = Counter()
    launched = 0
    for row in map(parse, csv.DictReader(raw.decode().splitlines())):
        launched += 1
        try:
            validate(row, cores, opts)
        except ValueError as exc:
            raise ValueError(f"line {launched+1}: {exc}") from exc
        if row["reject"]:
            rejects.update(row["reject"].split("|"))
            continue
        cfg = tuple(row[k] for k in PROFILE)
        groups[cfg].append(row)
        pairs[cfg,row["rep"]].append(row)
    expected = {(cfg, rep) for cfg in conditions() for rep in range(opts["reps"])}
    require(set(pairs) == expected, "incomplete grid")
    for cfg, pair in pairs.items():
        require(len(pair) == 2, f"missing reversed pair {cfg}")
        a,b = pair
        require(a["attempt"] == b["attempt"] and a["swap"] != b["swap"] and
                a["cpu"] == b["sibling"] and a["other"] == b["other_sib"], "mismatched CPUs")
    count = 2*len(pairs)
    audit = dict(launched=launched, accepted=count, rejected=launched-count, configs=len(groups),
                 pairs=len(pairs), observed_cores=len({min(x["cpu"],x["sibling"])
                         for g in groups.values() for x in g}),
                 rejection_tags=dict(sorted(rejects.items())),
                 raw_sha256=hashlib.sha256(raw).hexdigest())
    if (source / "audit.json").exists():
        require(audit == json.loads((source / "audit.json").read_text()), "archive audit mismatch")
    return groups, audit, raw


def measures(row, edge=False):
    n, _ = geometry((row["shape"], row["target"]))
    out = {}
    for pre in ([""] if row["location"] == "idle" else ["", "peer_"]):
        cycles = row[pre+"cycles"]
        instr = row[pre+"instr"]
        decoder = row[pre+"decoder"]
        dispatch = decoder+row[pre+"oc"]
        out[pre+"xor_per_cycle"] = n*row[pre+"done"]/cycles
        out[pre+"retired_per_cycle"] = instr/cycles
        out[pre+"dispatch_per_cycle"] = dispatch/cycles
        out[pre+"decoder_share"] = decoder/dispatch
        out[pre+"dispatch_per_instr"] = dispatch/instr
        if row["cmask"]:
            out[pre+("rise_k" if edge else "ge_k")] = row[pre+"extra"]/cycles
        else:
            out[pre+"ic_miss_per_million"] = row[pre+"extra"]*1e6/instr
    if row["location"] == "smt":
        out["sum_xor_per_cycle"] = out["xor_per_cycle"]+out["peer_xor_per_cycle"]
    if row["location"] != "idle":
        out["duration_ratio"] = row["peer_roi_ns"]/row["roi_ns"]
    return out


def summary(rows, edge=False):
    values = [measures(r, edge) for r in rows]
    result = {"samples": len(rows)}
    for key in values[0]:
        a = [v[key] for v in values]
        result[key] = median(a)
        if key in ("xor_per_cycle","decoder_share","ge_k","rise_k"):
            q1,_,q3 = quantiles(a, method="inclusive")
            for suffix,x in (("min",min(a)),("q1",q1),("q3",q3),("max",max(a))):
                result[key+"_"+suffix] = x
        if key == "xor_per_cycle":
            for field in ("swap","layout"):
                for level in (0,1):
                    result[field+str(level)] = median(x for x,r in zip(a,rows) if r[field] == level)
    return result


def widths(summaries):
    for shape,target,peer,loc,mask in sorted(summaries):
        if shape != "main" or loc == "other" or mask:
            continue
        for pre in ([""] if loc == "idle" else ["","peer_"]):
            base = (shape,target,peer,loc)
            tails = [summaries[base+(i,)][pre+"ge_k"] for i in range(1,8)]
            measured = summaries[base+(0,)][pre+"dispatch_per_cycle"]
            yield dict(target=target, peer=peer, location=loc, side=pre[:-1] or "target",
                       **{f"ge{i}":x for i,x in enumerate(tails,start=1)},
                       sum_ge=sum(tails), dispatch_per_cycle=measured,
                       delta=sum(tails)-measured)


def save(path, records):
    fields = list(dict.fromkeys(k for row in records for k in row))
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in records:
            writer.writerow({k: f"{v:.10g}" if isinstance(v,float) else v for k,v in row.items()})


def export(source, dest, groups, audit, raw, edge=False):
    dest.mkdir(parents=True, exist_ok=False)
    (dest/"raw.csv.gz").write_bytes(gzip.compress(raw, mtime=0))
    shutil.copyfile(source/"host.json", dest/"host.json")
    (dest/"audit.json").write_text(json.dumps(audit, indent=2)+"\n")
    summaries = {k:summary(g, edge) for k,g in sorted(groups.items())}
    save(dest/"summary.csv", [{**dict(zip(PROFILE,cfg)), **row} for cfg,row in summaries.items()])
    if not edge:
        save(dest/"widths.csv", list(widths(summaries)))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--export", type=Path)
    p.add_argument("--check-sources", action="store_true")
    p.add_argument("--edge", action="store_true", help="Read the independent edge-triggered run.")
    args = p.parse_args()
    groups,audit,raw = dataset(args.source, args.check_sources, args.edge)
    if args.export:
        export(args.source, args.export, groups, audit, raw, args.edge)
    print(json.dumps(audit, indent=2))
