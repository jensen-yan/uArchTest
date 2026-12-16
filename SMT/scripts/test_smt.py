"""Offline tests. No PMU or processor-specific instructions are executed."""
import copy
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from analyze import (EVENTS, by_thread, curve, crossing, dispatch, knee, longest_run,
                     tail_boundaries, throughput, values)
from audit import audit, counts, export
from experiments import PLANS
from plans import point, smoke
from run import cpu_list, reject
from verify import check_body


def worker(cpu, kind, n):
    i = 1024
    body = counts()[kind, n]
    return dict(cpu=cpu, kind=kind, n=n, iters=i, body_insns=body,
                start_ns=1000, end_ns=1001000, cycles=3600000, insns=i*body,
                enabled=1000000, running=1000000, cpu_ns=1100000,
                roi_cpu_ns=1000000, switches=0, faults=0, ring_len=0,
                rob=0, ops=i, dram=2*i)


def sample():
    case = next(smoke())
    occ = {"1": 0, "193": 0}
    a = worker(1, case.kind, case.n)
    a["ring_len"] = 2048
    return dict(**asdict(case), case=0, repeat=0, attempt=1, utc="2026-12-15",
                direction=0, cpu=1, peer_cpu=193, llc="test", size=1024, seed=51,
                sample=dict(a=a), pre_ns=occ.copy(), pre_ticks=occ.copy(),
                busy_ns={"1": 1100000, "193": 0}, busy_ticks={"1": 1, "193": 0},
                pre_elapsed_ns=20000000, wall_ns=1200000, child_ns=1100000, reject=[])


