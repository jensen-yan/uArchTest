PYTHON ?= python3
CFLAGS ?= -O2 -Wall -Wextra -Werror -mclflushopt -mavx2 -pthread -no-pie
.PHONY: all check audit plot
all: build/activation

build/kernels.S build/kernels.h &: plan.py ../native/generate.py
	mkdir -p build
	$(PYTHON) -B plan.py build

build/activation: activation.c ../native/probe.c build/kernels.S build/kernels.h
	$(CC) $(CFLAGS) -Ibuild activation.c build/kernels.S -o $@

check: all
	$(PYTHON) -B verify.py build/activation

audit:
	$(PYTHON) -B analyze.py data --check

plot:
	MPLCONFIGDIR=$(CURDIR)/build/mpl $(PYTHON) -B plot.py data
