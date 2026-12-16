"""Plot separate layouts and the fixed-T1-PC measurements from the CSV summaries."""
import csv
from pathlib import Path
from statistics import median
import sys
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Rectangle
from matplotlib.ticker import PercentFormatter


def read(folder):
    with (folder/"summary.csv").open() as f:
        return {(r["target"],r["peer"],int(r["layout"])):r for r in csv.DictReader(f)}


def boundary_plot(folder):
    rows = read(folder/"boundary")
    fig,(a,b) = plt.subplots(1,2,figsize=(12,4.4),layout="constrained",
                             gridspec_kw={"width_ratios":(1,1.15)})
    fig.suptitle("Zen 4   |   短 JMP 平移 1 B，保留率从 94% 跌到 62%",size=15,weight="bold")
    for ax in (a,b):
        ax.set_ylim(-.57,4.62)
        ax.spines[["top","left","right","bottom"]].set_visible(False)
        ax.tick_params(length=0)
    a.set_xlim(24,36)
    a.set_title("每段末尾的字节位置，以 2 B XOR 为例",loc="left",pad=10)
    a.axvspan(32,36,color="#eef1f5")
    a.set_xticks([i+.5 for i in range(24,36)],labels=list(range(24,36)))
    a.set_yticks([4,3,2,1,0],labels=["剩 1 B","恰好放下","JMP 跨界","指令间跨界","XOR 跨界"])
    a.set_xlabel("字节下标从 0 开始，虚线为 32 B 边界")
    for j in range(29,34):
        y = 33-j
        for x in range(j-10,j+1,2):
            name,fill = ("JMP","#c15320") if x==j else ("XOR","#14749b")
            a.add_patch(Rectangle((x,y-.31),2,.62,fc=fill,ec="white",lw=1.2))
            if x>=24:
                a.text(x+1,y,name,color="white",size=9,weight="bold",ha="center",va="center")
    a.axvline(32,color="#13263d",ls=(0,(2,2)),lw=1.35)
    b.set_title("两种编码、两个位置的中位数",loc="left",pad=10)
    b.set(xlim=(0,1.12),xticks=[0,.25,.5,.75,1],yticks=[],xlabel="相对同布局单线程的吞吐")
    b.xaxis.set_major_formatter(PercentFormatter(xmax=1,decimals=0))
    b.set_axisbelow(True)
    b.grid(axis="x",color="#dce5ec",lw=.7)
    for p,delta,color in [("p1",.17,"#14749b"),("p768",-.17,"#d48b27")]:
        heights = []
        for j in range(29,34):
            points = [float(r["retention"]) for (t,peer,_),r in rows.items()
                      if peer==p and int(t.split("@")[1])%32 + 8*int(t[4])==j]
            if len(points)!=4:
                raise ValueError("incomplete boundary series")
            heights.append(median(points))
        bars = b.barh([i+delta for i in range(4,-1,-1)],heights,height=.29,color=color,label=p)
        b.bar_label(bars,labels=[f"{v:.2%}" for v in heights],padding=5,size=9)
    b.legend(loc="upper right",bbox_to_anchor=(1,1.115),frameon=False,ncol=2,
             borderaxespad=0,handlelength=1.0,fontsize=9)
    fig.savefig(folder/"boundary"/"threshold.png",dpi=135)


