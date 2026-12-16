"""Compile only the ROB loops used by this experiment."""
import sys
from pathlib import Path

POINTS = (144, 154, 155, 156, 157, 158, 159, 160, 161, 200, 304,
          314, 315, 316, 317, 318, 319, 320, 321, 328)
CONTROL = (144, 157, 158, 159, 200, 304, 317, 318, 319, 328)
SMOKE = (144, 200, 304, 328)
ORDERS = ("ASA", "SAS")
PAIRS = 32768


def schedule(short):
    for order in ORDERS:
        for n in SMOKE if short else POINTS:
            yield (order, n, "check")
        if not short:
            for n in CONTROL:
                yield (order, n, "rob")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native"))
    import generate
    original = generate.kernels
    generate.kernels = lambda: (k for k in original() if k[0] == "rob" and k[1] in POINTS)
    generate.main(Path(sys.argv[1]))
