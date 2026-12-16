CC ?= gcc
CFLAGS ?= -O2 -std=gnu11 -Wall -Wextra -Werror
.PHONY: all verify
all: build/duty
build/kernel.S: streams.py
	mkdir -p build
	python3 $< > $@
build/kernel.o: build/kernel.S
	$(CC) -c $< -o $@
build/duty: duty.c build/kernel.o
	$(CC) $(CFLAGS) -no-pie -Wl,-z,now -pthread $^ -o $@
verify: build/duty
	python3 streams.py $<
