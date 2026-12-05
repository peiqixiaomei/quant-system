# 本地一键检查。Windows 无 make 时用 scripts/check.ps1 或 scripts/check.sh。
PYTHON ?= python

.PHONY: check lint test fmt cov

check: lint test

lint:
	$(PYTHON) -m ruff check .

test:
	$(PYTHON) -m pytest tests

fmt:
	$(PYTHON) -m ruff format .

cov:
	$(PYTHON) -m pytest tests --cov --cov-report=term-missing
