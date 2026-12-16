"""Regenerate the report figures from the archived CSVs."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.lines import Line2D


ROOT = Path(__file__).resolve().parent
INK = "#183142"
GRAY = "#607789"
COLORS = {"A":"#b74814","S":"#006e82"}
LAB = {"A":"忙等","S":"睡眠"}
matplotlib.rcParams.update({
    "font.family":"Source Han Sans CN",
    "svg.hashsalt":"zen4-limits",
    "font.size":10,
    "axes.titleweight":"bold",
    "axes.titlepad":12,
    "axes.titlecolor":INK,
    "axes.labelcolor":INK,
    "axes.edgecolor":"#cad4dd",
    "text.color":INK,
    "xtick.color":GRAY,
    "ytick.color":GRAY,
})


def read(path):
    with (ROOT/path).open() as f:
        return list(csv.DictReader(f))


def style(ax):
    ax.set_axisbelow(True)
    ax.spines[["top","right"]].set_visible(False)
    ax.grid(axis="y",lw=.7,color="#e1e7ed")
    ax.tick_params(labelsize=9,length=3)


def save(fig,folder):
    (ROOT/"build").mkdir(exist_ok=True)
    fig.savefig(ROOT/folder/"curves.svg",metadata={"Date":None})
    fig.savefig(ROOT/"build"/(folder+".png"),dpi=110)
    plt.close(fig)


def memory():
    data = {(r["kind"],int(r["n"]),r["mode"]):float(r["ns"])
            for r in read("data/summary.csv")}
    fig,axs = plt.subplots(1,3,figsize=(12.8,4.1),sharey=True)
    fig.subplots_adjust(left=.072,right=.982,bottom=.18,top=.73,wspace=.16)
    fig.suptitle("相同物理核上，同胞状态对三类访存填充的影响",fontsize=15,weight="bold",y=.97)
    fig.text(.5,.835,"每个点为 18 个阶段的中位数   ·   横轴仅列出所测 N 中的关键点   ·   非连续区间断开",
             ha="center",color=GRAY,fontsize=9.5)
    for ax,(kind,title,xs) in zip(axs,(
            ("st","固定地址 store", [31,32,33,34,48,63,64,65,66]),
            ("ld","固定热地址 load", [113,114,115,116,124,133,134,135,136]),
            ("lddep","等待 A 返回的 load",list(range(42,51))))):
        style(ax)
        ax.set_title(title)
        ax.set_xticks(range(len(xs)),xs)
        ax.set_ylim(110,270)
        ax.set_yticks([130,160,185,210,240,270])
        ax.axhline(185,color="#9cabb6",ls=":",lw=1)
        ax.set_xlabel("两次冷读之间的指令数 N")
        for mode,marker,offset in (("A","o",-.07),("S","s",.07)):
            color = COLORS[mode]
            levels = [data[kind,n,mode] for n in xs]
            for i in range(len(xs)-1):
                if xs[i+1]==xs[i]+1:
                    ax.plot([i+offset,i+1+offset],levels[i:i+2],lw=1.7,color=color)
            ax.plot([i+offset for i in range(len(xs))],levels,ls="none",marker=marker,
                    color=color,mfc="white" if mode=="S" else color,lw=1.4,ms=5,
                    label=LAB[mode])
            first = next(i for i,v in enumerate(levels) if v>=185)
            ax.text(first,251,f"{LAB[mode]} {xs[first]}",ha="center",fontsize=9.5,color=color)
    axs[0].set_ylabel("目标线程耗时（ns / 圈）")
    axs[0].legend(loc="center",frameon=True,facecolor="white",edgecolor="none",fontsize=9)
    save(fig,"data")


def dose():
    data = {(r["kind"],r["mode"],r["t0"],r["t1"]):r for r in read("dose_data/edges.csv")}
    fig,axs = plt.subplots(1,3,figsize=(13,4.5),gridspec_kw={"width_ratios":[1,1,1.3]})
    fig.subplots_adjust(left=.064,right=.982,bottom=.24,top=.75,wspace=.23)
    fig.suptitle("把自异或逐个换成普通写入，拐点成阶梯变化",fontsize=15,weight="bold",y=.97)
    fig.text(.50,.855,"T0 执行两次冷读   ·   T1 在同核忙等或睡眠   ·   纵轴为进入高耗时平台的首个 N",
             ha="center",fontsize=9.5,color=GRAY)
    for j,ax in enumerate(axs):
        style(ax)
        kind = "mask" if j<2 else "fp"
        xs = list(range(9 if j<2 else 33))
        ax.set_xticks(xs if j<2 else xs[::4])
        ax.set_title(("KADDW · T0 写 K，T1 自异或","KADDW · T1 写 K，T0 自异或",
                      "VPADDQ · T0 写 ZMM，T1 自异或")[j])
        ax.set_yticks([29,35,41,47,53,59] if j<2 else [107,119,131,143,155,167,179,185])
        ax.set_ylim(*( (25,63) if j<2 else (101,192) ))
        ax.set_xlabel("普通写入的寄存器数 k")
        for mode in "AS":
            for tag,marker in (("W","o"),("Z","s")):
                code = [f"{tag}{x:02d}" if x else "X00" for x in xs]
                rows = [data[kind,mode,"X00",c] if j==1 else data[kind,mode,c,"X00"] for c in code]
                vals = [float(r["median_cut"] or "nan") for r in rows]
                color = COLORS[mode]
                if tag=="W":
                    ax.step(xs,vals,where="post",lw=1.25,color=color,alpha=.75)
                ax.plot(xs,vals,marker=marker,ls="none",ms=5 if tag=="W" else 6.5,
                        color=color,mfc=color if tag=="W" else "none",mew=.9)
                for x,v,r in zip(xs,vals,rows):
                    if int(r["mixed_points"]):
                        ax.plot(x,v,marker="x",ms=9.2,mew=.9,color=INK)
    axs[0].set_ylabel("首个高点 N")
    handles = [Line2D([0],[0],color=c,lw=2,label=LAB[m]) for m,c in COLORS.items()]
    for label,marker,fill in (("普通写非零","o",INK),("普通写零","s","none"),("有混杂样本","x",INK)):
        handles.append(Line2D([0],[0],marker=marker,mfc=fill,color=INK,ls="none",label=label,ms=6))
    fig.legend(handles=handles,ncol=5,loc="lower center",frameon=False,bbox_to_anchor=(.5,.006))
    save(fig,"dose_data")


def phase():
    primary = read("phase_data/edges.csv")
    extra = read("prefix_data/edges.csv")
    long = read("period_data/edges.csv")
    fig,axs = plt.subplots(1,3,figsize=(14,4.55))
    fig.subplots_adjust(left=.064,right=.982,bottom=.24,top=.74,wspace=.19)
    fig.suptitle("第一条冷读前加 LEA，六条分组的预测在哪里失效",
                 fontsize=15,weight="bold",y=.97)
    fig.text(.5,.855,"T0 与 T1 均先自异或   ·   纵轴按同一点严格多数判定   ·   样本平票或缺少相邻点时留空",
             ha="center",fontsize=9.5,color=GRAY)
    for ax,(op,mode,title) in zip(axs,(
            ("mask","A","KADDW · 同胞忙等"),("fp","A","VPADDQ · 同胞忙等"),
            ("fp","S","VPADDQ · 同胞睡眠"))):
        style(ax)
        def choose(row):
            return row["t0"]==row["t1"]=="X00" and row["op"]==op and row["mode"]==mode
        base = [r for r in primary if choose(r)]
        fresh = [r for r in extra if choose(r) and r["substitute"]=="none"]
        held = [r for r in long if choose(r) and r["nop_position"]=="0"]
        color = COLORS[mode]
        ax.set_title(title)
        for start in (5,9,13):
            ax.axvspan(start-.5,start+.5,color="#eef1f6",zorder=0)
        cuts = {int(r["prefix"]):int(r["predicted"]) for r in base}
        cuts.update({int(r["prefix"]):int(r["six"]) for r in fresh})
        cuts.update({int(r["prefix"]):int(r["six"]) for r in held})
        bottom,top = min(cuts.values())-1,max(cuts.values())+1
        ax.set_ylim(bottom-.15,top+.15)
        ax.set_yticks(range(bottom,top+1))
        ax.set_xticks(range(15))
        ax.set_xlabel("第一条冷读前的 LEA 数 P")
        ax.plot(range(15),[cuts[x] for x in range(15)],ls="--",color="#8191a3",
                lw=1.6,marker=".",ms=6,mec="#8191a3",mfc="#8191a3")
        for data,marker,filled,offset,size in (
                ([r for r in base if r["lea_bytes"]!="7"],"o",True,-.11,5.4),
                ([r for r in base if r["lea_bytes"]=="7"],"s",False,0,5.7),
                (fresh,"^",False,.13,6.5),(held,"D",True,0,5)):
            points = [(int(r["prefix"])+offset,int(r["majority_cut"])) for r in data
                      if r["majority_cut"]]
            ax.plot(*zip(*points),marker=marker,color=color,mfc=color if filled else "white",
                    ls="none",ms=size,mew=1.2)
    axs[0].set_ylabel("首个高点 N")
    handles = [Line2D([0],[0],ls="--",lw=1.6,color="#8191a3",label="原六条分组预测")]
    for label,marker,fill in (("4 字节 LEA","o",INK),("7 字节 LEA","s","white"),
                              ("独立复测和延伸 · 4 字节","^","white"),("新样本 · 4 字节","D",INK)):
        handles.append(Line2D([0],[0],marker=marker,mfc=fill,color=INK,ls="none",label=label,ms=6))
    fig.legend(handles=handles,ncol=5,loc="lower center",frameon=False,bbox_to_anchor=(.5,.006))
    save(fig,"phase_data")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("which",choices=("memory","dose","phase","all"),default="all",nargs="?")
    which = parser.parse_args().which
    if which in ("all","memory"):
        memory()
    if which in ("all","dose"):
        dose()
    if which in ("all","phase"):
        phase()
