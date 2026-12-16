"""Cross-check placements and raw counters, then join rate and source medians."""
from collections import Counter, defaultdict
import argparse
import csv
import gzip
import hashlib
import json
from pathlib import Path
from statistics import median, quantiles

from collect import EVENTS, PROFILE, ROOT, SLOTS, SOURCES, digest, grid, reasons


def require(ok, message):
    if not ok:
        raise ValueError(message)


def parsed(row):
    strings = {"op","pattern","location","group","utc","reject"}
    return {k: v if k in strings else int(v) if v else None for k,v in row.items()}


def validate(row, opts, cores):
    require(row["swap"] in (0,1) and row["layout"] == row["rep"] % 2, "swap/layout")
    step = 1 - 2*row["swap"]
    pair = (row["cpu"], row["sibling"])[::step]
    require(pair in cores, "invalid siblings")
    if row["location"] == "other":
        other = (row["other"], row["other_sib"])[::step]
        require(other != pair and cores.get(other) == cores[pair], "other core")
    else:
        require(row["other"] is None and row["other_sib"] is None, "unexpected other core")
    require(row["quiet_ns"] >= opts["quiet_ms"]*1e6, "short quiet check")
    expected = "|".join(reasons(row, opts))
    require(row["reject"] == expected or (row["reject"] == "unpaired" and not expected),
            "reject tag")
    for group, names in EVENTS.items():
        for key in names:
            for pre in ("", "peer_"):
                value = row[pre+key]
                if group == row["group"]:
                    require(value is not None and value >= 0, "invalid event")
                else:
                    require(value is None, "wrong group")


def dataset(source, check=False):
    meta = json.loads((source/"host.json").read_text())
    opts = meta["options"]
    if check:
        require(set(meta["sources"]) == set(SOURCES), "missing source")
        for path in SOURCES:
            require(digest(ROOT/path) == meta["sources"][path], "source mismatch "+path)
    cores = {tuple(map(int,k.split(","))): v for k,v in meta["topology"].items()}
    require(all(set(pair).isdisjoint(opts["exclude"]) for pair in cores), "exclusion")
    raw = ((source/"raw.csv").read_bytes() if (source/"raw.csv").exists()
           else gzip.decompress((source/"raw.csv.gz").read_bytes()))
    groups = defaultdict(list)
    pairs = defaultdict(list)
    rejected = Counter()
    launches = 0
    for r in map(parsed, csv.DictReader(raw.decode().splitlines())):
        launches += 1
        try:
            validate(r, opts, cores)
        except ValueError as error:
            raise ValueError(f"line {launches+1}: {error}") from error
        if r["reject"]:
            rejected.update(r["reject"].split("|"))
        else:
            cfg = tuple(r[k] for k in PROFILE)
            groups[cfg].append(r)
            pairs[cfg,r["rep"]].append(r)
    require(set(pairs) == {(cfg,i) for cfg in grid() for i in range(opts["reps"])}, "grid incomplete")
    for k, rows in pairs.items():
        require(len(rows) == 2, f"missing reversal {k}")
        a,b = rows
        require(a["swap"] != b["swap"] and a["attempt"] == b["attempt"] and
                a["cpu"] == b["sibling"] and a["other"] == b["other_sib"], "reversal mismatch")
    audit = dict(launched=launches, accepted=2*len(pairs), rejected=launches-2*len(pairs),
                 configs=len(groups), pairs=len(pairs), rejection_tags=dict(sorted(rejected.items())),
                 observed_cores=len({min(r["cpu"],r["sibling"]) for g in groups.values() for r in g}),
                 raw_sha256=hashlib.sha256(raw).hexdigest())
    if (source/"audit.json").exists():
        require(json.loads((source/"audit.json").read_text()) == audit, "audit differs")
    return groups, audit, raw


