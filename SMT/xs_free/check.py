#!/usr/bin/env python3
"""Cross-check the archived exception set and both Commit windows, without gem5."""
from collections import Counter, defaultdict
import csv
import gzip
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "xs_reserve/data/recovery/events.csv.gz"
KEY = ("policy", "phase", "gap", "tid", "turn")


def read(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as stream:
        for raw in csv.DictReader(stream):
            row = {k: v if k == "policy" or k.endswith("_sn") else int(v) for k, v in raw.items()}
            yield tuple(row[k] for k in KEY), row


def main():
    original = {}
    count = long = 0
    for key, row in read(SOURCE):
        count += 1
        if row["longest_gap"] >= 20:
            long += 1
            assert row["readmit_after_peer_free"] == 1
            if row["gap_free"] >= 5:
                assert key not in original
                original[key] = row
    events = {}
    for key, e in read(HERE / "events.csv"):
        assert key not in events
        events[key] = e
        source = original[key]
        assert all(e[k] == source[k] for k in source.keys() & e.keys())
        assert e["gap_own"] + e["gap_peer"] + e["gap_free"] == 352
        free = [e[f"free_end_{i}"] for i in range(4)]
        assert e["gap_free"] - e["peer_add_same"] == free[0]
        assert free[0] - e["peer_add_later"] == free[3]
        assert free[3] == e["free_before_release"] == 352 - e["gap_own"] - e["peer_before_release"]
        assert e["first_below_5"] == next(i for i, f in enumerate(free) if f < 5)
        assert all(a-b in (0, 5) for a, b in zip(free, free[1:]))
        assert e["low_at_admission_cycles"] == e["peer_free_delay"] - e["first_below_5"]
        assert e["longest_gap"] == e["peer_free_delay"] + 1
        assert e["peer_retired"] == 8 and e["free_after_release"] == free[3] + 8
        assert e["peer_before_own_at_resume"] == 0 and e["own_inserted_at_resume"] == 5
        assert e["free_before_own_at_resume"] == e["free_after_release"]
        assert e["gap_start"] + e["longest_gap"] + e["second_after_resume"] == e["second_ld_in"]
    assert events.keys() == original.keys()
    print(count, "events,", long, "long,", len(events), "exceptions,", len({k[:-1] for k in events}), "cases")
    print("same, later, first below 5:", Counter((e["peer_add_same"], e["peer_add_later"],
                                                e["first_below_5"]) for e in events.values()))
    print("low / no insert:", sum(e["low_at_admission_cycles"] for e in events.values()),
          sum(e["longest_gap"] - 1 for e in events.values()))
    for k in ("free_before_release", "first_below_5", "second_after_resume"):
        print(k, Counter(e[k] for e in events.values()))
    for k in ("longest_gap", "low_at_admission_cycles", "second_ld_in", "finish_retire"):
        v = [e[k] for e in events.values()]
        print(k, min(v), median(v), max(v))
    controls = defaultdict(list)
    for key, r in read(HERE / "commit.csv"):
        group = controls[key]
        assert len(group) == r["start"] and r["end"] - r["start"] + 1 == r["cycles"]
        assert r["free_begin"] - r["own_insert"] - r["peer_insert"] == r["free_after_alloc"]
        assert r["free_after_alloc"] + r["own_retire"] + r["peer_retire"] == r["free_end"]
        group.extend([r] * r["cycles"])
    assert len(controls) == 2
    for key, rows in controls.items():
        e = events[key]
        assert len(rows) == e["longest_gap"] + 1
        assert all(a["free_end"] == b["free_begin"] for a, b in zip(rows, rows[1:]))
        assert all(rows[i]["free_end"] == e[f"free_end_{i}"] for i in range(4))
        assert rows[-2]["peer_retire"] == e["peer_retired"]
        assert rows[-2]["free_end"] == e["free_after_release"]
        assert not any(r["own_insert"] for r in rows[1:-1])
        assert " ".join(r["own_renamed_sn"] for r in rows[:-1] if r["own_renamed_sn"]) == rows[-1]["own_inserted_sn"]
        print(key, "blocked cycles", sum(r["own_block"] for r in rows), "total cycles", len(rows))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable checks.")
    main()
