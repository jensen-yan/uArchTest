#!/usr/bin/env python3
"""Join audited sweeps, check PC relocation controls, and expose a small LD timing example."""
import argparse
import gzip
import json
from pathlib import Path
import re
from phase import HERE, ROOT, PAIRS, PADS, MODES, check, sha
import analyze as arb


def ld_timing(base):
    """Keep the first seven LDs per lane after the 8192 cycle warmup."""
    rx = re.compile(rb"^ *(\d+): system.cpu.rob: .*?PC \(0x(10140|40c40|10444|40f44)=>")
    sample = {}
    for mode in ("orig", "first"):
        pair = PAIRS[0]
        dest = base / (pair+"_+0_100_same") / mode / (pair+"-borrow")
        loads = [[], []]
        with gzip.open(dest/"rob.gz","rb") as stream:
            for line in stream:
                m = rx.search(line)
                if not m:
                    continue
                pc = int(m[2], 16)
                t = int(pc >= 0x40000)
                cycle = int(m[1]) // 333
                if cycle < 8192:
                    continue
                if cycle > 12000:
                    break
                if b"Adding inst PC" in line:
                    loads[t].append([pc,cycle,None])
                elif b"Retiring head instruction" in line:
                    pos = next((q for q in loads[t] if q[2] is None), None)
                    check(pos and pos[0] == pc, "unknown LD retirement")
                    pos[2] = cycle
        for tid, seq in enumerate(loads):
            check(len(seq) >= 7, "insufficient LD events")
            for k, (pc, insert, retire) in enumerate(seq[:7]):
                check(retire and retire > insert, "incomplete sample")
                row = sample.setdefault((tid,k), dict(tid=tid, ordinal=k+1, pc=hex(pc)))
                check(row["pc"] == hex(pc), "different LD streams")
                row[mode + "_insert"] = insert
                row[mode + "_retire"] = retire
                row[mode + "_lead"] = seq[k-1][2] - insert if k else ""
    return list(sample.values())