def plot(folder):
    data,slots,phase = map(read,(folder,folder/"slots",folder/"phase"))
    if "Source Han Sans CN" in font_manager.get_font_names():
        plt.rcParams["font.family"] = ["Source Han Sans CN","DejaVu Sans"]
    else:
        plt.rcParams["font.family"] = ["sans-serif"]
        plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC","Microsoft YaHei","SimHei","DejaVu Sans"]
    plt.rcParams.update({"font.size":10,"axes.titleweight":"bold","axes.titlesize":12,
                         "axes.edgecolor":"#abb8c6","text.color":"#15283d","axes.labelcolor":"#33465b",
                         "xtick.color":"#33465b","ytick.color":"#33465b"})
    fig,((a,b),(c,d)) = plt.subplots(2,2,figsize=(13,8.2),layout="constrained")
    fig.get_layout_engine().set(w_pad=.12,h_pad=.10,wspace=.035,hspace=.06)
    fig.suptitle("Zen 4   |   相同的 PAUSE 对侧，目标指令流决定吞吐损失",size=16,weight="bold")
    for ax in (a,b,c,d):
        ax.spines[["top","right"]].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis="y",color="#dce5ec",lw=.7)
        ax.tick_params(labelsize=9)
        if ax!=b:
            ax.set(ylim=(.57,1.045),yticks=(.6,.7,.8,.9,1.),ylabel="相对同布局单线程的吞吐")
            ax.yaxis.set_major_formatter(PercentFormatter(xmax=1,decimals=0))
    blue,orange = "#14749b","#c15320"
    for layout,label,col,marker in [(0,"起点偏移 0 B",blue,"o"),(1,"起点偏移 16 B",orange,"s")]:
        n = (0,2,4,5,6,7,8,9,11,13)
        y = [float(data[f"s32x2n{i}","p1",layout]["retention"]) for i in n]
        a.plot(n,y,color=col,label=label,marker=marker,ms=6 if not layout else 4,
               mfc=col if layout else "white",lw=1.7,ls="--" if layout else "-")
    a.set(xticks=n,xlabel="每条 JMP 前的 2 B XOR 条数")
    a.set_title("A    每 32 B 一条 JMP，拉开跳转间距",loc="left",pad=10)
    a.legend(loc="upper left",frameon=False,fontsize=9)
    keys = [(t,p,0) for t in ("s16x2n0","s16x2n5","flat23") for p in ("idle","p1")]
    xpos = (0,1,2.7,3.7,5.4,6.4)
    bottom = [0]*len(keys)
    for field,label,color in [("dispatch","已分发",blue),("smt","SMT 争用","#edb03d"),
                              ("fe","前端未供给","#b8d4e0"),("be","后端阻塞","#7a536d")]:
        y = [float(slots[k][field]) for k in keys]
        b.bar(xpos,y,bottom=bottom,width=.81,color=color,label=label)
        bottom = [x+y for x,y in zip(bottom,y)]
    for x,t in zip((.5,3.2,5.9),("纯 JMP","5 XOR + JMP","连续 XOR")):
        b.text(x,6.18,t,fontsize=9,ha="center")
    b.set(ylim=(0,7.8),yticks=(0,2,4,6),ylabel="目标线程的槽位 / 周期")
    b.set_xticks(xpos,labels=["单线程","p1"]*3)
    b.legend(loc="upper center",ncol=4,frameon=False,fontsize=8.5,columnspacing=1.1,handlelength=1.25)
    b.set_title("B    每周期 6 个分发槽，损失来自哪里",loc="left",pad=10)
    for ax,keys,title in [(c,[("s32x2n8","2 B XOR"),("s32x3n8","3 B XOR")],
                           "C    每条 JMP 前放 8 条 XOR，改变指令长度"),
                          (d,[("ccAltA","输入 0x55"),("ccAltB","输入 0xaa")],
                           "D    同一段代码，同样 63 次跳转，交换跳转位置")]:
        for start in (64,128):
            ax.axvspan(start-4,start+28,color="#edf4f7",zorder=-3)
        for i,(name,label) in enumerate(keys):
            entries = sorted((int(t.split("@")[1])+l*64,float(r["retention"]))
                             for (t,p,l),r in phase.items() if t.split("@")[0]==name and p=="p1")
            x,y=zip(*entries)
            ax.plot(x,y,color=(blue,orange)[i],marker=("o","s")[i],label=label,
                    ms=(6,4)[i],lw=1.6,mfc=("white",orange)[i],ls=("-","--")[i])
        ax.set(xticks=x,xlim=(60,188),xlabel="同一虚拟页内的循环起点偏移（B），每 32 B 交替底色")
        ax.set_title(title,loc="left",pad=10)
        ax.legend(ncol=2,loc="upper center",frameon=False,fontsize=9)
    fig.savefig(folder/"delivery.png",dpi=145)
    boundary_plot(folder)


if __name__ == "__main__":
    plot(Path(sys.argv[1]))
