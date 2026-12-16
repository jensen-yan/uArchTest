"""Replayable, whole-process and per-phase filters for the activation experiment."""
from plan import PAIRS


def reject(row):
    sample = row["sample"]
    order = row["order"]
    reasons = []
    if not (sample["cpu"] == row["cpu"] and sample["sibling"] == row["peer_cpu"] and
            "".join(p["mode"] for p in sample["phases"]) == order):
        raise ValueError("wrong CPUs or phase order")
    if sample["sleeps"] != order.count("S") or sample["last_woke"] != int(order[-1] == "S"):
        reasons.append("futex")
    extra = max(0, row["child_ns"] - sample["cpu_ns"] - sample["peer_ns"])
    for i, own in enumerate((sample["cpu_ns"] + extra, sample["peer_ns"])):
        if row["busy_ns"][i] - own > 200000 + row["wall_ns"] * .01:
            reasons.append(("cpu_busy", "peer_busy")[i])
    last = 0
    for j, ph in enumerate(sample["phases"]):
        a, b, t = ph["before"], ph["after"], ph["target"]
        duration = t["end_ns"] - t["start_ns"]
        elapsed = b["time_ns"] - a["time_ns"]
        if not (last <= ph["request_ns"] <= ph["settled_ns"] and
                ph["settled_ns"] + 2000000 <= a["time_ns"] <= t["start_ns"] <
                t["end_ns"] <= b["time_ns"]):
            raise ValueError("phase timing / settling guard")
        last = b["time_ns"]
        if (t["cpu"], t["kind"], t["n"], t["body_insns"], t["iters"], t["ring_len"]) != (
                row["cpu"], row["kind"], row["n"], row["n"] + 5, PAIRS, PAIRS*2):
            raise ValueError("wrong loop")
        if "dram" not in t or not all(k in t for k in (("ld", "st") if row["group"] == "mem" else ("int", "fp"))):
            raise ValueError("wrong group")
        if not t["cycles"] or t["enabled"] != t["running"] or t["running"] <= 0:
            reasons.append("pmu")
        if abs(t["insns"] - t["body_insns"]*PAIRS) > 1024:
            reasons.append("instructions")
        if t["switches"] or t["faults"]:
            reasons.append("target_switch_or_fault")
        if abs(duration - t["roi_cpu_ns"]) > 30000 + duration*.01:
            reasons.append("target_time")
        if not 3.2 <= t["cycles"]/duration <= 5.0:
            reasons.append("frequency")
        if ph["woke"] != int(j > 0 and order[j-1] == "S"):
            reasons.append("futex")
        if any(a[k] != b[k] for k in ("voluntary", "forced")):
            reasons.append("peer_switch")
        if order[j] == "A":
            if a["state"] != "R" or b["state"] != "R" or a["blocks"] >= b["blocks"]:
                reasons.append("peer_active")
            if abs(elapsed - (b["cpu_ns"] - a["cpu_ns"])) > 30000 + elapsed*.01:
                reasons.append("peer_time")
        else:
            if any(o["state"] != "S" for o in (a,b)) or any(
                    a[k] != b[k] for k in ("blocks", "cpu_ns")):
                reasons.append("peer_sleep")
            if ph["peer_busy_ns"] or ph["peer_busy_ticks"]:
                reasons.append("sibling_not_idle")
    return sorted(set(reasons))
