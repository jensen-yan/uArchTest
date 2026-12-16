"""Offline audit of the two dispatch experiments."""
from collections import Counter
import csv
import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import matched
import report
import streams


class DutyChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(__file__).resolve().parent / "data"
        cls.groups, cls.audit, cls.raw = report.dataset(cls.data, check=True)
        cls.meta = json.loads((cls.data / "host.json").read_text())
        cls.opts = cls.meta["options"]
        cls.cores = {tuple(map(int, k.split(","))): v for k, v in cls.meta["topology"].items()}

    def check_export(self, source, output):
        for name in ("summary.csv", "audit.json", "host.json"):
            with self.subTest(filename=name):
                self.assertEqual((output / name).read_bytes(), (source / name).read_bytes())
        self.assertEqual(gzip.decompress((output / "raw.csv.gz").read_bytes()),
                         gzip.decompress((source / "raw.csv.gz").read_bytes()))

    def test_reproduce_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "export"
            report.export(self.data, output, self.groups, self.audit, self.raw)
            self.check_export(self.data, output)
        stats = report.sensitivity(self.groups, self.raw)
        self.assertEqual(stats["relaxed_rate_rows"], 585)
        self.assertLess(stats["max_relative_change_pct"], .022)

    def test_matched_archive(self):
        source = self.data / "matched"
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "matched"
            subprocess.run([sys.executable, self.data.parent / "matched.py", "--report", source,
                            "--check-sources", "--export", output], check=True, capture_output=True)
            self.check_export(source, output)

    def test_matched_geometry_and_encoding(self):
        for n in (192, 384):
            block = streams.body(("add", n, "block"))
            pairs = matched.paired_body(("add", n, "pairs"))
            self.assertNotEqual(pairs, block)
            self.assertEqual(Counter(block), Counter(pairs))
            self.assertEqual(list(map(len, block)), list(map(len, pairs)))
            self.assertEqual(pairs.count(streams.ADD2), n // 2)
            self.assertEqual(pairs.count(streams.ADD3), n // 2)

    def test_invalid_sample(self):
        row = self.groups["add", 384, "even", "smt", "rate"][0]
        for k, v in (("ge1", row["cycles"]+1), ("rise1", row["ge1"]+1),
                     ("peer_rise1", row["peer_ge1"]+1), ("peer_start", row["start"]+1),
                     ("peer_end", row["end"]-1), ("peer_running", 0), ("peer_cycles", 1),
                     ("peer_instr", 1), ("switches", 1), ("sibling_pre_ticks", 1),
                     ("cpu", row["sibling"]), ("swap", 3)):
            with self.subTest(field=k), self.assertRaises(ValueError):
                report.validate({**row, k: v}, self.opts, self.cores)
        row = self.groups["add", 384, "even", "other", "src"][0]
        for delta in ({"ge6": row["cycles"]+1}, {"peer_decoder": -1},
                      {"other": row["cpu"], "other_sib": row["sibling"]}):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                report.validate({**row, **delta}, self.opts, self.cores)

    def test_require_complete_grid_and_reversals(self):
        lines = self.raw.decode().splitlines()
        accepted = [i for i, r in enumerate(csv.DictReader(lines), start=1) if not r["reject"]]
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / "host.json").write_text(json.dumps(self.meta))
            for count, msg in ((1, "missing reversal"), (2, "grid incomplete")):
                skip = set(accepted[:count])
                (source / "raw.csv").write_text("\n".join(s for i,s in enumerate(lines) if i not in skip))
                with self.subTest(count=count), self.assertRaisesRegex(ValueError, msg):
                    report.dataset(source)


if __name__ == "__main__":
    unittest.main()
