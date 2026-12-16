"""Negative controls for the archive verifier and the whole-triple filters."""
import copy
import gzip
import json
from pathlib import Path
import unittest

from analyze import audit, summary
from quality import reject

DATA = Path(__file__).resolve().parent/"data"


class TestActivation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.host = json.loads((DATA/"host.json").read_text())
        with gzip.open(DATA/"samples.jsonl.gz","rt") as src:
            cls.rows = [json.loads(line) for line in src]
        cls.valid = [r for r in cls.rows if not r["reject"]]

    def test_replay(self):
        info,rows = audit(self.host,self.rows)
        self.assertEqual(info["accepted"],len(self.valid))
        self.assertEqual(info["phases"],3*len(self.valid))
        curves,phases,edges = summary(rows)
        self.assertEqual(len(curves),30)
        self.assertTrue(all(row["triples"] == 2*self.host["reps"] for row in phases))
        self.assertEqual(len(edges),2*2*3*2*self.host["reps"])

    def test_lost_or_corrupted_partner(self):
        rows = list(self.rows)
        i = rows.index(self.valid[0])
        with self.assertRaises(ValueError):
            audit(self.host,rows[:i]+rows[i+1:])
        rows[i] = dict(rows[i],seed=rows[i]["seed"]+1)
        with self.assertRaises(ValueError):
            audit(self.host,rows)

    def test_bad_states(self):
        original = next(r for r in self.valid if r["order"] == "ASA")
        for phase,path,v,reason in (
                (0,"after.state","S","peer_active"),(0,"after.cpu_ns",0,"peer_time"),
                (1,"after.state","R","peer_sleep"),(1,"after.blocks",0,"peer_sleep"),
                (1,"peer_busy_ns",1,"sibling_not_idle"),(1,"peer_busy_ticks",1,"sibling_not_idle"),
                (1,"target.faults",1,"target_switch_or_fault"),
                (2,"woke",0,"futex"),(2,"target.running",0,"pmu"),
                (2,"target.insns",1,"instructions"),(2,"target.switches",1,"target_switch_or_fault")):
            with self.subTest(phase=phase,path=path):
                row = copy.deepcopy(original)
                p = row["sample"]["phases"][phase]
                keys = path.split(".")
                for k in keys[:-1]:
                    p = p[k]
                p[keys[-1]] = v
                self.assertIn(reason,reject(row))

    def test_too_early(self):
        row = copy.deepcopy(self.valid[0])
        ph = row["sample"]["phases"][0]
        ph["settled_ns"] = ph["before"]["time_ns"] - 100
        with self.assertRaises(ValueError):
            reject(row)


if __name__ == "__main__":
    unittest.main()
