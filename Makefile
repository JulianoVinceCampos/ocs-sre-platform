# Shortcuts for the common loops. Everything also works without make; see README.md.
PY      ?= python3
IMAGE   ?= ocs-sre-platform:local
export PYTHONPATH := src
export PYTHONDONTWRITEBYTECODE := 1

.DEFAULT_GOAL := help
.PHONY: help install test lint typecheck check demo console chaos docker docker-run compose-up compose-down load helm-lint tf-validate clean

help: ## list the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[1m%-13s\033[0m %s\n", $$1, $$2}'

install: ## editable install with dev tools (ruff, mypy, pytest, bandit)
	$(PY) -m pip install -e ".[dev]"

test: ## unit + integration + e2e tests (stdlib unittest, no install needed)
	$(PY) -m unittest discover -s tests -t .

lint: ## ruff lint and format check
	ruff check .
	ruff format --check .

typecheck: ## mypy --strict on src/
	mypy src

check: lint typecheck test ## everything CI runs before building the image

console: ## web console on http://localhost:8000
	$(PY) -m ocs.demo.app

demo: ## headless e2e: 2 OCS + DRA + load + pcap + revenue assurance (artifacts in var/demo)
	bash scripts/demo.sh

chaos: ## scripted game day against a running console (BASE=http://localhost:8000)
	bash scripts/chaos-demo.sh

docker: ## build the image
	docker build -t $(IMAGE) .

docker-run: docker ## run the console from the image
	docker run --rm -p 8000:8000 -p 3868:3868 -p 9300:9300 $(IMAGE)

compose-up: ## lab: 2 OCS + DRA + Prometheus + Alertmanager + Grafana
	docker compose up -d --build

compose-down: ## stop the lab and drop its volumes
	docker compose --profile load --profile oracle --profile demo down -v

load: ## Gy load through the compose DRA, pcap in the loadgen volume
	docker compose --profile load run --rm loadgen

helm-lint: ## lint and render the chart
	helm lint deploy/helm/ocs
	helm template ocs deploy/helm/ocs >/dev/null

tf-validate: ## terraform fmt + validate for every environment (no backend, no credentials)
	terraform -chdir=deploy/terraform fmt -check -recursive
	for env in dev prod; do terraform -chdir=deploy/terraform/envs/$$env init -backend=false -input=false >/dev/null && terraform -chdir=deploy/terraform/envs/$$env validate; done

clean: ## remove local runtime data and caches
	rm -rf var .pytest_cache .mypy_cache .ruff_cache build dist src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
