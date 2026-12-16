CC ?= gcc
CFLAGS ?= -O2 -std=gnu11 -Wall -Wextra -Werror
.PHONY: all verify
all: build/decode
build/kernels.S: kernels.py
	mkdir -p build
	python3 $< > $@
build/decode: decode.c build/kernels.S
	$(CC) $(CFLAGS) -DKERNELS=$$(python3 -c "import kernels; print(len(kernels.NAMES))") -no-pie -pthread $^ -o $@
verify: build/decode
	python3 kernels.py $<
