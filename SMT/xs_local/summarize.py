#!/usr/bin/env python3
"""Cross-check the archived XS ROB sweeps. No gem5 or plotting package needed."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from grid import grid, MODES as GRID
from run_local import MODES, PAIRS, HERE

DATA = HERE / "data"
EXTRA = "orig,local,bucket,rr,tie"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def load(folder, modes, pairs, cycles, prior, common, main_batch=False):
    meta = json.loads((folder / 'inputs.json').read_text())
    inp = meta['inputs']
    path = folder / 'points.csv'
    check(digest(path) == meta['points_sha256'], path)
    for name, expected in meta['source_sha256'].items():
        check(digest(HERE.parent / name) == expected, name)
    for name, expected in inp['sha256'].items():
        check(common.setdefault(name, expected) == expected, name)
    check(inp['ticks'] == 333 and inp['warm'] == 8192 and inp['cycles'] == cycles
          and inp['config_revision'] == '75a728493db9849fbc2efb26d82d9e2a7af7c9b0'
          and meta['modes'] == list(modes) and meta['prior_matches'] == prior, folder)
    policies = {'fixed': [72, 72]}
    if main_batch:
        policies['borrow'] = [72, 64]
    check(inp['policies'] == policies and inp['pairs'] == list(pairs), folder)
    expected = {(p if pol == 'borrow' else p+'-fixed', m)
                for p in pairs for pol in policies for m in modes}
    rows = read(path)
    result = {(r['case'], r['mode']): r for r in rows}
    check(len(rows) == meta['checked_cases'] == len(result) and result.keys() == expected, path)
    for (case, mode), r in result.items():
        ref = result[case, 'orig']
        check(r['policy'] == ('fixed' if case.endswith('-fixed') else 'borrow')
              and int(r['cycles']) == cycles and round(int(r['retired']) / cycles, 6) == float(r['ipc']), case)
        for key in ('t0', 't1', 'ipc'):
            check(round(100*(float(r[key])/float(ref[key])-1), 5) == float(r[key+'_pct']), (case,key))
        for t in (0, 1):
            q = [int(r[f'q{i}_t{t}']) for i in range(1,5)]
            check(min(q)>0 and sum(q)==int(r[f't{t}'])>int(r[f'overlap{t}']), (case,t))
        check(int(r['lag_changed']) == 0, (case,mode,'feedback changed'))
        if mode == 'lag':
            check(dict(r,mode='local') == result[case,'local'], (case,'lag/local mismatch'))
    return result


def compare(main, longer, short):
    old = {(r['case'],r['mode']):r for r in read(HERE.parent/'xs_arb/data/pressure.csv')
           if r['cycles']=='262144'}
    both = old.keys() & main.keys()
    check(Counter(m for c,m in both)=={'orig':11,'rr':11,'tie':11}, 'prior coverage')
    for key in both:
        a,b = old[key],main[key]
        for col in a.keys() & b.keys() - {'ipc_pct','t0_pct','t1_pct'}:
            check(a[col]==b[col],(key,col))
        if key[1]=='orig':
            check(b['trace_sha256']==old[key[0],'stock']['trace_sha256'],key)
    shared = longer.keys() & short.keys()
    check(Counter(m for c,m in shared)=={'orig':28,'bucket':28,'local':28,'rr':28,'lag':7},'window coverage')
    for key in shared:
        for t in (0,1):
            check(short[key][f't{t}']==longer[key][f'q1_t{t}'],(key,t))
    print('Prior matches',len(both),'including 11 stock/orig trace checks. Short vs Q1',len(shared),'pairs.')
    print('Largest short vs full IPC differences in percentage points')
    for k in sorted(shared,key=lambda k: (-abs(float(short[k]['ipc_pct'])-float(longer[k]['ipc_pct'])), k))[:5]:
        print(*k,short[k]['ipc_pct'],longer[k]['ipc_pct'])


def stats(suites, dest):
    rows = []
    for name, table in suites:
        for mode in MODES:
            group = [r for (c,m),r in table.items() if m==mode]
            if not group:
                continue
            v = [float(r['ipc_pct']) for r in group]
            rows.append(dict(suite=name, mode=mode, n=len(v), min_pct=min(v),
                             median_pct=round(median(v),5), max_pct=max(v),
                             lt_m10=sum(x < -10 for x in v), gt10=sum(x > 10 for x in v),
                             min_case=group[v.index(min(v))]['case'], max_case=group[v.index(max(v))]['case'],
                             conflicts=sum(int(r['conflicts']) for r in group),
                             different=sum(int(r['different']) for r in group)))
    with (dest/'summary.csv').open('w') as f:
        writer = csv.DictWriter(f,fieldnames=rows[0].keys(),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def plot(short, longer, dest):
    # Standalone SVG. Colors use a common scale, with a neutral cell at zero.
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1040 714">',
             '<rect width="1040" height="714" fill="white"/>',
             '<g font-family="Source Han Sans CN, sans-serif" fill="#18354b">']
    def label(x,y,s,size=15,anchor='start',weight=400):
        parts.append(f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}">{s}</text>')
    def rect(x,y,w,h,c):
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="{c}"/>')
    def color(v):
        base = (184,63,20) if v<0 else (0,113,117)
        k = min(abs(v)/35,1)
        return '#'+''.join(f'{round(a*k+b*(1-k)):02x}' for a,b in zip(base,(240,243,246)))
    label(24,36,'相同 ROB 预留下，改变 LD 间隔就可能翻转仲裁收益',23,weight=700)
    label(24,64,'固定 72/72  ·  前 65,536 拍总 IPC 相对原评分的变化  ·  每格一个程序对',15)
    for i,v in enumerate([-35,-20,-10,0,10,20,35]):
        rect(706+43*i,21,41,16,color(v))
        label(726+43*i,56,f'{v:+d}%' if v else '0',13,'middle')
    for j,title in enumerate(['A(N) / B(N)','A(N) / B(192)','B(192) / A(N)']):
        y=100+122*j
        label(24,y,title,16,weight=700)
        for i,n in enumerate(range(152,217,2)):
            x=144+26*i
            if i%2==0:
                label(x+12,y,str(n),13,'middle')
            if j and n==192:
                label(x+12,y+54,'—',14,'middle')
                continue
            c=[f'a{n}-b{n}',f'a{n}-b192',f'b192-a{n}'][j]+'-fixed'
            for k,m in enumerate(('local','bucket','rr')):
                if not i:
                    label(123,y+28+28*k,m,16,'end')
                v=float(short[c,m]['ipc_pct'])
                parts.append(f'<g><title>{c} {m} {v:+.2f}%</title>')
                rect(x,y+9+28*k,24,26,color(v))
                parts.append('</g>')
    label(24,467,'N 为相邻 LD 间指令数，步长 2。横线表示网格未单列 N=192 的交叉组合。色阶在 ±35% 截断。',14)
    label(24,512,'同样是分档仲裁，首段收益有时无法持续',21,weight=700)
    label(24,540,'下表为长窗每 65,536 拍两线程退休 LD 总量相对原评分的变化',15)
    for i,title in enumerate(['第 1 段','第 2 段','第 3 段','第 4 段','完整长窗']):
        label(355+i*143,570,title,15,'middle')
    for i,(c,m) in enumerate([('a202-b192-fixed','bucket'),('a206-b206-fixed','bucket'),('a206-b206-fixed','local'),('a160-b160-fixed','local')]):
        y=578+31*i
        label(24,y+19,c[:-6]+'  /  '+m,15)
        def work(mode,part):
            return sum(int(longer[c,mode][part+f't{t}']) for t in (0,1))
        for j,p in enumerate(['q1_','q2_','q3_','q4_','']):
            v=100*(work(m,p)/work('orig',p)-1)
            x=355+143*j
            rect(x-68,y,135,27,'#f1f4f6')
            rect(x-65,y+3,6,21,color(v))
            label(x,y+19,f'{v:+.2f}%',15,'middle',700 if j==4 else 400)
    (dest/'sensitivity.svg').write_text('\n'.join(parts+['</g></svg>','']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=Path, help='directory containing local, local-extend and local-grid')
    parser.add_argument('--out', type=Path, help='write both derived files in this directory')
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(exist_ok=True, parents=True)
    root, extension, sweep = ((args.runs / name for name in ('local', 'local-extend', 'local-grid'))
                              if args.runs else (DATA, DATA/'extend', DATA/'grid'))
    common = {}
    main = load(root, MODES, PAIRS, 262144, 33, common, main_batch=True)
    extra_pairs = json.loads((DATA/'extend/inputs.json').read_text())['inputs']['pairs']
    check(len(extra_pairs)==21,'extended cases')
    extra = load(extension, EXTRA.split(','), extra_pairs, 262144, 0, common)
    short = load(sweep, GRID.split(','), list(grid()), 65536, 0, common)
    check(main.keys().isdisjoint(extra),'long suite overlap')
    longer = main | extra
    compare(main,longer,short)
    stats([('grid',short)]+[(p,{k:r for k,r in longer.items() if r['policy']==p}) for p in ('fixed','borrow')], args.out or DATA)
    plot(short,longer, args.out or HERE)
