"""Replay the independent fifth-LEA checks and score competing predictions."""
import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path

import prefix
import dose_analysis
from analyze import read_archive, save


def summarize(rows):
    normalized = []
    for row in rows:
        if len(set(dose_analysis.check_labels(row)))!=1:
            raise ValueError("expected fixed initialization")
        normalized.append(dict(row,n=row["n"]-int(row["kind"][1])))
    tables = dose_analysis.summarize(normalized)
    for table in tables.values():
        for r in table:
            name = r["kind"]
            key,p = name[0],int(name[1])
            r.update(op=name[2:],prefix=p,substitute="none",location="none")
            if key!="p":
                alt,idx = prefix.SLOTS[key]
                r.update(substitute={"s":"store","n":"nop","l":"load","m":"imul"}[alt],
                         location=idx+1)
            if "n" in r:
                r["total"] = p+r["n"]
            if "t0" in r:
                pair = r["t0"]+r["t1"]
                r["test"] = ("substitute" if key!="p" else "extension" if p>5 else
                             "challenge" if pair!=prefix.BASE else "repeat")
                r.update(prefix.models(name,r["mode"],pair))
    counts = defaultdict(list)
    for r in tables["curves"]:
        for name in prefix.models(r["kind"],r["mode"],r["t0"]+r["t1"]):
            wrong = r["high"] if r["n"]<r[name] else r["count"]-r["high"]
            counts[r["test"],name].append((wrong,r["count"]))
    scores = []
    for (test,name),points in sorted(counts.items()):
        edges = [r for r in tables["edges"] if r["test"]==test]
        scores.append(dict(test=test,model=name,points=len(points),
            observations=sum(n for w,n in points),disagreements=sum(w for w,n in points),
            majority_disagrees=sum(2*w>n for w,n in points),ties=sum(2*w==n for w,n in points),
            curves=len(edges),resolved=sum(r["majority_cut"]!="" for r in edges),
            majority_matches=sum(r["majority_cut"]==r[name] for r in edges),
            strict_matches=sum(r["clean_cut"]==r[name] for r in edges)))
    tables["prediction"] = scores
    return tables


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("--check",action="store_true")
    args = parser.parse_args()
    host = json.loads((args.out/"host.json").read_text())
    if host["write_order"]!={k:list(v) for k,v in prefix.dose.ORDER.items()} or host["pmu"]!="reg":
        raise ValueError("mismatched initializer list or counters")
    info,valid = read_archive(args.out,prefix.schedule)
    with gzip.open(args.out/"objdump.txt.gz","rt") as f:
        info["verified_loops"] = prefix.check_text(f.read())
    tables = summarize(valid)
    edges = tables["edges"]
    info.update(curves=len(edges),clean_cuts=sum(r["clean_cut"]!="" for r in edges),
                majority_cuts=sum(r["majority_cut"]!="" for r in edges),
                median_cuts=sum(r["median_cut"]!="" for r in edges))
    save(args.out,args.check,info,tables)


if __name__=="__main__":
    main()
