"""Small named sweeps. The unit of n is a generated filler, not a ROB entry."""
from dataclasses import dataclass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native"))
from generate import MAXIMUM, length  # noqa: E402


@dataclass(frozen=True)
class Case:
    kind: str
    n: int
    peer: str = "idle"
    m: int = 0
    pmu: str = "rob"
    mode: str = "cold"
    place: str = "solo"


def point(kind, n, peer="idle", m=None, pmu=None, mode="cold", other=False):
    if pmu is None:
        pmu = {"st": "st", "st8": "st", "stdep": "st", "ld": "ld",
               "ld8": "ld", "ldmix": "ld", "lddep": "ld", "fpiq": "fpiq", "iq": "iq",
               "iqadd": "iq", "iqmul": "iq"}.get(kind, "rob")
    if peer.startswith("hold_") != (m is not None):
        raise ValueError("Pass an explicit burst size only for hold_* peers")
    if other and peer == "idle":
        raise ValueError("idle peer does not have a placement")
    return Case(kind, n, peer, length(peer) if m is None else m, pmu, mode,
                "other" if other else "solo" if peer == "idle" else "smt")


def rate(kind, peer, pmu="disp", other=False):
    return point(kind, length(kind), peer, pmu=pmu, mode="rate", other=other)


def smoke():
    for n in [96, 224, 352]:
        for peer in ["idle", "pause"]:
            yield point("rob", n, peer, pmu="check")
    yield point("rob", 224, "pause", other=True)
    yield point("rob", 224, mode="hot", pmu="check")
    yield point("ld", 96, "hold_ld", 48)
    yield rate("zero", "zero")
    yield rate("zero", "dep", "edge")
    yield rate("decode", "idle", "slots")


