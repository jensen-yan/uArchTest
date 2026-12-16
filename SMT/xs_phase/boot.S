// Keep all instructions at fixed addresses. Choose the entry at link time.
// The original setup and the measurement loop are inherited verbatim.
.option norvc
.option norelax
.text
.rept 128
    add zero, zero, zero
.endr
#include "../xs_arb/pressure.S"
