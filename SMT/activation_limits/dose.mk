include Makefile

build/dose_src/kernels.S build/dose_src/kernels.h build/dose_src/setup.S build/dose_src/setup.h &: dose.py ../native/generate.py
	mkdir -p build/dose_src
	$(PYTHON) -B dose.py generate build/dose_src

build/dose_src/dose.c: dose.patch build/activation.c
	mkdir -p build/dose_src
	patch --silent -o $@ build/activation.c < dose.patch

build/dose: build/dose_src/dose.c build/dose_src/kernels.S build/dose_src/kernels.h build/dose_src/setup.S build/dose_src/setup.h ../native/probe.c
	$(CC) $(CFLAGS) -I. -Ibuild/dose_src $< build/dose_src/kernels.S build/dose_src/setup.S -o $@

.PHONY: dose-check dose-audit
dose-check: build/dose
	$(PYTHON) -B dose.py check

dose-audit:
	$(PYTHON) -B dose_analysis.py dose_data --check
