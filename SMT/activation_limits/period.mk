include phase.mk

build/period_src/kernels.S build/period_src/kernels.h &: period.py prefix.py phase.py dose.py ../native/generate.py
	mkdir -p build/period_src
	$(PYTHON) -B period.py generate build/period_src

build/period: build/phase_src/phase.c build/period_src/kernels.S build/period_src/kernels.h build/dose_src/setup.S build/dose_src/setup.h ../native/probe.c
	$(CC) $(CFLAGS) -I. -Ibuild/period_src -Ibuild/dose_src $< build/period_src/kernels.S build/dose_src/setup.S -o $@

.PHONY: period-check period-audit
period-check: build/period
	$(PYTHON) -B period.py check

period-audit:
	$(PYTHON) -B period.py analyze period_data --check
