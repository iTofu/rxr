PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE := 1
# rxr-core is pinned to the interpreter running install.py, unless PYTHON is given
# (make install PYTHON=/usr/bin/python3): then to that path, as written
PIN := $(if $(filter file,$(origin PYTHON)),,--python '$(PYTHON)')

.PHONY: test check install uninstall dry-run clean

test: check
	$(PYTHON) -B tests/run.py

check:
	$(PYTHON) -B -c 'import ast, sys; [ast.parse(open(f).read(), f) for f in sys.argv[1:]]' \
		src/rxr-core src/*.py install.py tests/*.py
	zsh -n src/rxr.zsh

install:
	$(PYTHON) -B install.py $(PIN)

uninstall:
	$(PYTHON) -B install.py uninstall

dry-run:
	$(PYTHON) -B install.py $(PIN) --dry-run

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
