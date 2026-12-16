"""Recheck the full archive, including rejected rows, and summarize each pair of PMU groups."""
import argparse
import csv
import gzip
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median, quantiles

from collect import (ROOT, SOURCES, EVENTS, PROFILE, PLACES, digest, grid, location,
                     other_name, reasons)
from kernels import CC, TARGETS, kernels, work


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def parse(row):
    return {k:v if k in (*PROFILE,"utc","reject") else int(v) if v else None for k,v in row.items()}


def validate(row, opts, cores):
    require(row["swap"] in (0,1) and row["layout"] == row["rep"]%2, "swap or layout")
    step = 1-2*row["swap"]
    main = (row["cpu"],row["sibling"])[::step]
    require(main in cores, "invalid siblings")
    if location(row["peer"]) == "other":
        other = (row["other"],row["other_sib"])[::step]
        require(main != other and cores.get(other) == cores[main], "other physical core or LLC")
    else:
        require(row["other"] is None and row["other_sib"] is None, "unexpected placement")
    require(row["quiet_ns"] >= opts["quiet_ms"]*1e6, "short quiet check")
    for name in PLACES:
        for suffix in ("_pre","_pre_ticks","_busy","_ticks"):
            require((row[name] is None) == (row[name+suffix] is None), "placement details")
    for group,events in EVENTS.items():
        for field in events:
            for prefix in ("","peer_"):
                v = row[prefix+field]
                if row["group"] == group:
                    require(v is not None and v >= 0, "missing event")
                else:
                    require(v is None, "wrong event group")
    want = "|".join(reasons(row,opts))
    require(want == row["reject"] or (not want and row["reject"] == "unpaired"), "reject tags")


def check_pairs(pairs, opts):
    require(set(pairs) == {(cfg,i) for cfg in grid(opts["scope"]) for i in range(opts["reps"])},
            "missing config or rep")
    for k,rows in pairs.items():
        require(len(rows) == 2, ("reversal",k))
        a,b = rows
        require(a["swap"] != b["swap"] and a["attempt"] == b["attempt"] and
                a["cpu"] == b["sibling"] and a["sibling"] == b["cpu"] and
                a["other"] == b["other_sib"] and a["other_sib"] == b["other"], ("pair mismatch",k))


def dataset(path,check=False):
    meta = json.loads((path/"host.json").read_text())
    opts = meta["options"]
    require(meta["events"] == EVENTS,"PMU mapping changed")
    pcs = meta["pcs"]
    require(set(pcs) == {s for s,*_ in kernels()} and len(set(pcs.values()))==len(pcs),"entry PCs")
    require(all(int(pcs[s],16)%4096 == offset for s,_,_,_,offset in kernels()),"page offsets")
    if check:
        require(meta["sources"] == {name:digest(ROOT/name) for name in SOURCES}, "source mismatch")
    cores = {tuple(map(int,k.split(","))):v for k,v in meta["topology"].items()}
    require(all(a<b and {a,b}.isdisjoint([*opts["exclude"],opts["control"]])
                for a,b in cores),"topology exclusions")
    raw = ((path/"raw.csv").read_bytes() if (path/"raw.csv").exists()
           else gzip.decompress((path/"raw.csv.gz").read_bytes()))
    groups,pairs = defaultdict(list),defaultdict(list)
    tags = Counter()
    launches = 0
    for row in map(parse,csv.DictReader(raw.decode().splitlines())):
        launches += 1
        try:
            validate(row,opts,cores)
        except ValueError as e:
            raise ValueError(f"line {launches+1}: {e}") from e
        cfg = tuple(row[k] for k in PROFILE)
        if row["reject"]:
            tags.update(row["reject"].split("|"))
        else:
            groups[cfg].append(row)
            pairs[cfg,row["rep"]].append(row)
    check_pairs(pairs,opts)
    audit = dict(launched=launches,accepted=2*len(pairs),rejected=launches-2*len(pairs),
                 configs=len(groups),pairs=len(pairs),rejection_tags=dict(sorted(tags.items())),
                 observed_cores=sorted({min(r["cpu"],r["sibling"]) for g in groups.values() for r in g}),
                 raw_sha256=hashlib.sha256(raw).hexdigest())
    if (path/"audit.json").exists():
        require(json.loads((path/"audit.json").read_text()) == audit,"audit differs")
    return groups,audit,raw


