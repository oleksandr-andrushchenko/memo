.DEFAULT_GOAL := help
PYTHON ?= $(if $(wildcard .venv/bin/python),$(CURDIR)/.venv/bin/python,python3)
LOCAL_ENV_FILE ?= .env
PROD_ENV_FILE ?= .env.prod
TEST_ENV_FILE := $(if $(wildcard .env.test.local),.env.test.local,$(if $(wildcard .env.test),.env.test,.env.test.example))
export TEST_ENV_FILE
PROJECT_NAME := $(or $(shell sed -n 's/^PROJECT_NAME=//p' $(LOCAL_ENV_FILE) 2>/dev/null),memo)
WEB_LAMBDA_PORT := $(or $(shell sed -n 's/^WEB_LAMBDA_PORT=//p' $(LOCAL_ENV_FILE) 2>/dev/null),5200)
TEST_WEB_LAMBDA_PORT := $(shell sed -n 's/^WEB_LAMBDA_PORT=//p' $(TEST_ENV_FILE))
TEST_API_LAMBDA_PORT := $(shell sed -n 's/^API_LAMBDA_PORT=//p' $(TEST_ENV_FILE))
TEST_DYNAMODB_PORT := $(shell sed -n 's/^DYNAMODB_PORT=//p' $(TEST_ENV_FILE))
DC := $(if $(shell command -v docker-compose 2>/dev/null),docker-compose,docker compose)
LOCAL_DC = $(DC) --env-file $(LOCAL_ENV_FILE) -p $(PROJECT_NAME) -f docker-compose.yml
SCRIPTS_DC = $(LOCAL_DC) -f docker-compose.scripts.yml
TEST_DC = WEB_LAMBDA_PORT=$(TEST_WEB_LAMBDA_PORT) API_LAMBDA_PORT=$(TEST_API_LAMBDA_PORT) DYNAMODB_PORT=$(TEST_DYNAMODB_PORT) $(DC) --env-file $(TEST_ENV_FILE) -p $(PROJECT_NAME)-tests -f docker-compose.test.yml
AWS = $(PYTHON) scripts/aws.py --env-file "$(PROD_ENV_FILE)"
CDN_PATHS ?=
export PYTHONPATH := .:shared:api-lambda:scripts:tests/support
PORT ?= 8000
DB ?= .local/memo.sqlite3
export MEMO_DB := $(DB)

# Hold one shared lock for the full deployment, including recursive Make calls.
_PRODUCTION_LOCK_GOALS := $(filter deploy deployment deploy-% get-% drop-cdn-cache generate-code-files generate-%-lambda-code-files generate-site-files check-production-config check-aws preflight,$(MAKECMDGOALS))
ifneq ($(_PRODUCTION_LOCK_GOALS),)
ifneq ($(PRODUCTION_LOCK_HELD),1)
_PRODUCTION_LOCK_REQUIRED := 1
endif
endif
ifeq ($(_PRODUCTION_LOCK_REQUIRED),1)
.PHONY: __production_locked $(MAKECMDGOALS)
$(MAKECMDGOALS): __production_locked ;
__production_locked:
	@$(PYTHON) scripts/production_lock.py "$(PROD_ENV_FILE)" -- $(MAKE) -j1 PRODUCTION_LOCK_HELD=1 $(MAKECMDGOALS)
else

.PHONY: help init up down restart rebuild login logs open scripts-up login-scripts tail-scripts-logs tests test check dev demo test-browser create-local-dynamodb fetch-local-dynamodb drop-local-dynamodb recreate-local-dynamodb create-local-dynamodb-dummy-fixtures generate-site-files generate-code-files generate-api-lambda-code-files generate-web-lambda-code-files clean validate-infra aws-login deploy deploy-cert-infra get-cert-infra deploy-code-infra get-code-infra deploy-infra get-infra deploy-code-files deploy-api-lambda deploy-web-lambda deploy-site-files drop-cdn-cache

