# SZL Fleet local structural demo. Production and workload acceptance are separate.
SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c
PYTHON ?= python3
STATE_DIR ?= $(CURDIR)/.demo-state
DEMO = $(PYTHON) scripts/local_demo.py --state-dir "$(STATE_DIR)"
.DEFAULT_GOAL := help

.PHONY: help preflight demo-up demo-status demo-receipts demo-tear-down cluster-create \
        cluster-delete network-install uds-init uds-core-deploy metrics-install \
        packages-register peat-classify flagships-deploy szl-mesh-deploy seed-receipts \
        sign-receipts build clean

help: ## Show local demo commands
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*?##/ {printf "%-22s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo "Local Linux amd64 only; see docs/LOCAL_DEMO_OWNERSHIP.md."

preflight: ## Check existing tools without installing or restarting services
	@$(DEMO) preflight

demo-up: ## Create and qualify owned structural prerequisites; does not deploy flagship apps
	@$(DEMO) up

demo-status: ## Read owned local Package state without a remote health fallback
	@$(DEMO) status

demo-tear-down: ## Delete only the recorded local cluster and its private state
	@$(DEMO) delete

cluster-delete: demo-tear-down ## Alias for ownership-checked cleanup

cluster-create: ## Create a fresh random-name cluster; existing or partial state is refused
	@$(DEMO) create

network-install: ## Install the reviewed owned-cluster network prerequisites
	@$(DEMO) network

uds-init: ## Check local storage and initialize Zarf in the owned cluster
	@$(DEMO) init

uds-core-deploy: ## Deploy immutable base and identity Core packages
	@$(DEMO) core

metrics-install: ## Seed, install and verify authenticated metrics with bounded retries
	@$(DEMO) metrics

packages-register: ## Create namespaces and require current-generation Package readiness
	@$(DEMO) packages

peat-classify: ## Classify optional Peat admission; mesh operation remains unqualified
	@$(DEMO) peat

flagships-deploy: ## Explicit legacy workload deployment; every rollout failure propagates
	@$(DEMO) flagships

szl-mesh-deploy: ## Refuse an operational mesh claim without a selected pinned runtime
	@echo "No pinned operational Peat runtime is selected; use peat-classify for admission evidence." >&2
	@exit 1

demo-receipts: ## Display the last ten committed MODELED fixture receipts
	@echo "MODELED source fixtures; not live execution or signed deployment evidence"
	@tail -10 receipts/demo-receipts.jsonl

seed-receipts: ## Regenerate explicitly MODELED source fixtures
	@$(PYTHON) scripts/seed-receipts.py

sign-receipts: ## Verify source checksums; production signing remains in reviewed release CI
	@uds run sign-receipts

build: ## Build one recorded private artifact with default SBOM
	@$(PYTHON) scripts/local_tasks.py build

clean: ## Remove only the verified private build; keep cluster ownership state
	@$(PYTHON) scripts/local_tasks.py clean-build
