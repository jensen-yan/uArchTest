#!/usr/bin/env bash
# No new measurement or simulation. Run in an x86-64 development environment.
set -eu
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
make check
make rtl
for suite in activation activation_limits; do
    make -C "$suite" check audit
done
(cd activation && python3 -m unittest discover)
for plan in state dose phase prefix period; do
    make -C activation_limits -f "$plan.mk" "$plan-check" "$plan-audit"
done
for suite in frontend decode dispatch_duty; do
    make -C "$suite" verify
    (cd "$suite" && python3 -m unittest discover)
done
(cd frontend && python3 short.py --verify &&
    python3 short_report.py data/short --check-sources && python3 analyze.py data --check-sources)
(cd decode && python3 edge.py --verify && python3 report.py data --check-sources &&
    python3 report.py data/edge --check-sources --edge)
(cd dispatch_duty && python3 matched.py --verify && python3 report.py data --check-sources --sensitivity &&
    python3 matched.py --report data/matched --check-sources)
python3 xs_free/check.py
python3 xs_reserve/audit.py
mkdir -p build/summary-local
python3 xs_local/summarize.py --out build/summary-local
cmp build/summary-local/sensitivity.svg xs_local/sensitivity.svg
cmp build/summary-local/summary.csv xs_local/data/summary.csv
mkdir -p build/age-check
cp age/data/manifest.json age/data/*.gz build/age-check/
python3 age/analyze.py build/age-check
cmp build/age-check/points.csv age/data/points.csv
cmp build/age-check/extra.csv age/data/extra.csv
python3 scripts/accept.py
(cd frontend_delivery && python3 windows.py --lookups --report data/windows/lookups --check-sources &&
    python3 windows.py --report data/windows/sources --check-sources &&
    python3 windows.py --edges --report data/windows/edges --check-sources)
(cd xs_shared8/analysis && python3 -m unittest test_lane_split)
python3 scripts/overview.py --check
