"""Plot measured dispatch opportunities, rate and cadence for the fixed stream."""
import csv
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt


def plot(path):
    with (path/"summary.csv").open() as f:
        rows = {(r["op"], int(r["n"])):r for r in csv.DictReader(f)
                if r["location"] == "smt" and r["pattern"] == "even"}
    fig, (left,right) = plt.subplots(1,2,figsize=(11.5,4.8),layout="constrained")
    fig.suptitle("Zen 4   |   Fixed XOR target, varying sibling demand", weight="bold",size=14)
    for ax in (left,right):
        ax.grid(color="#d9e2e8",lw=.6)
        ax.set_axisbelow(True)
        ax.spines[["top","right"]].set_visible(False)
        ax.tick_params(labelsize=9)
        ax.set(ylim=(2.8,6.15),yticks=(3,4,5,6),ylabel="Target dispatched ops / cycle")
    right.plot([0, .5],[6,3],ls="--",label="6 × (1 – sibling active fraction)",color="#69758a",lw=1.25)
    left.axhline(6,ls="--",color="#69758a",lw=1.25)
    for op,label,color,mark in (
            ("pause","PAUSE","#167596","o"),("fence","LFENCE","#c35a1a","s"),
            ("add","Dependent ADD","#12845f","^")):
        data = [rows["zero",0]] + [r for (kind,n),r in sorted(rows.items()) if kind == op]
        n = [int(r["n"]) for r in data]
        y = [float(r["dispatch"]) for r in data]
        activity = [float(r["peer_ge1"]) for r in data]
        left.plot(n,y,mark+"-",label=label,color=color,ms=5,lw=1.5)
        right.plot(activity,y,mark+"-",color=color,ms=5,lw=1.5)
    left.set(xscale="symlog",xlim=(-.05,850),xlabel="Replacements in a 768-instruction loop",
             title="Only PAUSE approaches solo throughput")
    ticks = [0,1,4,12,48,192,384,768]
    left.set_xticks(ticks,labels=list(map(str,ticks)))
    left.legend(loc="upper left",bbox_to_anchor=(0, .92),fontsize=9,frameon=False)
    right.set(xlim=(0,.52),xlabel="Sibling fraction of cycles with dispatch",
              title="Similar sibling activity, different target rate")
    right.legend(frameon=False,loc="upper right",fontsize=9)
    right.annotate("384 ADD",(.3346,3.9915),(.355,4.39),fontsize=9,
                   arrowprops=dict(arrowstyle="-",lw=.9,color="#12845f"))
    right.annotate("12 LFENCE",(.3414,3),(.355,3.34),fontsize=9,
                   arrowprops=dict(arrowstyle="-",lw=.9,color="#c35a1a"))
    fig.savefig(path/"curves.png",dpi=150)


if __name__ == "__main__":
    plot(Path(sys.argv[1]))
