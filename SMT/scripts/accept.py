"""Check complete plan coverage, regenerate the tables and validate local document links."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import unquote

from analyze import analyze
from audit import PLANS, ROOT, require

raw = ROOT / "data/raw"
wanted = set(PLANS) - {"smoke"}
present = {p.name for p in raw.iterdir() if p.is_dir()}
require(wanted == present, f"plan mismatch {wanted ^ present}")
accepted = attempts = cases = 0
with TemporaryDirectory() as temp:
    out = Path(temp)
    for plan in sorted(wanted):
        receipt = json.loads((raw/plan/"audit.json").read_text())
        require(receipt["plan"] == plan, "misplaced archive")
        analyze(raw/plan, out)
        accepted += receipt["accepted"]
        attempts += receipt["attempts"]
        cases += receipt["cases"]
    tables = ROOT / "data/summary"
    require({p.name for p in out.glob("*.csv")} == {p.name for p in tables.glob("*.csv")},
            "missing or stale summaries")
    for p in out.glob("*.csv"):
        require(p.read_bytes() == (tables/p.name).read_bytes(), f"changed table {p}")
print(f"{len(wanted)} plans, {cases} cases, {accepted}/{attempts} samples")
bad = []
for doc in [ROOT/"README.md", *ROOT.glob("*/*.md")]:
    if doc.parent.name in ("runs", "build"):
        continue
    for link in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
        if link.startswith(("http:", "https:", "#", "mailto:")):
            continue
        path = doc.parent/unquote(link.split("#")[0])
        if not path.exists():
            bad.append((doc.name, link))
require(not bad, f"broken local links {bad}")
print("Local Markdown paths present")
