.PHONY: setup seed run test

PY := .venv/bin/python
PORT ?= 8000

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

# Seeds on first run, so `make run` alone is enough to see the demo.
run: setup
	@test -f demo.db || $(PY) -m app.seed
	$(PY) -m uvicorn app.main:app --reload --reload-dir app --port $(PORT)

test: setup
	$(PY) -m pytest -q
