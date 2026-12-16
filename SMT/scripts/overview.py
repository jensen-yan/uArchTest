"""Build the offline SMT reader from the Markdown table and archived medians."""
import argparse
import csv
from html import escape
import json
from pathlib import Path
import re
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
STAGES = ["前端", "Midcore", "LSU"]


def read_csv(name):
    with (ROOT / name).open(encoding="utf-8") as source:
        return list(csv.DictReader(source))


def charts():
    times = {row["n"]: [round(float(row[f"p{i}_ns"]), 1) for i in range(3)]
             for row in read_csv("activation/data/phases.csv")
             if row["group"] == "check" and row["order"] == "ASA"}
    rates = {r["peer"]: float(r["disp"]) for r in read_csv("data/summary/widths.csv")
             if r["kind"] == "zero" and r["side"] == "A" and r["place"] != "other"}
    itlb = {}
    phase = read_csv("frontend_delivery/data/phase/summary.csv")
    def retained(name, offset):
        samples = [100 * float(r['retention']) for r in phase
                   if r['peer'] == 'p1' and r['target'].split('@')[0] == name
                   and int(r['target'].split('@')[1]) % 32 == offset]
        if len(samples) != 4:
            raise ValueError((name, offset))
        return median(samples)
    boundary = read_csv("frontend_delivery/data/boundary/summary.csv")

    def boundary_pct(peer, pos):
        samples = []
        for row in boundary:
            kernel, offset = row["target"].split("@")
            jump = int(offset) % 32 + {"s32x2n8": 16, "s32x3n8": 24}[kernel]
            if row["peer"] == peer and jump == pos:
                samples.append(100 * float(row["retention"]))
        if len(samples) != 4:
            raise ValueError((peer, pos))
        return median(samples)

    for r in read_csv("frontend/data/summary.csv"):
        if (r["test"] == "itlb" and r["same_va"] == "0" and
                (r["location"] == "idle" or (r["location"], r["peer"]) == ("smt", "itlb"))
                and float(r["primary"]) >= .01):
            m = 0 if r["location"] == "idle" else int(r["M"])
            itlb[m] = min(itlb.get(m, 1000), int(r["N"]))
    edges = {(r["kind"], r["mode"]): int(r["median_cut"])
             for r in read_csv("activation_limits/data/edges.csv")
             if not r["order"] and r["kind"] in ("ld", "lddep", "st")}
    return {"times": times, "itlb": sorted(itlb.items()),
            "edge": [[boundary_pct(peer, pos) for pos in range(29, 34)]
                     for peer in ("p1", "p768")],
            "phase": [[retained(n, i) for i in (0, 8, 16, 24)] for n in
                      ("s32x2n8", "s32x3n8", "ccAltA", "ccAltB")],
            "rates": [[name, round(rates[k], 3)] for k, name in
                      zip(["idle", "pause", "dep", "zero", "fence"],
                          ["单跑", "PAUSE", "串行 ADD", "XOR", "LFENCE"])],
            "lsu": [[name, edges[k, "S"], edges[k, "A"]] for k, name in
                    [("st", "store"), ("ld", "热 load"), ("lddep", "等地址的 load")]]}


def sections():
    tables = {}
    for line in (ROOT / "docs/matrix.md").read_text().splitlines():
        if line.startswith("## "):
            rows = tables[line[3:]] = []
        elif line.startswith("| ") and not line.startswith("| 部件"):
            cells = [x.strip() for x in line.strip("|").split("|")]
            if len(cells) != 6 or not all(cells):
                raise ValueError(line)
            rows.append(cells)
    if list(tables) != STAGES:
        raise ValueError("unexpected matrix headings")
    return tables.values()


def markup(s):
    s = re.sub(r"\[([^]]+)\]\(([^)]+)\)", lambda m:
               f'<a href="{(ROOT / "docs" / m[2]).resolve().relative_to(ROOT.resolve())}">{m[1]}</a>',
               escape(s))
    return re.sub(r"(实测|外测|截图|推算|仿真|AMD 演讲) ",
                  r'<span class="tag" data-tag="\1">\1</span> ', s)


def table(rows):
    headings = ["部件", "Zen 4", "Zen 5", "XS-GEM5 · SMT2", "香山 · RTL"]
    out = ['<table><thead><tr>' + ''.join(f'<th scope="col">{h}</th>' for h in headings)
           + '</tr></thead>']
    for title, z4, z5, model, rtl, note in rows:
        flags = ' '.join(f for f in ["实测", "外测", "截图", "待定"] if f in z4 + z5 + note)
        out.append(f'<tbody data-filter="{flags}"><tr><th scope="row">{escape(title)}</th>')
        for label, s in zip(headings[1:], (z4, z5, model, rtl)):
            out.append(f'<td data-label="{label}">{markup(s)}</td>')
        note = markup(note).replace('待定 ·', '<strong>待定</strong>')
        out.append(f'</tr><tr class="evidence"><td class="note" colspan="5">{note}</td></tr></tbody>')
    return '\n'.join(out) + '</table>'


def render(page="overview"):
    result = (ROOT / f"scripts/{page}.html").read_text()
    if "@@DATA@@" in result:
        result = result.replace("@@DATA@@", json.dumps(charts(), ensure_ascii=False))
    for i, rows in enumerate(sections()):
        result = result.replace(f"@@TABLE{i}@@", table(rows))
    if "@@" in result:
        raise ValueError("template placeholder")
    for href in re.findall('href="([^"]+)"', result.split("<script>", 1)[0]):
        if href.startswith('#'):
            if f'id="{href[1:]}"' not in result:
                raise ValueError(href)
        elif href not in ("index.html", "experiments.html") and not href.startswith("https://") and not (ROOT / href).exists():
            raise ValueError(href)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for page, filename in (("overview", "index.html"), ("experiments", "experiments.html")):
        html = render(page)
        target = ROOT / filename
        if args.check:
            if target.read_text() != html:
                raise SystemExit(f"Run python3 scripts/overview.py to refresh {filename}")
        else:
            target.write_text(html)
        print(f'{filename}: {html.count("<tbody ")} rows, local links OK')
