"""Regenerate the figures from audited summary CSVs. No benchmark is run."""
import argparse
import csv
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.ticker import PercentFormatter, MaxNLocator

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "summary"
DEST = ROOT / "data" / "figures"
NAVY, BLUE, TEAL, RED, GOLD, PURPLE = (
    "#183249", "#2966b4", "#087d75", "#ca5130", "#ab7415", "#7855a1")
PALETTE = (BLUE, TEAL, RED, PURPLE)
plt.rcParams.update({
    "font.size": 10, "font.family": "DejaVu Sans", "text.color": NAVY,
    "axes.labelcolor": NAVY, "xtick.color": NAVY, "ytick.color": NAVY,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.spines.left": False, "axes.spines.bottom": False,
    "xtick.major.size": 0, "ytick.major.size": 0, "xtick.major.pad": 6,
    "legend.frameon": False, "legend.fontsize": 9, "legend.handlelength": 1.7,
    "grid.alpha": .62, "grid.color": "#d5e0e6", "axes.axisbelow": True,
    "axes.titleweight": "bold", "axes.titlepad": 11, "axes.titlesize": 12,
})


def read(name):
    path = DATA / (name + ".csv") if isinstance(name, str) else name
    with path.open() as f:
        return list(csv.DictReader(f))


def choose(rows, **filters):
    out = [r for r in rows if all(r[k] == str(v) for k, v in filters.items())]
    if not out:
        raise ValueError(f"no points matching {filters}")
    return out


def nums(rows, key):
    return [float(r[key]) for r in rows]


def panel(ax, title, x="", y="", grid="y"):
    ax.set_title(title, loc="left")
    ax.set(xlabel=x, ylabel=y)
    ax.grid(axis=grid)


def save(fig, name):
    DEST.mkdir(parents=True, exist_ok=True)
    fig.savefig(DEST / (name + ".png"), dpi=155, bbox_inches="tight", pad_inches=.16)
    plt.close(fig)


def line(ax, rows, label, color, style="-", marker="o", field="ns", band=True):
    rows = sorted(rows, key=lambda r: int(r["n"]))
    x = nums(rows, "n")
    if band:
        ax.fill_between(x, nums(rows, field+"_q25"), nums(rows, field+"_q75"),
                        color=color, alpha=.15, linewidth=0)
    ax.plot(x, nums(rows, field), style, color=color, marker=marker, ms=3.3,
            lw=1.7, label=label, alpha=.95)


def rob():
    fine, coarse = read("rob"), read("coarse")
    fig, axes = plt.subplots(2, 2, figsize=(12.1, 7.25), layout="constrained")
    a, b, c, d = axes.flat
    panel(a, "A   Two cold loads with mixed fillers", "Fillers between loads", "ns / pair")
    for peer, label, color in [("idle", "Solo", BLUE), ("pause", "Sibling PAUSE", TEAL),
                                ("add", "Sibling ADD", RED)]:
        line(a, choose(coarse, kind="rob", peer=peer), label, color)
    line(a, choose(coarse, kind="serial", peer="idle"), "Serialized, solo", PURPLE, "--", None)
    a.set(ylim=(103, 327), xlim=(-4, 389), xticks=[0, 80, 160, 240, 320, 384])
    a.legend(loc="upper left", ncol=2)
    panel(b, "B   Waiting for retire tokens", "Fillers between loads", "Fraction of cycles")
    for peer, label, color in [("idle", "Solo", BLUE), ("pause", "Sibling PAUSE", TEAL)]:
        # The isolated token-stall peak immediately before the time jump
        # disappears if only the coarse grid is drawn.
        grid = {r["n"]: r for r in choose(coarse, kind="rob", peer=peer)}
        grid.update({r["n"]: r for r in choose(fine, kind="rob", peer=peer)})
        line(b, grid.values(), label, color, marker=None, field="rob", band=False)
    b.set(xlim=(-4, 389), ylim=(0, 1.04), xticks=[0, 80, 160, 240, 320, 384])
    b.yaxis.set_major_formatter(PercentFormatter(1))
    b.legend(loc="upper left", ncol=2)
    for ax in [a, b]:
        for v in [158, 318]:
            ax.axvline(v, color=NAVY, lw=1, alpha=.45, ls=":", zorder=0)
    for ax, n, title, lines in [
        (c, 158, "C   Same physical core",
         [("rob", "smt", "pause", 16, "PAUSE"), ("split", "smt", "add", 192, "Split + ADD"),
          ("rob", "smt", "hold_rob", 0, "Burst 0"), ("rob", "smt", "hold_rob", 140, "Burst 140")]),
        (d, 318, "D   Solo and a busy core in the same L3",
         [("rob", "solo", "idle", 0, "Solo"), ("split", "solo", "idle", 0, "Split, solo"),
          ("rob", "other", "add", 192, "Other core ADD")])]:
        panel(ax, title, "Fillers between loads", "ns / pair")
        ax.axvspan(n-1, n, color=NAVY, alpha=.09, lw=0)
        for i, (kind, place, peer, m, label) in enumerate(lines):
            rows = choose(fine, kind=kind, place=place, peer=peer, m=m)
            line(ax, [r for r in rows if n-11 <= int(r["n"]) <= n+10],
                 label, PALETTE[i], marker="os^D"[i])
        ax.set(ylim=(104, 324), xlim=(n-10.5, n+9.5), xticks=[n+k for k in [-10,-6,0,4,8]])
        ax.annotate(f"{n-1} → {n}", (n-.5, 202), xytext=(n+1.2, 200),
                    color=NAVY, fontsize=9, arrowprops=dict(arrowstyle="-", color=NAVY))
        ax.legend(loc="upper left", ncol=2)
    save(fig, "rob")


