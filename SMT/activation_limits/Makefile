PYTHON ?= python3
CFLAGS ?= -O2 -Wall -Wextra -Werror -mclflushopt -mavx2 -pthread -no-pie
.PHONY: all check audit
all: build/activation

build/kernels.S build/kernels.h &: plan.py ../native/generate.py
	mkdir -p build
	$(PYTHON) -B plan.py build

build/activation.c: ../activation/activation.c activation.patch
	mkdir -p build
	patch --silent -o $@ $< < activation.patch

build/activation: build/activation.c ../native/probe.c build/kernels.S build/kernels.h
	$(CC) $(CFLAGS) -I. -Ibuild $< build/kernels.S -o $@

check: all
	$(PYTHON) -B verify.py build/activation

audit:
	$(PYTHON) -B analyze.py data --check
	$(PYTHON) -B test_limits.py
