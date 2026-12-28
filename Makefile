UV ?= uv

.PHONY: help install lint format imports test web check schema build clean

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Create venv and install with test extras
	$(UV) venv
	$(UV) pip install -e ".[dev]"

lint:  ## Ruff check + format check
	$(UV)x ruff@0.15.16 check src/ tests/ consumers/ scripts/
	$(UV)x ruff@0.15.16 format --check src/ tests/ consumers/ scripts/

imports:  ## Import contracts (.importlinter)
	PYTHONPATH=src $(UV)x --from 'import-linter==2.17' lint-imports --no-cache

format:  ## Ruff autoformat + autofix
	$(UV)x ruff@0.15.16 format src/ tests/ consumers/ scripts/
	$(UV)x ruff@0.15.16 check --fix src/ tests/ consumers/ scripts/

check: lint imports test  ## Run before pushing: the lint and tests CI runs

# pytest processes; TEST_WORKERS=0 runs one, for a debugger
TEST_WORKERS ?= 4
test:  ## Run the test suite
	$(UV) run --no-sync pytest --tb=short -q -n $(TEST_WORKERS)

web:  ## Test the npm package in web/ (needs Node 22.18 or newer)
	cd web && npm ci --ignore-scripts && npm test && ./smoke.sh

schema:  ## Regenerate the committed taxonomy, provenance, consent, gpu-lease, gpu-tenant, gpu-resident, service-health, service-directory and puppet-wire schemas, and suite-links.json
	$(UV) run --no-sync python -c "from pathlib import Path; from argus_cortex.taxonomy import taxonomy_schema; from argus_cortex.provenance import provenance_schema; from argus_cortex.consent import consent_schema; from argus_cortex.gpu_wire import lease_schema, tenant_schema, resident_schema; from argus_cortex.service import service_health_schema, service_directory_schema; from argus_cortex.pose_wire import pose_schema; [Path(f).write_text(r(), encoding='utf-8') for f, r in (('taxonomy-schema.json', taxonomy_schema), ('provenance-schema.json', provenance_schema), ('consent-schema.json', consent_schema), ('gpu-lease-schema.json', lease_schema), ('gpu-tenant-schema.json', tenant_schema), ('gpu-resident-schema.json', resident_schema), ('service-health-schema.json', service_health_schema), ('service-directory-schema.json', service_directory_schema), ('puppet-wire-schema.json', pose_schema))]; from argus_cortex.suite_links import suite_links_json; Path('suite-links.json').write_text(suite_links_json(), encoding='utf-8')"

build:  ## Build sdist + wheel
	$(UV) build

clean:  ## Remove build + cache artifacts
	rm -rf dist build .venv *.egg-info .pytest_cache .ruff_cache src/argus_cortex/_version.py
