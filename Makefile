SHELL := /bin/bash
UV ?= uv
RUNS ?= 5
INBOX ?= data/northwind/tickets.jsonl

.PHONY: setup up down migrate seed demo run eval test clean

setup:
	$(UV) sync --extra dev

up:
	docker compose up -d --wait

down:
	docker compose down

migrate: setup
	$(UV) run relay migrate

seed: setup
	$(UV) run relay seed

demo: setup up migrate seed
	$(UV) run relay run --inbox data/northwind/tickets.jsonl --inbox data/harbor/tickets.jsonl
	$(UV) run relay queue list

run: setup
	$(UV) run relay run --inbox "$(INBOX)"

eval: setup
	$(UV) run relay eval --runs $(RUNS)

test: setup
	$(UV) run pytest -v

clean:
	docker compose down -v
	rm -rf out/*.jsonl eval/runs/*.jsonl
