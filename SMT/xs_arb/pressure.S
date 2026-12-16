// Two independent streams of cold loads separated by exactly GAP fillers.
// Each thread has its own SE address space. Stop both at a shared tick.
.option norvc
.option norelax
.text
.global _start, loop, load_b, loop_end
_start:
    lla s0, list_a
    lla s1, list_b
    li t0, 1
    li t1, 2
#ifdef CHECK
    li s6, 511
#endif
    j loop
    .p2align 6
loop:
    ld s0, 0(s0)
    .rept GAP
    add zero, t0, t1
    .endr
load_b:
    ld s1, 0(s1)
    .rept GAP - 1
    add zero, t0, t1
    .endr
loop_end:
#ifndef CHECK
    j loop
#else
    addi s6, s6, -1
    bnez s6, loop
    addi sp, sp, -16
    sd s0, 0(sp)
    sd s1, 8(sp)
    li a0, 1
    mv a1, sp
    li a2, 16
    li a7, 64
    ecall
    li a0, 0
    li a7, 93
    ecall
#endif

.data
.macro chain name
    .p2align 12
\name:
    .rept 2048
    .quad . + 64
    .zero 56
    .endr
    .quad .
.endm
    chain list_a
    chain list_b
