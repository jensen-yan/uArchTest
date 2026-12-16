"""Compare prefix instruction counts and LEA encodings after replaying raw totals."""
import argparse
import gzip
import json
from pathlib import Path
from collections import defaultdict

from analyze import read_archive, save
from dose import ORDER
import dose_analysis
from phase import CONTROLS, LEA, schedule, check_text, prediction


def summarize(rows):
    normalized = []
    for row in rows:
        condition = dose_analysis.check_labels(row)
        if len(set(condition)) != 1:
            raise ValueError("treatments must stay fixed across phase shifts")
        normalized.append(dict(row,n=row["n"]-int(row["kind"][1])))
    tables = dose_analysis.summarize(normalized)
    for table in tables.values():
        for r in table:
            name = r["kind"]
            p = int(name[1])
            r["prefix"] = p
            r["lea_bytes"] = len(bytes.fromhex(LEA[name[0]])) if p else 0
            r["op"] = name[2:]
            if "t0" in r:
                r["predicted"] = prediction(r["op"],r["mode"],r["t0"],r["t1"],p)
            if "n" in r:
                r["total"] = r["n"]+p
                if "t0" in r:
                    r["disagree"] = r["high"] if r["n"]<r["predicted"] else r["count"]-r["high"]
            else:
                order = "ASA" if r["mode"]=="A" else "SAS"
                pair = r["t0"]+r["t1"]
                r["sweep"] = "wide" if pair in CONTROLS[r["op"]][order] else "two_point"
                base = prediction(r["op"],r["mode"],r["t0"],r["t1"],0)
                r["base"] = base
                r["shift"] = r["median_cut"]-base if r["median_cut"]!="" else ""
                r["total_cut"] = r["median_cut"]+p if r["median_cut"]!="" else ""
                r["residue"] = r["total_cut"]%6 if r["total_cut"]!="" else ""
                r["error"] = r["median_cut"]-r["predicted"] if r["median_cut"]!="" else ""
    # Score all models on exactly the same selected points. For the
    # two-point challenges only the group model was explicitly bracketed.
    scores = defaultdict(list)
    for r in tables["curves"]:
        kind,mode,p = r["op"],r["mode"],r["prefix"]
        order = "ASA" if mode=="A" else "SAS"
        if not p or r["t0"]+r["t1"] not in CONTROLS[kind][order]:
            continue
        base = prediction(kind,mode,r["t0"],r["t1"],0)
        for model,cut in (("fixed",base),("subtract",base-p),("group",r["predicted"])):
            wrong = r["high"] if r["n"]<cut else r["count"]-r["high"]
            scores[kind,mode,r["lea_bytes"],model].append((wrong,r["count"]))
    tables["prediction"] = [dict(kind=k,mode=m,lea_bytes=w,model=name,points=len(obs),
                                  observations=sum(n for _,n in obs),
                                  disagreements=sum(wrong for wrong,n in obs),
                                  majority_disagrees=sum(2*wrong>n for wrong,n in obs),
                                  ties=sum(2*wrong==n for wrong,n in obs))
                            for (k,m,w,name),obs in sorted(scores.items())]
    # Preserve the predeclared prediction even if follow-ups fit a better rule.
    # In the narrow sweep a missing cut says only that the adjacent pair
    # failed to delimit the transition.
    group = defaultdict(list)
    for r in tables["edges"]:
        group[r["sweep"],r["prefix"]].append(r)
    totals = []
    for (sweep,p),edges in sorted(group.items()):
        keys = {(r["kind"],r["mode"],r["t0"],r["t1"]) for r in edges}
        points = [r for r in tables["curves"] if (r["kind"],r["mode"],r["t0"],r["t1"]) in keys]
        totals.append(dict(sweep=sweep,prefix=p,curves=len(edges),points=len(points),
            observations=sum(r["count"] for r in points),
            disagreements=sum(r["disagree"] for r in points),
            vote_ties=sum(2*r["high"]==r["count"] for r in points),
            majority_resolved=sum(r["majority_cut"]!="" for r in edges),
            majority_matches=sum(r["majority_cut"]==r["predicted"] for r in edges),
            clean_matches=sum(r["clean_cut"]==r["predicted"] for r in edges),
            median_matches=sum(r["median_cut"]==r["predicted"] for r in edges),
            majority_at_base=sum(r["majority_cut"]==r["base"] for r in edges)))
    tables["by_prefix"] = totals
    return tables


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("--check",action="store_true")
    args = parser.parse_args()
    host = json.loads((args.out/"host.json").read_text())
    if host["write_order"] != {k:list(v) for k,v in ORDER.items()} or host["pmu"]!="reg":
        raise ValueError("mismatched initializer list or counters")
    info,valid = read_archive(args.out,schedule)
    with gzip.open(args.out/"objdump.txt.gz","rt") as f:
        info["verified_loops"] = check_text(f.read())
    tables = summarize(valid)
    info["curves"] = len(tables["edges"])
    info["median_cuts"] = sum(r["median_cut"]!="" for r in tables["edges"])
    info["clean_cuts"] = sum(r["clean_cut"]!="" for r in tables["edges"])
    info["matching_predictions"] = sum(r["error"]==0 for r in tables["edges"])
    info["outside_observations"] = sum(r["count"] for r in tables["curves"])
    info["outside_disagreements"] = sum(r["disagree"] for r in tables["curves"])
    info["prefix_1_to_5"] = dict(
        curves=sum(r["prefix"]>0 for r in tables["edges"]),
        matches=sum(r["prefix"]>0 and r["error"]==0 for r in tables["edges"]),
        observations=sum(r["count"] for r in tables["curves"] if r["prefix"]),
        disagreements=sum(r["disagree"] for r in tables["curves"] if r["prefix"]))
    info["by_sweep"] = {}
    for key in ("wide","two_point"):
        selected = [r for r in tables["edges"] if r["sweep"]==key and r["prefix"]]
        info["by_sweep"][key] = dict(count=len(selected),
            median=sum(r["error"]==0 for r in selected),
            strict=sum(r["clean_cut"]==r["predicted"] for r in selected),
            majority=sum(r["majority_cut"]==r["predicted"] for r in selected))
    save(args.out,args.check,info,tables)


if __name__=="__main__":
    main()
