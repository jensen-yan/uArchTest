#!/usr/bin/env python3
"""Plot medians and ranges from extra.csv (optional, needs matplotlib)."""
import csv
import os
import sys
from pathlib import Path

os.environ.setdefault('MPLCONFIGDIR', str(Path(__file__).resolve().parent / 'build/mpl'))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

plt.rcParams.update({'font.size': 10, 'font.family': 'DejaVu Sans', 'svg.fonttype': 'none',
                     'svg.hashsalt': 'zen4-age', 'axes.spines.top': False,
                     'axes.spines.right': False, 'axes.spines.left': False})
path = Path(sys.argv[1])
with (path / 'extra.csv').open() as f:
    rows = list(csv.DictReader(f))
fig, axes = plt.subplots(1, 3, figsize=(12, 3.6), sharey=True, layout='constrained')


def curve(i, family, control, peer, base, label, color, marker='o'):
    group = [r for r in rows if (r['family'], r['control'], r['peer'], r['base']) ==
             (family, control, peer, base)]
    x = [int(r['n']) for r in group]
    y = [float(r['median']) for r in group]
    lo = [float(r['min']) for r in group]
    hi = [float(r['max']) for r in group]
    ax = axes[i]
    ax.fill_between(x, lo, hi, color=color, alpha=.13, linewidth=0)
    ax.plot(x, y, marker=marker, ms=5, linewidth=2, color=color, label=label,
            linestyle='--' if marker != 'o' else '-', mfc='white' if marker != 'o' else color)
    ax.set_xticks(x)


blue, green, red = '#1C628B', '#007665', '#AE480D'
curve(0, 'sep', 'A', 'mul', 'idle', 'LFENCE · 6 IMUL chains', blue)
curve(0, 'sep', 'A', 'ready', 'idle', 'LFENCE · independent IMUL', red, 's')
curve(0, 'open', 'A', 'mul', 'idle', 'No LFENCE · 6 IMUL chains', green, '^')
curve(1, 'fixed', 'L', 'mul', 'fadd', 'Control = load', blue)
curve(1, 'fixed', 'A', 'mul', 'fadd', 'Control = ADD', red, 's')
curve(2, 'pad', 'A', 'mul', 'idle', '6 IMUL chains', blue)
curve(2, 'pad', 'A', 'fadd', 'idle', 'Vector ADD', green, '^')
for ax, title, xlabel in zip(axes, ['Vary the dependent prefix', 'Fix the target offset',
                                    'Keep three dependent loads'],
                             ['Preceding dependent loads', 'Dependent loads in first four',
                             'Preceding NOPs (64 total)']):
    ax.set_title(title, loc='left', fontsize=12, weight='bold', pad=12)
    ax.tick_params(length=0, pad=5)
    ax.spines['bottom'].set_visible(False)
    ax.grid(axis='y', color='#DDE3E8')
    ax.set_xlabel(xlabel, labelpad=9)
    ax.legend(frameon=False, loc='upper left' if ax == axes[2] else 'upper right', fontsize=8.5)
axes[0].set_ylabel('Extra cycles per segment')
fig.savefig(path / 'curves.svg', metadata={'Date': None})