class Sampling(unittest.TestCase):
    def test_placement(self):
        self.assertEqual(cpu_list("0-2,8,10-11"), [0, 1, 2, 8, 10, 11])
        with self.assertRaises(ValueError):
            point("rob", 10, other=True)
        with self.assertRaises(ValueError):
            point("rob", 10, "hold_rob")
        for name, factory in PLANS.items():
            cases = list(factory())
            self.assertEqual(len(cases), len(set(cases)), name)
            self.assertTrue(cases)

    def test_reject(self):
        row = sample()
        self.assertFalse(reject(row, 3.2))
        self.assertEqual(values(row)["dram"], 2)
        for path, val, flag in [
            (("sample", "a", "switches"), 1, "a_switch"),
            (("sample", "a", "faults"), 1, "a_fault"),
            (("sample", "a", "running"), 999999, "a_pmu"),
            (("sample", "a", "cycles"), 3000000, "a_freq"),
            (("sample", "a", "insns"), 0, "body"),
            (("sample", "a", "roi_cpu_ns"), 900000, "a_offcpu"),
            (("busy_ticks", "193"), 1, "sibling_ticks"),
            (("busy_ns", "193"), 500000, "sibling"),
            (("busy_ns", "1"), 1600000, "busy"),
        ]:
            test = copy.deepcopy(row)
            node = test
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = val
            self.assertEqual(reject(test, 3.2), [flag])

    def test_peer(self):
        row = sample()
        row["sample"]["b"] = b = worker(193, "hold_rob", 64)
        b.update(start_ns=1001, ring_len=b["iters"])
        self.assertEqual(reject(row, 3.2), ["bracket", "peer_wrap"])
        b.update(start_ns=0, end_ns=1020000, ring_len=0)
        row["mode"] = "rate"
        self.assertIn("duration", reject(row, 3.2))

    def test_archive(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            cfg = dict(plan="smoke", cases=[asdict(x) for x in smoke()],
                       repeats=1, pairs=1024, hot_pairs=1024, us=16000, seed=51,
                       host="test", started="2026-12-15", min_ghz=3.2,
                       topology=[[[1, 193], "test"]], controller=0, sha256={})
            (path / "manifest.json").write_text(json.dumps(cfg))
            log = path / "samples.jsonl"
            x = sample()
            log.write_text(json.dumps(x) + "\n")
            with self.assertRaisesRegex(ValueError, "incomplete"):
                audit(path, check_sources=False)
            rec, _ = audit(path, check_sources=False, partial=True)
            dest = path / "archive"
            export(path, dest, rec)
            self.assertEqual(audit(dest, check_sources=False, partial=True)[0], rec)
            with (dest / "samples.jsonl.gz").open("ab") as f:
                f.write(b"changed")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                audit(dest, check_sources=False, partial=True)
            for bad, reason in [({"seed": 52}, "wrong chain"), ({"reject": ["busy"]}, "gate"),
                                ({"cpu": 193}, "direction"), ({"n": 1234}, "case mismatch")]:
                log.write_text(json.dumps({**x, **bad}) + "\n")
                with self.assertRaisesRegex(ValueError, reason):
                    audit(path, check_sources=False, partial=True)
            log.write_text((json.dumps(x) + "\n") * 2)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                audit(path, check_sources=False, partial=True)


class Measurement(unittest.TestCase):
    def test_disassembly(self):
        ops = [(64, "nop"), (65, "dec %rcx"), (68, "jne 40 <x>"),
               (70, "mov %rdi,%rax"), (73, "mov %rsi,%rdx"), (76, "vzeroupper"), (79, "ret")]
        check_body("test", ops, ["nop"])
        with self.assertRaisesRegex(ValueError, "mismatches"):
            check_body("test", ops, ["lfence"])
        ops[2] = (68, "jne 41 <y>")
        with self.assertRaisesRegex(ValueError, "64B"):
            check_body("test", ops, ["nop"])

    def test_boundary(self):
        self.assertEqual(longest_run([1, 8, 12, 13, 14, 15, 22, 32]), [12, 13, 14, 15])
        ns = list(range(10))
        self.assertIsNone(knee(ns, list(range(10)))["n50"])
        self.assertIsNone(crossing(ns, [200] * 10, 180))
        self.assertIsNone(crossing(ns, [130] * 9 + [220], 180))
        data = [130, 130, 225, 130, 130, 130, 230, 230, 230, 230]
        self.assertEqual(crossing(ns, data, 180), 6)
        by_n = {n: {0: {"ns": t}, 1: {"ns": t + 1}} for n, t in zip(ns, data)}
        metric = curve(by_n)
        self.assertEqual((metric["n50"], metric["falls"], metric["agreement"]), (6, 1, 2))

    def test_rate_controls(self):
        main, control, mixed = throughput([
            dict(kind="zero", place="solo", peer="idle", rate=6),
            dict(kind="fence", place="smt", peer="zero", rate=.2, b_rate=3, sum_rate=3.2),
            dict(kind="zero", place="smt", peer="fence", rate=3, b_rate=.2, sum_rate=3.2)])
        self.assertEqual((main["a_rel"], control["b_rel"], mixed["a_rel"]), (1, .5, .5))
        for row in (control, mixed):
            self.assertNotIn("weighted_speedup", row)

    def test_tail_and_censor(self):
        def series(first):
            return {n: {i: {"ns": 130 if n < 6 else 235, "rob": .52 if n >= first else .004}
                        for i in (0, 1)} for n in range(10)}
        a, b = tail_boundaries({
            ("tail4", "cold", "smt", "pause", 16, "rob"): series(2),
            ("tail4", "cold", "smt", "pause", 16, "check"): series(0),
            ("total12", "cold", "smt", "pause", 16, "rob"): series(0),
        })
        self.assertEqual((a["n50"], a["stall20"], a["total_at_stall20"]), (6, 2, 6))
        self.assertEqual((a["stall20_agree"], a["stall10"], a["stall30"]), (2, 2, 2))
        self.assertEqual((b["n50"], b["total"], b["stall20_left"], b["stall20"]),
                         (6, 12, True, None))

    def test_by_thread(self):
        points = []
        for kind, peer, x in (("add", "idle", 4), ("mul", "idle", 1), ("add", "mul", 1)):
            for pmu in ("iqdetail", "iqtail", "rob", "disp", "edge", "slots"):
                row = dict(kind=kind, peer=peer, place="solo" if peer == "idle" else "smt", pmu=pmu)
                for pre, v in (("", x), ("b_", .5)):
                    row[pre+"rate"] = v
                    for suffix in ("q25", "q75", "min", "max", "d0", "d1"):
                        row[pre+"rate_"+suffix] = v
                    for event in EVENTS[pmu]:
                        row[pre+event] = v / 10 if pmu != "edge" else .32
                points.append(row)
        a, b = [r for r in by_thread(points) if r["place"] == "smt"]
        self.assertEqual((a["worker"], a["sch1"], a["ge1"], a["edge_ge1"]), ("add", .1, .1, .32))
        self.assertEqual((b["worker"], b["sch1"], b["rel"], b["weighted_speedup"]),
                         ("mul", .05, .5, .75))
        with self.assertRaisesRegex(ValueError, "missing PMU"):
            by_thread(points[:-1])

    def test_width(self):
        summary = [dict(kind="zero", place="solo", peer="idle", pmu=group, **row)
                   for group, row in [("disp", dict(rate=5.95, disp=6, ge1=1, ge6=1)),
                                      ("mid", dict(ge2=1, ge3=1, ge4=1)),
                                      ("tail", dict(ge5=1, ge6=1, ge7=0)),
                                      ("edge", dict(ge1=1, rise1=0, rise6=0)),
                                      ("slots", dict(opcache=6, decoder=0, smt=0))]]
        w = dispatch(summary)[0]
        self.assertEqual((w["tail_error"], w["inversion"], w["active_run"]), (0, 0, None))


if __name__ == "__main__":
    unittest.main()
