// Two SE processes execute identical code forever. An alternate ELF entry
// point skips the first 16 adds once, then rejoins the very same loop.
.option norvc
.option norelax
.text
.global _start
_start:
    .rept 7
    .irp r,8,9,10,11,12,13,14,15,16
    addi x\r, x\r, 1
    .endr
    .endr
    j _start
