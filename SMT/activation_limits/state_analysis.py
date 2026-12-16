"""Replay the controlled register histories without pooling first and last sleep."""
from collections import Counter, defaultdict
import argparse
import gzip
from pathlib import Path
import statistics as st
from analyze import THRESHOLD, read_archive, save, values
from state import check_text, schedule


def summarize(rows):
    grouped = defaultdict(list)
    by_phase = defaultdict(list)
    for r in rows:
        code = r["group"]
        if r["sample"]["applied"] != code or r["sample"]["pmu"] != "reg" or r["order"]!="SAS":
            raise ValueError("invalid sleep preconditioning")
        trace = [values(p) for p in r["sample"]["phases"]]
        grouped[r["kind"],r["n"],code].append(trace)
        direction = int(r["cpu"]>r["peer_cpu"])
        for j, obs in enumerate(trace):
            by_phase[r["kind"],r["n"],code,j,direction].append(obs)
    detail = []
    for (kind,n,code,j,d),obs in sorted(by_phase.items()):
        times = [o["ns"] for o in obs]
        detail.append(dict(kind=kind,n=n,treatments=code,phase=j,direction=d,
                           state=code[j//2] if j!=1 else "A", count=len(times),
                           high=sum(t>=THRESHOLD for t in times), ns=st.median(times),
                           ns_min=min(times), ns_max=max(times),
                           dram=st.median(x["dram"] for x in obs),
                           fp=st.median(x["fp"] for x in obs)))
    steps = []
    for (kind,n,code),obs in sorted(grouped.items()):
        level = [tuple(v["ns"]>=THRESHOLD for v in line) for line in obs]
        steps.append(dict(kind=kind,n=n,treatments=code,triples=len(obs),
                          **{f"ns{i}":st.median(v[i]["ns"] for v in obs) for i in range(3)},
                          **{f"high{i}":sum(f[i] for f in level) for i in range(3)},
                          high_to_low=sum(f[0] and not f[2] for f in level),
                          low_to_high=sum(not f[0] and f[2] for f in level),
                          s2_minus_s0=st.median(v[2]["ns"]-v[0]["ns"] for v in obs),
                          **{f"fp{i}":st.median(v[i]["fp"] for v in obs) for i in range(3)}))
    edges = []
    for (kind,code) in sorted({(r["kind"],r["treatments"]) for r in steps}):
        obs = [r for r in steps if r["kind"]==kind and r["treatments"]==code]
        for j in (0,1,2):
            any_high = [r["n"] for r in obs if r[f"high{j}"]]
            any_low = [r["n"] for r in obs if r[f"high{j}"]<r["triples"]]
            lo, hi = min(any_high,default=None),max(any_low,default=None)
            edges.append(dict(kind=kind,treatments=code,phase=j,
                              state=code[j//2] if j!=1 else "A",
                              first_any_high=lo,last_any_low=hi,
                              clean_cut=lo if hi is not None and hi+1==lo else ""))
    return dict(triples=steps,phases=detail,edges=edges)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--check",action="store_true")
    args = p.parse_args()
    info,valid = read_archive(args.out,schedule)
    with gzip.open(args.out/"objdump.txt.gz","rt") as src:
        info["verified_loops"] = check_text(src.read())
    info["treatments"] = Counter(r["group"] for r in valid)
    save(args.out,args.check,info,summarize(valid))


if __name__=="__main__":
    main()
