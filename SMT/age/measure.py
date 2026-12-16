#!/usr/bin/env python3
"""Measure IMUL recurrence cost under our own sibling workloads on Zen 4."""
import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import platform
import random
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import run
import generate as gen
from plans import Case

UNROLL = 12
LD = 'mov (%rdi),%rdi'
ALT = 'mov (%rsi),%rsi'
MUL = 'imul %r8,%r10'
SAT = 'imul $5,%r8,%r10'
PEERS = ['idle', 'mul', 'ready', 'muldep', 'add', 'fadd']
# All targets are four bytes. L is a load with an explicit zero displacement.
TARGET = {'M': 'imul %rax,%rdi', 'A': 'add $0,%rdi', 'L': '.byte 0x48,0x8b,0x7f,0x00'}
PLAN = {'sep': (range(8), 'MA'), 'open': (range(8), 'MA'),
        'fixed': (range(5), 'MAL'), 'pad': (range(0, 65, 8), 'MA')}
CAL = {'independent': SAT, 'serial': MUL, 'loadOnly': LD}


def segment(family, n, mode):
    target = [TARGET[mode]]
    if family == 'fixed':
        return (['lfence'] + [LD]*n + [ALT]*(4-n) + target
                + [LD]*(4-n) + [ALT]*n + [LD]*4)
    if family == 'pad':
        return ['lfence'] + [LD]*3 + ['nop']*n + target + [LD]*5 + ['nop']*(64-n)
    fence = ['lfence'] if family == 'sep' else []
    return fence + [LD]*n + target + [LD]*(8-n)


def kernels():
    for family, (positions, modes) in PLAN.items():
        for n in positions:
            for mode in modes:
                yield family+mode, n, segment(family,n,mode)*UNROLL
    for name, instruction in CAL.items():
        yield name, 0, [instruction]*192
    for op in PEERS[1:]:
        body = gen.WIDE[op]
        yield op, 192, [body[i % len(body)] for i in range(192)]


def build():
    out = HERE / 'build'
    out.mkdir(exist_ok=True)
    gen.WIDE['ready'] = [SAT]
    gen.kernels = kernels
    gen.main(out)
    run.PROBE = out / 'age'
    subprocess.run(['cc', '-O2', '-Werror', '-Wall', '-Wextra', '-mavx2', '-mclflushopt',
                    '-pthread', '-no-pie', '-I', out, ROOT/'native/probe.c', out/'kernels.S',
                    '-o', run.PROBE], check=True)
    with (out/'age.dis').open('w') as stream:
        subprocess.run(['objdump', '-d', '-M', 'intel', run.PROBE], stdout=stream, check=True)


def cases():
    for name in CAL:
        yield name, 0, 'idle'
    for family, (positions, modes) in PLAN.items():
        for n in positions:
            for mode in modes:
                for peer in (PEERS if family=='sep' else ['idle', 'mul', 'fadd']):
                    yield family+mode, n, peer


def sample(args):
    run.PROBE = HERE / 'build/age'
    pool = run.topology(1, [args.core])
    if len(pool) != 1 or args.controller in pool[0][0]:
        raise ValueError('need a socket 1 SMT pair and a separate controller')
    info = dict(tuple(s.strip() for s in line.split(':', 1)) for line in
                Path('/proc/cpuinfo').read_text().split('\n\n')[0].splitlines() if ':' in line)
    if [info[k] for k in ('vendor_id','cpu family','model')] != ['AuthenticAMD','25','17']:
        raise ValueError('raw counters validated on family 19h model 11h only')
    os.sched_setaffinity(0, {args.controller})
    work = list(cases())
    rng = random.Random(args.seed)
    files = [Path(__file__).resolve(), ROOT/'native/generate.py', ROOT/'native/probe.c',
             ROOT/'scripts/run.py', ROOT/'scripts/plans.py', run.PROBE,
             HERE/'build/kernels.S', HERE/'build/kernels.h', HERE/'build/age.dis']
    def inputs():
        return {str(p.relative_to(ROOT)): run.digest(p) for p in files}
    meta = dict(host=platform.node(), kernel=platform.release(), utc=run.stamp(),
                cpu={k: info[k] for k in ('model name','cpu family','model','stepping','microcode')},
                topology=pool, controller=args.controller, command=sys.argv, iterations=args.iters,
                seed=args.seed, repeats=args.repeats, warm_ms=args.warm_ms, pre_ms=args.pre_ms,
                compiler=subprocess.check_output(['cc','--version'], text=True).splitlines()[0],
                sha256=inputs(), cases=work)
    args.out.mkdir(parents=True)
    (args.out/'manifest.json').write_text(json.dumps(meta, indent=2)+'\n')
    with gzip.open(args.out/'age.dis.gz','wb') as stream:
        stream.write((HERE/'build/age.dis').read_bytes())
    errors = Counter()
    start = time.monotonic()
    with gzip.open(args.out/'samples.jsonl.gz','wt') as stream:
        for rep in range(args.repeats):
            rng.shuffle(work)
            for kind,n,peer in work:
                case = Case(kind,n,peer,0 if peer=='idle' else 192,'iq','hot',
                            'solo' if peer=='idle' else 'smt')
                for attempt in range(80):
                    setup = run.pick(pool,False,rep%2,rng,args.pre_ms)
                    if setup is None:
                        time.sleep(.05)
                        continue
                    row = run.run_one(case,setup,args.iters,args.seed,3.0,args.warm_ms)
                    row.update(repeat=rep,direction=rep%2,attempt=attempt+1)
                    if 'sample' in row and 'b' in row['sample']:
                        a,b = (row['sample'][k] for k in 'ab')
                        if b['end_ns']-b['start_ns'] > 1.01*(a['end_ns']-a['start_ns']):
                            row['reject'].append('duration')
                    print(json.dumps(row,separators=(',',':')), file=stream)
                    if not row['reject']:
                        break
                    errors.update(row['reject'])
                    if row.get('error') and 'Cannot schedule' not in row['error']:
                        raise RuntimeError(row['error'])
                else:
                    raise RuntimeError((case, errors))
            print(rep+1, '/', args.repeats, round(time.monotonic()-start,1), errors, flush=True)
    if inputs() != meta['sha256']:
        raise RuntimeError('inputs changed during measurement')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--core', type=int, default=133)
    p.add_argument('--controller', type=int, default=120)
    p.add_argument('--repeats', type=int, default=12)
    p.add_argument('--seed', type=int, default=90739)
    p.add_argument('--iters', type=int, default=60000)
    p.add_argument('--warm-ms', type=int, default=30)
    p.add_argument('--pre-ms', type=float, default=20)
    args = p.parse_args()
    if args.repeats % 2 or min(args.iters,args.repeats,args.warm_ms,args.pre_ms)<=0:
        p.error('use even number of repeats and positive counts')
    build()
    sample(args)
