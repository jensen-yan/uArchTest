"""Shift the first load by 0–5 independent LEAs in every iteration."""
from pathlib import Path
import re
import subprocess
import sys
import verify

# The shared collector prepends ../scripts to find run.py. Restore local
# module precedence for users importing phase before phase_analysis.
_path = sys.path[:]
try:
    import dose
finally:
    sys.path[:] = _path

ELF = dose.ROOT / "build/phase"
LEA = {"p": "4d8d5001", "q": "4d8d9001000000"}
# Each pair of bounds is generous enough for a shifted / rolled transition.
POINTS = {f"{prefix}{p}{kind}": ns
          for prefix in LEA for p in range(6) if prefix=="p" or p
          for kind,ns in (("mask",range(20,71)),("fp",range(98,198)))}
# Initial hypotheses from the independent no-prefix acquisition. N is
# the number of KADDW or VPADDQ instructions strictly between the loads.
CONTROLS = {
    "mask": {"ASA": {"X00X00":35, "W08X00":29},
             "SAS": {"X00X00":59, "X00W08":53, "W08W08":47}},
    "fp": {"ASA": {"X00X00":137, "W32X00":107},
           "SAS": {"X00X00":185, "W32X00":155}},
}

# Check the no-effect-on-T1 claim at every phase, and changes smaller than
# one group. These additional curves only bracket the predicted low and
# high points in the 4-byte encoding. Keep that distinction in the CSV.
CHALLENGES = {
    "mask": {"ASA": ("X00W08","W08W08","W01X00","W04X00"),
             "SAS": ("X00W01","X00W04","W01X00","W04X00","W08X00")},
    "fp": {"ASA": ("X00W32","W32W32","W01X00","W04X00"),
           "SAS": ("X00W32","W32W32","W01X00","W04X00")},
}

# Before the first run with LEAs, the no-prefix k sweep suggested these
# offsets. They are effective parameters, not physical register-file sizes.
# If B is held back as soon as the previous batch consumes all but < 6
# credits, the first blocked batch begins at 6*floor((F+P+1)/6). The
# preceding A and P LEAs are part of that count, with no K/FP destinations.
OFFSETS = {"mask": {"A": 39,"S": 61}, "fp": {"A": 137,"S": 189}}


def prediction(kind,mode,t0,t1,p):
    def written(s):
        if s[0] not in "XWZ":
            raise ValueError("no prediction without an explicit initializer")
        return int(s[1:])
    remaining = OFFSETS[kind][mode] - min(written(t0),6 if kind=="mask" else 29)
    if kind=="mask" and mode=="S":
        remaining -= written(t1)
    return 6*((remaining+p+1)//6)-p-1


def schedule(short=False):
    for name in sorted(POINTS):
        p,kind = int(name[1]),name[2:]
        if short and p not in (0,5):
            continue
        for order, treatments in CONTROLS[kind].items():
            for pair, base in treatments.items():
                if short and pair != dose.BASE:
                    continue
                if prediction(kind,order[0],pair[:3],pair[3:],0)!=base:
                    raise ValueError("no-prefix controls inconsistent with predicted offsets")
                candidates = {base, base-p, base+6-p} if p else {base}
                for n in sorted({x+j for x in candidates for j in (-1,0)}):
                    # Keep the native instruction accounting intact. The raw
                    # kernel length is total P+N, not the distance N.
                    assert n+p in POINTS[name]
                    yield order, n+p, pair*3, name
            if short or name[0]=="q":
                continue
            for pair in CHALLENGES[kind][order]:
                edge = prediction(kind,order[0],pair[:3],pair[3:],p)
                for n in (edge-1,edge):
                    assert n+p in POINTS[name]
                    yield order, n+p, pair*3, name


def emit(out):
    sys.path.insert(0,str(dose.ROOT.parent/"native"))
    import generate
    def kernels():
        for name, ns in POINTS.items():
            p,kind = int(name[1]),name[2:]
            lea = ("{disp32} " if name[0]=="q" else "") + generate.INT
            for total in ns:
                ops = [lea]*p + ["mov (%rdi),%rdi"] + generate.body(kind,total-p)
                yield name,total,ops+["mov (%rsi),%rsi","lfence"]
    generate.kernels = kernels
    generate.main(out)


def expected(name, total):
    p = int(name[1])
    body = bytes.fromhex(LEA[name[0]])*p + bytes.fromhex("488b3f")
    body += bytes.fromhex(verify.OPCODES[name[2:]])*(total-p)
    body += bytes.fromhex("488b360faee848ffc9")
    width = 1 if len(body)+2<=128 else 4
    body += bytes.fromhex("75" if width==1 else "0f85")
    body += (-len(body)-width).to_bytes(width,"little",signed=True)
    return body + bytes.fromhex("4889f84889f2c5f877c3")


def check_text(text):
    # Use the dose gate and initializer checks with a phase-specific oracle.
    old_points,old_expected = dose.POINTS,verify.expected
    try:
        dose.POINTS,verify.expected = POINTS,expected
        count = dose.check_text(text)
    finally:
        dose.POINTS,verify.expected = old_points,old_expected
    chunks = re.split(r"(?m)^[0-9a-f]+ <probe_[pq][0-5]mask_[0-9]+>:\n",text)[1:]
    for chunk in chunks:
        code = chunk.split("\n\n",1)[0].splitlines()
        blob = bytes.fromhex("".join(line.split("\t")[1] for line in code[:8]))
        if blob[41:46] != bytes.fromhex("c4c17892c8"):
            raise ValueError("missing phase K1 initialization")
    return count


def run():
    dose.ELF,dose.schedule = ELF,schedule
    dose.SOURCES += ("phase.py","phase.mk","phase.patch")
    dose.verify_dose = verify_phase
    dose.run()


def verify_phase(elf):
    text = subprocess.check_output(["objdump","-dw",elf],text=True)
    check_text(text)
    return text


if __name__=="__main__":
    if sys.argv[1]=="generate":
        emit(Path(sys.argv[2]))
    elif sys.argv[1]=="check":
        verify_phase(ELF)
        print(f"Verified {sum(map(len,POINTS.values()))} prefix loops and all initialization routines.")
    else:
        run()
