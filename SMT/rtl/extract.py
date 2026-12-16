"""Pack every request, observed grant mask and failed recheck. Compare matched traces."""
import csv
import gzip
import hashlib
from pathlib import Path
import struct
import sys

modes = ['orig', 'rr', 'local', 'bucket', 'tie']
reserves = {'fixed': (72, 72), 'borrow': (72, 64), 'half': (176, 176)}
pairs = ['a192-b192', 'a154-b154', 'a188-b188', 'a194-b192']


def collect(path, out, mode, policy):
    base, low = reserves[policy]
    digest = hashlib.sha256()
    counts = [0]*4
    drops = conflicts = 0
    req = None

    def emit():
        nonlocal drops, conflicts
        u, v, n, m, a, b, x, y, d, e, turn, pref, tie = req
        assert 0 <= a <= n <= 5 and 0 <= b <= m <= 5 and u+v <= 352
        counts[grant] += 1
        drops += (a != n or b != m)
        conflicts += retry
        out.write(struct.pack('<HH14B', u, v, n, m, a, b, x, y,
                              low if d else base, low if e else base,
                              turn, pref, tie, modes.index(mode), grant, retry))

    with gzip.open(path, 'rb') as f:
        for line in f:
            if b'XSREQ ' in line:
                if req is not None:
                    emit()
                req = tuple(map(int, line.split(b'XSREQ ')[1].split()))
                grant = retry = 0
            elif b'XSGRANT ' in line:
                bit = 1 << int(line.split()[-1])
                assert req and not grant & bit
                grant |= bit
            else:
                digest.update(line)
                if b'XSARB ' in line:
                    assert req and retry == 0
                    retry = 1
    assert req
    emit()
    match = path.parents[2].parent / 'local-grid' / mode / path.parent.name / 'rob.gz'
    if match.exists():
        with gzip.open(match, 'rb') as other:
            assert hashlib.file_digest(other, 'sha256').digest() == digest.digest(), match
    return [sum(counts), *counts, conflicts, drops, int(match.exists()), digest.hexdigest()]


if __name__ == '__main__':
    target = Path(sys.argv[2])
    target.mkdir(exist_ok=True)
    with gzip.GzipFile(target/'vectors.bin.gz', 'wb', compresslevel=5, mtime=0) as out, \
            open(target/'summary.csv', 'w', newline='') as table:
        writer = csv.writer(table, lineterminator='\n')
        writer.writerow('mode pair policy calls none only0 only1 both retry squash matched trace_sha256'.split())
        for mode in modes:
            for pair in pairs:
                for policy in reserves:
                    path = Path(sys.argv[1])/mode/(pair+'-'+policy)/'rob.gz'
                    writer.writerow([mode, pair, policy, *collect(path, out, mode, policy)])
