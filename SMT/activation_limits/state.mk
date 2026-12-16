include Makefile

build/state_src/kernels.S build/state_src/kernels.h &: state.py ../native/generate.py
	mkdir -p build/state_src
	$(PYTHON) -B state.py generate build/state_src

build/state_src/state.c: state.patch build/activation.c
	mkdir -p build/state_src
	patch --silent -o $@ build/activation.c < state.patch

build/state: build/state_src/state.c build/state_src/kernels.S build/state_src/kernels.h state.S ../native/probe.c
	$(CC) $(CFLAGS) -I. -Ibuild/state_src $< build/state_src/kernels.S state.S -o $@

.PHONY: state-check state-audit
state-check: build/state
	$(PYTHON) -B state.py check

state-audit:
	$(PYTHON) -B state_analysis.py state_data --check
