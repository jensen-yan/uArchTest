"""Render the two measured views of the primary decoder/Op Cache streams."""
import csv
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt


def draw(folder):
    def key(row):
        return (row["target"], row["peer"])

    with (folder / "summary.csv").open() as f:
        speed = {key(r): r for r in csv.DictReader(f) if r["shape"] == "main"
                 and r["cmask"] == "0" and r["location"] != "other"}
    with (folder / "widths.csv").open() as f:
        widths = {key(r): r for r in csv.DictReader(f) if r["side"] == "target"}
    d, o = "aligned", "shifted"
    order = [(d, "idle"), (o, "idle"), (d, d), (d, o), (o, d), (o, o)]
    names = ("D solo", "O solo", "D + D", "D + O", "O + D", "O + O")
    palette = {d: "#186783", o: "#b45c1d"}
    fig, (left, right) = plt.subplots(1, 2, figsize=(11.5, 4.2), layout="constrained")
    fig.suptitle("Zen 4   |   EPYC 9684X   /   matched six-block streams", weight="bold", size=14)
    for ax in (left, right):
        ax.set(xticks=range(len(names)), xticklabels=names)
        ax.tick_params(labelsize=9)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#d5dce5", lw=.65)
        ax.set_axisbelow(True)
    for i, k in enumerate(order):
        row = speed[k]
        a = float(row["xor_per_cycle"])
        left.bar(i, a, width=.64, color=palette[k[0]], label=names[i][0] if i < 2 else None)
        left.text(i, a*.5, f"{a:.2f}", color="white", ha="center", va="center", weight="bold")
        if k[1] != "idle":
            b = float(row["peer_xor_per_cycle"])
            left.bar(i, b, bottom=a, width=.64, color=palette[k[1]], edgecolor="white", lw=1)
            left.text(i, a+b*.5, f"{b:.2f}", color="white", ha="center", va="center", weight="bold")
    left.set(title="Work completed by each thread", ylabel="Body XORs / cycle", ylim=(0, 7.3))
    left.legend(["D = Decoder", "O = Op Cache"], loc="upper center", ncol=2, frameon=False)
    for i, (count, color) in enumerate(((1, "#41556e"), (4, "#078572"), (6, "#9765a7"))):
        right.bar([j+.24*(i-1) for j in range(len(names))],
                  [100*float(widths[k][f"ge{count}"]) for k in order], width=.23,
                  color=color, label=f"At least {count}")
    right.set(title="Dispatch for the first thread in each pair",
              ylabel="Cycles meeting threshold (%)", ylim=(0, 122), yticks=range(0, 101, 20))
    right.legend(frameon=False, ncol=3, loc="upper center", fontsize=9)
    fig.savefig(folder / "curves.png", dpi=155)


if __name__ == "__main__":
    draw(Path(sys.argv[1]))
