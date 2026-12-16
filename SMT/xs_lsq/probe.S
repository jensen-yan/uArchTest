// RV64 bare SE guests. No compressed instructions, relaxation or manual hints.
#include <gem5/asm/generic/m5ops.h>
.option norvc
.option norelax
.text
.global _start
_start:
#ifdef LIGHT
    rdcycle t0
    j _start
#elif defined(PEER)
    lla s0, list_a
    lla s2, scratch
    j peer_ld
    .p2align 6
peer_ld:
    ld s0, 0(s0)
    sd s0, 0(s2)
    rdcycle t0
    j peer_ld
#else
    lla s0, list_a
    lla s1, list_b
    lla s2, scratch + 1024
    li a0, 0
    li a1, 0
    li s3, ITERS
    li s4, 0
    .set pos, -1024
    .rept 40
    ld t0, pos(s2)
    .set pos, pos + 64
    .endr
    fence rw, rw
    rdcycle t0
    j first
    .p2align 6
first:
    ld s0, 0(s0)
    .set pos, -1024
    .rept COUNT
#ifdef LQ
    ld t1, pos(s2)
#else
    sd s3, pos(s2)
#endif
#ifdef LINES
    .set pos, pos + 64
#endif
    .endr
    .rept PAD
    add zero, s3, s4
    .endr
second:
    ld s1, 0(s1)
    xor t2, s0, s1
    add s4, s4, t2
    fence rw, rw
    rdcycle t0
    addi s3, s3, -1
    bnez s3, first
    .long 0x7b | (M5OP_EXIT << 25)
1:  j 1b
#endif
#ifndef LIGHT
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
    .p2align 12
scratch:
    .zero 4096
#ifdef PEER
    chain list_a, 8*ITERS
#else
    chain list_a, ITERS
    chain list_b, ITERS
#endif
#endif
