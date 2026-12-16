"""Recompute the short-chain tables and verify branch accounting."""
import csv
import json
from pathlib import Path
import tempfile
import unittest

import short_report as report


class ShortChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path(__file__).resolve().parent/"data/short"
        cls.groups,cls.audit,cls.meta,cls.raw = report.dataset(cls.source,check_sources=True)

    def test_recompute(self):
        rows = list(report.summary(self.groups))
        self.assertEqual(len(rows), 2*len(report.short.CASES))
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/"export"
            report.export(output,self.source,rows,self.audit,self.raw)
            for name in ("summary.csv","audit.json","host.json"):
                self.assertEqual((output/name).read_bytes(), (self.source/name).read_bytes())

    def test_loop_accounting(self):
        row = dict(N=8,iters=512,cycles=2*4607,location="smt",peer_wall_ns=100,roi_ns=100,
                   peer_loops=512,ev2=4607,brmiss=0)
        result = report.metrics(row)
        self.assertEqual(result["with_loop"], .5)
        self.assertEqual(result["core_with_loop"], 1)
        self.assertEqual(result["body"], 4096/9214)
        self.assertEqual(result["core_body"], 4096/4607)

    def test_incorrect_taken_count(self):
        rows = list(csv.DictReader(self.raw.decode().splitlines()))
        sample = next(r for r in rows if not r["reject"] and r["location"] == "smt")
        sample["ev2"] = str(int(sample["ev2"]) - int(sample["iters"]))
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            (tmp/"host.json").write_text(json.dumps(self.meta))
            with (tmp/"raw.csv").open("w",newline="") as f:
                writer = csv.DictWriter(f,fieldnames=rows[0])
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaisesRegex(ValueError,"wrong taken count"):
                report.dataset(tmp)


if __name__ == "__main__":
    unittest.main()
