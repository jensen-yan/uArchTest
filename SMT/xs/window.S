// RV64 Linux SE guest. Run only under gem5 (m5_reset_stats and m5_exit).
// The two LDs are exactly GAP+1 instructions apart in both directions.
#include <gem5/asm/generic/m5ops.h>
.option norvc
.option norelax
.text
.global _start
_start:
#ifdef LIGHT
    rdcycle t0
    j _start
#else
    li t0, 1
    li t1, 2
#ifdef PRESSURE
    li t2, 4 * (WARM + ITERS)
#else
    li t2, WARM
#endif
    li s2, 0
    lla s0, list_a
    lla s1, list_b
    li a0, 0
    li a1, 0
    j load_a

    .p2align 6
load_a:
    ld s0, 0(s0)
    .rept GAP
    add zero, t0, t1
    .endr
load_b:
#ifdef SERIAL
    ld s0, 0(s0)       // Negative control, no independent second chain.
#else
    ld s1, 0(s1)
#endif
    .rept GAP-2
    add zero, t0, t1
    .endr
    addi t2, t2, -1
    bnez t2, load_a
#ifndef PRESSURE
    bnez s2, done
    li t2, ITERS
    li s2, 1
    .long 0x7b | (M5OP_RESET_STATS << 25)
    j load_a           // Reuse the same loop PCs but continue to cold lines.
done:
    .long 0x7b | (M5OP_EXIT << 25)
#endif
1:  j 1b

// Each data line holds the address of the next. Prefetchers are off.
// The terminal self-link keeps a speculative extra iteration in bounds.
.data
.macro chain name, count
    .p2align 12
\name:
    .rept \count
    .quad . + 64
    .zero 56
    .endr
    .quad .
.endm
#ifdef PRESSURE
    chain list_a, 4*(WARM+ITERS)
    chain list_b, 4*(WARM+ITERS)
#else
    chain list_a, 2*(WARM+ITERS)
    chain list_b, 2*(WARM+ITERS)
#endif
#endif
