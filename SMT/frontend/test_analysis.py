"""Regression checks against the retained dataset. No benchmark is launched."""
import csv
import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import analyze


class RecordChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(__file__).parent / "data"
        cls.groups, cls.audit, cls.meta, cls.raw = analyze.read_dataset(cls.data)
        cls.opts = cls.meta["options"]
        cls.cores = {tuple(map(int, k.split(","))): v for k, v in cls.meta["topology"].items()}

    def test_archive(self):
        self.assertEqual(self.audit, json.loads((self.data / "audit.json").read_text()))
        pages = json.loads((self.data / "pages.json").read_text())
        self.assertEqual(pages["binary_sha256"], self.meta["binary_sha256"])
        self.assertEqual({r["kernel"] for r in pages["layouts"]}, {"a_itlb", "b_itlb"})
        for name, digest in self.meta["sources"].items():
            self.assertEqual(hashlib.sha256((self.data.parent / name).read_bytes()).hexdigest(), digest)
        result = {cfg: analyze.summarize(rows) for cfg, rows in self.groups.items()}
        with tempfile.TemporaryDirectory() as d:
            analyze.export(Path(d), result, self.audit)
            self.assertEqual((self.data / "summary.csv").read_bytes(), (Path(d) / "summary.csv").read_bytes())

    def test_invalid_sample(self):
        row = self.groups["itlb", 64, "idle", 1, "idle", 0][0]
        for field, val in (("cpu_pre_ticks", "1"), ("sibling_ticks", "1"),
                           ("switches", "1"), ("running", "0"), ("instr", "13")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                analyze.validate({**row, field: val}, self.opts, self.cores)
        for cfg, event in ((("ras", 32, "hold", 32, "smt", 0), "ev1"),
                           (("jcc", 16, "jcc", 16, "smt", 0), "ev2")):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                analyze.validate({**self.groups[cfg][0], event: "0"}, self.opts, self.cores)

    def test_orphaned_pair(self):
        lines = self.raw.decode().splitlines()
        accepted = next(i for i, r in enumerate(csv.DictReader(lines), start=1) if not r["reject"])
        lines.pop(accepted)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "host.json").write_text(json.dumps(self.meta))
            (Path(d) / "raw.csv.gz").write_bytes(gzip.compress("\n".join(lines).encode()))
            with self.assertRaisesRegex(ValueError, "missing or duplicate pair"):
                analyze.read_dataset(Path(d))


if __name__ == "__main__":
    unittest.main()
