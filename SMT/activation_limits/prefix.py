"""An independent follow-up for the fifth-LEA exception in phase_data."""
from collections import defaultdict
from pathlib import Path
import re
import subprocess
import sys

import phase
import dose
import verify

ELF = dose.ROOT / "build/prefix"

# At P=5, preserve the 20-byte prefix, the addresses of A and B within
# a 64-byte line, and the retirement count. Change just one of the LEAs.
# The final descriptor indicates whether the replacement writes a GPR.
ALTERNATIVES = {
    "n": ("{disp8} nopl 0(%rax)", "0f1f4000", False),
    "s": ("mov %r9,16(%rdx)", "4c894a10", False),
    "l": ("mov 16(%rdx),%r10", "4c8b5210", True),
    "m": ("imul $3,%r8,%r10", "4d6bd003", True),
}
SLOTS = {key: (key,4) for key in ALTERNATIVES}
SLOTS.update({key: (op,0) for key,op in zip("otri","nslm")})
BASE = "X00X00"


def models(name, mode, pair):
    """Bracket full groups, a four-ALU split, and selective five-op resets."""
    key,p,op = name[0],int(name[1]),name[2:]
    def cut(offset):
        return phase.prediction(op,mode,pair[:3],pair[3:],offset)
    all_lea = key=="p"
    gpr_only = all_lea or ALTERNATIVES[SLOTS[key][0]][2]
    alu_only = all_lea or SLOTS[key][0]=="m"
    # If each group can consume at most four ALUs and each extra ALU
    # starts the next group, eight consecutive LEAs leave four before A.
    four = (p-1)%4+1 if alu_only and p else p
    return dict(fixed=cut(0), six=cut(p), five=cut(p%5),
                four_alu=cut(four), five_alu=cut(p%5 if alu_only else p),
                five_gpr=cut(p%5 if gpr_only else p), five_lea=cut(p%5 if all_lea else p))


def schedule(short=False):
    for op in ("mask","fp"):
        for order in ("ASA","SAS"):
            for key,p in [("p",p) for p in (0,4,5,6,7,8,9)]+[(key,5) for key in SLOTS]:
                if short and (key,p) not in (("p",5),("s",5)):
                    continue
                name = f"{key}{p}{op}"
                # The held-out data for the 17 previously two-point settings
                # now bracket both the P=0 edge and the original six-op edge.
                pairs = [BASE]
                if key=="p" and p==5 and not short:
                    pairs.extend(phase.CHALLENGES[op][order])
                for pair in pairs:
                    candidates = set(models(name,order[0],pair).values())
                    for n in sorted({c+d for c in candidates for d in (-1,0)}):
                        yield order,n+p,pair*3,name


POINTS = defaultdict(set)
for _,total,_,name in schedule():
    POINTS[name].add(total)


def emit(out):
    sys.path.insert(0,str(dose.ROOT.parent/"native"))
    import generate
    def kernels():
        for name, ns in sorted(POINTS.items()):
            key,p,op = name[0],int(name[1]),name[2:]
            front = [generate.INT]*p
            if key!="p":
                alt,position = SLOTS[key]
                front[position] = ALTERNATIVES[alt][0]
            for total in sorted(ns):
                ops = front + ["mov (%rdi),%rdi"] + generate.body(op,total-p)
                yield name,total,ops+["mov (%rsi),%rsi","lfence"]
    generate.kernels = kernels
    generate.main(out)


def expected(name,total):
    body = phase.expected("p"+name[1:],total)
    if name[0] in SLOTS:
        key,idx = SLOTS[name[0]]
        body = body[:4*idx] + bytes.fromhex(ALTERNATIVES[key][1]) + body[4*idx+4:]
    return body


def check_text(text):
    old_points,old_expected = dose.POINTS,verify.expected
    try:
        dose.POINTS,verify.expected = POINTS,expected
        count = dose.check_text(text)
    finally:
        dose.POINTS,verify.expected = old_points,old_expected
    chunks = re.split(r"(?m)^[0-9a-f]+ <probe_[a-z][0-9]mask_[0-9]+>:\n",text)[1:]
    if len(chunks)!=sum(len(ns) for name,ns in POINTS.items() if name.endswith("mask")):
        raise ValueError("missing mask prologues")
    for chunk in chunks:
        code = chunk.split("\n\n",1)[0].splitlines()
        blob = bytes.fromhex("".join(line.split("\t")[1] for line in code[:8]))
        if blob[41:46]!=bytes.fromhex("c4c17892c8"):
            raise ValueError("missing prefix K1 initialization")
    return count


def verify_prefix(elf):
    text = subprocess.check_output(["objdump","-dw",elf],text=True)
    check_text(text)
    return text


if __name__=="__main__":
    if sys.argv[1]=="generate":
        emit(Path(sys.argv[2]))
    elif sys.argv[1]=="check":
        verify_prefix(ELF)
        print(f"Verified {sum(map(len,POINTS.values()))} loops and all initialization routines.")
    else:
        dose.ELF,dose.schedule,dose.verify_dose = ELF,schedule,verify_prefix
        dose.SOURCES += ("phase.py","phase.mk","phase.patch","prefix.py","prefix.mk")
        dose.run()
