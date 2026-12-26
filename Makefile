.PHONY: setup seed test

PY := .venv/bin/python

setup: .venv/.installed

# Uses uv when present (it can download Python 3.12); otherwise needs python3.12 on PATH.
.venv/.installed: requirements.txt
	@if command -v uv >/dev/null 2>&1; then \
		uv venv --python 3.12 .venv && uv pip install --python $(PY) -r requirements.txt; \
	else \
		python3.12 -m venv .venv && $(PY) -m pip install -q -r requirements.txt; \
	fi
	@touch $@

seed: setup
	$(PY) -m app.seed

test: setup
	$(PY) -m pytest -q
