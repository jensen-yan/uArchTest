include phase.mk

build/prefix_src/kernels.S build/prefix_src/kernels.h &: prefix.py phase.py dose.py ../native/generate.py
	mkdir -p build/prefix_src
	$(PYTHON) -B prefix.py generate build/prefix_src

build/prefix: build/phase_src/phase.c build/prefix_src/kernels.S build/prefix_src/kernels.h build/dose_src/setup.S build/dose_src/setup.h ../native/probe.c
	$(CC) $(CFLAGS) -I. -Ibuild/prefix_src -Ibuild/dose_src $< build/prefix_src/kernels.S build/dose_src/setup.S -o $@

.PHONY: prefix-check prefix-audit
prefix-check: build/prefix
	$(PYTHON) -B prefix.py check

prefix-audit:
	$(PYTHON) -B prefix_analysis.py prefix_data --check