def tail():
    points, cuts = read("rob_tail"), read("rob_tail_cuts")
    fig, axes = plt.subplots(2, 2, figsize=(12.2, 7.2), layout="constrained")
    for j, (place, label, mid) in enumerate([("smt", "Sibling PAUSE", 158),
                                             ("solo", "Solo", 318)]):
        a, b = axes[:,j]
        panel(a, f"{'AB'[j]}   {label}", "Extra fillers K after B", "First N at threshold")
        rows = sorted([r for r in choose(cuts, place=place) if r["k"]], key=lambda r: int(r["k"]))
        for key, leg, color, mrk in [("stall20","Retire stalls ≥20%",RED,"s"),
                                      ("n50","Pair time crosses midpoint",BLUE,"o")]:
            a.plot(nums(rows, "k"), nums(rows, key), marker=mrk, lw=1.8, ms=5,
                   color=color, label=leg)
        a.set(ylim=(mid-33,mid+6), xticks=[0,1,4,8,16,24])
        a.legend(loc="lower left")
        panel(b, f"{'CD'[j]}   Move B, keep {mid+4} fillers in total", "Fillers N before B",
              "ns / pair")
        for kind, leg, color in [(f"total{mid+4}", "Fixed total", TEAL), ("tail0", "K = 0", BLUE)]:
            rows = choose(points, kind=kind, pmu="rob", place=place)
            line(b, [r for r in rows if mid-12 <= int(r["n"]) <= mid+4], leg, color)
        b.set(ylim=(120,268), xticks=range(mid-12,mid+5,2))
        b.legend(loc="upper left")
    save(fig, "rob_tail")


def contention():
    rows = read("contention_by_thread")
    probes = [("add","idle"), ("add","add"), ("add","dep"), ("add","muldep"),
              ("add","mul"), ("mul","add"), ("mul","fma"), ("mul","idle")]
    labels = ["ADD alone","ADD + ADD","ADD + serial ADD","ADD + serial IMUL",
              "ADD + IMUL","IMUL + ADD","IMUL + FMA","IMUL alone"]
    vals = [choose(rows, kind=k, place="solo" if p=="idle" else "smt", peer=p, side="A")[0]
            for k,p in probes]
    fig, (a,b) = plt.subplots(1,2,figsize=(11.6,4.4),layout="constrained", sharey=True)
    panel(a,"A   Throughput of the first worker","Relative to solo",grid="x")
    panel(b,"B   Its stalls for integer scheduler 1","Fraction of cycles",grid="x")
    for ax, key, color in [(a,"rel", BLUE),(b,"sch1", RED)]:
        ys = range(len(vals))
        data = nums(vals,key)
        ax.barh(ys, data, height=.59, color=color)
        ax.set(yticks=ys, yticklabels=labels, ylim=(len(vals)-.4,-.6),
               xlim=(0,1.19 if ax == a else .59))
        ax.xaxis.set_major_formatter(PercentFormatter(1))
        for i, v in enumerate(data):
            ax.text(v+(.019 if ax==a else .009),i,f"{v:.1%}",va="center",fontsize=9)
    save(fig, "contention")


