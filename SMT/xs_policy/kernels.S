// The measured loops run forever. CHECK builds have a finite trip count
// and return the accumulator or final pointers via Linux write(2).
.option norvc
.option norelax
.text
.global _start, loop, done_work, loop_end
_start:
#ifndef RNG
    lla s0, table
#endif
#ifdef CHECK
    li s6, 1021
#endif
#ifdef WEIGHT
    li s1, 0
    li s2, 2053*64
    li s3, 32768*64-1
    lla t0, constants
    fld f1, 0(t0)
    fld f2, 8(t0)
    fmv.d.x f0, zero
#elif defined(RNG)
    li s0, 1
    li s1, 16807
    li s2, 2147483647
#elif defined(WALK4)
    addi s1, s0, 64
    addi s2, s0, 128
    addi s3, s0, 192
#elif defined(HASH)
    li s1, 0xcbf29ce484222325
    li s2, 0x100000001b3
#endif
    j loop

    .p2align 6
loop:
#ifdef WEIGHT
    // One strided sample, weighted by x^2 * (1-x)^2, x=index/32768.
    add s1, s1, s2
    and s1, s1, s3
    srli t0, s1, 6
    add t1, s0, s1
    fld f3, 0(t1)
    fcvt.d.l f4, t0
    fmul.d f4, f4, f1
    fsub.d f5, f2, f4
    fmul.d f6, f4, f5
    fmul.d f7, f6, f6
done_work:
    fmadd.d f0, f7, f3, f0
#elif defined(RNG)
    // Park-Miller with no skip-ahead. Count every retired remainder.
    .rept 16
    mul s0, s0, s1
    remu s0, s0, s2
    .endr
    .set done_work, .-4
#elif defined(HASH)
    // FNV-1a over repeated 64-byte records, carrying the digest.
    .set byte_index,0
    .rept 64
    lbu t0, byte_index(s0)
    xor s1, s1, t0
    mul s1, s1, s2
    .set byte_index,byte_index+1
    .endr
    .set done_work, .-4
#else
    // One or four independent random successor walks. Each retired load
    // completes one edge. Both variants use 32 loads per loop.
done_work:
#ifdef WALK4
    .rept 8
    ld s0, 0(s0)
    ld s1, 0(s1)
    ld s2, 0(s2)
    ld s3, 0(s3)
    .endr
#else
    .rept 32
    ld s0, 0(s0)
    .endr
#endif
#endif
loop_end:
#ifndef CHECK
    j loop
#else
    addi s6, s6, -1
    bnez s6, loop
    addi sp, sp, -32
    li a2, 8
#ifdef WEIGHT
    fsd f0, 0(sp)
#elif defined(HASH)
    sd s1, 0(sp)
#else
    sd s0, 0(sp)
#ifdef WALK4
    sd s1, 8(sp)
    sd s2, 16(sp)
    sd s3, 24(sp)
    li a2, 32
#endif
#endif
    li a0, 1
    mv a1, sp
    li a7, 64
    ecall
    li a0, 0
    li a7, 93
    ecall
#endif

.data
.p2align 12
.global table
table:
#ifdef WEIGHT
    .incbin "values.bin"
constants:
    .double 0.000030517578125, 1.0
#elif defined(RNG)
    .quad 0
#elif defined(HASH)
    .incbin "key.bin"
#else
    .incbin "graph.bin"
#endif
