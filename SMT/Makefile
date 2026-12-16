CC ?= gcc
CFLAGS ?= -O2 -g -Wall -Wextra -Werror
PYTHON ?= python3

.PHONY: all check smoke audit analyze plots
all: build/probe build/tail/probe

build/kernels.S build/kernels.h &: native/generate.py
	mkdir -p build
	$(PYTHON) native/generate.py build

build/probe: native/probe.c build/kernels.S build/kernels.h
	$(CC) $(CFLAGS) -mclflushopt -mavx2 -Ibuild -pthread -no-pie native/probe.c build/kernels.S -o $@

build/tail/kernels.S build/tail/kernels.h &: scripts/experiments.py native/generate.py
	mkdir -p build/tail
	$(PYTHON) scripts/experiments.py build/tail

build/tail/probe: native/probe.c build/tail/kernels.S build/tail/kernels.h
	$(CC) $(CFLAGS) -mclflushopt -mavx2 -Ibuild/tail -pthread -no-pie native/probe.c build/tail/kernels.S -o $@

check: all
	$(PYTHON) scripts/verify.py
	$(PYTHON) -m unittest discover -s scripts -p 'test_*.py'

smoke: build/probe
	mkdir -p runs
	@out=$$(mktemp -d runs/smoke.XXXXXX) && echo "$$out" && \
		$(PYTHON) scripts/run.py smoke --output "$$out" --repeats 2 && \
		$(PYTHON) scripts/audit.py "$$out" --check-binary

audit:
	$(PYTHON) scripts/accept.py

analyze:
	$(PYTHON) scripts/analyze.py

plots: analyze
	MPLCONFIGDIR=$(CURDIR)/build/mpl $(PYTHON) scripts/plot.py

.PHONY: rtl
rtl:
	mkdir -p build/rtl
	CCACHE_DISABLE=1 verilator --cc --exe --build -j 2 --Mdir build/rtl rtl/Admission.sv $(CURDIR)/rtl/test.cc
	gzip -dc rtl/data/vectors.bin.gz | build/rtl/VAdmission

.PHONY: offline
offline:
	bash scripts/offline.sh
