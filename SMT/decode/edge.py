"""Retain the original measurement binary's kernels and switch only extra to edge mode."""
import subprocess
import sys
import campaign
from kernels import NAMES, verify

ROOT = campaign.ROOT
BIN = ROOT / "build" / "edge"
SOURCES = campaign.SOURCES + ("edge.py",)


def grid():
    for cfg in campaign_grid():
        shape, target, peer, place, mask = cfg
        if shape == "main" and place != "other" and mask in (1, 4, 6):
            yield cfg


campaign_grid = campaign.grid


def build():
    subprocess.run(["make", "verify"], cwd=ROOT, check=True)
    source = (ROOT / "decode.c").read_text()
    plain = "(cmask << 24) | 0x3aa"
    assert source.count(plain) == 1
    path = BIN.with_suffix(".c")
    path.write_text(source.replace(plain, plain + " | (1ULL << 18)"))
    subprocess.run(["cc", "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                    f"-DKERNELS={len(NAMES)}", "-no-pie", "-pthread", path,
                    BIN.with_name("kernels.S"), "-o", BIN], check=True)
    verify(BIN)
    from verify import inspect
    base, _ = inspect(campaign.BIN)
    edge, _ = inspect(BIN)
    names = {k for k in base if k.startswith("body_")}
    if not names or any(edge[k] != base[k] for k in names):
        raise RuntimeError("Kernel addresses changed in the edge variant")


if __name__ == "__main__":
    build()
    if sys.argv[1:] != ["--verify"]:
        # Leave the recorded primary runner byte-identical for archive checks.
        campaign.grid, campaign.BIN, campaign.SOURCES = grid, BIN, SOURCES
        campaign.main()