def metrics(row):
    values = {}
    for pre in (("",) if row["peer"] == "idle" else ("","peer_")):
        def get(k):
            return row[pre+k]
        name = other_name(row["target"],row["peer"]) if pre else row["target"]
        n,b = work(name)
        c = get("cycles")
        body = n * get("done") / c
        if row["group"] == "rate":
            d = dict(body=body,ipc=get("instr")/c,taken=get("taken")/c,
                     body_taken=b*get("done")/c,dispatch=get("dispatch")/c,
                     ge1=get("ge1")/c,width=get("dispatch")/get("ge1"),
                     ghz=c/get("roi_ns"))
        elif "fe" in row:
            d = dict(src_body=body,fe=get("fe")/c,be=get("be")/c,smt=get("smt")/c)
        else:
            d = dict(src_body=body,decoder=get("decoder")/c,oc=get("oc")/c,
                     oc_fraction=get("oc")/(get("decoder")+get("oc")),
                     miss_per_million_instr=get("miss")*1e6/get("instr"))
        values.update({pre+k:v for k,v in d.items()})
    return values


def summarize(rows):
    m = [metrics(row) for row in rows]
    result = {k:median(x[k] for x in m) for k in m[0]}
    if "body" in result:
        for k in ("body","ge1","width"):
            values = [x[k] for x in m]
            q1,_,q3 = quantiles(values,method="inclusive")
            result.update({k+"_min":min(values),k+"_q1":q1,k+"_q3":q3,k+"_max":max(values)})
        for i in (0,1):
            result[f"body_swap{i}"] = median(x["body"] for x,r in zip(m,rows) if r["swap"]==i)
    return result


def results(groups):
    data = {}
    for target,peer,layout in sorted({(t,p,l) for t,p,_ in groups for l in (0,1)}):
        row = dict(target=target,peer=peer,layout=layout,body_instructions=work(target)[0],
                   body_jumps=work(target)[1],mask=CC.get(target))
        if target in TARGETS:
            row.update(TARGETS[target]._asdict())
        for g in EVENTS:
            rows = [r for r in groups[target,peer,g] if r["layout"] == layout]
            row[g+"_samples"] = len(rows)
            row.update(summarize(rows))
        row["match"] = row["src_body"]/row["body"]
        if "fe" in row:
            for pre in (("",) if peer == "idle" else ("","peer_")):
                row[pre+"slots"] = sum(row[pre+k] for k in ("dispatch","fe","be","smt"))
        data[target,peer,layout] = row
    for (target,peer,layout),row in data.items():
        solo = data[target,"idle",layout]
        row["retention"] = row["body"]/solo["body"]
        row["src_retention"] = row["src_body"]/solo["src_body"]
    return data


def csv_bytes(data):
    out = io.StringIO()
    cols = list(dict.fromkeys(k for row in data.values() for k in row))
    writer = csv.DictWriter(out,fieldnames=cols,lineterminator="\n")
    writer.writeheader()
    for row in data.values():
        writer.writerow({k:f"{v:.10g}" if isinstance(v,float) else v for k,v in row.items()})
    return out.getvalue().encode()


def sensitivity(groups):
    """How much do aggregate rates change with PMU group, layout, swap or frequency?"""
    table = results(groups)
    freq = defaultdict(dict)
    for (target,peer,group),rows in groups.items():
        for layout,high in ((0,True),(0,False),(1,True),(1,False)):
            selected = [r for r in rows if r["layout"] == layout and
                        (r["cycles"]/r["roi_ns"] >= 2.7) == high]
            if selected:
                n,_ = work(target)
                freq[target,peer,group,layout][high] = median(n*r["done"]/r["cycles"] for r in selected)
    changes = [abs(v[True]/v[False]-1) for v in freq.values() if len(v)==2]
    return dict(max_group_delta_pct=100*max(abs(row["match"]-1) for row in table.values()),
                split_both_freq_groups=len(changes),
                max_freq_delta_pct=100*max(changes,default=0) if changes else None,
                max_swap_delta_pct=100*max(abs(row["body_swap0"]/row["body_swap1"]-1)
                                           for row in table.values()),
                max_layout_delta_pct=100*max(abs(row["body"]/table[t,p,1]["body"]-1)
                                             for (t,p,l),row in table.items() if l==0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("--export",type=Path)
    parser.add_argument("--check-sources",action="store_true")
    args = parser.parse_args()
    groups,audit,raw = dataset(args.source,args.check_sources)
    summary = csv_bytes(results(groups))
    if (args.source/"summary.csv").exists():
        require((args.source/"summary.csv").read_bytes() == summary,"summary differs")
    if args.export:
        dest = args.export
        dest.mkdir(parents=True,exist_ok=False)
        (dest/"host.json").write_bytes((args.source/"host.json").read_bytes())
        (dest/"audit.json").write_text(json.dumps(audit,indent=2)+"\n")
        (dest/"raw.csv.gz").write_bytes(gzip.compress(raw,mtime=0))
        (dest/"summary.csv").write_bytes(summary)
    print(json.dumps({**audit,"sensitivity":sensitivity(groups)},indent=2))


if __name__ == "__main__":
    main()
