"""Validate the actual SE configuration, guest images, events and timing."""
import configparser
import csv
import json
from pathlib import Path
import re
from statistics import median
import tempfile

import replay
import sweep as recovery
import run as rob
from run import check, image_hash

HERE = Path(__file__).resolve().parent
COMMON = {
    "numThreads": 2, "enableSpMT": False, "decodeWidth": 5, "renameWidth": 5,
    "commitWidth": 8, "enableDispatchStage": False, "enableMoveElimination": False,
    "enableConstantFolding": False, "smtPregPolicy": "Dynamic", "smtIQPolicy": "Dynamic",
    "numPhysIntRegs": 224, "numPhysFloatRegs": 256, "smtFetchPolicy": "RoundRobin",
    "smtDecodePolicy": "MultiPriority", "smtCommitPolicy": "RoundRobin",
    "smtFetchBlockPolicy": "BaseLine", "smtMlpFetchBlockPolicy": "DisableMlp",
    "enableTwoFetch": False, "LQEntries": 120, "SQEntries": 64, "RARQEntries": 96,
    "RAWQEntries": 56, "smtRARQPolicy": "Dynamic", "smtRAWQPolicy": "Dynamic",
    "SbufferEntries": 16, "SbufferEvictThreshold": 8, "smtLQBorrowBaseReserveEntries": 54,
    "smtSQBorrowBaseReserveEntries": 29, "smtLQBorrowDonorHoldCycles": 1,
    "smtSQBorrowDonorHoldCycles": 8, "lsqBorrowDonorSkipRenameGate": True,
    "branchPred.smtFTQPolicy": "Partitioned", "branchPred.ftq_size": 64,
    "branchPred.fsq_size": 64, "branchPred.type": "DecoupledBPUWithBTB",
    "branchPred.abtb.enabled": True, "branchPred.microtage.enabled": True,
    "branchPred.pairtage.enabled": False, "branchPred.pairtage.enableTwoTaken": False,
    "dcache.mshrs": 16, "BankConflictCheck": True, "EnableLdMissReplay": True,
    "EnablePipeNukeCheck": True, "DcacheSetBits": 8, "EnablePHASTMDP": True,
}
DIFFS = {
    "iewToFetchDelay": (4, 2), "enableDecodeFusionCompaction": (False, True),
    "robWalkPolicy": ("Replay", "NaiveCpt"), "valuePred": ("Null", "system.cpu.valuePred"),
    "branchPred.ubtb.numEntries": (32, 64), "branchPred.ubtb.usingS3Pred": (True, False),
    "branchPred.abtb.usingS3Pred": (True, False),
    "branchPred.microtage.trainingStage": ("Commit", "Resolve"),
    "branchPred.tage.tableSizes": ("2048 " * 7 + "2048", "2048 2048 8192 8192 8192 8192 8192 2048"),
    "branchPred.tage.numWays": ("2 2 2 2 2 2 2 2", "2 2 4 2 2 2 2 2"),
    "icache.hit_under_block": (False, True), "dcache.hit_under_block": (False, True),
    "icache.icache_data_bank_bytes": (0, 8), "dcache.tag_load_read_ports": (3, 100),
    "dcache.simulate_dcache_refill": (False, True), "DcacheSetDivNum": (1, 2),
    "sbufferBankWriteAccurately": (False, True), "store_prefetch_train": (True, False),
    "scheduler.enableFpDivSqrtPipelining": (False, True),
    **{f"branchPred.{bp}.smtTidPartitioned": (False, True)
       for bp in ("ubtb", "abtb", "microtage", "mbtb", "tage", "ittage", "mgsc")},
}


def ini(out, expected, aligned):
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.optionxform = str
    cfg.read(out / "config.ini")
    full = {**COMMON, **expected, **{k: v[aligned] for k, v in DIFFS.items()}}
    params = {"system.cpu." + k: v for k, v in full.items()}
    params.update({
        "system.cpu_clk_domain.clock": recovery.PERIOD, "system.mem_ctrls.type": "SimpleMemory",
        "system.mem_ctrls.latency": 100000, "system.multi_thread": True, "root.full_system": False,
        "system.l2_wrappers.data_sram_banks": 2 if aligned else 1,
        "system.l2_wrappers.dir_sram_banks": 2 if aligned else 1,
        "system.tol2bus_list.forward_latency": 0 if aligned else 3,
        "system.tol2bus_list.response_latency": 1 if aligned else 4,
        "system.tol2bus_list.hint_wakeup_ahead_cycles": 1 if aligned else 2,
        "system.l3.num_slices": 4 if aligned else -1,
    })
    if aligned:
        params["system.cpu.valuePred.type"] = "CompositeValuePredictor"
        for i in range(4):
            key = f"system.l2_wrappers.slices{i}.inner_cache."
            params[key + "wpu"] = "Null"
            params[key + "replacement_policy.type"] = "XSDRRIPRP"
            params[key + "replacement_policy.mode"] = 2
        for i, direction in enumerate(("req", "resp")):
            key = f"system.tol2bus_list.layer_bandwidth_configs{i}."
            params[key + "direction"] = direction
            params[key + "max_per_cycle"] = 2
            params[key + "port_index"] = i
    for key, val in params.items():
        section, _, attr = key.rpartition(".")
        value = cfg[section][attr]
        target = str(val).lower() if isinstance(val, bool) else str(val)
        check(value == target, f"{out.name} {key}: {value} != {target}")
    iq = [cfg[sec]["smtIQWatermark"] for sec in cfg.sections() if "smtIQWatermark" in cfg[sec]]
    check(len(iq) == 21 and set(iq) == {"0"}, "unexpected IQ watermarks")
    check(all(cfg[sec].get("prefetcher", "Null") == "Null" for sec in cfg.sections()), "prefetch enabled")
    return {sec + "." + key: value for sec in cfg.sections() for key, value in cfg[sec].items()
            if key != "children" and not sec.startswith(("system.cpu.workload", "system.redirect_paths"))}


