#!/usr/bin/env python3
"""Render the archived ROB sweep as annotated SVG tables using only Python."""
import argparse
import csv
from pathlib import Path
from xml.sax.saxutils import escape

from audit import HERE, audit, rows
from run_sweep import APPS, GAPS, POLICIES


def work(data):
    pairs = {}
    for app in APPS:
        points = rows(data / app / "points.csv")
        for pair in (f"weight-{app}", f"{app}-weight"):
            totals = {}
            for policy in POLICIES:
                group = {r["kernel"]: r for r in points if r["pair"] == pair and r["policy"] == policy}
                totals[policy] = (int(group["weight"]["work"]), int(group[app]["work"]),
                                  sum(int(r["retired"]) for r in group.values()))
            pairs[pair] = {k: tuple(100 * (v / b - 1) for v, b in zip(t, totals["r176"]))
                           for k, t in totals.items()}
    return pairs


def shade(value, limit):
    tone = (0, 103, 100) if value >= 0 else (161, 54, 13)
    scale = min(abs(value) / limit, 1)
    rgb = [round(b + (c - b) * scale) for b, c in zip((241, 245, 248), tone)]
    return "#%02x%02x%02x" % tuple(rgb), ("white" if scale >= .64 else "#142639")


def chart(path, title, subtitle, columns, labels, panels, width):
    w, h = 188 + len(columns) * width, 92 + len(panels) * (84 + len(labels) * 32)
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
           f'<title>{escape(title)}</title><rect width="100%" height="100%" fill="white"/>',
           '<g font-family="Source Han Sans CN, Microsoft YaHei, sans-serif">']

    def label(x, y, text, size=15, color="#142639", align="start", bold=400):
        svg.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
                   f'text-anchor="{align}" font-weight="{bold}">{escape(str(text))}</text>')

    label(20, 34, title, 24, bold=700)
    label(20, 64, subtitle, 16, "#41596f")
    y = 76
    for heading, values, limit, fmt in panels:
        label(20, y + 26, heading, 19, bold=700)
        for j, c in enumerate(columns):
            label(166 + (j + .5) * width, y + 52, c, align="middle")
        y += 62
        for i, row in enumerate(labels):
            label(152, y + 21, row, align="end", bold=600)
            for j, c in enumerate(columns):
                v = values(row, c)
                bg, fg = shade(v, limit)
                x = 166 + j * width
                svg.append(f'<rect x="{x}" y="{y}" width="{width-2}" height="30" fill="{bg}"/>')
                label(x + width / 2 - 1, y + 21, fmt(v), color=fg, align="middle")
            y += 32
        y += 22
    path.write_text("\n".join(svg + ["</g></svg>", ""]), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=HERE / "data")
    parser.add_argument("--out", type=Path, default=HERE / "figures")
    args = parser.parse_args()
    audit(args.data)
    args.out.mkdir(parents=True, exist_ok=True)
    pairs = work(args.data)
    with (args.out / "changes.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["pair", "policy", "weight_pct", "partner_pct", "core_ipc_pct"])
        for pair, changes in pairs.items():
            for policy, values in changes.items():
                writer.writerow([pair, policy, *(f"{v:.5f}" for v in values)])
    panels = [(name, lambda row, c, i=i: pairs[row][c][i], 42,
               lambda v: f"{v:+.1f}" if abs(v) >= .05 else "0.0")
              for i, name in enumerate(("weight 完成量", "另一线程完成量", "整核 IPC"))]
    chart(args.out / "work.svg", "持续负载  ·  相对同序 r176 的变化（%）",
          "行名按 T0、T1 排列。青色为增加，橙色为减少，三个面板共用色阶。每格统计 262,144 拍。",
          POLICIES, pairs, panels, 82)
    rec = {(r["policy"], int(r["gap"])): r for r in rows(args.data / "recovery/by-gap.csv")}
    panels = [(name, lambda row, c, k=k: float(rec[row, c][k]), limit, lambda v: f"{v:g}")
              for name, k, limit in [("出现长间断的圈数（共 192 圈）", "long_gaps", 192),
                                     ("第二条 LD 进入 ROB 的中位拍数", "second_ld_in_p50", 240)]]
    chart(args.out / "recovery.svg", "间歇恢复  ·  两条独立冷读之间的填充指令数 N",
          "每列是一个实测间距。上图统计相邻插入拍差至少 20 拍的圈数，下图从 gate 退休起算。颜色越深，数值越大。",
          GAPS, POLICIES, panels, 59)


if __name__ == "__main__":
    main()
