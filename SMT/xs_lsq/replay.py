#!/usr/bin/env python3
"""Replay the retained LSQ, IEW and Rename lines without running the simulator."""

from collections import deque
from dataclasses import dataclass
import gzip
import re
from statistics import median

from run_lsq import BASE, ITERS, PERIOD, SKIP, check, write_table


@dataclass
class Op:
    queue: str
    pc: int
    sn: int
    idx: int
    entered: int
    size: int
    sent: int = -1
    reply: int = -1
    left: int = -1
    addr: int = -1


def replay(case, out):
    q = [dict(lq=deque(), sq=deque()) for _ in range(2)]
    peaks = [dict(lq=0, sq=0) for _ in range(2)]
    completed, pending, stores = [], {}, {}
    rename, full, iq = {}, set(), set()
    total_full, total_iq = 0, 0
    tid = case.tid
    tag = f"[tid:{tid}]".encode()
    with gzip.open(out / "trace.gz", "rb") as stream:
        mode = b"Partitioned" if case.mode == "half" else b"DynamicBorrowing"
        check(b"LSQ mode set to Shared: LQ/SQ use " + mode in next(stream), "wrong LSQ policy")
        for line in stream:
            tick, unit, body = line.split(maxsplit=2)
            cycle, rem = divmod(int(tick[:-1]), PERIOD)
            check(not rem, "LSQ event off CPU clock")
            if b".lsq.thread" not in unit:
                if b"blockRename:" in body:
                    if body.startswith(tag):
                        check(cycle not in rename, "duplicate Rename state")
                        rename[cycle] = (b"blockRename: 1" in body, b"canRename: 1" in body)
                elif b"has become full" in body:
                    total_full += 1
                    if body.startswith(tag):
                        check(case.queue.upper().encode() + b" has become full" in body,
                              "unexpected other queue stall")
                        full.add(cycle)
                elif b"Dispatch: IQ is full" in body:
                    total_iq += 1
                    if body.startswith(tag):
                        iq.add(cycle)
                continue
            who = int(unit[-2:-1])
            sn = int(body.split(b"[sn:", 1)[1].split(b"]", 1)[0])
            key = (who, sn)
            if body.startswith(b"Inserting "):
                kind = "lq" if body.startswith(b"Inserting load") else "sq"
                pc = int(body.split(b"(0x", 1)[1].split(b"=>", 1)[0], 16)
                idx = int(body.split(b"idx:", 1)[1].split()[0])
                queue = q[who][kind]
                if queue:
                    check(queue[-1].idx + 1 == idx, "nonconsecutive queue index")
                op = Op(kind, pc, sn, idx, cycle, len(queue) + 1)
                check(key not in pending, "duplicate sequence number")
                queue.append(op)
                pending[key] = op
                peaks[who][kind] = max(peaks[who][kind], op.size)
                if who == tid and kind == case.queue:
                    check(op.size <= case.limit, "admission over logical ceiling")
                continue
            op = pending[key]
            queue = q[who][op.queue]
            if body.startswith(b"Memory request"):
                if b"pkt: ReadReq" in body:
                    op.sent = cycle
                    op.addr = int(body.split(b"ReadReq [")[1].split(b":")[0], 16)
                continue
            if body.startswith(b"LSQUnit::recvTimingResp"):
                op.reply = cycle
                continue
            if b"squashed," in body:
                check(queue.pop() is op, "unexpected squash order")
                del pending[key]
                continue
            if body.startswith(b"Completing store"):
                # completeStore prints the head before and after popping.
                idx, head = map(int, re.findall(rb"idx:(\d+)", body))
                check(op.queue == "sq" and idx == op.idx, "wrong store index")
                if key not in stores:
                    check(head == idx, "non-head store completion")
                    stores[key] = cycle
                    continue
                check(head == idx + 1 and stores.pop(key) == cycle, "wrong SQ head advance")
            else:
                check(body.startswith(b"Committing head load") and op.queue == "lq",
                      f"unexpected queue trace {body}")
            check(queue.popleft() is op, "unexpected dequeue order")
            op.left = cycle
            del pending[key]
            if who == tid:
                completed.append(op)
    check(not stores and not q[tid]["lq"] and not q[tid]["sq"], "undrained probe")
    return sorted(completed, key=lambda op: op.sn), peaks, rename, full, iq, total_full, total_iq


