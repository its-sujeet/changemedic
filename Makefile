SHELL := /bin/bash
PROFILE ?= changemedic
NS ?= demo

.PHONY: help up down build install dev test lint smoke clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

up: ## Start local cluster (minikube)
	./scripts/cluster-up.sh

down: ## Delete local cluster
	./scripts/cluster-down.sh

build: ## Build images and load into the local cluster
	./scripts/build-images.sh

install: ## Install/upgrade charts
	./scripts/install.sh

dev: ## Port-forward the ChangeMedic API
	./scripts/dev.sh

test: ## Run unit tests
	pytest

lint: ## Ruff
	ruff check .

smoke: ## Deploy the app and hit it once
	kubectl -n $(NS) rollout status deploy/payments-api --timeout=90s
	kubectl -n $(NS) port-forward svc/payments-api 8001:8000 & sleep 2; \
	curl -sf localhost:8001/healthz; kill %1

clean: down ## Remove cluster and local state
	rm -rf data/
