// Run only under XS-GEM5 SE. Keep active PCs fixed when varying the pause.
#include <gem5/asm/generic/m5ops.h>
.option norvc
.option norelax
.text
.global _start
_start:
    lla s0, chain0
    li t0, 1
    li t1, 2
#ifdef PEER
    j peer_ld
    .p2align 6
peer_ld:
    ld s0, 0(s0)
    .rept 319
    add zero, t0, t1
    .endr
    j peer_ld
#else
    lla s1, chain1
    lla s2, chain2
    li s3, ITERS
    li s4, 0
    li a0, 0
    li a1, 0
    j pause_ld
    .p2align 6
pause_ld:
    ld s0, 0(s0)
    j gate - (PHASE * 4)
    .rept 48
    rdcycle t3
    .endr
gate:
    rdcycle t3
first:
    ld s1, 0(s1)
    .rept GAP
    add zero, t0, t1
    .endr
second:
    ld s2, 0(s2)
    xor s5, s1, s2
finish:
    add s4, s4, s5
    rdcycle t3
    addi s3, s3, -1
    bnez s3, pause_ld
    .long 0x7b | (M5OP_EXIT << 25)
1:  j 1b
#endif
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
#ifdef PEER
    chain chain0, 8*ITERS
#else
    chain chain0, ITERS
    chain chain1, ITERS
    chain chain2, ITERS
#endif