def audit_gate(case, first, target, second, rename, full, iq):
    """Reconstruct the conservative gate on two constant-quota examples."""
    for cycle in range(first.entered, second.entered + 1):
        used = sum(op.entered < cycle <= op.left for op in target)
        pops = sum(op.left == cycle - 1 for op in target)
        stop, can = rename[cycle]
        low = case.limit - used < 5 + pops
        # Count the cycle of second-load insertion for context only. A later
        # instruction in its dispatch group could supply another block reason.
        if cycle != second.entered:
            check(can and stop == (low or cycle in full or cycle in iq), "gate mismatch")
        yield dict(group=case.group, n=case.n, mode=case.mode, turn=SKIP + 1,
                   offset=cycle - first.entered, used_start=used, free_start=case.limit - used,
                   prev_pop=pops, needed=5 + pops, low_free=int(low),
                   direct_full=int(cycle in full), iq_or_bw=int(cycle in iq),
                   block_rename=int(stop), can_rename=int(can),
                   inserted=sum(op.entered == cycle for op in target),
                   popped=sum(op.left == cycle for op in target),
                   second_in=int(cycle == second.entered))


def measure(case, out, audit=None):
    ops, peaks, rename, full, iq, total_full, total_iq = replay(case, out)
    check([op.pc for op in ops[:40]] == list(range(0x10128, 0x101c8, 4)), "bad warmup loads")
    check(len(ops) == 40 + ITERS * (case.n + 2), "wrong dynamic memory-op count")
    info = dict(group=case.group, n=case.n, mode=case.mode, tid=case.tid, pad=case.pad,
                limit=case.limit)
    events = []
    prev_exit = 0
    addresses = set()
    for i in range(ITERS):
        lo = 40 + i * (case.n + 2)
        first, *fill, second = ops[lo:lo + case.n + 2]
        check(first.pc == 0x10200 and second.pc == 0x10204 + 4 * (case.n + case.pad)
              and first.queue == second.queue == "lq" and all(
                  op.pc == first.pc + k * 4 and op.queue == case.queue
                  for k, op in enumerate(fill, 1)), "unexpected memory-op sequence")
        check(prev_exit < first.entered, "previous iteration still occupies LSQ")
        prev_exit = max(op.left for op in (first, *fill, second))
        for op in (first, second):
            check(op.entered <= op.sent < op.reply <= op.left and op.reply - op.sent >= 300,
                  f"missing cold-read response for {op}")
            check(op.addr >= 0 and op.addr % 64 == 0 and op.addr not in addresses,
                  "misaligned or reused target cache line")
            addresses.add(op.addr)
        if i < SKIP:
            continue
        start = first.entered
        target = [first, *fill, second] if case.queue == "lq" else fill
        if audit is not None and i == SKIP and case.label in ("sq-32-half", "lq-65-fixed"):
            audit.extend(audit_gate(case, first, target, second, rename, full, iq))
        peak = max(op.size for op in target)
        before = [op for op in target if op.entered < first.left]
        check(before and all(op.left >= first.left for op in target), "early target exit")
        check(max(op.size for op in before) == len(before), "inconsistent peak")
        # Before the first cold load leaves, the target queue can only grow.
        # Count conservative-gate cycles only at start-of-cycle occupation
        # strictly below capacity and with no direct LSQ or IQ failure.
        gate = direct = other = blocked = 0
        idx = streak = max_streak = 0
        for c in range(start, min(first.left, second.entered)):
            while idx < len(before) and before[idx].entered < c:
                idx += 1
            stop, can_rename = rename[c]
            direct += c in full
            other += c in iq
            blocked += stop
            if (stop and can_rename and c not in full and c not in iq
                    and 0 < case.limit - idx < 5):
                gate += 1
                streak += 1
                max_streak = max(max_streak, streak)
            else:
                streak = 0
        events.append(dict(
            **info, turn=i + 1, first_cycle=start, first_send=first.sent - start,
            first_response=first.reply - start, first_pop=first.left - start,
            second_in=second.entered - start, second_send=second.sent - start,
            second_response=second.reply - start, second_pop=second.left - start,
            request_overlap=int(second.sent < first.reply), queue_peak=peak,
            before_first_pop=len(before), peak_before_cycle=before[-1].entered - start,
            queue_first_pop=target[0].left - start, queue_last_pop=target[-1].left - start,
            blocked_rename=blocked, direct_full=direct, iq_or_bw=other,
            low_free_block=gate, longest_low_free_block=max_streak))
    with gzip.open(out / "stats.txt.gz", "rt") as f:
        stats = dict(re.findall(r"^(\S+)\s+(\d+)\s", f.read(), re.M))
    def stat(key):
        return int(stats["system.cpu." + key])
    tid, peer = case.tid, 1 - case.tid
    count = f"commit.committedInstType_{tid}"
    # This binary counts the 1+ITERS fences as MemRead, with no LQ entry.
    stores = case.n * ITERS if case.queue == "sq" else 0
    check(stat(count + "::MemRead") == len(ops) - stores + 1 + ITERS
          and stat(count + "::MemWrite") == stores, "unexpected MemRead or MemWrite")
    check(stat("iew.lsqFullEvents") == total_full and stat("iew.iqFullEvents") == total_iq,
          "dispatch event totals disagree with stats")
    peer_reads = stat(f"commit.committedInstType_{peer}::MemRead")
    check((peer_reads == 0 if case.light else 0 < peer_reads < ITERS * 8),
          "incorrect peer workload")
    l3 = int(stats["system.l3.demandMisses::cpu.data"])
    check(abs(l3 - (40 + 2 * ITERS + peer_reads)) <= 4, "unexpected L3 miss count")
    state = f"lsq.{case.queue}BorrowingState::"
    donor = stat(state + f"Tid{peer}Donor") + stat(state + "BothDonor")
    check((donor == 0) == case.light, "unexpected peer donor state")
    lsq = f"lsq{tid}."
    merged, new = stat(lsq + "sbufferMerge"), stat(lsq + "sbufferNewline")
    check(merged + new == stores, "incomplete SBuffer handoff")
    summary = dict(
        **info, events=len(events), overlap=sum(e["request_overlap"] for e in events),
        max_peak=max(e["queue_peak"] for e in events),
        min_before=min(e["before_first_pop"] for e in events),
        max_before=max(e["before_first_pop"] for e in events),
        above_fixed=sum(e["queue_peak"] > BASE[case.queue] for e in events),
        direct_full_turns=sum(e["direct_full"] > 0 for e in events),
        low_free_turns=sum(e["longest_low_free_block"] >= 100 for e in events),
        **{k + "_p50": median(e[k] for e in events)
           for k in ("second_in", "second_send", "second_pop", "blocked_rename",
                     "direct_full", "iq_or_bw", "longest_low_free_block")},
        peer_peak=peaks[peer][case.queue], peer_donor_cycles=donor,
        state_cycles=stat(state + "total"), peer_reads=peer_reads, l3_misses=l3,
        merged=merged, new_lines=new, sbuffer_full=stat(lsq + "sbufferFull"),
        rar_full=stat(lsq + "RARQueueFull"), raw_full=stat(lsq + "RAWQueueFull"),
        reg_full=stat("rename.fullRegistersEvents::total"),
        mispred=stat(f"commit.branchMispredicts::{tid}"),
        peer_mispred=stat(f"commit.branchMispredicts::{peer}"))
    return summary, events


def report(out, cases):
    points, events, audit = [], [], []
    for case in cases:
        try:
            summary, rows = measure(case, out / case.label, audit)
        except Exception as e:
            raise RuntimeError(f"invalid trace in {case.label}") from e
        points.append(summary)
        events.extend(rows)
    write_table(out / "points.csv", points)
    write_table(out / "events.csv", events)
    write_table(out / "gate-audit.csv", audit)