def rates(row):
    values = {}
    for prefix in (("",) if row["location"] == "idle" else ("","peer_")):
        def get(name):
            return row[prefix+name]
        c = get("cycles")
        slots = get("done")*SLOTS/c
        if row["group"] == "rate":
            n = (row["n"] if prefix else 0)
            data = dict(body=slots, special=get("done")*n/c, xor=get("done")*(SLOTS-n)/c,
                        retired=get("instr")/c, dispatch=get("dispatch")/c, ge1=get("ge1")/c,
                        rise1=get("rise1")/c, width=get("dispatch")/get("ge1"),
                        active_run=get("ge1")/max(1,get("rise1")))
        else:
            data = dict(src_body=slots, decoder=get("decoder")/c, oc=get("oc")/c,
                        oc_fraction=get("oc")/(get("decoder")+get("oc")), ge6=get("ge6")/c)
        values.update({prefix+k:v for k,v in data.items()})
    if row["group"] == "rate" and row["location"] == "smt":
        values["ge1_sum"] = values["ge1"] + values["peer_ge1"]
        values["dispatch_sum"] = values["dispatch"] + values["peer_dispatch"]
    return values


def summarize(rows):
    values = [rates(r) for r in rows]
    result = {}
    for key in values[0]:
        xs = [v[key] for v in values]
        result[key] = median(xs)
        if key in ("dispatch","ge1","rise1","peer_ge1","peer_dispatch","peer_rise1"):
            q1, _, q3 = quantiles(xs, method="inclusive")
            for name,x in [("min",min(xs)),("q1",q1),("q3",q3),("max",max(xs))]:
                result[key+"_"+name] = x
        if key in ("dispatch","ge1"):
            for kind in ("layout","swap"):
                for i in (0,1):
                    result[f"{key}_{kind}{i}"] = median(x for x,r in zip(xs,rows) if r[kind]==i)
    return result


def table(groups):
    for cfg in sorted({k[:-1] for k in groups}):
        out = dict(zip(PROFILE[:-1], cfg))
        for group in EVENTS:
            rows = groups[cfg+(group,)]
            out[group+"_samples"] = len(rows)
            out.update(summarize(rows))
        yield out


def sensitivity(groups, raw):
    """Relax only the frequency and reversal cuts, retaining all other checks."""
    relaxed = defaultdict(list)
    for row in map(parsed, csv.DictReader(raw.decode().splitlines())):
        if row["group"] != "rate":
            continue
        if set(row["reject"].split("|")) <= {"", "unpaired", "frequency", "peer_frequency"}:
            relaxed[tuple(row[k] for k in PROFILE)].append(rates(row)["dispatch"])
    original = {k: median(rates(row)["dispatch"] for row in rows)
                for k, rows in groups.items() if k[-1] == "rate"}
    require(relaxed.keys() == original.keys(), "sensitivity coverage")
    return dict(relaxed_rate_rows=sum(map(len, relaxed.values())),
                max_relative_change_pct=100 * max(abs(median(relaxed[k])/v - 1)
                                                  for k, v in original.items()))


def export(source, dest, groups, audit, raw):
    dest.mkdir(parents=True, exist_ok=False)
    (dest/"raw.csv.gz").write_bytes(gzip.compress(raw, mtime=0))
    (dest/"host.json").write_bytes((source/"host.json").read_bytes())
    (dest/"audit.json").write_text(json.dumps(audit,indent=2)+"\n")
    records = list(table(groups))
    fields = list(dict.fromkeys(k for row in records for k in row))
    with (dest/"summary.csv").open("w",newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in records:
            writer.writerow({k:f"{v:.10g}" if isinstance(v,float) else v for k,v in row.items()})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--check-sources",action="store_true")
    p.add_argument("--sensitivity", action="store_true")
    p.add_argument("--export",type=Path)
    args=p.parse_args()
    g,a,raw=dataset(args.source,args.check_sources)
    if args.export:
        export(args.source,args.export,g,a,raw)
    if args.sensitivity:
        a = {**a, "sensitivity": sensitivity(g, raw)}
    print(json.dumps(a,indent=2))


if __name__ == "__main__":
    main()
