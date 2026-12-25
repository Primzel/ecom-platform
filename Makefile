COMPOSE        ?= docker compose
WEB_CONTAINER  ?= com.oscar.store
PG_CONTAINER   ?= com.primzel.psql
PG_USER        ?= primzel_store
WAIT_TIMEOUT   ?= 60

# Local settings live in .local.env (git-ignored; see .local.env.example).
-include .local.env
LOCAL_STORAGE ?= filesystem

# Host ports for docker-compose. Empty values are auto-picked: defaults when free,
# otherwise alternates so the stack can run next to other local projects.
# Override in .local.env or with e.g. `make dev.setup PG_HOST_PORT=5440`.
port_busy = $(shell nc -z 127.0.0.1 $(1) >/dev/null 2>&1 && echo busy)
PG_HOST_PORT    := $(or $(PG_HOST_PORT),$(if $(call port_busy,5432),5433,5432))
# LocalStack listens on the same port inside and outside docker (see docker-compose.yml),
# so the URLs it hands to the browser work too.
LOCALSTACK_PORT := $(or $(LOCALSTACK_PORT),$(if $(call port_busy,4566),4566,4566))
export PG_HOST_PORT LOCALSTACK_PORT LOCAL_STORAGE LOCALSTACK_AUTH_TOKEN

.PHONY: help dev.setup dev.check dev.env dev.up dev.down dev.wait_for_db dev.wait_for_localstack dev.collectstatic.all dev.tenant_setup dev.seed dev.themes dev.theme dev.store_key

help:
	@echo "make dev.setup                                  # One-shot local setup: build, start, wait for DB, migrate"
	@echo "make dev.setup schema=<schema> email=<email>    # ...plus countries, collectstatic and superuser for a tenant"
	@echo "make dev.up / dev.down                          # Start / stop the docker-compose stack"
	@echo "make dev.collectstatic.all                      # Re-upload static files for all tenants (after LocalStack restarts)"
	@echo "make dev.themes                                 # Publish, install and pin the themes in themes/ (dev key)"
	@echo "make dev.theme name=<theme> [schema=<schema>]   # Theme dev loop: save a file, reload the page"
	@echo "make dev.store_key                              # Dev-only store-tier signing key, so local store uploads can be signed"
	@echo "make dev.seed schema=<schema> [profile=minimal] [only=payments,shipping] [args=--reset]  # ACME-TEST sandbox data"

## ---------------------------------------------------------------------------
## Single-command setup
## ---------------------------------------------------------------------------
dev.setup: dev.check dev.env dev.up dev.wait_for_db
	docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py migrate_schemas
	$(MAKE) --no-print-directory dev.themes
	@if [ -n "$(schema)" ]; then $(MAKE) --no-print-directory dev.tenant_setup schema=$(schema) email=$(email); \
	else echo "Skipping tenant setup (pass schema=<schema> [email=<email>] to run it)."; fi
	@echo "Setup complete. App is available at http://localhost:8081"

dev.check:
	@command -v docker >/dev/null 2>&1 || { echo "docker is not installed"; exit 1; }
	@docker info >/dev/null 2>&1 || { echo "docker daemon is not running"; exit 1; }
	@$(COMPOSE) version >/dev/null 2>&1 || { echo "'$(COMPOSE)' is not available (override with COMPOSE=docker-compose)"; exit 1; }
	@if [ "$(LOCAL_STORAGE)" = "s3" ] && [ -z "$$LOCALSTACK_AUTH_TOKEN" ]; then \
		echo "WARNING: LOCAL_STORAGE=s3 but LOCALSTACK_AUTH_TOKEN is empty; LocalStack will exit and S3 storage will be unavailable."; \
		echo "         Set it in .local.env (git-ignored), or use LOCAL_STORAGE=filesystem."; \
	fi

dev.env:
	@if [ ! -f .local.env ]; then \
		cp .local.env.example .local.env; \
		echo "Created .local.env from .local.env.example."; \
	fi
	@if [ ! -f e_store_primzel/settings/env/local.py ]; then \
		cp e_store_primzel/settings/env/local.py.template e_store_primzel/settings/env/local.py; \
		echo "Created e_store_primzel/settings/env/local.py from template."; \
	elif grep -q "mysql_backend" e_store_primzel/settings/env/local.py; then \
		echo "WARNING: e_store_primzel/settings/env/local.py uses a MySQL backend; docker-compose runs PostgreSQL, so migrations will fail."; \
	fi
	@if [ ! -f stripe_cli.env ]; then \
		touch stripe_cli.env; \
		echo "Created empty stripe_cli.env - add STRIPE_API_KEY and STRIPE_DEVICE_NAME for the Stripe CLI container."; \
	fi

dev.up:
	@echo "Using storage=$(LOCAL_STORAGE), host ports: postgres=$(PG_HOST_PORT) localstack=$(LOCALSTACK_PORT)"
	$(COMPOSE) up -d --build

