PYTHON := .venv/bin/python
RANOPS := .venv/bin/ranops
DATE ?= 2026-12-17

.PHONY: install generate pipeline run-date eval dashboard test lint report review-init clean-generated

install:
	uv venv --python 3.12 .venv
	uv pip install --python $(PYTHON) -e ".[dev]"

generate:
	$(RANOPS) generate-data

pipeline:
	$(RANOPS) run-all

run-date:
	$(RANOPS) run --date $(DATE)

report:
	$(RANOPS) report --date $(DATE)

eval:
	$(RANOPS) eval

dashboard:
	$(RANOPS) dashboard --port 8501

test:
	$(PYTHON) -m pytest -q

lint:
	.venv/bin/ruff check src dashboard tests scripts/generate_agent_eval_50.py scripts/generate_data_dictionary_doc.py

review-init:
	$(RANOPS) review-init --n 10

# 仅清理可再生数据（谨慎使用：会删除 data/、logs/、reports/ 下生成物）
clean-generated:
	rm -rf data/* logs/* reports/*
