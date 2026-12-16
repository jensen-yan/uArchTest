"""Replay per-phase quality checks and retain integer high/low counts by direction."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import statistics as st
from plan import PAIRS, MID, schedule
from quality import reject
from verify import verify_text

THRESHOLD = 185
ROOT = Path(__file__).resolve().parent


def values(ph):
    t = ph["target"]
    elapsed = t["end_ns"] - t["start_ns"]
    vals = dict(ns=elapsed/PAIRS, ghz=t["cycles"]/elapsed, dram=t["dram"]/PAIRS)
    for k in ("ld", "st", "int", "fp"):
        if k in t:
            vals[k] = t[k]/t["cycles"]
    return vals


def audit(host, rows, make_plan=schedule):
    pool = {tuple(pair): llc for pair,llc in host["pool"]}
    if not pool or host["socket"] != 1 or any(host["controller"] in p for p in pool):
        raise ValueError("invalid pool")
    attempts = defaultdict(list)
    accepted = []
    plan = {(*c, rep) for rep in range(host["reps"]) for c in make_plan(host["smoke"])}
    for row in rows:
        pair = tuple(sorted((row["cpu"],row["peer_cpu"])))
        case = (row["order"], row["n"], row["group"], row["kind"], row["rep"])
        if not (case in plan and pair in pool and row["llc"] == pool[pair] and
                row["pre_elapsed_ns"] >= host["pre_ms"] * 1000000 and
                all(0 <= row["pre_ns"][str(c)] < .015*row["pre_elapsed_ns"] and
                    not row["pre_ticks"][str(c)] for c in pair)):
            raise ValueError("wrong plan, placement or pre-screening")
        attempts[case,row["attempt"]].append(row)
        reasons = reject(row)
        if reasons != row["reject"] and (reasons or row["reject"] != ["unpaired"]):
            raise ValueError("mismatched rejection")
        if not row["reject"]:
            accepted.append(row)
    complete = Counter()
    for (case,_), pair in attempts.items():
        a = pair[0]
        if len(pair) == 1:
            if not a["reject"]:
                raise ValueError("unpaired direction")
            continue
        if len(pair) != 2:
            raise ValueError("repeated direction")
        b = pair[1]
        if ((a["cpu"], a["peer_cpu"], a["seed"]) != (b["peer_cpu"], b["cpu"], b["seed"])
                or a["reject"] != (["unpaired"] if b["reject"] else [])
                or b["reject"] == ["unpaired"]):
            raise ValueError("unmatched placement, seed or rejection")
        if not a["reject"]:
            complete[case] += 1
    if complete != Counter(plan):
        raise ValueError("missing or repeated cases")
    phases = [ph for r in accepted for ph in r["sample"]["phases"]]
    metrics = {
        "ghz": [values(ph)["ghz"] for ph in phases],
        "settled_to_target_ms": [(ph["target"]["start_ns"]-ph["settled_ns"])/1e6 for ph in phases],
        "insns_excess": [t["insns"] - PAIRS*t["body_insns"] for p in phases for t in [p["target"]]],
        "ns_per_pair": [values(ph)["ns"] for ph in phases],
        "dram_fills_per_pair": [values(ph)["dram"] for ph in phases],
        "active_peer_cpu_over_observation": [
            (p["after"]["cpu_ns"]-p["before"]["cpu_ns"])/
            (p["after"]["time_ns"]-p["before"]["time_ns"]) for p in phases if p["mode"]=="A"],
        "sleep_peer_busy_ns": [p["peer_busy_ns"] for p in phases if p["mode"]=="S"],
    }
    info = dict(attempts=len(rows), accepted=len(accepted), reversed_pairs=sum(complete.values()),
                rejected=len(rows)-len(accepted), phases=len(phases), threshold_ns=THRESHOLD,
                peer_states=Counter(p["mode"] for p in phases),
                physical_cores=Counter(min(r["cpu"],r["peer_cpu"]) for r in accepted),
                reasons=Counter(k for r in rows for k in r["reject"]),
                threshold_sensitive_170_to_200=sum(170<=v<200 for v in metrics["ns_per_pair"]),
                min_median_max={k:[min(v),st.median(v),max(v)] for k,v in metrics.items()})
    return info, accepted


def summarize(rows):
    phases, triples, paired, curves = (defaultdict(list) for _ in range(4))
    for row in rows:
        kind, n, order = row["kind"], row["n"], row["order"]
        direction = int(row["cpu"] > row["peer_cpu"])
        samples = [values(ph) for ph in row["sample"]["phases"]]
        for i, v in enumerate(samples):
            phases[kind,n,order,i,direction].append(v)
            curves[kind,n,order[i]].append(v)
            paired[kind,n,order[i],row["rep"],order,i].append(v["ns"]>=THRESHOLD)
        triples[kind,n,order].append([v["ns"] for v in samples])
    def aggregate(observations):
        times = [o["ns"] for o in observations]
        return dict(count=len(times), high=sum(t >= THRESHOLD for t in times),
                    ns_min=min(times), ns_max=max(times),
                    **{k:st.median(o[k] for o in observations) for k in observations[0]})
    curve, detail, steps = [], [], []
    discord = Counter()
    for (kind,n,mode,*_), flags in paired.items():
        if len(flags) != 2:
            raise ValueError("lost reverse observation")
        discord[kind,n,mode] += flags[0] != flags[1]
    for key, obs in sorted(curves.items()):
        kind,n,mode = key
        curve.append(dict(kind=kind,n=n,mode=mode,**aggregate(obs),reversed_different=discord[key]))
    for (kind,n,order,i,direction), obs in sorted(phases.items()):
        detail.append(dict(kind=kind,n=n,order=order,phase=i,mode=order[i],
                           direction=direction,**aggregate(obs)))
    for (kind,n,order), obs in sorted(triples.items()):
        sign = 1 if order=="ASA" else -1
        gaps = [(sign*(x-y),sign*(z-y)) for x,y,z in obs]
        flags = [tuple(v>=THRESHOLD for v in trace) for trace in obs]
        steps.append(dict(kind=kind,n=n,order=order,triples=len(obs),
                          **{f"ns{i}":st.median(v[i] for v in obs) for i in range(3)},
                          **{f"high{i}":sum(f[i] for f in flags) for i in range(3)},
                          repeated_changed=sum(f[0]!=f[2] for f in flags),
                          both_switched=sum(f==tuple(mode=="A" for mode in order) for f in flags),
                          gap_ns=st.median(st.mean(g) for g in gaps), min_step_ns=min(map(min,gaps))))
    return curve, detail, steps


def boundaries(curve, detail):
    # Give a single N only if every point separates the regimes. A mixed
    # region or non-monotonicity remains visible even when medians agree.
    def bands(tab, keys):
        grouped = defaultdict(list)
        for row in tab:
            grouped[tuple(row[k] for k in keys)].append(row)
        for key, obs in sorted(grouped.items()):
            any_high = [r["n"] for r in obs if r["high"]]
            any_low = [r["n"] for r in obs if r["high"]<r["count"]]
            lo = min(any_high,default=None)
            hi = max(any_low,default=None)
            def median_cut(threshold):
                first = min((r["n"] for r in obs if r["ns"]>=threshold),default=None)
                last = max((r["n"] for r in obs if r["ns"]<threshold),default=None)
                return first if last is not None and first==last+1 else ""
            yield dict(zip(keys,key), first_any_high=lo, last_any_low=hi,
                       clean_cut=lo if hi is not None and hi+1==lo else "",
                       mixed_points=sum(0<r["high"]<r["count"] for r in obs),
                       median_cut=median_cut(THRESHOLD),
                       median_cut170=median_cut(170), median_cut200=median_cut(200))
    return list(bands(curve,["kind","mode"])) + list(bands(
        detail,["kind","mode","order","phase","direction"]))


def encode(table):
    s = io.StringIO()
    keys = list(dict.fromkeys(k for row in table for k in row))
    w = csv.DictWriter(s,fieldnames=keys,lineterminator="\n")
    w.writeheader()
    for row in table:
        w.writerow({k:(f"{v:.7f}" if isinstance(v,float) else v) for k,v in row.items()})
    return s.getvalue()


def read_archive(out, make_plan=schedule):
    host = json.loads((out/"host.json").read_text())
    with gzip.open(out/"samples.jsonl.gz","rt") as src:
        rows = [json.loads(line) for line in src]
    info, valid = audit(host,rows,make_plan)
    info["sha256"] = {k:hashlib.sha256((out/k).read_bytes()).hexdigest()
                      for k in ("samples.jsonl.gz","objdump.txt.gz","host.json")}
    changed = []
    for k,v in host["source_sha256"].items():
        source = (ROOT/k).read_bytes()
        if hashlib.sha256(source).hexdigest()==v:
            continue
        # One reporting-only correction after acquisition. Check both the
        # archived source and the exact allowed edit to the live copy.
        if k=="period.py" and (out/"period.py.source").exists():
            old = (out/"period.py.source").read_bytes()
            if (hashlib.sha256(old).hexdigest()==v and old.count(b",count=cut(5),")==1 and
                    old.replace(b",count=cut(5),",b",count_nop=cut(5),")==source):
                continue
        changed.append(k)
    if changed:
        raise ValueError(f"Archived source hashes differ for {changed}")
    return info, valid


def save(out, check, info, tables):
    if "prediction" in tables and "curves" in tables:
        if sum(r["count"] for r in tables["curves"])!=2*info["accepted"]:
            raise ValueError("wrong number of endpoint samples")
        if sum(r["count"] for r in tables["phases"])!=info["phases"]:
            raise ValueError("wrong number of phase samples")
        if any(not 0<=r["high"]<=r["count"] for r in tables["curves"]):
            raise ValueError("high count out of bounds")
    outputs = {k+".csv":encode(tab) for k,tab in tables.items()}
    outputs["audit.json"] = json.dumps(info,indent=2,sort_keys=True)+"\n"
    for name,data in outputs.items():
        path = out/name
        if check:
            if path.read_text() != data:
                raise ValueError(f"Archive mismatch {name}")
        else:
            path.write_text(data)
    print(outputs["audit.json"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--check",action="store_true",help="replay archived outputs without rewriting")
    args = p.parse_args()
    info, valid = read_archive(args.out)
    with gzip.open(args.out/"objdump.txt.gz","rt") as src:
        info["verified_loops"] = verify_text(src.read())
    curve, detail, steps = summarize(valid)
    edges = boundaries(curve,detail)
    info["midpoint_triples"] = {k:dict(n=n,
        count=sum(r["triples"] for r in steps if r["kind"]==k and r["n"]==n),
        both_switched=sum(r["both_switched"] for r in steps if r["kind"]==k and r["n"]==n))
        for k,n in MID.items()}
    save(args.out,args.check,info,dict(summary=curve,phases=detail,triples=steps,edges=edges))


if __name__ == "__main__":
    main()