dev.up.run:
	@echo "Using storage=$(LOCAL_STORAGE), host ports: postgres=$(PG_HOST_PORT) localstack=$(LOCALSTACK_PORT)"
	$(COMPOSE) up

dev.down:
	$(COMPOSE) down

dev.wait_for_db:
	@echo "Waiting for postgres ($(PG_CONTAINER))..."
	@# Check over TCP on the container's network address: on a fresh volume the image
	@# first runs a temporary socket-only server for initdb, then restarts.
	@i=0; until docker exec $(PG_CONTAINER) sh -c 'pg_isready -q -U $(PG_USER) -h "$$(hostname -i | cut -d" " -f1)" -p 5432' >/dev/null 2>&1; do \
		i=$$((i+1)); if [ $$i -ge $(WAIT_TIMEOUT) ]; then echo "postgres not ready after $(WAIT_TIMEOUT)s"; exit 1; fi; \
		sleep 1; \
	done
	@echo "postgres is ready."

dev.wait_for_localstack:
	@echo "Waiting for localstack on port $(LOCALSTACK_PORT) (init scripts done)..."
	@i=0; until curl -s http://localhost:$(LOCALSTACK_PORT)/_localstack/init 2>/dev/null | grep -q '"READY": true'; do \
		i=$$((i+1)); if [ $$i -ge $(WAIT_TIMEOUT) ]; then echo "localstack not ready after $(WAIT_TIMEOUT)s"; exit 1; fi; \
		sleep 1; \
	done
	@if curl -s http://localhost:$(LOCALSTACK_PORT)/_localstack/init | grep -q '"state": "ERROR"'; then \
		echo "localstack init script failed (bucket may be missing); see: docker logs localstack"; exit 1; \
	fi
	@echo "localstack is ready."

# Re-upload static files for every tenant. Needed with LOCAL_STORAGE=s3 after LocalStack
# is recreated, since the freemium LocalStack tier does not persist S3 objects.
# Runs one process per schema: `collectstatic_schemas --all-schemas` reuses a single
# collectstatic instance, which skips every file after the first tenant as "already copied".
dev.collectstatic.all: dev.wait_for_localstack
	@schemas=$$(docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py shell -c \
		"from django_tenants.utils import get_tenant_model; [print('SCHEMA:' + s) for s in get_tenant_model().objects.values_list('schema_name', flat=True)]" \
		2>/dev/null | sed -n 's/^SCHEMA://p'); \
	[ -n "$$schemas" ] || { echo "No tenant schemas found (run migrations first)."; exit 1; }; \
	for s in $$schemas; do \
		echo "== collectstatic: $$s"; \
		out=$$(docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py collectstatic_schemas --noinput --schema=$$s 2>&1); \
		if [ $$? -ne 0 ]; then echo "$$out" | grep -v " DEBUG " | tail -15; exit 1; fi; \
		echo "$$out" | grep -E "static files? copied"; \
	done

dev.tenant_setup:
	docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py tenant_command oscar_populate_countries --schema=$(schema)
	docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py collectstatic_schemas --noinput --schema=$(schema)
	@if [ -n "$(email)" ]; then $(MAKE) --no-print-directory dev.create_superuser schema=$(schema) email=$(email); fi

# Storefront themes (apps.themes). Publishes every theme in themes/ to the local store, signed with this machine's
# dev key (created on first use), installs and approves it, then pins stores that still use template_dir_name.
dev.themes:
	@for t in $$(ls themes); do \
		docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py theme dev $$t --once || exit 1; \
	done
	docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py theme migrate-legacy

# Theme dev loop: edit themes/<name>, save, reload the page. Ctrl-C to stop.
dev.theme:
	@[ -n "$(name)" ] || { echo "Usage: make dev.theme name=<theme> [schema=<schema>]"; exit 1; }
	docker exec -it -w /src/backend/ $(WEB_CONTAINER) python3 manage.py theme dev $(name) $(if $(schema),--schema=$(schema))

# Seed one store with ACME-TEST sandbox data (products, stock, payments, shipping, users). Dev/sandbox only:
# the command refuses without DEBUG or SANDBOX_SEED_ALLOWED, on the public schema and on unlisted DB hosts.
# Sandbox gateway keys come from SEED_* variables in .local.env. Re-running restores the scenario state.
dev.seed:
	@[ -n "$(schema)" ] || { echo "Usage: make dev.seed schema=<schema> [profile=minimal] [only=a,b] [args=...]"; exit 1; }
	docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py tenant_command seed_sandbox --schema=$(schema) \
		--profile=$(or $(profile),full) $(if $(only),--only=$(only)) $(args)

## ---------------------------------------------------------------------------
## Individual commands
## ---------------------------------------------------------------------------
dev.create_superuser:
	docker exec -it -w /src/backend/ com.oscar.store python3 manage.py tenant_command createsuperuser --email=$(email) --schema=$(schema)
