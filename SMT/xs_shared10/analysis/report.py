"""Build a standalone comparison from both audited A+A runs."""
import csv
import json
import math
from statistics import geometric_mean
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT.parent / 'xs_shared8/results'
NEW = ROOT / 'results'
GROUPS = {'overall_avg': '总体', 'int_avg': 'INT', 'fp_avg': 'FP'}


def read(path):
    with path.open() as src:
        rows = list(csv.DictReader(src))
    by_name = {r['benchmark']: r for r in rows}
    if len(by_name) != len(rows) or len(rows) != 32:
        raise ValueError(path)
    return by_name


def colored(value):
    style = 'up' if value >= 0 else 'down'
    return f'<td class="{style}">{value:+.2f}%</td>'


def build():
    for name in ['scores.csv', 'points.csv', 'metrics.csv']:
        if (OLD / 'base' / name).read_bytes() != (NEW / 'base' / name).read_bytes():
            raise ValueError('5+5 mismatch in ' + name)
    scores = [read(d / 'score-delta.csv') for d in (OLD, NEW)]
    metrics = [read(d / 'metrics.csv') for d in (NEW / 'base', OLD / 'candidate', NEW / 'candidate')]
    lanes = read(NEW / 'lanes/metrics.csv')
    if any(rows.keys() != lanes.keys() for rows in scores + metrics):
        raise ValueError('inconsistent benchmark sets')
    for d, run_id in [(OLD, '49516303739'), (NEW, '49713957726')]:
        audit = json.loads((d / 'candidate/audit.json').read_text())
        if audit['metadata']['workflow_run_id'] != run_id or audit['slices'] != 148:
            raise ValueError(d)
    rows = []
    summary = []
    details = []
    for name in scores[1]:
        a, b = (s[name] for s in scores)
        for col in ['coverage', 'score_base', 'time_base']:
            if a[col] != b[col]:
                raise ValueError((name, col))
        base, eight, ten = map(float, (a['score_base'], a['score_candidate'], b['score_candidate']))
        pct = 100 * (ten / base - 1)
        row = {'benchmark': name, 'fixed': base, 'shared8': eight, 'shared10': ten,
               'shared8_vs_fixed_pct': float(a['score_pct']), 'shared10_vs_fixed_pct': pct,
               'shared10_vs_shared8_pct': 100 * (ten / eight - 1)}
        for stage in ['decode', 'rename', 'dispatch']:
            full = sum(float(lanes[name][f'{stage}_{10-i}_{i}_pct']) for i in range(6))
            if not math.isclose(full, float(metrics[2][name][stage+'_w10_pct'])):
                raise ValueError((stage, name))
            for label, values in zip(['fixed', 'shared8', 'shared10'], metrics):
                row[stage + '_' + label] = float(values[name][stage+'_mean'])
            for key in ['gt5_pct', 'both_gt5_pct', 'excess5_per_cycle']:
                row[stage + '_' + key] = float(lanes[name][stage+'_'+key])
        rows.append(row)
        line = ('<tr><th>' + escape(GROUPS.get(name, name)) + '</th>' +
                ''.join(f'<td>{v:.3f}</td>' for v in (base, eight, ten)) +
                ''.join(colored(row[k]) for k in ['shared8_vs_fixed_pct', 'shared10_vs_fixed_pct',
                                                  'shared10_vs_shared8_pct']) + '</tr>')
        if name in GROUPS:
            summary.append((list(GROUPS).index(name), line))
            continue
        details.append((pct, line))
    by_name = {r['benchmark']: r for r in rows}
    int_end = list(by_name).index('int_avg')
    fp_end = list(by_name).index('fp_avg')
    groups = {'int_avg': rows[:int_end], 'fp_avg': rows[int_end+1:fp_end]}
    groups['overall_avg'] = groups['int_avg'] + groups['fp_avg']
    if [len(g) for g in groups.values()] != [12, 17, 29]:
        raise ValueError('unexpected SPEC06 groups')
    for name, group in groups.items():
        for arm in ('fixed', 'shared8', 'shared10'):
            if not math.isclose(geometric_mean(r[arm] for r in group), by_name[name][arm]):
                raise ValueError((name, arm))
    with (NEW / 'three-way.csv').open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator='\n')
        w.writeheader()
        w.writerows(rows)
    avg = next(r for r in rows if r['benchmark'] == 'overall_avg')
    stages = []
    for key, label in [('decode', 'Decode'), ('rename', 'Rename'), ('dispatch', 'Dispatch')]:
        stages.append('<tr><th>' + label + '</th>' +
                      ''.join(f'<td>{avg[key+"_"+arm]:.3f}</td>' for arm in ['fixed','shared8','shared10']) +
                      ''.join(f'<td>{avg[key+"_"+v]:.2f}%</td>' for v in ['gt5_pct','both_gt5_pct']) +
                      f'<td>{avg[key+"_excess5_per_cycle"]:.3f}</td></tr>')
    template = (ROOT / 'analysis/template.html').read_text()
    for key, lines in [('SUMMARY', [s for _, s in sorted(summary)]),
                       ('DETAILS', [s for _, s in sorted(details, reverse=True)]), ('STAGES', stages)]:
        template = template.replace('@@' + key + '@@', '\n'.join(lines))
    if '@@' in template:
        raise ValueError('unexpanded template')
    (ROOT / 'index.html').write_text(template)


if __name__ == '__main__':
    build()
