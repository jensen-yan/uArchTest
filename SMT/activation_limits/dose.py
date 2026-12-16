"""Change register histories for T0 or T1 in a single process and one linked image."""
import json
from pathlib import Path
import subprocess
import sys
import collect
import verify

ROOT = Path(__file__).resolve().parent
ELF = ROOT / "build/dose"
SOURCES = ("dose.mk", "dose.patch", "dose.py")
POINTS = {"fp": range(72, 201), "mask": range(20, 65)}
# T0's kernel overwrites K1 and K2 or XMM0–2; put these registers last.
ORDER = {"mask": (0,3,4,5,6,7,1,2), "fp": (*range(3,32),0,1,2)}
X, N = "X00", "N00"
BASE = X+X


def schedule(short):
    # Narrow pairs bracket adjacent candidate edges found in broad pilots.
    # A missing edge is reported as such, never interpolated from a sparse gap.
    cases = set()

    def add(kind, mode, ns, first, last):
        if short:
            ns = (min(ns),)
        for n in ns:
            for a,b in ((first,last),(last,first)):
                cases.add((mode, n, a + BASE + b, kind))

    for order, start in (("ASA",35),("SAS",59)):
        def around(*levels):
            return sorted({start-6*k+j for k in levels for j in (-1,0)})

        # Hold the other context at all-X while programming K0–7 on one side.
        # Also repeat the T1 sweep with all K written by T0.
        for k in ((1,8) if short else range(1,9)):
            w,z = f"W{k:02d}", f"Z{k:02d}"
            add("mask",order,around(0,1),w+X,z+X)
            add("mask",order,around(0,1,2) if order=="SAS" else around(0,1),X+w,X+z)
            add("mask",order,around(1,2,3) if order=="SAS" else around(0,1),"W08"+w,"W08"+z)
            for a,b in ((BASE,w+X),(BASE,X+w),("W08"+X,"W08"+w)):
                add("mask",order,(start-(10 if order=="SAS" and a!=BASE else 3),),a,b)
        # Dense controls for the four corners, including identical repeats.
        for t0 in (X,"W08"):
            for t1 in (X,"W08"):
                cut = start-6*(t0!=X)-6*(order=="SAS" and t1!=X)
                cond = t0+t1
                add("mask",order,range(cut-2,cut+2),cond,cond)

    for order, start in (("ASA",137),("SAS",185)):
        # Keep all 32 initializer instructions even when only k broadcasts
        # are requested. The final three destinations are overwritten by T0.
        for k in ((8,32) if short else range(1,33)):
            w,z = f"W{k:02d}", f"Z{k:02d}"
            q,r = divmod(min(k,29),6)
            near = sorted({start-6*i+j for i in (q,q+int(r>0)) for j in (-1,0)})
            add("fp",order,near,w+X,z+X)
            if k in (8,16,24,32):
                add("fp",order,(start-7,start-6,start-1,start),X+w,X+z)
                add("fp",order,(start-3,),BASE,w+X)
        for t0 in (X,"W32"):
            for t1 in (X,"W32"):
                cut = start-30*(t0!=X)
                cond = t0+t1
                add("fp",order,range(cut-2,cut+2),cond,cond)
                if t1!=X:
                    add("fp",order,(cut-1,cut),t0+X,cond)
        # Untouched throughout, including the middle phase. This is the
        # baseline for startup vs. a second visit to the same state.
        for n in ((106,107,128) if order=="ASA" else (154,155,158,160,161)):
            cases.add((order,n,(N+N)*3,"fp"))
    yield from sorted(cases)


