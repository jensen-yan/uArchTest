#!/usr/bin/env python3
"""Audit linked code and accepted runs, then compute paired per-segment costs."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
from statistics import median, quantiles

import measure as m


def require(ok, *detail):
    if not ok:
        raise ValueError(detail)


def check_code(path, meta):
    dis = gzip.decompress((path/'age.dis.gz').read_bytes())
    require(hashlib.sha256(dis).hexdigest() == meta['sha256']['age/build/age.dis'], 'objdump')
    pattern = r'^([0-9a-f]+) <probe_(\w+)_(\d+)>:\n([^\n]+(?:\n[ \t]+[^\n]+)*)'
    loops = {}
    opcodes = {m.LD: '488b3f', m.ALT: '488b36', 'lfence': '0faee8', 'nop': '90',
               m.TARGET['M']: '480faff8', m.TARGET['A']: '4883c700', m.TARGET['L']: '488b7f00',
               m.MUL: '4d0fafd0', m.SAT: '4d6bd005'}
    for addr, kind, n, block in re.findall(pattern, dis.decode(), re.M):
        key = kind, int(n)
        lines = [line.strip().split('\t') for line in block.splitlines()]
        ins = [(int(a[:-1], 16), code.replace(' ', ''), ''.join(op.split()))
               for a, code, op in (line for line in lines if len(line) == 3)]
        j, = [i for i, (_, _, op) in enumerate(ins) if op.startswith('jne')]
        start = int(ins[j][2][3:].split('<')[0], 16)
        require(int(addr, 16) % 64 == start % 64 == 0 and ins[j-1][2] == 'decrcx', key, 'loop')
        require(ins[4][2] == 'moveax,0x1', key, 'identity multiplier')
        body = [(code, op) for pc, code, op in ins[:j-1] if pc >= start]
        require(len(body) == len([i for i in lines if start <= int(i[0][:-1], 16) < ins[j-1][0]]),
                key, 'undecoded bytes')
        loops[key] = len(body)+2
        if kind in m.PEERS:
            peer = {'mul': ['imul'+r+',r8' for r in ('rax', 'r9', 'r10', 'r11', 'rdi', 'rsi')],
                    'ready': ['imulr10,r8,0x5'], 'muldep': ['imulr10,r8'],
                    'add': ['add'+r+',r8' for r in ('rax', 'r9', 'r10', 'r11', 'rdi', 'rsi')],
                    'fadd': [f'vaddpsymm{i},ymm1,ymm0' for i in range(2, 10)]}[kind]
            require([op for _, op in body] == peer*(192//len(peer)), key, 'peer')
        else:
            seq = ([m.CAL[kind]]*192 if kind in m.CAL else
                   m.segment(kind[:-1], int(n), kind[-1])*m.UNROLL)
            require([code for code, _ in body] == [opcodes[i] for i in seq], key, 'encoding')
            if kind.startswith('fixed'):
                require(all(body[i][0] == opcodes[m.TARGET[kind[-1]]] for i in range(5, len(body), 14)),
                        key, 'fixed position')
    expected = {(k, n) for k, n, _ in m.cases()} | {(p, 192) for p in m.PEERS[1:]}
    require(set(loops) == expected, 'missing or extra kernels', set(loops) ^ expected)
    return loops


def check_rows(path, meta, loops):
    keys = list(m.cases())
    require(keys == [tuple(key) for key in meta['cases']], 'plan changed')
    pair, llc = meta['topology'][0]
    accepted = defaultdict(dict)
    reasons = Counter()
    ghz, bracket, ins_delta = [], [], []
    rejected = 0
    with gzip.open(path/'samples.jsonl.gz', 'rt') as stream:
        for line in stream:
            r = json.loads(line)
            k, n, p = case = r['kind'], r['n'], r['peer']
            rep = r['repeat']
            require(case in keys and r['direction'] == rep % 2 and r['cpu'] == pair[rep % 2] and
                    r['peer_cpu'] == pair[1-rep % 2] and r['llc'] == llc, case, 'placement')
            require(all(r['pre_ns'][str(i)] < .015*r['pre_elapsed_ns'] and not
                        r['pre_ticks'][str(i)] for i in pair), case, 'busy precheck')
            require(r['mode'] == 'hot' and r['pmu'] == 'iq' and r['size'] == meta['iterations'] and
                    r['seed'] == meta['seed'], case, 'mode')
            errors = m.run.reject(r, 3.)
            a, b = (r.get('sample', {}).get(worker) for worker in 'ab')
            if b and b['end_ns']-b['start_ns'] > 1.01*(a['end_ns']-a['start_ns']):
                errors.append('duration')
            require(errors == r['reject'], case, 'filter changed')
            if errors:
                rejected += 1
                reasons.update(errors)
                continue
            require(a['cpu'] == r['cpu'] and (a['kind'], a['n']) == (k, n) and
                    a['body_insns'] == loops[k, n] and a['iters'] == meta['iterations'], case, 'T0')
            require((p == 'idle') == (b is None), case, 'peer presence')
            if b:
                require(b['cpu'] == r['peer_cpu'] and (b['kind'], b['n']) == (p, 192) and
                        b['body_insns'] == loops[p, 192] and b['iters'] % 64 == 0, case, 'T1')
                bracket.append((b['end_ns']-b['start_ns'])/(a['end_ns']-a['start_ns']))
            ghz.extend(w['cycles']/(w['end_ns']-w['start_ns']) for w in r['sample'].values())
            ins_delta.append(abs(a['insns']-a['body_insns']*a['iters']))
            require(rep not in accepted[case], case, 'duplicate', rep)
            units = a['iters']*(192 if k in m.CAL else m.UNROLL)
            cost = a['cycles']/units
            peer_rate = b['iters']*192/b['cycles'] if b else 0.
            accepted[case][rep] = cost, peer_rate, a['iq']/units, b['iq']/b['cycles'] if b else 0.
    require(set(accepted) == set(keys) and
            all(set(d) == set(range(meta['repeats'])) for d in accepted.values()), 'coverage')
    print(f'{len(loops)} loops, {len(keys)} conditions x {meta["repeats"]} repetitions')
    print(f'{rejected} rejected, overlapping reasons {dict(reasons)}')
    print(f'GHz {min(ghz):.4f}..{max(ghz):.4f}, max T1/T0 {max(bracket):.6f}, '
          f'max T0 count difference {max(ins_delta)}')
    return accepted


def stats(values):
    q1, _, q3 = quantiles(values, n=4, method='inclusive')
    return {'median': median(values), 'q1': q1, 'q3': q3,
            'dir0': median(values[::2]), 'dir1': median(values[1::2]),
            'min': min(values), 'max': max(values)}


def summarize(accepted):
    points, extra = [], []

    def costs(kind, n, peer):
        rows = accepted[kind, n, peer]
        return [rows[rep][0] for rep in range(len(rows))]
    for k, n, p in m.cases():
        rows = accepted[k, n, p].values()

        def column(i):
            return median(v[i] for v in rows)
        points.append(dict(kind=k, n=n, peer=p, unit='cy/op' if k in m.CAL else 'cy/segment',
                           **stats(costs(k, n, p)), peer_ops_per_cy=column(1) if p != 'idle' else '',
                           t0_iq_per_unit=column(2), t1_iq_per_cy=column(3) if p != 'idle' else ''))
        if k in m.CAL or not k.endswith('M') or p == 'idle':
            continue
        family = k[:-1]
        for control in m.PLAN[family][1][1:]:
            for baseline in (['idle', 'fadd'] if p == 'mul' else ['idle']):
                quartet = [costs(family+t, n, b) for b in [p, baseline] for t in ['M', control]]
                delta = [(x-y)-(u-v) for x, y, u, v in zip(*quartet)]
                extra.append(dict(family=family, n=n, peer=p, control=control, base=baseline,
                                  **stats(delta)))
    return points, extra


def describe(points, extra):
    latency = next(r['median'] for r in points if r['kind'] == 'loadOnly')
    for family, control in [('sep', 'A'), ('open', 'A'), ('fixed', 'L'), ('pad', 'A')]:
        for base in ['idle', 'fadd']:
            rows = [r for r in extra if (r['family'], r['control'], r['peer'], r['base'])
                    == (family, control, 'mul', base)]
            print(family, control, base, *(f"{r['median']:.3f}" for r in rows))
            if family == 'sep' and base == 'idle':
                horizon = rows[0]['median']
                error = max(abs(r['median'] - max(0, horizon-r['n']*latency)) for r in rows[1:])
                print(f'  D={latency:.4f}, H={horizon:.4f}, max absolute error n=1..7: {error:.4f}')
                print('  max difference between directions:',
                      f"{max(abs(r['dir0']-r['dir1']) for r in rows):.4f}")


def write_csv(filename, rows):
    with filename.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('path', type=Path)
    args = p.parse_args()
    meta = json.loads((args.path/'manifest.json').read_text())
    loops = check_code(args.path, meta)
    samples = check_rows(args.path, meta, loops)
    points, extra = summarize(samples)
    write_csv(args.path/'points.csv', points)
    write_csv(args.path/'extra.csv', extra)
    describe(points, extra)