def read_csv(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def load_stats(out):
    text = (out / "stats.txt").read_text()
    check(text.count("Begin Simulation Statistics") == 1, f"ambiguous ROI at {out}")
    return {k: int(v) for k, v in re.findall(r"^(\S+)\s+(\d+)\s", text, re.M)}


def measure(args, t, out, images, params):
    stats = load_stats(out)
    def stat(key):
        return stats["system.cpu." + key]
    c = dict(profile=t.profile, mispred=stat("commit.branchMispredicts::0"),
             peer_mispred=stat("commit.branchMispredicts::1"),
             cycles=stat("numCycles"), iq_full=stat("iew.iqFullEvents"),
             lsq_full=stat("iew.lsqFullEvents"), reg_full=stat("rename.fullRegistersEvents::total"),
             rob_full=stat("commit.ROBFull::0"), peer_rob_full=stat("commit.ROBFull::1"),
             rab_peak=stat("rename.rabPeakOccupancy"),
             snapshot_squashes=stat("rob.snapshotSquashWidth::samples"),
             l3_misses=stats["system.l3.demandMisses::cpu.data"],
             vp_predicted=stat("valuePred.VPpredicted") if t.profile == "aligned" else "",
             vp_squashes=stat("commit.squashDueToValuePrediction::total"))
    check(max(c["mispred"], c["peer_mispred"]) <= 5, f"branch interference at {out}")
    if t.is_lsq:
        summary, events = replay.measure(t.case, out)
        summary["mode"] = t.mode
        for e in events:
            e["mode"] = t.mode
        return {**c, **summary}, [dict(profile=t.profile, **e) for e in events]
    loads, peer = [stat(f"commit.committedInstType_{i}::MemRead") for i in range(2)]
    check(abs(c["l3_misses"] - loads - peer) <= 6, f"unexpected L3 misses at {out}")
    donor = params["smtBorrowDonorReserveEntries"]
    if t.kind == "rob":
        check(loads == 2 * args.iters and peer == 0 and stat("commit.instsCommitted::1") > 0
              and stat("commit.instsCommitted::0") == args.iters * 2 * (t.n + 1) + 3,
              "guest mismatch")
        base = 0 if t.mode == "part352" else 72
        occ = rob.occupancy(out / "rob.log.gz", stats["finalTick"] - stats["simTicks"],
                            rob.load_pcs(args, images[0], t.n), 0, loads, t.n, 352, base,
                            recovery.PERIOD)
        check(0 < occ["peak"] <= (352 - donor if base else 176), "unexpected ROB peak")
        return dict(**c, case=t.mode, gap=t.n, **occ, cycles_per_pair=round(c["cycles"] / args.iters, 4),
                    l3_miss_concurrency=round(stats["system.l3.demandMissLatency::cpu.data"] /
                                              stats["simTicks"], 5)), []
    check(loads == recovery.ITERS * 3 and 0 < peer < recovery.ITERS * 8, "wrong recovery guest")
    events = recovery.measure(out, recovery.symbols(args.prefix, images[0]), 66, 0, donor)
    long = [e for e in events if e["longest_gap"] >= 20]
    info = dict(policy=t.mode, phase=t.n, gap=66, tid=0)
    row = dict(**c, **info, events=len(events), long_gaps=len(long),
               long_below_width=sum(e["gap_free"] < 5 for e in long),
               long_resume_next=sum(e["readmit_after_peer_free"] == 1 for e in long),
               above_280=sum(e["above_280"] for e in events),
               **{k + "_p50": median(e[k] for e in events)
                  for k in ("second_ld_in", "finish_retire", "longest_gap", "first_after_gate")})
    return row, [dict(profile=t.profile, **info, **e) for e in events]


def compare_original(groups):
    """Use the isolated runs as reference data, never as simulator input."""
    cases = (
        ("rob", "xs/data/points.csv", ("case", "gap")),
        ("lsq", "xs_lsq/points.csv", ("group", "n", "mode")),
        ("lsq-events", "xs_lsq/events.csv", ("group", "n", "mode", "turn")),
        ("recovery", "xs_recovery/summary.csv", ("policy", "phase", "gap", "tid")),
        ("recovery-events", "xs_recovery/events.csv", ("policy", "phase", "gap", "tid", "turn")),
    )
    for group, path, keys in cases:
        def key(row):
            return tuple(str(row[k]) for k in keys)
        reference = {key(r): r for r in read_csv(HERE.parent / path)}
        for profile in ("queues", "aligned"):
            subset = [r for r in groups[group] if r["profile"] == profile and r.get("mode") != "target"]
            shared = set(subset[0]) & set(reference[key(subset[0])])
            changes = [k for r in subset for k in shared if str(r[k]) != reference[key(r)][k]]
            yield dict(table=group, profile=profile, rows=len(subset), common_fields=len(shared),
                       changed_values=len(changes), changed_fields=" ".join(sorted(set(changes))))
        if group.startswith("lsq"):
            aligned = {key(r): r for r in groups[group] if r["profile"] == "aligned"}
            subset = [r for r in aligned.values() if r["mode"] == "target"]
            shared = set(subset[0]) - {"mode"}
            changes = [k for r in subset for k in shared if r[k] != aligned[key({**r, "mode": "fixed"})][k]]
            yield dict(table=group, profile="target-vs-fixed", rows=len(subset),
                       common_fields=len(shared), changed_values=len(changes),
                       changed_fields=" ".join(sorted(set(changes))))


def report(args, runs):
    old = HERE.parent
    windows = {(r["case"], int(r["gap"])): r for r in read_csv(old / "xs/data/points.csv")}
    lsq_images = json.loads((old / "xs_lsq/manifest.json").read_text())["image_sha256"]
    rec_images = json.loads((old / "xs_recovery/manifest.json").read_text())["image_sha256"]
    groups = {name: [] for name in ("rob", "lsq", "lsq-events", "recovery", "recovery-events",
                                    "images", "config-delta")}
    profiles = {}
    for t, (out, images, params) in runs.items():
        if t.is_lsq:
            expected = [lsq_images[f"{t.kind}-n{t.n}-p0"], lsq_images["peer"]]
        elif t.kind == "recovery":
            expected = [rec_images[f"p{t.n}-g66"], rec_images["peer"]]
        else:
            ref = windows[t.mode, t.n]
            expected = [ref["image_sha256"], ref["peer_sha256"]]
        check([image_hash(args.prefix, elf) for elf in images] == expected, f"guest changed at {out}")
        groups["images"].append(dict(point=t.label, probe_sha256=expected[0], peer_sha256=expected[1]))
        cfg = ini(out, params, t.profile == "aligned")
        reference = profiles.setdefault(t.profile, cfg)
        allowed = {"system.cpu." + k for k in (
            "smtROBPolicy", "smtBorrowDonorReserveEntries", "smtLSQPolicy",
            "smtLQBorrowDonorReserveEntries", "smtSQBorrowDonorReserveEntries")}
        diff = {k for k in cfg.keys() | reference.keys() if cfg.get(k) != reference.get(k)}
        check(diff <= allowed, f"unrelated config changes at {out}: {diff - allowed}")
        try:
            summary, events = measure(args, t, out, images, params)
        except Exception as e:
            raise RuntimeError(f"replay failed at {out}") from e
        if t.profile == "se":
            check(all(str(v) == ref[k] for k, v in summary.items() if k in ref),
                  f"baseline drift at {out}")
        group = "lsq" if t.is_lsq else t.kind
        groups[group].append(summary)
        if events:
            groups[group + "-events"].extend(events)
    for (a, x), (b, y) in zip(profiles.items(), list(profiles.items())[1:]):
        diff = sorted(k for k in x.keys() | y.keys() if x.get(k) != y.get(k))
        check(b == "aligned" or len(diff) == 1, f"{a} to {b} changed {diff}")
        for k in diff:
            groups["config-delta"].append(dict(before=a, after=b, key=k, original=x.get(k), new=y.get(k)))
    groups["comparison"] = list(compare_original(groups))
    for name, rows in groups.items():
        path = args.out / f"{name}.csv"
        if args.recheck:
            with tempfile.TemporaryDirectory() as tmp:
                other = Path(tmp) / path.name
                recovery.write_table(other, rows)
                check(path.read_bytes() == other.read_bytes(), f"table drift at {path}")
        else:
            recovery.write_table(path, rows)
        print(name, len(rows), flush=True)
