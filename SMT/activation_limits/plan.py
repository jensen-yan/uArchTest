"""Keep dense neighborhoods around both provisional limits plus controls."""
import sys
from pathlib import Path

STORE = (30, 31, 32, 33, 34, 48, 63, 64, 65, 66, 68)
MASK = (24, 27, 28, 29, 30, 34, *range(37, 56), 58)
POINTS = {
    "st": STORE, "st8": STORE, "stdep": STORE,
    "ld": (112, 113, 114, 115, 116, 124, 133, 134, 135, 136, 138),
    "lddep": (40, *range(42, 51), 52),
    "fp": (104, 105, 106, 107, 108, 128, 153, 154, 155, 156, 158),
    "mask": MASK, "kor": MASK, "kmov": MASK,
}
MID = dict(st=48, st8=48, stdep=48, ld=124, lddep=46, fp=128, mask=38, kor=38, kmov=38)
ORDERS = ("ASA", "SAS")
PAIRS = 32768


def schedule(short):
    for kind, lengths in POINTS.items():
        for order in ORDERS:
            for n in ((49 if lengths == MASK else MID[kind],) if short else lengths):
                yield order, n, ("mem" if kind.startswith(("st", "ld")) else "reg"), kind


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native"))
    import generate
    original = generate.kernels
    generate.kernels = lambda: (k for k in original() if k[1] in POINTS.get(k[0], ()))
    generate.main(Path(sys.argv[1]))
