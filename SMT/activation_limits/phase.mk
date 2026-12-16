include dose.mk

build/phase_src/kernels.S build/phase_src/kernels.h &: phase.py ../native/generate.py
	mkdir -p build/phase_src
	$(PYTHON) -B phase.py generate build/phase_src

build/phase_src/phase.c: phase.patch build/dose_src/dose.c
	mkdir -p build/phase_src
	patch --silent -o $@ build/dose_src/dose.c < phase.patch

build/phase: build/phase_src/phase.c build/phase_src/kernels.S build/phase_src/kernels.h build/dose_src/setup.S build/dose_src/setup.h ../native/probe.c
	$(CC) $(CFLAGS) -I. -Ibuild/phase_src -Ibuild/dose_src $< build/phase_src/kernels.S build/dose_src/setup.S -o $@

.PHONY: phase-check phase-audit
phase-check: build/phase
	$(PYTHON) -B phase.py check

phase-audit:
	$(PYTHON) -B phase_analysis.py phase_data --check