dev.makemigrations:
	docker exec -it -w /src/backend/ com.oscar.store python3 manage.py makemigrations
dev.collectstatic:
	docker exec -it -w /src/backend/ com.oscar.store python3 manage.py collectstatic_schemas --noinput --schema=$(schema)
dev.migrate:
	docker exec -it -w /src/backend/ com.oscar.store python3 manage.py migrate_schemas
dev.oscar_populate_countries:
	docker exec -it -w /src/backend/ com.oscar.store python3 manage.py tenant_command oscar_populate_countries --schema=$(schema)
dev.requirements:
	docker exec -it -w /src/backend/ com.oscar.store pip3 install -r requirements
dev.ping.psql.primzel.com:
	 docker exec -it -w /src/backend/ com.oscar.store ping psql.primzel.com
dev.ping.redis.oscar.com:
	 docker exec -it -w /src/backend/ com.oscar.store ping redis.oscar.com
dev.celery.beat.shell:
	docker exec -it -w /src/backend/ com.oscar.celery_beat bash
dev.celery.worker.shell:
	docker exec -it -w /src/backend/ com.oscar.celery_worker bash
dev.web.shell:
	docker exec -it -w /src/backend/ com.oscar.store bash
dev.redis.shell:
	docker exec -it -w /src/backend/ com.oscar.redis bash
dev.postgres.shell:
	docker exec -it com.primzel.psql psql -U postgres
dev.import.wordpress:
	docker exec -it -w /src/backend/ com.oscar.store python3 manage.py tenant_command import_from_woocommerce --schema=$(schema) "$(host)" "$(consumer_key)" "$(consumer_secret)"
# PrestaShop: export credentials first (kept out of the command line):
#   Admin API (PrestaShop 9):  PRESTASHOP_CLIENT_ID + PRESTASHOP_CLIENT_SECRET  (scopes: product_read, category_read)
#   Webservice (legacy):       PRESTASHOP_WS_KEY
# Extra flags via args="...", e.g. args="--dry-run --limit 10 --skip-images --locale en-US".
dev.import.prestashop:
	@if [ -z "$$PRESTASHOP_WS_KEY" ] && { [ -z "$$PRESTASHOP_CLIENT_ID" ] || [ -z "$$PRESTASHOP_CLIENT_SECRET" ]; }; then \
		echo "Set PRESTASHOP_CLIENT_ID and PRESTASHOP_CLIENT_SECRET (Admin API) or PRESTASHOP_WS_KEY (Webservice) first."; exit 1; \
	fi
	docker exec -it -e PRESTASHOP_CLIENT_ID -e PRESTASHOP_CLIENT_SECRET -e PRESTASHOP_WS_KEY -w /src/backend/ $(WEB_CONTAINER) \
		python3 manage.py tenant_command import_from_prestashop --schema=$(schema) "$(host)" $(args)

## Dev-only store-tier signing key (docs/themes.md, "Store themes"). The private key goes to .theme-keys/ (git- and
## docker-ignored, created 0700, file 0600) and is never printed; only the public trusted-keys JSON is shown.
STORE_DEV_KEY_ID   ?= acme-test-key-store-dev
STORE_DEV_KEY_FILE ?= .theme-keys/store-dev.pem
dev.store_key:
	@git check-ignore -q $(STORE_DEV_KEY_FILE) || { echo "$(STORE_DEV_KEY_FILE) is not git-ignored; refusing to write a key there."; exit 1; }
	@if [ -e "$(STORE_DEV_KEY_FILE)" ]; then echo "$(STORE_DEV_KEY_FILE) already exists; delete it first to make a new key."; exit 1; fi
	@mkdir -p -m 700 $(dir $(STORE_DEV_KEY_FILE))
	@out="$$(docker exec -w /src/backend/ $(WEB_CONTAINER) python3 manage.py theme keygen --key-id $(STORE_DEV_KEY_ID) --tier store --out /src/backend/$(STORE_DEV_KEY_FILE))" || exit 1; \
		printf '%s\n' "$$out" | tail -n 1 > $(dir $(STORE_DEV_KEY_FILE))store-dev.public.json
	@echo "Dev store key written to $(STORE_DEV_KEY_FILE). Add to .local.env, then recreate web and the themes worker:"
	@echo "  THEME_STORE_SIGNING_KEY_ID=$(STORE_DEV_KEY_ID)"
	@echo "  THEME_STORE_SIGNING_KEY_FILE=/src/backend/$(STORE_DEV_KEY_FILE)"
	@echo "  THEME_TRUSTED_KEYS='$$(cat $(dir $(STORE_DEV_KEY_FILE))store-dev.public.json)'"
	@echo "(THEME_TRUSTED_KEYS replaces the setting: keep any other keys you trust in the same JSON object.)"
