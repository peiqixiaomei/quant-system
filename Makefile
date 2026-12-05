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

.PHONY: deploy-start deploy-stop deploy-status deploy-backup deploy-drill deploy-schedule deploy-unschedule deploy-logs

POWERSHELL ?= powershell

deploy-start:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/start.ps1

deploy-stop:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/stop.ps1

deploy-status:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/status.ps1

deploy-backup:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/backup.ps1

deploy-drill:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/restore-drill.ps1

deploy-schedule:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/install-schedule.ps1 -Action install

deploy-unschedule:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/install-schedule.ps1 -Action uninstall

deploy-logs:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File deploy/logs.ps1
