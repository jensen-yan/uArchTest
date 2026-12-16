CC ?= gcc
CFLAGS ?= -O2 -std=gnu11 -Wall -Wextra -Werror
.PHONY: all verify
all: build/frontend
build/kernels.S: generate.py
	mkdir -p build
	python3 $< > $@
build/frontend: frontend.c build/kernels.S
	$(CC) $(CFLAGS) -no-pie -pthread $^ -o $@
verify: build/frontend
	python3 verify.py $<
