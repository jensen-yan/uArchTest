"""Synthetic checks for the sparse shared-width vectors and their projections."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from compare import HIST, roi_stats
from lane_split import normalized, split


def synthetic_stats(pairs, stage="decode", width=8):
    widths, threads = HIST[stage]
    prefix = widths.split(".")[0] + ".smtLaneSplit::"
    stats = {prefix + str(a * (width + 1) + b): n for (a, b), n in pairs.items() if (a or b) and n}
    by_width, by_threads = [0] * (width + 1), [0] * 3
    for (a, b), n in pairs.items():
        by_width[a + b] += n
        by_threads[int(a > 0) + int(b > 0)] += n
    for name, bins in ((widths, by_width), (threads, by_threads)):
        values = {str(i): n for i, n in enumerate(bins)}
        values.update(total=sum(bins), samples=sum(bins), underflows=0, overflows=0,
                      max_value=max(i for i, n in enumerate(bins) if n))
        stats.update({name + "::" + k: v for k, v in values.items()})
    return stats


class TestLaneSplit(unittest.TestCase):
    def test_sparse_and_reversed(self):
        pairs = {(0, 0): 40, (4, 4): 10, (8, 0): 4, (0, 8): 6, (6, 2): 11, (2, 6): 9,
                 (5, 3): 13, (0, 5): 3, (1, 1): 4}
        row = {"cycles": 100}
        for stage in HIST:
            row.update(split("synthetic", synthetic_stats(pairs, stage), stage, 100))
            self.assertEqual(row[stage + "_0_0"], 40)
            self.assertEqual(row[stage + "_6_2"], 11)
            self.assertEqual(row[stage + "_2_6"], 9)
        metrics = normalized(row)
        for stage in HIST:
            self.assertEqual(metrics[stage + "_4_4_pct"], 10)
            self.assertEqual(metrics[stage + "_8_0_pct"], 10)
            self.assertEqual(metrics[stage + "_6_2_pct"], 20)
            self.assertEqual(metrics[stage + "_gt4_pct"], 46)
            self.assertEqual(metrics[stage + "_gt5_pct"], 30)
            self.assertEqual(metrics[stage + "_both_gt4_pct"], 33)
            self.assertEqual(metrics[stage + "_both_gt5_pct"], 20)
            self.assertAlmostEqual(metrics[stage + "_excess4_per_cycle"], .96)
            self.assertAlmostEqual(metrics[stage + "_excess5_per_cycle"], .50)

    def test_shared_ten(self):
        pairs = {(0, 0): 35, (5, 5): 20, (8, 2): 10, (2, 8): 5,
                 (0, 10): 10, (10, 0): 6, (1, 6): 4, (3, 4): 10}
        row = {"cycles": 100}
        for stage in HIST:
            stats = synthetic_stats(pairs, stage, 10)
            row.update(split("ten", stats, stage, 100, 10))
            with self.assertRaises(ValueError):
                split("wrong width", stats, stage, 100, 8)
        metrics = normalized(row, 10)
        for stage in HIST:
            self.assertEqual(metrics[stage + "_5_5_pct"], 20)
            self.assertEqual(metrics[stage + "_8_2_pct"], 15)
            self.assertEqual(metrics[stage + "_10_0_pct"], 16)
            self.assertEqual(metrics[stage + "_gt5_pct"], 35)
            self.assertEqual(metrics[stage + "_both_gt5_pct"], 19)
            self.assertAlmostEqual(metrics[stage + "_excess5_per_cycle"], 1.29)

    def test_idle(self):
        row = split("idle", synthetic_stats({(0, 0): 25}), "decode", 25)
        self.assertEqual(sum(row.values()), 25)
        self.assertEqual(row["decode_0_0"], 25)

    def test_bad_vector(self):
        for key, count in (("0", 1), ("80", 1), ("81", 0), ("-1", 1), ("1", -1),
                           ("040", 1), ("total", 3)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                stats = synthetic_stats({(0, 0): 6, (4, 4): 4})
                stats["decode.smtLaneSplit::" + key] = count
                split("bad", stats, "decode", 10)

    def test_bad_projections(self):
        for key, histogram in (("72", "threadsDecodedPerCycle"), ("39", "instsDecodedPerCycle"),
                               (None, "instsDecodedPerCycle")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, histogram):
                stats = synthetic_stats({(0, 0): 6, (4, 4): 4})
                del stats["decode.smtLaneSplit::40"]
                if key:
                    stats["decode.smtLaneSplit::" + key] = 4
                split("bad", stats, "decode", 10)

    def test_roi_and_duplicates(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as root:
            folder = Path(root)
            (folder / "completed").touch()
            (folder / "log.txt").write_text("because a thread reached the max instruction count")
            (folder / "m5out").mkdir()
            stats = folder / "m5out/stats.txt"
            key = "decode.smtLaneSplit::40"
            section = "Begin Simulation Statistics\n{}End Simulation Statistics\n"
            warmup = section.format(f"system.cpu.{key} 7\n")
            roi = f"system.cpu.{key} 4\n"
            stats.write_text(warmup + section.format(roi))
            self.assertEqual(roi_stats(folder)[key], b"4")
            stats.write_text(warmup + section.format(roi * 2))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                roi_stats(folder)


if __name__ == "__main__":
    unittest.main()
