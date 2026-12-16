"""Control the sibling's register writes immediately before each of two sleeps."""
import json
from pathlib import Path
import subprocess
import sys

import collect
import verify

ROOT = Path(__file__).resolve().parent
ELF = ROOT / "build/state"
# N = untouched, W = nonzero, Z = zero via the same move/broadcast, X = XOR.
SWEEPS = {
    "fp": (106, 107, 128, 140, 148, *range(152, 163), 166, 170, 174, 180, 188, 192, 198),
    "mask": (28, 29, 36, 38, *range(40, 50), 52, 54, 56),
}
CONTROL = {"fp": (128, 154, 155, 158, 162, 170), "mask": (38, 41, 44, 46, 47, 49)}
POINTS = {k:sorted(set(ns+CONTROL[k])) for k,ns in SWEEPS.items()}
SOURCES = ("state.mk", "state.patch", "state.py", "state.S")


def schedule(short):
    for k, ns in SWEEPS.items():
        for treatment in ("NN","WX","XW","WW","XX","WZ","ZW"):
            selected = ns if treatment in ("NN","WX","XW") else CONTROL[k]
            if short:
                selected = (155, 162) if k=="fp" else (41, 46)
            for n in selected:
                yield "SAS", n, treatment, k


def generate_asm(out):
    sys.path.insert(0, str(ROOT.parent / "native"))
    import generate
    original = generate.kernels
    generate.kernels = lambda: (k for k in original() if k[1] in POINTS.get(k[0], ()))
    generate.main(out)


def check_text(text):
    previous = verify.POINTS
    try:
        verify.POINTS = POINTS
        count = verify.verify_text(text)
    finally:
        verify.POINTS = previous
    for kind, total in (("k",8),("fp",32)):
        for variant in ("write","clear"):
            label = f"{variant}_{kind}"
            code = text.split(f"<{label}>:\n")[1].split("\n\n",1)[0]
            ops = [" ".join(line.split("\t")[2].split()) for line in code.splitlines()]
            expected = []
            for i in range(total):
                reg = "%"+("k" if kind=="k" else "zmm")+str(i)
                if variant=="write":
                    expected.append(("kmovw" if kind=="k" else "vpbroadcastd")+" %edi,"+reg)
                else:
                    expected.append(("kxorw" if kind=="k" else "vpxord")+" "+",".join([reg]*3))
            if ops[:total+1] != expected+["ret"]:
                raise ValueError(f"incorrect peer initialization {label}")
    return count


def verify_state(elf):
    text = subprocess.check_output(["objdump","-dw",elf],text=True)
    check_text(text)
    return text


def run():
    # Keep the original runner, enforced filtering, shuffling and paired retries.
    # The group column carries the two treatments; all use the 'reg' PMU.
    digests = {k:collect.digest(ROOT/k) for k in SOURCES}
    collect.BIN, collect.schedule, collect.verify = ELF, schedule, verify_state
    out = Path(sys.argv[1])
    collect.main()
    if any(collect.digest(ROOT/k)!=v for k,v in digests.items()):
        raise ValueError("state-control sources changed during acquisition")
    path = out/"host.json"
    manifest = json.loads(path.read_text())
    manifest["source_sha256"].update(digests)
    manifest["pmu"] = "reg"
    manifest["group_field"] = "T1 treatments immediately before the first and second sleep"
    path.write_text(json.dumps(manifest,indent=2)+"\n")


if __name__=="__main__":
    if sys.argv[1]=="generate":
        generate_asm(Path(sys.argv[2]))
    elif sys.argv[1]=="check":
        verify_state(ELF)
        print(f"Verified {sum(map(len,POINTS.values()))} target loops and four peer routines.")
    else:
        run()
