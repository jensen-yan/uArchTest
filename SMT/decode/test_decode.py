"""Recompute the archive and check rejection of malformed measurements."""
import csv
import json
from pathlib import Path
import tempfile
import unittest

import report


class DecodeChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(__file__).resolve().parent / "data"
        cls.groups, cls.audit, cls.raw = report.dataset(cls.data, check_sources=True)
        cls.meta = json.loads((cls.data / "host.json").read_text())
        cls.opts = cls.meta["options"]
        cls.cores = {tuple(map(int, p.split(","))): llc for p, llc in cls.meta["topology"].items()}

    def test_reproduce_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "export"
            report.export(self.data, output, self.groups, self.audit, self.raw)
            for name in ("summary.csv", "widths.csv", "audit.json"):
                with self.subTest(name=name):
                    self.assertEqual((output / name).read_bytes(), (self.data / name).read_bytes())

    def test_counter_consistency(self):
        summaries = {k: report.summary(v) for k, v in self.groups.items()}
        widths = list(report.widths(summaries))
        self.assertEqual(len(widths), 10)
        for row in widths:
            with self.subTest(record=row):
                self.assertLess(abs(row["delta"]), .01)
                self.assertLess(row["ge7"], .001)

    def test_edge_archive(self):
        folder = self.data / "edge"
        with self.assertRaisesRegex(ValueError, "wrong --edge mode"):
            report.dataset(folder)
        groups, audit, raw = report.dataset(folder, check_sources=True, edge=True)
        with tempfile.TemporaryDirectory() as path:
            output = Path(path) / "export"
            report.export(folder, output, groups, audit, raw, edge=True)
            self.assertEqual((folder / "summary.csv").read_bytes(), (output / "summary.csv").read_bytes())
        for cfg, rows in groups.items():
            rates = report.summary(rows, edge=True)
            self.assertLess(abs(rates["xor_per_cycle"] /
                                report.summary(self.groups[cfg])["xor_per_cycle"] - 1), .01)
            self.assertNotIn("ge_k", rates)
            self.assertLessEqual(rates["rise_k_max"], .501)

    def test_reject_invalid_samples(self):
        row = self.groups["main", "aligned", "shifted", "smt", 6][0]
        for field, value in (("peer_roi_ns", row["roi_ns"]-1), ("peer_running", 0),
                             ("peer_cycles", 1), ("cpu_pre_ticks", 1), ("peer_instr", 1),
                             ("switches", 1), ("cpu", row["sibling"]), ("swap", 3),
                             ("extra", row["cycles"] + 1), ("peer_decoder", -1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                report.validate({**row, field: value}, self.cores, self.opts)
        row = self.groups["main", "shifted", "shifted", "other", 0][0]
        with self.assertRaisesRegex(ValueError, "wrong other-core"):
            report.validate({**row, "other": row["cpu"], "other_sib": row["sibling"]},
                            self.cores, self.opts)

    def test_require_both_directions(self):
        lines = self.raw.decode().splitlines()
        accepted = next(i for i, r in enumerate(csv.DictReader(lines), start=1) if not r["reject"])
        del lines[accepted]
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / "host.json").write_text(json.dumps(self.meta))
            (source / "raw.csv").write_text("\n".join(lines))
            with self.assertRaisesRegex(ValueError, "missing reversed pair"):
                report.dataset(source)


if __name__ == "__main__":
    unittest.main()
