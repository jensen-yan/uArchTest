"""Build the offline SPEC06 SMT comparison after both audits pass."""
import csv
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULT = ROOT / 'results'
STAGES = ('decode', 'rename', 'dispatch')


def load(name):
    with (RESULT / name).open() as src:
        return {row['benchmark']: row for row in csv.DictReader(src)}


def build():
    scores = load('score-delta.csv')
    base, candidate, split = [load(name + '/metrics.csv') for name in ('base', 'candidate', 'lanes')]
    if not scores.keys() == base.keys() == candidate.keys() == split.keys() or len(scores) != 32:
        raise ValueError('inconsistent benchmark sets')
    rows = []
    groups = {'INT': list(scores)[:list(scores).index('int_avg')],
              'FP': list(scores)[list(scores).index('int_avg')+1:list(scores).index('fp_avg')]}
    if [len(members) for members in groups.values()] != [12, 17]:
        raise ValueError('unexpected SPEC06 groups')
    for key, row in scores.items():
        group = next((g for g, members in groups.items() if key in members), 'summary')
        def values(source, *names):
            return [float(source[key][n]) for n in names]
        stages = {}
        for s in STAGES:
            stages[s] = (values(base, s+'_mean', s+'_gt8_pct') +
                         values(candidate, s+'_mean', s+'_t2_pct') +
                         values(split, s+'_4_4_pct', s+'_8_0_pct', s+'_gt5_pct', s+'_both_gt5_pct', s+'_6_2_pct',
                                s+'_7_1_pct', s+'_5_3_pct') + values(candidate, s+'_w8_pct'))
            m = stages[s]
            if not math.isclose(m[4] + m[5] + sum(m[8:11]), m[11]) or not 0 < m[11] <= 100:
                raise ValueError(f'{key}: inconsistent {s} full-width share')
        rows.append(dict(name=key, group=group, score=values(scores,'score_base','score_candidate','score_pct'),
                         stages=stages))
    data = json.dumps(rows, allow_nan=False, separators=(',',':')).replace('<',r'\u003c')
    (ROOT/'index.html').write_text((ROOT/'analysis/template.html').read_text().replace('@@ROWS@@', data))


if __name__ == '__main__':
    build()
