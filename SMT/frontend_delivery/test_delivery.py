"""Geometry, filtering and offline replay. No perf access or CPU pinning required."""
import csv
import json
import subprocess
import sys
import unittest
from pathlib import Path

import collect
import kernels
import report

DATA = kernels.ROOT/"data"


def read(path):
    with (path/"summary.csv").open() as f:
        return {(r["target"],r["peer"],int(r["layout"])):r for r in csv.DictReader(f)}


class Geometry(unittest.TestCase):
    def test_all_paths(self):
        # Independent reference order for every possible DL, not only archived inputs.
        for flag in range(256):
            expected = []
            for base in range(0,126,3):
                jump = (flag >> ((base//3)%8)) & 1
                expected.extend([base,base+1+jump,base+2-jump])
            expected += [126,127]
            pc = 0
            for i in expected:
                self.assertEqual(pc,i)
                pc = kernels.next_site(i) if kernels.mask(i)&flag else i+1
            self.assertEqual(pc,128)

    def test_counts_and_labels(self):
        self.assertEqual([kernels.work(f"cc{i}")[1] for i in range(9)],
                         [0,18,36,51,66,81,96,111,126])
        for t in ("ccAltA","ccAltB","ccRunA","ccRunB"):
            self.assertEqual(kernels.work(t),(768,63))
            for layout in (0,1):
                self.assertEqual(kernels.index("t",layout,t),kernels.index("t",layout,"cc0"))
        for t,spec in kernels.TARGETS.items():
            n,b = kernels.work(t)
            if spec.stride:
                self.assertEqual(spec.stride*b,2048)
                self.assertEqual((spec.fills+1)*b,n)
                self.assertLess(len(kernels.payload(t))//2+spec.jmp_bytes,spec.stride)
            else:
                self.assertEqual((n,b),(768,0))
                self.assertEqual(len(kernels.payload(t))//2, {2:1536,3:2304,23:1920}[spec.xor_bytes])


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.opts = json.loads((DATA/"host.json").read_text())["options"]
        cls.groups,cls.audit,_ = report.dataset(DATA,True)

    def test_rejections(self):
        sample = self.groups[kernels.JUMP,"p1","rate"][0]
        def check(tag, **changed):
            self.assertIn(tag,collect.reasons(dict(sample,**changed),self.opts))
        check("peer_switch",peer_switches=1)
        check("peer_pmu",peer_running=1)
        check("bad_taken",taken=sample["taken"]+256)
        check("bad_instr",instr=sample["instr"]+512)
        check("threshold",ge1=sample["dispatch"]+1)
        check("peer_window",peer_roi_ns=sample["roi_ns"]*2)
        check("no_bracket",peer_start=sample["start"]+1)
        check("cpu_prebusy",cpu_pre_ticks=2)
        check("sibling_busy",sibling_busy=sample["peer_cpu_ns"]+2000000)

    def test_pairing(self):
        pairs = {}
        for key,group in self.groups.items():
            for r in group:
                pairs.setdefault((key,r["rep"]),[]).append(r)
        report.check_pairs(pairs,self.opts)
        pair = next(iter(pairs.values()))
        pair[1] = dict(pair[1],swap=pair[0]["swap"])
        with self.assertRaisesRegex(ValueError,"pair mismatch"):
            report.check_pairs(pairs,self.opts)

    def test_full_replay(self):
        self.assertEqual(report.csv_bytes(report.results(self.groups)),(DATA/"summary.csv").read_bytes())
        for name in ("slots","phase","boundary"):
            subprocess.run([sys.executable,"-B",kernels.ROOT/f"{name}.py","--report",
                            DATA/name,"--check-sources"],check=True,stdout=subprocess.DEVNULL)
        main,slots,phase = map(read,(DATA,DATA/"slots",DATA/"phase"))
        self.assertEqual((len(main),len(slots),len(phase)),(400,84,128))
        for key,row in slots.items():
            self.assertAlmostEqual(float(row["slots"]),6,delta=.002)
            self.assertAlmostEqual(float(row["retention"]),float(main[key]["retention"]),delta=.001)
        meta = [json.loads((folder/"host.json").read_text())
                for folder in (DATA,DATA/"slots",DATA/"phase",DATA/"boundary")]
        self.assertEqual(meta[0]["pcs"],meta[1]["pcs"])
        self.assertEqual(meta[0]["pcs"],meta[2]["pcs"])
        self.assertEqual(meta[0]["pcs"],meta[3]["pcs"])

    def test_boundary(self):
        # Count bytes to the JMP independently of the collection offset list.
        table = read(DATA/"boundary")
        self.assertEqual(len(table),60)
        for name in ("s32x2n8","s32x3n8"):
            size = len(bytes.fromhex(kernels.payload(name)))
            for first in range(29,34):
                label = f"{name}@{64+first-size}"
                for layout in (0,1):
                    for peer in ("p1","p768"):
                        val = float(table[label,peer,layout]["retention"])
                        self.assertAlmostEqual(val,.95 if first<=30 else .667 if first==32 else .621,
                                               delta=.012)


if __name__ == "__main__":
    unittest.main()
