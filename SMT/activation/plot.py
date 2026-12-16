"""Show the two local knees and the reversible same-process sequences."""
import csv
from pathlib import Path
import sys
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt


def main(root):
    with (root/"summary.csv").open() as f:
        data = {int(r["n"]): r for r in csv.DictReader(f) if r["group"]=="check"}
    with (root/"phases.csv").open() as f:
        seq = {r["order"]:r for r in csv.DictReader(f) if r["n"]=="200" and r["group"]=="check"}
    matplotlib.rcParams["svg.hashsalt"] = "zen4-activation"
    fig,axes = plt.subplots(1,3,figsize=(12,4.0),layout="constrained",sharey=True)
    colors = {"A":"#bd481f","S":"#006c86"}
    fig.suptitle("Zen 4   |   Two cold loads with an active or sleeping sibling",
                 fontsize=15,weight="bold")
    for ax in axes:
        ax.set_ylim(110,274)
        ax.spines[["top","right"]].set_visible(False)
        ax.grid(axis="y",color="#d7dfe6",lw=.7)
        ax.set_axisbelow(True)
        ax.tick_params(labelsize=9)
    axes[0].set_ylabel("Target time (ns per load pair)")
    for ax,n0 in zip(axes[:2],(158,318)):
        xs = range(n0-4,n0+4)
        ax.axvline(n0-0.5,ls=":",lw=1.2,color="#657288")
        ax.set_title(f"First high point at N = {n0}",fontsize=11)
        ax.set_xticks(list(xs))
        ax.set_xlabel("Filler instructions (N)")
        for mode,marker,ls,label in (("A","o","-","PAUSE"),("S","s","--","Futex sleep")):
            def series(suffix):
                return [float(data[n][mode+"_ns"+suffix]) for n in xs]
            c = colors[mode]
            ax.fill_between(xs,series("_q25"),series("_q75"),color=c,alpha=.18)
            ax.plot(xs,series(""),color=c,marker=marker,ls=ls,lw=1.8,ms=5,label=label,
                    mfc=c if mode=="A" else "white")
    axes[0].legend(loc="upper left",frameon=False,fontsize=9)
    ax = axes[2]
    ax.set_title("Same process, N = 200",fontsize=11)
    ax.set_xticks([0,1,2],labels=["First","Second","Third"])
    ax.set_xlim(-.32,2.32)
    ax.set_xlabel("Measurement phase")
    for order,ls in (("ASA","-"),("SAS","--")):
        y = [float(seq[order][f"p{i}_ns"]) for i in range(3)]
        ax.plot(range(3),y,ls=ls,lw=1.4,color="#737f88",label=" → ".join(order))
        for i,mode in enumerate(order):
            ax.plot(i,y[i],marker="o" if mode=="A" else "s",color=colors[mode],ms=6)
            ax.text(i,y[i]+(10 if mode=="A" else -10),f"{mode} {y[i]:.1f}",
                    ha="center",va="center",fontsize=8.5,color=colors[mode])
    fig.savefig(root/"curves.svg",metadata={"Date":None})
    fig.savefig(Path(__file__).parent/"build"/"preview.png",dpi=110)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
