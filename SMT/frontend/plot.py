#!/usr/bin/env python3
"""Draw the four panels from summary.csv. Only the plot needs matplotlib."""
import csv
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt

from analyze import config


def draw(folder):
    with (folder / "summary.csv").open() as f:
        rows = {config(row): row for row in csv.DictReader(f)}

    def series(test, peer, m, location):
        return sorted((n, r) for (t, n, p, x, loc, shared), r in rows.items()
                      if (t, p, x, loc, shared) == (test, peer, m, location, 0))

    def extract(data, field):
        return [float(r[field]) for _, r in data]

    def curve(ax, data, label, color, mark):
        x = [n for n, _ in data]
        ax.plot(x, extract(data, "primary"), mark + "-", label=label, color=color, ms=4, lw=1.6)
        ax.fill_between(x, extract(data, "q1"), extract(data, "q3"), color=color, alpha=0.16)

    def ring(m):
        return series("itlb", "itlb", m, "smt") if m else series("itlb", "idle", 1, "idle")

    colors = ("#136489", "#b65318", "#008170", "#7755b5", "#c74668")
    fig, axes = plt.subplots(2, 2, figsize=(12, 7.9), layout="constrained")
    fig.suptitle("Zen 4   |   EPYC 9684X   /   two hardware threads per core",
                 fontweight="bold", size=15)
    for ax in axes.flat:
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#d5dce5", lw=.6)
        ax.set_axisbelow(True)
        ax.tick_params(labelsize=9)

    ax = axes[0, 0]
    for i, (test, peer, m, loc, label) in enumerate((
            ("ras", "idle", 1, "idle", "Idle sibling"),
            ("ras", "ras", 48, "smt", "Sibling depth 48"),
            ("ras", "hold", 32, "smt", "Sibling holds 32"),
            ("flat", "ras", 48, "smt", "Flat calls + depth 48"))):
        curve(ax, series(test, peer, m, loc), label, colors[i], "o^x+"[i])
    ax.axvline(32, color="#758491", linestyle=":", lw=1)
    ax.set(xlim=(24, 40.5), ylim=(-.25, 8.6), xlabel="CALL / RET pairs per lap",
           ylabel="Mispredicted returns per lap", title="A   Nested return depth")
    ax.legend(frameon=False, fontsize=9)

    ax = axes[0, 1]
    for i, m in enumerate((0, 8, 16, 24, 32)):
        curve(ax, ring(m), f"M = {m}" if m else "Idle", colors[i], "o^sx+"[i])
    ax.axhline(.01, color="#758491", linestyle=":", lw=1)
    ax.set(yscale="log", xlim=(20, 81), ylim=(1e-6, 2), xlabel="Target pages (N)",
           ylabel="L1 ITLB miss events / site", title="B   Sibling instruction footprint")
    ax.legend(frameon=False, fontsize=9, ncol=2, loc="lower right")

    ax = axes[1, 0]
    sizes = range(0, 65, 8)
    ax.plot(sizes, [64 - m for m in sizes], "--", color="#758491", label="64 - M")
    for i, cutoff in enumerate((.005, .01, .05)):
        knee = [next(n for n, r in ring(m) if float(r["primary"]) >= cutoff) for m in sizes]
        ax.plot(sizes, knee, "o^s"[i] + "-", color=colors[i], ms=4, lw=1.5,
                label=f"At least {cutoff:g} miss / site")
    ax.set(xlabel="Sibling pages (M), 0 = idle", xticks=list(sizes),
           ylabel="First measured N crossing threshold", title="C   Asymmetric page pressure")
    ax.legend(frameon=False, fontsize=9)

    ax = axes[1, 1]
    names = ("JMP", "Jcc", "TEST/Jcc", "Pair 16+48", "Not taken")
    for i, test in enumerate(("jmp", "jcc", "testcc", "pair64", "nt")):
        gap = 2 if test == "nt" else 16
        idle = rows[test, gap, "idle", 1, "idle", 0]
        smt = rows[test, gap, test, gap, "smt", 0]
        for j, (r, key, lab) in enumerate(((idle, "primary", "Idle sibling"),
                                          (smt, "primary", "SMT target"),
                                          (smt, "core_body_per_cycle", "SMT sum (est.)"))):
            ax.bar(i + (j-1)*.25, float(r[key]), width=.23, color=colors[j], label=lab if not i else None)
    ax.set(xticks=list(range(len(names))), xticklabels=names, ylim=(0, 2.4),
           ylabel="Body branches / cycle", title="D   Hot branch chains, 128 sites")
    ax.legend(frameon=False, fontsize=9, ncol=3)
    fig.savefig(folder / "curves.png", dpi=155)


if __name__ == "__main__":
    draw(Path(sys.argv[1]))