def dispatch():
    widths, rates = read("widths"), read("rates")
    fig, (a, b) = plt.subplots(1, 2, figsize=(12.2, 4.5), layout="constrained")
    panel(a, "A   Short XOR loop with different peers", "Fraction of target cycles", grid="x")
    peers = ("idle", "pause", "dep", "zero", "add", "fence")
    rows = [choose(widths, kind="zero", peer=p, place="solo" if p=="idle" else "smt",
                   side="A")[0] for p in peers]
    idx = list(range(len(rows)))
    for j, (k, title, color) in enumerate([("edge_ge1", "Any dispatch", BLUE),
                                            ("ge6", "6+ ops", TEAL), ("rise1", "Rising edge", RED)]):
        a.barh([i+(j-1)*.23 for i in idx], nums(rows, k), .205, label=title, color=color)
    a.set(yticks=idx, yticklabels=["Solo", "PAUSE", "Serial ADD", "XOR", "ADD", "LFENCE"],
          xlim=(0, 1.035), ylim=(5.65, -1.18))
    a.xaxis.set_major_formatter(PercentFormatter(1))
    a.legend(loc="upper center", ncol=3)
    pair_names = [("add", "mul"), ("zero", "zero"), ("mul", "mul"), ("add", "loads"),
                  ("add", "fadd"), ("add", "dep"), ("mul", "fma"), ("dep", "dep")]
    labels = ["ADD + IMUL", "XOR + XOR", "IMUL + IMUL", "ADD + LD", "ADD + FADD",
              "ADD + serial ADD", "IMUL + FMA", "Serial ADD × 2"]
    panel(b, "B   Work rate relative to running alone", "Sum of two normalized rates", grid="x")
    rows = [choose(rates, kind=k, peer=p, place="smt")[0] for k,p in pair_names]
    x, y = nums(rows, "a_rel"), nums(rows, "b_rel")
    idx = list(range(len(rows)))
    b.barh(idx, x, color=BLUE, height=.65, label="First thread")
    b.barh(idx, y, left=x, color=TEAL, height=.65, label="Second thread")
    b.axvline(1, ls="--", color=NAVY, lw=1, zorder=0)
    for i, z in enumerate(nums(rows, "weighted_speedup")):
        b.text(z+.035, i, f"{z:.2f}", va="center", fontsize=9,
               bbox=dict(facecolor="white", edgecolor="none", pad=.5))
    b.set(xlim=(0, 2.26), ylim=(7.6, -1.45), yticks=idx, yticklabels=labels)
    b.legend(loc="upper center", ncol=2)
    save(fig, "dispatch")


def limits():
    data = read("limits")
    fig, axes = plt.subplots(3, 3, figsize=(12.7, 9), layout="constrained")
    for ax, (kind,label) in zip(axes.flat, [
            ("st", "Stores, same line"), ("mask", "KADDW"), ("ld", "Independent loads"),
            ("int", "Integer LEA"), ("fp", "Vector VPADDQ"), ("lddep", "Dependent loads"),
            ("iq", "Dependent LEA"), ("iqmul", "Dependent IMUL"), ("fpiq", "Dependent VPADDQ")]):
        panel(ax, label, "Filler count", "ns / pair")
        for i, (place, peer, leg) in enumerate([("solo", "idle", "Solo"), ("smt","pause","PAUSE"),
                                                ("smt", "add", "ADD")]):
            line(ax, choose(data, kind=kind, place=place, peer=peer), leg, PALETTE[i])
        ax.set(ylim=(95, 310))
        ax.xaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
    axes[0,0].legend(ncol=3, loc="upper left", columnspacing=.9)
    save(fig, "limits")