help: ## Show familiar project commands
	@awk -F '## ' '/^[a-zA-Z0-9_-]+:.*##/ {split($$1,a,":"); printf "  %-38s %s\n",a[1],$$2}' $(MAKEFILE_LIST) | sort

init: ## Create .env from .env.example if missing; preserve existing settings
	@$(PYTHON) -c "from pathlib import Path; p=Path('$(LOCAL_ENV_FILE)'); p.exists() or p.write_text(Path('.env.example').read_text()); print('Local settings: $(LOCAL_ENV_FILE)')"

up: init ## Start local web, API, and DynamoDB; create the table automatically
	$(LOCAL_DC) up -d --build --remove-orphans
	@$(MAKE) --no-print-directory open

down: init ## Stop this project's local containers; retain data
	$(SCRIPTS_DC) down

restart: ## Restart this project's local containers
	$(MAKE) down
	$(MAKE) up

rebuild: init ## Rebuild and recreate local containers
	$(LOCAL_DC) up -d --build --force-recreate

login: init ## Open a shell in the web container
	$(LOCAL_DC) exec web-lambda sh

logs: init ## Follow local service logs
	$(LOCAL_DC) logs -f

open: ## Show the local browser URL
	@echo "Visit http://localhost:$(WEB_LAMBDA_PORT)"

scripts-up: init ## Start the scripts container and local DynamoDB
	$(SCRIPTS_DC) up -d --build scripts

login-scripts: scripts-up ## Open a shell in the scripts container
	$(SCRIPTS_DC) exec scripts bash

tail-scripts-logs: scripts-up ## Follow scripts-container logs
	$(SCRIPTS_DC) logs -f scripts

create-local-dynamodb: scripts-up ## Create the local app table from cf.yml (idempotent)
	$(SCRIPTS_DC) exec -T scripts python3 scripts/local_dynamodb.py create

fetch-local-dynamodb: scripts-up ## Inspect up to 100 local records, excluding credential mappings
	$(SCRIPTS_DC) exec -T scripts python3 scripts/local_dynamodb.py fetch

drop-local-dynamodb: scripts-up ## Delete only the local development table
	$(SCRIPTS_DC) exec -T scripts python3 scripts/local_dynamodb.py drop

create-local-dynamodb-dummy-fixtures: scripts-up ## Add clearly labeled sample proposals, votes, and chat
	$(SCRIPTS_DC) exec -T scripts python3 scripts/local_dynamodb.py seed

recreate-local-dynamodb: scripts-up ## Replace local development data with demo fixtures
	$(SCRIPTS_DC) exec -T scripts python3 scripts/local_dynamodb.py recreate

tests: ## Run pytest and JS checks in an isolated Docker Compose stack
	@mkdir -p .tmp
	@: > .tmp/test-external-calls.jsonl
	@status=0; \
	$(TEST_DC) up -d --build --remove-orphans || status=$$?; \
	if [ $$status -eq 0 ]; then $(TEST_DC) exec -T tests python3 -m pytest -v /app/tests || status=$$?; fi; \
	if [ $$status -eq 0 ]; then $(TEST_DC) exec -T tests node --test /app/tests/share.test.mjs /app/tests/feed.test.mjs /app/tests/auth.test.mjs /app/tests/forms.test.mjs || status=$$?; fi; \
	if [ $$status -eq 0 ]; then $(TEST_DC) exec -T tests sh -c 'node --check --input-type=module < /app/static/scripts.js' || status=$$?; fi; \
	$(TEST_DC) down --volumes || status=$$?; \
	exit $$status

test: ## Run fast native Python tests (DynamoDB/service checks need their dependencies)
	MEMO_TEST_NETWORK_GUARD=1 PROD_CONFIG_PREFIX= TELEGRAM_BOT_TOKEN= TELEGRAM_CHAT_ID= IP_BLACKLIST= $(PYTHON) tests/run_native.py

check: test ## Run native tests and JavaScript checks
	node --check --input-type=module < static/scripts.js
	node --check scripts/browser-smoke.mjs
	node --test tests/share.test.mjs tests/feed.test.mjs tests/auth.test.mjs tests/forms.test.mjs

