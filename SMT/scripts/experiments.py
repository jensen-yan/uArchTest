"""Follow-up experiments. The original capacity and throughput ELF is unchanged."""
from pathlib import Path
import sys

from plans import PLANS as PRIMARY, point, rate
import generate


def contention():
    """Count stalls by integer scheduler, keeping worker order and placement."""
    units = ("add", "mul", "dep", "muldep", "zero", "fma")
    pairs = [("add", "mul"), ("add", "muldep"), ("dep", "mul"),
             ("dep", "muldep"), ("zero", "mul"), ("fma", "mul"),
             ("fma", "add"), ("add", "dep"), ("mul", "muldep")]
    for pmu in ("iqdetail", "iqtail", "disp", "edge", "slots", "rob"):
        for kind in units:
            for peer in ("idle", "pause", kind):
                yield rate(kind, peer, pmu)
        for a, b in pairs:
            yield rate(a, b, pmu)
            yield rate(b, a, pmu)
        for a, b in [("add", "mul"), ("mul", "add"), ("add", "add"), ("mul", "mul")]:
            yield rate(a, b, pmu, other=True)


TAILS = (0, 1, 4, 8, 16, 24)


def rob_tail():
    for peer, center in (("idle", 318), ("pause", 158)):
        for k in TAILS:
            for n in range(center - 35, center + 7):
                yield point("tail" + str(k), n, peer)
            for n in (center - 12, center - 5, center - 1, center, center + 1):
                yield point("tail" + str(k), n, peer, pmu="check")
        # Keep the total filler stream identical and only move the second load.
        for n in range(center - 28, center + 5):
            yield point("total" + str(center + 4), n, peer)


def tail_kernels():
    seen = set()
    for c in rob_tail():
        if (c.kind, c.n) in seen:
            continue
        seen.add((c.kind, c.n))
        total = (int(c.kind[5:]) if c.kind.startswith("total")
                 else c.n + int(c.kind[4:]))
        fill = generate.body("rob", total)
        code = (["mov (%rdi),%rdi"] + fill[:c.n] + ["mov (%rsi),%rsi"]
                + fill[c.n:] + ["lfence"])
        yield c.kind, c.n, code
    yield "pause", generate.length("pause"), ["pause"] * generate.length("pause")


PLANS = {**PRIMARY, "contention": contention, "rob_tail": rob_tail}


def binary(plan):
    return "build/tail/probe" if plan == "rob_tail" else "build/probe"


def extra_sources(plan):
    return () if plan in PRIMARY else ("scripts/experiments.py", "scripts/plans.py", "scripts/run.py")


if __name__ == "__main__":
    generate.kernels = tail_kernels
    generate.main(Path(sys.argv[1]))
