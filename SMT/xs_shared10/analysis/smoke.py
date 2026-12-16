"""Collect the six short FS checks from a local build, outside scoring."""
import csv
from pathlib import Path
import re
import sys

root = Path(sys.argv[1])
out = csv.writer(sys.stdout, lineterminator="\n")
out.writerow("case,width,stage,cycles,retired0,retired1,max_width,half+half,W-2+2,2+W-2,W+0,0+W".split(","))
for folder in sorted(root.glob("*:*")):
    width, name = folder.name.split(":")
    w = int(width)
    assert "a thread reached the max instruction count" in (folder / "log.txt").read_text()
    stats = dict(re.findall(r"^system\.cpu\.(\S+)\s+(\S+)", (folder / "m5out/stats.txt").read_text(), re.M))
    counts = [int(stats[key]) for key in ("numCycles", "committedInsts::0", "committedInsts::1")]
    assert min(counts) > 0 and max(counts[1:]) >= 600000
    for stage in ("decode", "rename", "iew"):
        hist = {divmod(int(k.split("::")[1]), w+1): int(v) for k,v in stats.items()
                if k.startswith(stage + ".smtLaneSplit::")}
        assert bool(hist) == bool(w)
        if w:
            assert max(map(sum,hist)) == w and sum(hist.values()) <= counts[0]
        pairs = [(w//2,w//2),(w-2,2),(2,w-2),(w,0),(0,w)]
        out.writerow([name, w or "5+5", stage, *counts, w or "", *[hist.get(p,0) if w else "" for p in pairs]])