def heatmap(path, rows):
    """Categorical columns retain repeated skews rather than averaging distinct starts."""
    cells = {(r["case"],r["mode"],int(r["delta"])):r for r in rows
             if (r["cycles"],r["latency"],r["layout"]) == ("65536","100","same")}
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="1160" height="660" viewBox="0 0 1160 660">',
             '<rect width="1160" height="660" fill="#fff"/>',
             '<g font-family="Source Han Sans CN,Noto Sans CJK SC,Microsoft YaHei,sans-serif" fill="#20364a">']
    def label(x,y,s,size=16,anchor="middle",weight=400,fill="#20364a"):
        parts.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" '
                     f'font-weight="{weight}" fill="{fill}">{s}</text>')
    label(24,37,"相同循环在不同启动时差下的两线程退休 LD 总数",24,"start",700)
    label(24,68,"XS-GEM5　352 项 ROB，预留 72/64，100 ns　｜　预热 8,192 拍后测 65,536 拍。颜色越深，退休的 LD 越多。",16,"start")
    label(24,106,"首 LD 时差（拍）",16,"start",600)
    label(24,132,"前导差（条）",15,"start")
    for j,d in enumerate(PADS):
        x = 212 + j*74
        skews = {int(cells[p,m,d]["skew"]) for p in PAIRS for m in MODES[:4]}
        check(len(skews) == 1, "skews differ across cases")
        label(x,106,f"{skews.pop():+d}",17,weight=700)
        label(x,132,f"{d:+d}" if d else "0",15)
    for i,p in enumerate(PAIRS):
        y = 151 + 150*i
        label(24,y+75, p[1:4]+"/"+p[6:9],17,"start",700)
        for k,m in enumerate(MODES[:4]):
            row_y = y + k*34
            label(154,row_y+22,m,15,"end",600)
            for j,d in enumerate(PADS):
                r = cells[p,m,d]
                count = int(r["t0"]) + int(r["t1"])
                pct = max(0,min(1,(count-365)/185))
                color = "#"+"".join(f"{round(a+(b-a)*pct):02x}" for a,b in
                                   zip((240,245,246),(9,91,106)))
                x = 212 + j*74
                parts.append(f'<rect x="{x-36}" y="{row_y}" width="72" height="32" rx="3" fill="{color}"/>')
                label(x,row_y+22,count,16,weight=600,fill="white" if pct>.65 else "#142536")
    label(24,617,"横轴按实测时差分列，间距不代表拍数。时差和前导差都按 T1 减 T0 计算，同一时差可对应多个入口。",15,"start")
    label(24,643,"orig 用原评分，rr 每次轮转，local 优先当前 ROB 占用少的一侧，first 仅反转第一次竞争。",15,"start")
    path.write_text("\n".join(parts+["</g></svg>",""]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--main", required=True, type=Path, help="raw 262144-cycle baseline directory")
    p.add_argument("audits", type=Path, nargs="+")
    args = p.parse_args()
    rows, certs, inputs, guests, sweep, signatures = [], [], {}, {}, {}, {}
    matched = 0
    for folder in args.audits:
        info = json.loads((folder/"manifest.json").read_text())
        for filename, digest in info["csv_sha256"].items():
            check(sha(folder / filename)==digest, f"CSV changed {folder}")
        for name, v in info["runs"].items():
            for k,value in v.items():
                if k != "points":
                    check(inputs.setdefault(k,value)==value, f"different {k} across batches")
            for key,m in v["points"].items():
                for image in m["guests"].values():
                    check(guests.setdefault(image["file"],image)==image, "different ELF")
                sweep[f'{m["cycles"]}_{key}'] = m["modes"]
                for k in ("ticks","warm","policies"):
                    check(inputs.setdefault(k,m[k])==m[k], f"different {k} across batches")
        for f,h in info["analysis_sha256"].items():
            check(signatures.setdefault(f,h)==h==sha(ROOT / f), f"analysis changed {f}")
        matched += info["baseline_matches"]
        rows.extend(arb.read(folder / "points.csv"))
        certs.extend(arb.read(folder / "flips.csv"))
    for f,h in inputs["source_sha256"].items():
        check(sha(ROOT / f)==h, f"source changed {f}")
    def sortkey(r):
        return (int(r["cycles"]),PAIRS.index(r["case"]),int(r["latency"]),r["layout"],
                int(r["delta"]),MODES.index(r["mode"]))
    rows.sort(key=sortkey)
    certs.sort(key=sortkey)
    check(len(set(map(sortkey,rows))) == len(rows) == sum(map(len,sweep.values())), "incomplete matrix")
    check(len(certs)==sum(r["mode"] not in MODES[:3] for r in rows), "missing flip records")
    reference = {sortkey(r):r for r in rows}
    moves = 0
    for row in rows:
        if row["layout"] != "same":
            b = reference[sortkey(dict(row, layout="same"))]
            for k in row:
                if k not in ("layout","trace_sha256"):
                    check(row[k]==b[k], f"relocation changed {k} at {sortkey(row)}")
            moves += 1
    signatures["xs_phase/publish.py"] = sha(HERE/"publish.py")
    args.out.mkdir(parents=True)
    arb.write(args.out/"points.csv", rows)
    arb.write(args.out/"flips.csv", certs)
    arb.write(args.out/"timing.csv", ld_timing(args.main))
    heatmap(args.out/"startup.svg",rows)
    report = dict(inputs=inputs, analysis_sha256=signatures, total=len(rows), flips=len(certs),
                  baseline_matches=matched, relocated_matches=moves, guests=guests, sweeps=sweep,
                  outputs_sha256={p.name:sha(p) for p in sorted(args.out.iterdir())})
    (args.out/"manifest.json").write_text(json.dumps(report,indent=2)+"\n")
    print(len(rows),"simulations,",len(certs),"verified flips,",moves,"matched relocations")


if __name__=="__main__":
    main()
