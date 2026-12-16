"""Rebuild the T0/T1 dose curves and paired order checks from the archived processes."""
import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import statistics as st

from analyze import read_archive, save, THRESHOLD, values
from dose import ORDER, check_text, schedule


def check_labels(r):
    code = r["group"]
    sample = r["sample"]
    if (len(code) != 18 or sample["applied"] != code or sample["pmu"] != "reg" or
            r["order"] not in ("SAS","ASA")):
        raise ValueError("wrong program or PMU")
    return tuple((code[i:i+3],code[i+3:i+6]) for i in (0,6,12))


def summary(obs):
    ns = [v["ns"] for v in obs]
    return dict(count=len(obs), high=sum(t>=THRESHOLD for t in ns), ns=st.median(ns),
                ns_min=min(ns), ns_max=max(ns), fp=st.median(v["fp"] for v in obs),
                int_stall=st.median(v["int"] for v in obs), dram=st.median(v["dram"] for v in obs))


def edges(curves):
    grouped = defaultdict(list)
    for r in curves:
        grouped[r["kind"],r["mode"],r["t0"],r["t1"]].append(r)
    for (kind,mode,t0,t1), group in sorted(grouped.items()):
        def cut(level):
            lo = min((r["n"] for r in group if r["ns"]>=level),default=None)
            hi = max((r["n"] for r in group if r["ns"]<level),default=None)
            return lo if hi is not None and hi+1==lo else ""
        votes = [r["high"]*2-r["count"] for r in group]
        upper = min((r["n"] for r,v in zip(group,votes) if v>0),default=None)
        lower = max((r["n"] for r,v in zip(group,votes) if v<0),default=None)
        majority = upper if 0 not in votes and lower is not None and lower+1==upper else ""
        lo = min((r["n"] for r in group if r["high"]),default=None)
        hi = max((r["n"] for r in group if r["count"]>r["high"]),default=None)
        yield dict(kind=kind,mode=mode,t0=t0,t1=t1,
                   clean_cut=lo if hi is not None and hi+1==lo else "",
                   majority_cut=majority, tied_points=votes.count(0),
                   median_cut=cut(THRESHOLD), median_cut170=cut(170), median_cut200=cut(200),
                   first_any_high=lo,last_any_low=hi,
                   n_points=len(group), mixed_points=sum(0<r["high"]<r["count"] for r in group),
                   samples=sum(r["count"] for r in group))


def summarize(rows):
    phases, curves, contrasts = (defaultdict(list) for _ in range(3))
    for r in rows:
        ops = check_labels(r)
        kind,n,order = r["kind"],r["n"],r["order"]
        direction = int(r["cpu"]>r["peer_cpu"])
        trace = [values(p) for p in r["sample"]["phases"]]
        contrasts[kind,order,n,r["group"]].append([v["ns"] for v in trace])
        for i,(mode,(a,b),v) in enumerate(zip(order,ops,trace)):
            phases[kind,order,n,i,mode,direction,a,b].append(v)
            # The middle phase is a control. Pool only the outside phases.
            if i!=1:
                curves[kind,mode,a,b,n].append(v)
    fine = []
    for (kind,order,n,i,mode,d,a,b),obs in sorted(phases.items()):
        fine.append(dict(kind=kind,order=order,n=n,phase=i,mode=mode,direction=d,
                         t0=a,t1=b,**summary(obs)))
    merged = [dict(kind=k,mode=m,t0=a,t1=b,n=n,**summary(obs))
              for (k,m,a,b,n),obs in sorted(curves.items())]
    triples = []
    for (k,order,n,code),obs in sorted(contrasts.items()):
        flags = [tuple(t>=THRESHOLD for t in ts) for ts in obs]
        triples.append(dict(kind=k,order=order,n=n,program=code,count=len(obs),
                            **{f"ns{i}":st.median(ts[i] for ts in obs) for i in range(3)},
                            **{f"high{i}":sum(f[i] for f in flags) for i in range(3)},
                            high_to_low=sum(f[0] and not f[2] for f in flags),
                            low_to_high=sum(not f[0] and f[2] for f in flags),
                            last_minus_first_ns=st.median(z-x for x,y,z in obs)))
    return dict(phases=fine,curves=merged,edges=list(edges(merged)),triples=triples)


def by_treatment(rows):
    # First and last phases are the same sibling state in one process.
    # Keep both orders and CPU directions. Never pair across processes.
    grouped = defaultdict(list)
    for row in rows:
        (a,b),_,(c,d) = check_labels(row)
        if a==c and b==d:
            category = "same"
        else:
            if (a!=c) == (b!=d):
                raise ValueError("both threads changed within a dose contrast")
            start,end = (a,c) if a!=c else (b,d)
            category = ("T0" if a!=c else "T1") + "_" + start[0] + end[0]
            if {start[0],end[0]}=={"W","Z"} and start[1:]!=end[1:]:
                raise ValueError("register count changed in a W/Z contrast")
        t0,_,t2 = [values(p)["ns"] for p in row["sample"]["phases"]]
        grouped[row["kind"],row["order"][0],category].append((t0,t2))
    for (kind,mode,category), obs in sorted(grouped.items()):
        yield dict(kind=kind,mode=mode,contrast=category,processes=len(obs),
                   high_to_low=sum(a>=THRESHOLD>b for a,b in obs),
                   low_to_high=sum(a<THRESHOLD<=b for a,b in obs),
                   same_class=sum((a>=THRESHOLD)==(b>=THRESHOLD) for a,b in obs),
                   delta_ns=st.median(b-a for a,b in obs),
                   abs_delta_ns=st.median(abs(b-a) for a,b in obs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("--check",action="store_true")
    args = parser.parse_args()
    host = json.loads((args.out/"host.json").read_text())
    if host["write_order"] != {k:list(v) for k,v in ORDER.items()} or host["pmu"]!="reg":
        raise ValueError("mismatched initializer list or counters")
    info, valid = read_archive(args.out,schedule)
    with gzip.open(args.out/"objdump.txt.gz","rt") as f:
        info["verified_loops"] = check_text(f.read())
    info["programs"] = len(Counter((r["order"],r["kind"],r["group"]) for r in valid))
    tables = summarize(valid)
    tables["contrasts"] = list(by_treatment(valid))
    save(args.out,args.check,info,tables)


if __name__=="__main__":
    main()
