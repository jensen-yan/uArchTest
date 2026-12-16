"""Recompute measurement tables from audited logs using only the standard library."""
import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
from statistics import median, quantiles

from audit import audit, require
from run import ROOT

KEY = ("kind", "mode", "place", "peer", "m", "pmu")
EVENTS = {
    "rob": ("rob", "int", "fp"), "ld": ("rob", "ld", "int"),
    "st": ("rob", "st", "ld"), "iq": ("rob", "iq", "int"),
    "fpiq": ("rob", "fpiq", "fp"), "check": ("rob", "ops", "dram"),
    "disp": ("disp", "ge1", "ge6"), "mid": ("ge2", "ge3", "ge4"),
    "tail": ("ge5", "ge6", "ge7"), "edge": ("ge1", "rise1", "rise6"),
    "mixcheck": ("retired", "intdisp", "fpdisp"), "iqdetail": ("sch0", "sch1", "sch2"),
    "iqtail": ("sch3", "ld", "st"), "slots": ("smt", "opcache", "decoder"),
    "mem": ("ld", "st", "dram"), "reg": ("int", "fp", "dram"),
}
PER_ITER = {"ops", "retired", "intdisp", "fpdisp", "dram"}


def table(path, records):
    require(records, f"empty table {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = list(dict.fromkeys(k for row in records for k in row))
    with path.open("w", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=headers, lineterminator="\n")
        w.writeheader()
        for row in records:
            w.writerow({k: round(v, 7) if isinstance(v, float) else v for k, v in row.items()})


def values(x):
    """Normalize worker counts inside a run, before computing any statistics."""
    out = {}
    for side, w in x["sample"].items():
        c, i = w["cycles"], w["iters"]
        elapsed = w["end_ns"] - w["start_ns"]
        prefix = "" if side == "a" else "b_"
        v = dict(ns=elapsed / i, cycles=c / i, ghz=c / elapsed,
                 insns=w["insns"] / i, ipc=w["insns"] / c)
        if x["mode"] == "rate":
            v["rate"] = w["n"] * i / c
        for key in EVENTS[x["pmu"]]:
            v[key] = w[key] / (i if key in PER_ITER else c)
        out.update({prefix + k: value for k, value in v.items()})
    if x["mode"] == "rate" and "b" in x["sample"]:
        out["sum_rate"] = out["rate"] + out["b_rate"]
        out["share"] = out["rate"] / out["sum_rate"]
        if x["pmu"] == "disp":
            out["sum_disp"] = out["disp"] + out["b_disp"]
            out["sum_ge1"] = out["ge1"] + out["b_ge1"]
    return out


def grouped(rows):
    groups = defaultdict(lambda: defaultdict(dict))
    for x in rows:
        key = tuple(x[k] for k in KEY)
        require(x["repeat"] not in groups[key][x["n"]], "duplicate repeat")
        groups[key][x["n"]][x["repeat"]] = values(x)
    return groups


def iqrange(data):
    if len(data) == 1:
        return data[0], data[0]
    a, _, b = quantiles(data, n=4, method="inclusive")
    return a, b


def point_summary(key, n, samples):
    fields = next(iter(samples.values())).keys()
    main = "rate" if key[1] == "rate" else "ns"
    row = dict(zip(KEY, key), n=n, count=len(samples))
    for field in fields:
        all_v = [s[field] for s in samples.values()]
        row[field] = median(all_v)
        if field in {main, "b_rate", "share", "sum_rate"}:
            row[field + "_q25"], row[field + "_q75"] = iqrange(all_v)
            row[field + "_min"], row[field + "_max"] = min(all_v), max(all_v)
            for d in (0, 1):
                selected = [v[field] for r, v in samples.items() if r % 2 == d]
                if selected:
                    row[f"{field}_d{d}"] = median(selected)
    return row


def points(groups):
    return [point_summary(key, n, by_n[n])
            for key, by_n in sorted(groups.items()) for n in sorted(by_n)]


def longest_run(ns):
    """Largest regular part of a sweep. Discard widely spaced ROB guard points."""
    steps = [b - a for a, b in zip(ns, ns[1:])]
    step = Counter(steps).most_common(1)[0][0]
    runs = [[ns[0]]]
    for a, b in zip(ns, ns[1:]):
        if b - a != step:
            runs.append([])
        runs[-1].append(b)
    return max(runs, key=len)


def crossing(ns, times, threshold):
    # Require two consecutive points at/above the reference. A crossing at
    # the left endpoint or outside the window is censored, never extrapolate.
    if times[0] >= threshold:
        return None
    return next((n for n, a, b in zip(ns, times, times[1:])
                 if a >= threshold and b >= threshold), None)


def knee(ns, times, reference=None):
    width = min(5, max(2, len(ns) // 5))
    lo, hi = median(times[:width]), median(times[-width:])
    threshold = (lo + hi) / 2 if reference is None else reference
    at = crossing(ns, times, threshold) if hi - lo >= 40 or reference is not None else None
    j = max(range(1, len(times)), key=lambda i: times[i] - times[i - 1])
    rec = dict(n_min=ns[0], n_max=ns[-1], low_ns=lo, high_ns=hi, half_ns=threshold,
               n50=at, jump_n=ns[j], jump_ns=times[j] - times[j - 1],
               falls=sum(a >= threshold > b for a, b in zip(times, times[1:])))
    if at is not None:
        i = ns.index(at)
        rec.update(before_n=ns[i - 1], before_ns=times[i - 1], after_ns=times[i])
    if reference is not None:
        rec["censor"] = "left" if times[0] >= threshold else "right" if at is None else ""
    return rec


def curve(by_n, dense=False, reference=None):
    ns = sorted(by_n)
    if dense:
        ns = longest_run(ns)
    reps = sorted(by_n[ns[0]])
    require(all(sorted(by_n[n]) == reps for n in ns), "unbalanced repeats")

    def series(rs):
        return [median(by_n[n][r]["ns"] for r in rs) for n in ns]

    rec = knee(ns, series(reps), reference)
    for d in (0, 1):
        group = [r for r in reps if r % 2 == d]
        if group:
            rec[f"n50_d{d}"] = knee(ns, series(group), reference)["n50"]
    cuts = [knee(ns, series([r]), reference)["n50"] for r in reps]
    valid = [cut for cut in cuts if cut is not None]
    rec.update(repeats=len(reps), valid=len(valid),
               agreement=sum(cut == rec["n50"] for cut in valid),
               repeat_min=min(valid, default=None), repeat_max=max(valid, default=None))
    if rec["n50"] is not None:
        for label, n in [("before", rec["before_n"]), ("after", rec["n50"])]:
            data = by_n[n].values()
            for f in next(iter(data)):
                if f in ("rob", "int", "fp", "ld", "st", "iq", "fpiq", "sch0",
                         "sch1", "sch2", "sch3", "cycles"):
                    rec[label + "_" + f] = median(x[f] for x in data)
            rec[label + "_q25"], rec[label + "_q75"] = iqrange([x["ns"] for x in data])
    return rec


def boundaries(plan, groups):
    out = []
    for key, by_n in sorted(groups.items()):
        kind, mode, place, peer, m, pmu = key
        if mode != "cold":
            continue
        ref = None
        if plan == "pressure":
            # Use the same comparison level across pressure on a given target.
            # A different level per row would mistake a late plateau for relief.
            ref = curve(groups[kind, mode, "smt", "hold_" + kind, 0, pmu])["half_ns"]
        details = curve(by_n, dense=plan == "rob", reference=ref)
        out.append(dict(zip(KEY, key), **details))
    return out


def dispatch(summary):
    """CMASK counts P(X >= k) per worker, collected in separate PMU passes."""
    runs = defaultdict(dict)
    for rec in summary:
        runs[rec["kind"], rec["place"], rec["peer"]][rec["pmu"]] = rec
    out = []
    for (kind, place, peer), items in sorted(runs.items()):
        base, mid, tail, edge, slots = (items[k] for k in ("disp", "mid", "tail", "edge", "slots"))
        for p in ("", "b_") if peer != "idle" else ("",):
            row = dict(kind=kind, place=place, peer=peer, side="B" if p else "A",
                       rate=base[p + "rate"], disp=base[p + "disp"])
            dist = [v[p + f"ge{k}"] for k, v in enumerate(
                (base, mid, mid, mid, tail, base, tail), 1)]
            row.update({f"ge{i}": value for i, value in enumerate(dist, 1)})
            row.update(rise1=edge[p + "rise1"], rise6=edge[p + "rise6"],
                       edge_ge1=edge[p + "ge1"], tail_ge6=tail[p + "ge6"],
                       opcache=slots[p + "opcache"], decoder=slots[p + "decoder"],
                       smt_slots=slots[p + "smt"], sum_tails=sum(dist),
                       tail_error=sum(dist) - row["disp"],
                       inversion=max(0., max(b - a for a, b in zip(dist, dist[1:]))),
                       active_run=edge[p + "ge1"] / edge[p + "rise1"]
                       if edge[p + "rise1"] > 0 else None)
            out.append(row)
    return out


def throughput(summary):
    baseline = {r["kind"]: r["rate"] for r in summary if r["place"] == "solo"}
    out = []
    for r in summary:
        a, b = r["kind"], r["peer"]
        rec = dict(kind=a, place=r["place"], peer=b, a=r["rate"])
        # PAUSE and LFENCE are background controls. LFENCE also appears
        # in the reversed order, without a standalone useful-work rate.
        if a in baseline:
            rec.update(a_solo=baseline[a], a_rel=r["rate"] / baseline[a])
        if b != "idle":
            rec.update(b=r["b_rate"], total=r["sum_rate"])
            if b in baseline:
                rec.update(b_solo=baseline[b], b_rel=r["b_rate"] / baseline[b])
            if a in baseline and b in baseline:
                rec["weighted_speedup"] = rec["a_rel"] + rec["b_rel"]
                rec["worst_rel"] = min(rec["a_rel"], rec["b_rel"])
            if a == b:
                rec.update(share=r["share"], share_d0=r["share_d0"], share_d1=r["share_d1"],
                           share_min=r["share_min"], share_max=r["share_max"])
        out.append(rec)
    return out


def tail_boundaries(groups):
    """Compare time cuts with a persistent retire stall in the *same* samples."""
    out = []
    for key, by_n in sorted(groups.items()):
        kind, mode, place, peer, m, pmu = key
        if pmu != "rob":
            continue
        ns = sorted(by_n)
        reps = sorted(by_n[ns[0]])
        stalls = [median(v["rob"] for v in by_n[n].values()) for n in ns]
        onset = crossing(ns, stalls, .2)
        individual = [crossing(ns, [by_n[n][r]["rob"] for n in ns], .2) for r in reps]
        rec = dict(zip(KEY, key), **curve(by_n), stall20=onset,
                   stall20_left=stalls[0] >= .2, stall20_first=stalls[0],
                   stall20_agree=sum(v == onset for v in individual),
                   stall10=crossing(ns, stalls, .1), stall30=crossing(ns, stalls, .3))
        if kind.startswith("tail"):
            k = int(kind[4:])
            rec.update(k=k, total_at_stall20=k + onset if onset is not None else None)
        else:
            rec.update(total=int(kind[5:]))
        out.append(rec)
    return out


def by_thread(summary):
    """Preserve each measurement pass's rate alongside its counter values."""
    out = []
    cases = defaultdict(dict)
    for r in summary:
        cases[r["kind"], r["place"], r["peer"]][r["pmu"]] = r
    baseline = {a: groups["disp"]["rate"] for (a, place, b), groups in cases.items()
                if place == "solo"}
    for (a, place, b), groups in sorted(cases.items()):
        require(set(groups) == {"iqdetail", "iqtail", "rob", "disp", "edge", "slots"},
                "missing PMU pass")
        for p in ("", "b_") if b != "idle" else ("",):
            own, other = (a, b) if not p else (b, a)
            r = dict(kind=a, place=place, peer=b, side="B" if p else "A",
                     worker=own, other=other)
            for pmu, data in sorted(groups.items()):
                r["rate_" + pmu] = data[p + "rate"]
                for field in EVENTS[pmu]:
                    r[("edge_" if field == "ge1" and pmu == "edge" else "") + field] = data[p + field]
            for name in ("d0", "d1", "q25", "q75", "min", "max"):
                r["rate_" + name] = groups["disp"][p + "rate_" + name]
            if own in baseline:
                r["rel"] = r["rate_disp"] / baseline[own]
            if a in baseline and b in baseline:
                r["weighted_speedup"] = (groups["disp"]["rate"] / baseline[a] +
                                         groups["disp"]["b_rate"] / baseline[b])
            out.append(r)
    return out


def analyze(folder, out):
    receipt, rows = audit(folder)
    plan = receipt["plan"]
    groups = grouped(rows)
    summary = points(groups)
    require(len(summary) == receipt["cases"], "missing case summary")
    table(out / (plan + ".csv"), summary)
    if plan in {"rob", "limits", "pressure", "schedulers", "dense", "coarse"}:
        table(out / (plan + "_cuts.csv"), boundaries(plan, groups))
    elif plan == "dispatch":
        table(out / "widths.csv", dispatch(summary))
    elif plan == "throughput":
        table(out / "rates.csv", throughput(summary))
    elif plan == "rob_tail":
        table(out / "rob_tail_cuts.csv", tail_boundaries(groups))
    elif plan == "contention":
        table(out / "contention_by_thread.csv", by_thread(summary))
    print(f"{plan}: {len(rows)} samples, {len(summary)} conditions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="*", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "summary")
    args = parser.parse_args()
    for folder in args.folders or sorted((ROOT / "data" / "raw").glob("*/audit.json")):
        analyze(folder.parent if folder.is_file() else folder, args.out)