def emit(out):
    sys.path.insert(0, str(ROOT.parent/"native"))
    import generate
    original = generate.kernels
    generate.kernels = lambda: (k for k in original() if k[1] in POINTS.get(k[0], ()))
    generate.main(out)
    with (out/"setup.S").open("w") as s, (out/"setup.h").open("w") as h:
        def function(name, ops):
            print(f".p2align 5\n.globl {name}\n.type {name},@function\n{name}:",
                  *ops, f".size {name},.-{name}", sep="\n", file=s)
        print(".text",file=s)
        function("dose_gate", ("push %rdi", "mov active_t0_value(%rip),%edi",
                               "call *active_t0_fn(%rip)", "pop %rdi",
                               "jmp *original_kernel(%rip)"))
        print("typedef void initializer(unsigned);\nextern initializer untouched;",file=h)
        function("untouched", ["ret"])
        for kind, indices in ORDER.items():
            labels = []
            for k in range(len(indices)+1):
                ops = []
                for j,i in enumerate(indices):
                    if kind == "mask":
                        op = f"kmovw %edi,%k{i}" if j<k else f"kxorw %k{i},%k{i},%k{i}"
                    else:
                        op = (f"vpbroadcastd %edi,%zmm{i}" if j<k else
                              f"vpxord %zmm{i},%zmm{i},%zmm{i}")
                    ops.append(op)
                name = f"setup_{kind}_{k}"
                labels.append(name)
                print(f"extern initializer {name};",file=h)
                function(name, [*ops,"ret"])
            print(f"static initializer *const init_{kind}[] = {{"+",".join(labels)+"};",file=h)
        print('.section .note.GNU-stack,"",@progbits',file=s)


def check_text(text):
    previous = verify.POINTS
    try:
        verify.POINTS = POINTS
        count = verify.verify_text(text)
    finally:
        verify.POINTS = previous

    def instructions(label):
        code = text.split(f"<{label}>:\n")[1].split("\n\n",1)[0]
        return [" ".join(line.split("\t")[2].split()) for line in code.splitlines()]

    gate = instructions("dose_gate")[:5]
    if (gate[0]!="push %rdi" or gate[3]!="pop %rdi" or instructions("untouched")[0]!="ret" or
            any(not gate[i].startswith(op) or name not in gate[i] or frag not in gate[i]
                for i,op,frag,name in ((1,"mov ","(%rip),%edi","<active_t0_value>"),
                                       (2,"call *","(%rip)","<active_t0_fn>"),
                                       (4,"jmp *","(%rip)","<original_kernel>")))):
        raise ValueError(f"invalid T0 gate {gate}")
    for kind, indices in ORDER.items():
        form,write,clear = (("%k","kmovw","kxorw") if kind=="mask" else
                            ("%zmm","vpbroadcastd","vpxord"))
        for k in range(len(indices)+1):
            label = f"setup_{kind}_{k}"
            expected = []
            for j,i in enumerate(indices):
                reg = form+str(i)
                expected.append(write+" %edi,"+reg if j<k else clear+" "+",".join([reg]*3))
            if instructions(label)[:len(indices)+1] != expected + ["ret"]:
                raise ValueError(f"invalid initialization {label}")
    return count


def verify_dose(elf):
    text = subprocess.check_output(["objdump","-dw",elf],text=True)
    check_text(text)
    return text


def run():
    hashes = {k:collect.digest(ROOT/k) for k in SOURCES}
    collect.BIN, collect.schedule, collect.verify = ELF, schedule, verify_dose
    out = Path(sys.argv[1])
    collect.main()
    if any(collect.digest(ROOT/k)!=v for k,v in hashes.items()):
        raise ValueError("dose sources changed during acquisition")
    path = out/"host.json"
    host = json.loads(path.read_text())
    host["source_sha256"].update(hashes)
    host["pmu"] = "reg"
    host["group_field"] = "Phase 0/1/2, each with T0 and T1 program (operation and two digits)."
    host["write_order"] = ORDER
    path.write_text(json.dumps(host,indent=2)+"\n")


if __name__ == "__main__":
    if sys.argv[1]=="generate":
        emit(Path(sys.argv[2]))
    elif sys.argv[1]=="check":
        verify_dose(ELF)
        print(f"Verified {sum(map(len,POINTS.values()))} loops and all initialization routines.")
    else:
        run()