def coarse():
    # Cover the full programmed range before selecting single-step intervals.
    for kind, highest in MAXIMUM.items():
        step = 16 if kind == "serial" else (highest // 128 + 1) * 4
        for n in sorted({*range(0, highest + 1, step), highest}):
            for peer in ("idle", "pause", "add"):
                yield point(kind, n, peer)
            match = {"ld8": "ld", "st8": "st", "stdep": "st", "iqadd": "iq",
                     "pair": "rob", "split": "rob"}.get(kind, kind)
            burst = {"rob": 140, "st": 28, "ld": 80, "int": 140, "fp": 96,
                     "mask": 48, "iq": 64, "iqmul": 32, "fpiq": 64, "lddep": 48}
            if match in burst:
                yield point(kind, n, "hold_" + match, burst[match])


def throughput():
    units = ("zero", "blend", "decode", "add", "dep", "mul", "muldep", "vadd",
             "fadd", "fma", "loads", "stores", "mix", "nops")
    for kind in units:
        for peer in ("idle", "pause", kind):
            yield rate(kind, peer)
        yield rate(kind, kind, other=True)
    for a, b in [("zero", "add"), ("zero", "dep"), ("zero", "mul"),
                 ("zero", "muldep"), ("zero", "fence"), ("zero", "decode"),
                 ("add", "mul"), ("add", "dep"), ("add", "fadd"), ("add", "fma"),
                 ("add", "loads"), ("add", "stores"), ("loads", "stores"),
                 ("loads", "fadd"), ("vadd", "fadd"), ("fadd", "fma"),
                 ("mul", "fma"), ("muldep", "fma"), ("muldep", "mul")]:
        yield rate(a, b)
        yield rate(b, a)


def dispatch():
    for kind, peers in [
            ("zero", ("idle", "zero", "dep", "pause", "add", "muldep", "fence", "decode")),
            ("blend", ("idle", "blend")), ("add", ("idle", "add", "dep", "fadd")),
            ("decode", ("idle", "decode", "pause")), ("dep", ("idle", "dep")),
            ("mul", ("idle", "mul"))]:
        for peer in peers:
            for group in ("disp", "mid", "tail", "edge", "slots"):
                yield rate(kind, peer, group)
    for group in ("disp", "mid", "tail", "edge", "slots"):
        yield rate("zero", "zero", group, other=True)


def window(low, high, step=1):
    return range(low, high + 1, step)


def rob():
    # The low and high guard points are intentional. A second transition
    # or a misplaced sibling should be visible outside the dense region.
    whole = [128, 152, 160, 168, 224, 280, *window(296, 332), 352, 384]
    half = [64, 112, 128, *window(136, 172), 192, 224, 304, 320]
    for kind in ("rob", "split"):
        for n in whole:
            yield point(kind, n)
            yield point(kind, n, "add", other=True)
        for n in half:
            for peer in ("pause", "add", "fence"):
                yield point(kind, n, peer)
            yield point(kind, n, "hold_nop", 512)
            yield point(kind, n, "hold_rob", 64)
            if kind == "rob":
                yield point(kind, n, "hold_rob", 140)
                yield point(kind, n, "hold_rob", 0)


def controls():
    for n in [0, 64, 128, 144, 160, 176, 224, 288, 304, 320, 336, 352]:
        for peer in ("idle", "pause", "add"):
            for kind in ("rob", "serial"):
                yield point(kind, n, peer, pmu="check")
                yield point(kind, n, peer, pmu="check", mode="hot")
    # Counts per iteration and total elapsed time can disagree on what
    # constitutes an entry. Compare instruction mixes on both plateaus.
    for kind, ns in {
            "rob": [152, 156, 158, 159, 161, 308, 316, 318, 319, 321],
            "split": [152, 156, 158, 159, 161, 308, 316, 318, 319, 321],
            "pair": [144, 160, 184, 200, 208, 216, 288, 304, 312, 320],
            "mov": [144, 160, 304, 312, 320, 328, 600, 632, 640, 648],
            "nop": [160, 320, 600, 632, 640, 648, 1200, 1264, 1280, 1296],
            "mask": [24, 28, 32, 48, 56, 60],
            "st": [28, 32, 33, 60, 64, 65],
            "ld": [100, 108, 116, 120, 132, 136],
            "int": [140, 152, 156, 160, 192, 200],
            "fp": [96, 100, 104, 108, 152, 156]}.items():
        for n in ns:
            for peer in ("idle", "pause"):
                yield point(kind, n, peer, pmu="mixcheck")
                if kind != "rob" or n % 16:
                    yield point(kind, n, peer, pmu="check")


def limits():
    # Intervals chosen on coarse data. kadd, kmov and kor have different
    # data paths but all write k2. NOP templates exist at multiples of 4.
    intervals = {
        "st": (54, 74, 22, 42), "st8": (56, 72, 24, 40),
        "stdep": (56, 72, 24, 40), "mask": (44, 64, 16, 36),
        "kmov": (44, 64, 16, 36), "kor": (44, 64, 16, 36),
        "int": (178, 216, 134, 170), "fp": (134, 172, 86, 122),
        "ld": (118, 150, 96, 132), "ld8": (120, 148, 100, 128),
        "ldmix": (118, 150, 96, 132), "lddep": (33, 59, 28, 56),
        "iq": (74, 108, 52, 88), "iqadd": (54, 108, 50, 86),
        "iqmul": (13, 35, 10, 32), "fpiq": (106, 144, 70, 112),
        "pair": (284, 332, 184, 228), "mov": (606, 660, 292, 342),
        "nop": (1216, 1320, 584, 688)}
    for kind, (lo, hi, lo2, hi2) in intervals.items():
        stride = 4 if kind == "nop" else 1
        for n in window(lo, hi, stride):
            yield point(kind, n)
            # Test an active remote worker at both ends of the interval.
            if (n - lo) % (4 * stride) == 0 or n == hi:
                yield point(kind, n, "add", other=True)
        for n in window(lo2, hi2, stride):
            yield point(kind, n, "pause")
            yield point(kind, n, "add")


def pressure():
    # Match each contention curve against a different kind of resource
    # demand. Both peers execute one flushed pointer chase per burst.
    for kind, (ns, bursts, ctrl) in {
        "rob": (range(120, 181, 4), [0, 32, 64, 96, 128, 144, 160, 168], "nop"),
        "st": (range(20, 45, 2), [0, 8, 16, 24, 28, 32, 40, 64], "fp"),
        "mask": (range(14, 43, 2), [0, 8, 16, 24, 28, 32, 40, 56], "int"),
        "ld": (range(32, 137, 4), [0, 16, 24, 32, 48, 64, 80, 96, 112, 128], "fp"),
        "int": (range(24, 173, 4), [0, 16, 32, 48, 64, 80, 96, 112, 128, 152], "fp"),
        "fp": (range(24, 125, 4), [0, 24, 36, 48, 60, 72, 84, 96, 108, 128], "int"),
        "iq": (range(16, 93, 4), [0, 12, 24, 32, 40, 48, 56, 64, 72, 88], "int"),
        "iqmul": (range(4, 32, 2), [0, 4, 8, 12, 16, 20, 24, 32], "fp"),
        "fpiq": (range(20, 109, 4), [0, 16, 32, 44, 56, 68, 80, 96, 112], "fp"),
        "lddep": (range(8, 57, 2), [0, 8, 16, 24, 32, 40, 48, 56], "ld"),
    }.items():
        for n in ns:
            for m in bursts:
                yield point(kind, n, "hold_" + kind, m)
            yield point(kind, n, "hold_" + ctrl, bursts[-2] if kind != "rob" else 640)
            yield point(kind, n, "hold_" + kind, bursts[-2], other=True)


def schedulers():
    for kind, ns in [("iq", range(24, 113, 4)), ("iqadd", range(24, 105, 4)),
                     ("iqmul", range(4, 41, 2))]:
        for n in ns:
            for group in ("iqdetail", "iqtail"):
                for peer in ("idle", "pause", "add", "mul"):
                    yield point(kind, n, peer, pmu=group)


PLANS = {f.__name__: f for f in [smoke, coarse, throughput, dispatch, rob,
                                 controls, limits, pressure, schedulers]}
