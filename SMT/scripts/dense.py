"""Extend the left-censored scheduler scan without changing old plans or ELF."""
from experiments import PLANS, point


def dense():
    for kind, ns in (("iq", range(4, 49)), ("iqmul", range(1, 19)),
                     ("iqadd", range(36, 70))):
        for n in ns:
            for group in ("iqdetail", "iqtail", "iq"):
                yield point(kind, n, "mul", pmu=group)
                yield point(kind, n, "mul", pmu=group, other=True)


PLANS["dense"] = dense

if __name__ == "__main__":
    import run
    run.main()
