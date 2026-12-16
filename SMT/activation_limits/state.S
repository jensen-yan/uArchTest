// Separate SysV functions make the last register writes before futex visible.
// All vector and mask registers are caller-saved. No VZEROUPPER after writing.
.text
.macro function name
    .p2align 5
    .globl \name
    .type \name,@function
\name:
.endm
.macro done name
    ret
    .size \name,.-\name
.endm

function write_k
    .irp r,0,1,2,3,4,5,6,7
        kmovw %edi,%k\r
    .endr
done write_k

function clear_k
    .irp r,0,1,2,3,4,5,6,7
        kxorw %k\r,%k\r,%k\r
    .endr
done clear_k

function write_fp
    .irp r,0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31
        vpbroadcastd %edi,%zmm\r
    .endr
done write_fp

function clear_fp
    .irp r,0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31
        vpxord %zmm\r,%zmm\r,%zmm\r
    .endr
done clear_fp

.section .note.GNU-stack,"",@progbits
