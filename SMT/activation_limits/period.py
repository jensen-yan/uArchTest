"""Held-out long LEA prefixes and a four-byte NOP at each of five positions."""
import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path
import subprocess
import sys

import prefix
import dose
import dose_analysis
import phase
import verify
from analyze import read_archive, save

ELF = dose.ROOT / "build/period"
NOP = "{disp8} nopl 0(%rax)"


def decode(name):
    digit = int(name[1])
    return (10+digit,0) if name[0]=="a" else (5,digit)


def models(name, mode):
    p,pos = decode(name)
    op = name[2:]
    def cut(shift):
        return phase.prediction(op,mode,"X00","X00",shift)
    if pos:
        # A NOP at the very end of the prefix may leave the same effective
        # shift as four LEAs. Test every position, including 2–4 held out.
        return dict(position=cut(4 if pos==5 else 5),count_nop=cut(5),skip=cut(4),fixed=cut(0))
    return dict(period4=cut((p-5)%4),period5=cut(p%5),six=cut(p),fixed=cut(0))


def schedule(short=False):
    for op in ("mask","fp"):
        for order in ("ASA","SAS"):
            for code in (["a0","n5"] if short else
                         ["a"+str(j) for j in range(5)]+["n"+str(j) for j in range(1,6)]):
                name = code+op
                p,pos = decode(name)
                cuts = set(models(name,order[0]).values())
                for n in sorted({c+i for c in cuts for i in (-1,0)}):
                    yield order,n+p,prefix.BASE*3,name


POINTS = defaultdict(set)
for _,total,_,name in schedule():
    POINTS[name].add(total)


def emit(out):
    sys.path.insert(0,str(dose.ROOT.parent/"native"))
    import generate
    def kernels():
        for name,ns in sorted(POINTS.items()):
            p,pos = decode(name)
            front = [generate.INT]*p
            if pos:
                front[pos-1] = NOP
            for total in sorted(ns):
                ops = front+["mov (%rdi),%rdi"]+generate.body(name[2:],total-p)
                yield name,total,ops+["mov (%rsi),%rsi","lfence"]
    generate.kernels = kernels
    generate.main(out)


def expected(name,total):
    p,pos = decode(name)
    # All kernels including the shortest K probe require a long jump.
    lead = [bytes.fromhex("4d8d5001")]*p
    if pos:
        lead[pos-1] = bytes.fromhex("0f1f4000")
    body = b"".join(lead)+bytes.fromhex("488b3f")+bytes.fromhex(verify.OPCODES[name[2:]])*(total-p)
    body += bytes.fromhex("488b360faee848ffc90f85")
    assert len(body)>128
    return body+(-len(body)-4).to_bytes(4,"little",signed=True)+bytes.fromhex("4889f84889f2c5f877c3")


def check_text(text):
    old = prefix.POINTS,prefix.expected
    try:
        prefix.POINTS,prefix.expected = POINTS,expected
        return prefix.check_text(text)
    finally:
        prefix.POINTS,prefix.expected = old


def check(elf):
    text = subprocess.check_output(["objdump","-dw",elf],text=True)
    check_text(text)
    return text


def analysis():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("--check",action="store_true")
    args = parser.parse_args(sys.argv[2:])
    host = json.loads((args.out/"host.json").read_text())
    if host["write_order"]!={k:list(v) for k,v in dose.ORDER.items()} or host["pmu"]!="reg":
        raise ValueError("mismatched initializer list or counters")
    info,valid = read_archive(args.out,schedule)
    with gzip.open(args.out/"objdump.txt.gz","rt") as f:
        info["verified_loops"] = check_text(f.read())
    normalized = [dict(r,n=r["n"]-decode(r["kind"])[0]) for r in valid]
    tables = dose_analysis.summarize(normalized)
    for table in tables.values():
        for r in table:
            name = r["kind"]
            p,pos = decode(name)
            r.update(op=name[2:],prefix=p,nop_position=pos)
            if "mode" in r:
                r.update(models(name,r["mode"]))
            if "n" in r:
                r["total"] = r["n"]+p
    scores = []
    for test in ("long","nop"):
        rows = [r for r in tables["curves"] if bool(r["nop_position"])==(test=="nop")]
        edges = [r for r in tables["edges"] if bool(r["nop_position"])==(test=="nop")]
        for m in models(rows[0]["kind"],rows[0]["mode"]):
            scores.append(dict(test=test,model=m,curves=len(edges),
                clean=sum(r["clean_cut"]==r[m] for r in edges),
                majority=sum(r["majority_cut"]==r[m] for r in edges),
                median=sum(r["median_cut"]==r[m] for r in edges),
                observations=sum(r["count"] for r in rows),
                disagree=sum(r["high"] if r["n"]<r[m] else r["count"]-r["high"] for r in rows)))
    tables["prediction"] = scores
    save(args.out,args.check,info,tables)


if __name__=="__main__":
    if sys.argv[1]=="generate":
        emit(Path(sys.argv[2]))
    elif sys.argv[1]=="check":
        check(ELF)
        print(f"Verified {sum(map(len,POINTS.values()))} loops and all initialization routines.")
    elif sys.argv[1]=="analyze":
        analysis()
    else:
        dose.ELF,dose.schedule,dose.verify_dose = ELF,schedule,check
        dose.SOURCES += ("phase.py","phase.mk","phase.patch","prefix.py","period.py","period.mk")
        dose.run()
