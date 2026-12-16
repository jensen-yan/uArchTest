"""Audit the archive, then compare peer states inside each three-phase process."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import statistics as st
from plan import PAIRS, schedule
from quality import reject


def duration(t):
    return t["end_ns"] - t["start_ns"]


def values(p):
    t = p["target"]
    row = dict(ns=duration(t)/PAIRS, cycles=t["cycles"]/PAIRS, ghz=t["cycles"]/duration(t),
               stall=t["rob"]/t["cycles"])
    for k in ("dram", "ops", "int", "fp"):
        if k in t:
            row[k] = t[k]/(PAIRS if k in ("dram","ops") else t["cycles"])
    return row


def audit(host, rows):
    pool = {tuple(pair): llc for pair,llc in host["pool"]}
    if not pool or host["socket"] != 1 or any(host["controller"] in p for p in pool):
        raise ValueError("invalid pool")
    attempts = defaultdict(list)
    accepted = []
    plan = {(order,n,group,rep) for rep in range(host["reps"])
            for order,n,group in schedule(host["smoke"])}
    for row in rows:
        pair = tuple(sorted((row["cpu"],row["peer_cpu"])))
        case = (row["order"], row["n"], row["group"], row["rep"])
        if not (case in plan and row["llc"] == pool[pair] and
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
    targets = [ph["target"] for ph in phases]
    metrics = {
        "ghz": [values(ph)["ghz"] for ph in phases],
        "settled_to_target_ms": [(ph["target"]["start_ns"]-ph["settled_ns"])/1e6 for ph in phases],
        "insns_excess": [t["insns"] - PAIRS*t["body_insns"] for t in targets],
        "ns_per_pair": [duration(t)/PAIRS for t in targets],
        "dram_fills_per_pair": [t["dram"]/PAIRS for t in targets if "dram" in t],
        "active_peer_cpu_over_observation": [
            (p["after"]["cpu_ns"]-p["before"]["cpu_ns"])/
            (p["after"]["time_ns"]-p["before"]["time_ns"]) for p in phases if p["mode"]=="A"],
        "active_peer_blocks": [p["after"]["blocks"]-p["before"]["blocks"]
                               for p in phases if p["mode"]=="A"],
        "sleep_peer_busy_ns": [p["peer_busy_ns"] for p in phases if p["mode"]=="S"],
    }
    for k in ("int","fp"):
        metrics[k+"_token_stall"] = [t[k]/t["cycles"] for t in targets if k in t]
    info = dict(attempts=len(rows), accepted=len(accepted), reversed_pairs=sum(complete.values()),
                rejected=len(rows)-len(accepted), phases=len(phases),
                peer_states=Counter(p["mode"] for p in phases),
                physical_cores=Counter(min(r["cpu"],r["peer_cpu"]) for r in accepted),
                reasons=Counter(k for r in rows for k in r["reject"]),
                min_median_max={k:[min(v),st.median(v),max(v)] for k,v in metrics.items() if v})
    info["between_boundaries"] = {}
    for name in sorted({r["group"] for r in accepted}):
        relevant = [r for r in accepted if r["group"] == name and 158 <= r["n"] <= 317]
        differences = []
        for r in relevant:
            x, y, z = (values(p)["ns"] for p in r["sample"]["phases"])
            sign = 1 if r["order"] == "ASA" else -1
            differences.append((sign*(x-y), sign*(z-y)))
        if differences:
            info["between_boundaries"][name] = dict(
                triples=len(differences),
                both_changes_as_expected=sum(min(v)>0 for v in differences),
                minimum_single_change_ns=min(map(min,differences)),
                maximum_first_to_last_ns=max(abs(a-b) for a,b in differences))
    return info,accepted


def direction(row):
    return int(row["cpu"] > row["peer_cpu"])


def summary(rows):
    # Every process has weight one in each state, even if a state is visited twice.
    pooled = defaultdict(list)
    traces = defaultdict(list)
    sequences = defaultdict(dict)
    for r in rows:
        info = (r["group"],r["n"])
        phases = [values(p) for p in r["sample"]["phases"]]
        order = r["order"]
        trace = {}
        for j, obs in enumerate(phases):
            trace[f"p{j}_ns"] = obs["ns"]
            sequences[r["group"],order,r["rep"],direction(r),j][r["n"]] = obs["ns"]
        trace["drift_ns"] = abs(trace["p2_ns"] - trace["p0_ns"])
        traces[(*info,order)].append(trace)
        row = {}
        for mode in "AS":
            for k in phases[0]:
                row[f"{mode}_{k}"] = st.mean(obs[k] for j,obs in enumerate(phases)
                                             if order[j] == mode)
        row["gap_ns"] = row["A_ns"] - row["S_ns"]
        row["ratio"] = row["A_ns"]/row["S_ns"]
        row["drift_ns"] = trace["drift_ns"]
        pooled[info].append(row)

    def reduce(obs):
        return {k:st.median(d[k] for d in obs) for k in obs[0]}

    curve, phase_table, edges = [], [], []
    for (g,n),obs in sorted(pooled.items()):
        entry = dict(group=g,n=n,triples=len(obs),**reduce(obs))
        for k in ("A_ns","S_ns","gap_ns","drift_ns"):
            v = [d[k] for d in obs]
            entry[k+"_min"],entry[k+"_max"] = min(v),max(v)
            entry[k+"_q25"],_,entry[k+"_q75"] = st.quantiles(v,n=4,method="inclusive")
        curve.append(entry)
    for (g,n,order),obs in sorted(traces.items()):
        phase_table.append(dict(group=g,n=n,order=order,triples=len(obs),**reduce(obs)))
    medians = {(d["group"],d["n"]):d for d in curve}
    for (g,order,rep,direction_id,j),series in sorted(sequences.items()):
        if len(series) <= 4:  # Smoke covers broad controls only.
            continue
        mode = order[j]
        threshold = st.mean(medians[g,n][mode+"_ns"] for n in (144,328))
        x = sorted(series)
        cross = [a for a,b in zip(x,x[1:]) if min(series[a],series[b]) >= threshold]
        edges.append(dict(group=g,order=order,phase=j,mode=mode,rep=rep,direction=direction_id,
                          midpoint_ns=threshold,first_high_n=cross[0] if cross else "none"))
    return curve,phase_table,edges


def encode(table):
    s = io.StringIO()
    keys = list(dict.fromkeys(k for row in table for k in row))
    if not keys:
        return ""
    w = csv.DictWriter(s,fieldnames=keys,lineterminator="\n")
    w.writeheader()
    for row in table:
        w.writerow({k:(f"{v:.7f}" if isinstance(v,float) else v) for k,v in row.items()})
    return s.getvalue()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--check",action="store_true",help="verify archived outputs without rewriting")
    args = p.parse_args()
    out = args.out
    host = json.loads((out/"host.json").read_text())
    with gzip.open(out/"samples.jsonl.gz","rt") as src:
        rows = [json.loads(line) for line in src]
    info, valid = audit(host,rows)
    tables = summary(valid)
    info["sha256"] = {k:hashlib.sha256((out/k).read_bytes()).hexdigest()
                      for k in ("samples.jsonl.gz","objdump.txt.gz","host.json")}
    for g in sorted({d["group"] for d in tables[2]}):
        info[g+"_first_high"] = {m:Counter(str(d["first_high_n"]) for d in tables[2]
                                           if d["group"]==g and d["mode"]==m) for m in "AS"}
    outputs = {k:encode(tab) for k,tab in zip(("summary.csv","phases.csv","edges.csv"),tables)}
    outputs["audit.json"] = json.dumps(info,indent=2,sort_keys=True)+"\n"
    for name,data in outputs.items():
        path = out/name
        if args.check:
            if path.read_text() != data:
                raise ValueError(f"Archive mismatch {name}")
        else:
            path.write_text(data)
    print(outputs["audit.json"])


if __name__ == "__main__":
    main()
