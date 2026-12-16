"""Emit and verify fixed-stride jump chains, flat controls and sibling kernels."""
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent/"frontend"))
from verify import inspect, check, branch


class Loop(NamedTuple):
    stride: int
    fills: int
    xor_bytes: int
    jmp_bytes: int = 2

    @property
    def sites(self):
        return 2048 // self.stride if self.stride else 0

    @property
    def instructions(self):
        return (self.fills + 1) * self.sites if self.stride else self.fills


JUMP = "s16x2n0"
XOR = "flat23"
# In each triple, all three sites either fall through or execute in order
# A, C, B. The last two sites always fall through. The code never changes.
CC = {f"cc{i}": (1 << i) - 1 for i in range(9)}
# Matched 63-taken paths. Two phases of alternating or clustered triples.
CC.update(ccAltA=0x55, ccAltB=0xaa, ccRunA=0x1e, ccRunB=0xe1)


def mask(i):
    return 1 << ((i//3)%8) if i < 126 else 0


def next_site(i):
    return i + (2 if i%3 != 2 else -1) if i < 126 else i+1


TARGETS = {
    f"s{s}x{x}n{n}": Loop(s,n,x)
    for s,x,ns in ((16,2,range(7)), (16,3,(1,2,3,4)),
                   (32,2,(0,2,4,5,6,7,8,9,11,13)), (32,3,(2,4,5,6,7,8,9)))
    for n in ns
}
TARGETS.update({f"near{n}": Loop(16,n,2,5) for n in (0,2,4)})
TARGETS.update({f"flat{x}": Loop(0,768,x,0) for x in (2,3,23)})
PAUSES = {"p1":1, "p8":8, "p64":64, "p768":768, "p384x":384}
EXTRA = [*PAUSES,"alu"]
NAMES = [*TARGETS,*EXTRA]
XOR2, XOR3 = "31c0", "4831c0"  # xor eax,eax and xor rax,rax
PAIR = "31c04531c0"            # Legacy 2B / 3B pair from ../dispatch_duty.
INIT_PEER = "31c9"             # ECX = 0. XOR fillers can write EAX and R8D.
INIT_TARGET = "89f9"            # Save EDI in ECX.
INIT_ALU = "4531c04531c94531d24531db"
# Four independent ADD chains on R8D..R11D.
ADD4 = "4183c0014183c1014183c2014183c301"
POLL = "4883c1010fb61684d2"     # ++RCX, load atomic stop byte, TEST DL,DL.


def payload(name):
    if name == "alu":
        return ADD4 * 128
    if name == "p384x":
        return "f3904531c0" * 384
    if name in PAUSES:
        return "f390" * PAUSES[name]
    spec = TARGETS[name]
    if spec.xor_bytes == 23:
        return PAIR * (spec.fills // 2)
    return (XOR2 if spec.xor_bytes == 2 else XOR3) * spec.fills


def work(name):
    """Static body instructions and body taken branches per completed lap."""
    if name in CC:
        return 768,sum(bool(CC[name] & mask(i)) for i in range(128))
    if name in TARGETS:
        spec = TARGETS[name]
        return spec.instructions, spec.sites
    return (512 if name == "alu" else 768 if name == "p384x" else PAUSES[name]), 0


def kernels():
    for copy in (0,1):
        for role, names in (("t",[*TARGETS,"cc"]),("p",NAMES)):
            for name in names:
                init = INIT_TARGET if role == "t" else INIT_PEER + (INIT_ALU if name == "alu" else "")
                yield f"{role}_{copy}_{name}", role, name, init, 64 + 528*copy


def index(role, copy, name):
    if name in CC:
        name = "cc"
    return [row[0] for row in kernels()].index(f"{role}_{copy}_{name}")


def emit(code):
    if code:
        print(".byte " + ",".join(map(str,bytes.fromhex(code))))


def generate():
    print(".text")
    for sym, role, name, init, offset in kernels():
        print(f".balign 4096\n.space {offset-len(init)//2},0x90\n{sym}:")
        emit(init)
        print(f"{sym}_loop:")
        data = payload(name) if name != "cc" else None
        spec = TARGETS.get(name)
        if name == "cc":
            for i in range(128):
                emit(XOR3*3 + XOR2 + "f6c2" + f"{mask(i):02x}")
                print(f".byte 0x75,{(next_site(i)-i-1)*16}")
        elif spec and spec.stride:
            gap = spec.stride - len(data)//2 - spec.jmp_bytes
            if not 1 <= gap <= 127:
                raise ValueError(("invalid gap",name))
            print(f".rept {spec.sites}")
            emit(data)
            print(f".byte 0xeb,{gap}" if spec.jmp_bytes == 2 else f".byte 0xe9\n.long {gap}")
            print(f".fill {gap},1,0x90\n.endr")
        else:
            emit(data)
        if role == "t":
            print(f"dec %edi\njnz {sym}_loop\nmov %ecx,%eax\nret")
        else:
            emit(POLL)
            print(f"je {sym}_loop\nmov %rcx,%rax\nret")
    print('.section .rodata\n.balign 8\n.globl kernels\nkernels:')
    for sym,*_ in kernels():
        print(f".quad {sym}")
    print(f'.globl nkernels\nnkernels:\n.long {len(list(kernels()))}')
    print('.section .note.GNU-stack,"",@progbits')


def verify(binary):
    symbols, read = inspect(binary)
    table = symbols["kernels"]
    pages = set()
    count = 0
    pcs = {}
    for sym, role, name, init, offset in kernels():
        pc = symbols[sym]
        loop = check(read, pc, init)
        if (loop != symbols[sym+"_loop"] or loop % 4096 != offset or
                int.from_bytes(read(table,8,".rodata"),"little") != pc):
            raise ValueError((sym, "bad entry or table"))
        pcs[sym] = hex(loop)
        table += 8
        pos = loop
        spec = TARGETS.get(name)
        if name == "cc":
            for i in range(128):
                pos = check(read,pos,XOR3*3 + XOR2 + "f6c2" + f"{mask(i):02x}")
                pos = branch(read,pos,"75",loop + 16*next_site(i),1)
            for test,flag in CC.items():
                site = 0
                visited = set()
                taken = 0
                for _ in range(128):
                    if site in visited or site < 0 or site >= 128:
                        raise ValueError((sym,test,"loop or out-of-range branch"))
                    visited.add(site)
                    pc0 = loop + site*16
                    if read(pc0+13,1)[0] & flag:
                        site += 1 + int.from_bytes(read(pc0+15,1),"little",signed=True)//16
                        taken += 1
                    else:
                        site += 1
                if site != 128 or taken != work(test)[1]:
                    raise ValueError((sym,test,"wrong dynamic path"))
        elif spec and spec.stride:
            for i in range(spec.sites):
                dest = loop + spec.stride*(i+1)
                pos = check(read, pos, (XOR2 if spec.xor_bytes == 2 else XOR3) * spec.fills)
                pos = branch(read, pos, "eb" if spec.jmp_bytes == 2 else "e9", dest, spec.jmp_bytes-1)
                if pos >= dest:
                    raise ValueError((sym, "zero or negative gap"))
                pos = check(read, pos, "90"*(dest-pos))
            if pos-loop != 2048:
                raise ValueError((sym, "bad footprint"))
        else:
            pos = check(read,pos,payload(name))
        if role == "t":
            pos = check(read,pos,"ffcf")
            pos = branch(read,pos,"0f85",loop)
            end = check(read,pos,"89c8c3")
        else:
            pos = check(read,pos,POLL)
            pos = branch(read,pos,"74",loop,1) if read(pos,1)==b"\x74" else branch(read,pos,"0f84",loop)
            end = check(read,pos,"4889c8c3")
        if pc//4096 != (end-1)//4096 or pc//4096 in pages:
            raise ValueError((sym,"overlap"))
        pages.add(pc//4096)
        count += 1
    if int.from_bytes(read(symbols["nkernels"],4,".rodata"),"little") != count:
        raise ValueError("bad kernel count")
    print(f"Verified {count} linked streams, offsets, padding, backedges and table entries.")
    return pcs


if __name__ == "__main__":
    verify(sys.argv[1]) if len(sys.argv) > 1 else generate()