def pressure():
    raw, cuts = read("pressure"), read("pressure_cuts")
    fig, axes = plt.subplots(3, 3, figsize=(13.4, 10.4), layout="constrained")
    cmap = LinearSegmentedColormap.from_list("pair", ["#123672","#3092a1","#fcf1cf","#e36a38","#9b2e31"])
    for ax, (kind,label) in zip(axes.flat, [
            ("rob","ROB mix"), ("st","Stores"), ("mask","KADDW"),
            ("int","Integer LEA"), ("fp","Vector VPADDQ"), ("ld","Independent loads"),
            ("iq","Dependent LEA"), ("fpiq","Dependent VPADDQ"), ("lddep","Dependent loads")]):
        ax.set_title(label, loc="left")
        cond = dict(kind=kind, place="smt", peer="hold_"+kind)
        data = choose(raw, **cond)
        ns = sorted({int(r["n"]) for r in data})
        ms = sorted({int(r["m"]) for r in data})
        grid = {(int(r["n"]), int(r["m"])):float(r["ns"]) for r in data}
        im = ax.imshow([[grid[n,m] for n in ns] for m in ms], vmin=125, vmax=260,
                       aspect="auto", interpolation="nearest", cmap=cmap, origin="lower")
        for r in choose(cuts, **cond):
            if r["n50"]:
                ax.plot(ns.index(int(r["n50"])), ms.index(int(r["m"])), "o",
                        ms=4.8, markeredgecolor=NAVY, markerfacecolor="white")
        ticks = sorted(set([*range(0,len(ns), max(1, len(ns)//4)), len(ns)-1]))
        if len(ticks)>2 and ticks[-1]-ticks[-2]<2:
            del ticks[-2]
        ax.set(xticks=ticks, xticklabels=[ns[i] for i in ticks], yticks=range(len(ms)),
               yticklabels=ms, xlabel="Target fillers N", ylabel="Peer burst M")
    fig.colorbar(im, ax=axes, shrink=.78, pad=.015, label="ns / cold load pair")
    save(fig, "pressure")


def xs():
    points = read(ROOT / "xs_policy/data/long/points.csv")
    delays = read(ROOT / "xs_recovery/events.csv")
    fig, (a, b) = plt.subplots(1, 2, figsize=(12.1, 4.2), layout="constrained")
    panel(a, "A   Work completed over 262,144 cycles", "Change from 176 / 176", grid="x")
    cases = [("weight-rng", "weight"), ("weight-rng", "rng"), ("weight-walk", "weight"),
             ("weight-walk", "walk"), ("walk-weight", "walk"), ("walk-weight", "weight")]
    ids = range(len(cases))
    policies = ["half","fixed","borrow","low"]
    names = ["176 / 176", "72 / 72", "72 / 64", "64 / 64"]
    for j in range(1,4):
        changes = []
        for pair, kernel in cases:
            work = {r["policy"]:int(r["work"]) for r in choose(points, pair=pair, kernel=kernel)}
            changes.append(work[policies[j]]/work["half"]-1)
        a.barh([i+(j-2)*.22 for i in ids], changes, .19, color=PALETTE[j], label=names[j])
    a.set(yticks=ids, yticklabels=["Weight + RNG   ·   weight","RNG",
          "Weight + walk   ·   weight","walk", "Walk + weight   ·   walk","weight"],
          ylim=(5.6,-1.23), xlim=(-.28,.27))
    a.xaxis.set_major_formatter(PercentFormatter(1))
    a.axvline(0, ymax=.88, color=NAVY, lw=.7)
    for y in (1.5,3.5):
        a.axhline(y, color="#c2d2de", lw=.6)
    a.legend(ncol=3, loc="upper center")
    panel(b, "B   Second load after the restart marker", "Fillers between loads", "Median cycles to ROB entry")
    for j, pol in enumerate(("half","fixed72","borrow","fixed64")):
        bars = [median(nums(choose(delays, policy=pol, gap=g), "second_ld_in")) for g in [48,66,80]]
        xpos = [i+(j-1.5)*.206 for i in range(3)]
        b.bar(xpos, bars, width=.184, color=PALETTE[j], label=names[j])
        for x,y in zip(xpos,bars):
            b.text(x, y+4, f"{y:g}", ha="center", va="bottom", fontsize=8)
    b.set(xticks=[0,1,2], xticklabels=[48,66,80], ylim=(0,257))
    b.legend(ncol=4, loc="upper center", columnspacing=.9)
    save(fig, "xs_tradeoff")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", help="subset of rob, tail, dispatch, contention, limits, pressure, xs")
    names = parser.parse_args().names
    methods = [rob, tail, dispatch, contention, limits, pressure, xs]
    if set(names) - {fn.__name__ for fn in methods}:
        parser.error("unknown plot")
    for fn in methods:
        if not names or fn.__name__ in names:
            fn()
