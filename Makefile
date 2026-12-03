.PHONY: setup-owner run test audit

setup-owner:
	python3 -m app.cli setup-owner

run:
	python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8443

test:
	python3 -m pytest -v

audit:
	python3 -m app.cli diagnostics