dev: ## Run the optional native SQLite app at localhost:8000
	STORAGE_BACKEND=sqlite $(PYTHON) -m local_server --port $(PORT)

demo: ## Seed the optional native SQLite database
	STORAGE_BACKEND=sqlite $(PYTHON) -m memo.cli seed

test-browser: ## Exercise the native app in Chrome (Node 22+ and Chrome required)
	PYTHON="$(PYTHON)" node scripts/browser-smoke.mjs

generate-site-files: ## Build static browser assets into .site-build
	$(PYTHON) scripts/generate_site_build.py

generate-api-lambda-code-files: ## Build the API ZIP
	$(PYTHON) scripts/generate_lambda_build.py api

generate-web-lambda-code-files: ## Build the homepage ZIP
	$(PYTHON) scripts/generate_lambda_build.py web

generate-code-files: generate-api-lambda-code-files generate-web-lambda-code-files ## Build Lambda code packages

clean: ## Remove generated builds only; preserve local databases and settings
	$(PYTHON) -c "import shutil; [shutil.rmtree(p, ignore_errors=True) for p in ('.site-build', '.code-build')]"

validate-infra: ## Validate CloudFormation syntax and local schema (requires scripts dependencies)
	$(PYTHON) scripts/validate_infra.py

.PHONY: check-production-config check-aws preflight
check-production-config: validate-infra ## Check migration input or read SSM settings after migration
	$(AWS) check-config

check-aws: ## Verify the AWS account and the public Route 53 zone
	$(AWS) check-aws $(if $(EXPECTED_ACCOUNT),--expected-account "$(EXPECTED_ACCOUNT)")

preflight: check-production-config generate-code-files check-aws ## Check configuration, package, AWS identity and DNS without deploying

aws-login: ## Obtain AWS authentication using .env.prod's AWS_PROJECT profile
	$(AWS) login

deploy-cert-infra: ## Deploy the CloudFront certificate in us-east-1
	$(AWS) deploy-cert

get-cert-infra: ## Show certificate stack events
	$(AWS) get-cert

deploy-code-infra: ## Deploy the retained private code bucket
	$(AWS) deploy-code

get-code-infra: ## Show code-bucket stack events
	$(AWS) get-code

deploy-code-files: generate-code-files ## Upload both Lambda ZIPs and record their versions in .env.prod
	$(AWS) upload-code

deploy-infra: ## Deploy the application CloudFormation stack
	$(AWS) deploy-infra

get-infra: ## Show application stack events
	$(AWS) get-infra

deploy-api-lambda: generate-api-lambda-code-files ## Update API code through CloudFormation
	$(AWS) upload-api
	$(AWS) deploy-api

deploy-web-lambda: generate-web-lambda-code-files ## Update homepage code through CloudFormation
	$(AWS) upload-web
	$(AWS) deploy-web

deploy-site-files: ## Capture public production results, build static HTML, and upload it
	$(AWS) upload-site

drop-cdn-cache: ## Invalidate exact files: CDN_PATHS="/ /index.html /styles.css"
	@test -n "$(strip $(CDN_PATHS))" || { echo "Set CDN_PATHS to exact changed-file paths; wildcards are not allowed"; exit 1; }
	$(AWS) invalidate --paths $(foreach path,$(CDN_PATHS),'$(path)')

.PHONY: deployment create-worktree
deployment: deploy ## Familiar alias for the full deployment

create-worktree: ## Create isolated local services: make create-worktree NAME=feature-name
	$(PYTHON) scripts/create_worktree.py "$(NAME)"

deploy: ## Deploy certificate, code bucket, Lambdas, infrastructure, and static files
	$(MAKE) deploy-cert-infra
	$(MAKE) deploy-code-infra
	$(MAKE) deploy-code-files
	$(MAKE) deploy-infra
	$(MAKE) deploy-site-files

endif # shared production lock
