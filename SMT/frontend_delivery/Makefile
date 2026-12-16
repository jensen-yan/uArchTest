CC ?= gcc
CFLAGS ?= -O2 -std=gnu11 -Wall -Wextra -Werror
.PHONY: all verify
all: build/delivery
build/streams.S: kernels.py
	mkdir -p build
	python3 -B $< > $@
build/delivery: delivery.c build/streams.S
	$(CC) $(CFLAGS) -no-pie -Wl,-z,now -pthread $^ -o $@
verify: build/delivery
	python3 -B kernels.py $<
