# CLAUDE.md

Primzel e-commerce platform: a multi-tenant Django 5.2 + django-oscar 4 store. Each store is one
Postgres schema (django-tenants). Also uses Celery (tenant_schemas_celery), Redis, S3 (LocalStack
locally), ClamAV and Ed25519 theme signing. Production runs on AWS ECS Fargate (`cloudformation/`,
`deploy.sh`) or on a single Ubuntu host (`deploy/ubuntu/setup-production.sh`).

## Workflow the user expects

1. **Groom first.** For a new feature, ask clarifying questions, then propose options with a
   recommendation. Don't start coding until the user approves.
2. **Spec and plan go in a GitHub issue** for review before implementation. Also commit them as
   `docs/superpowers/specs/YYYY-MM-DD-<topic>-design.md` and
   `docs/superpowers/plans/YYYY-MM-DD-<topic>.md`, each linking the issue.
3. **Branch from `master`**, never from the current feature branch. Use a separate branch and PR
   for unrelated fixes.
4. **Test first** (red, then green). Implementation usually runs subagent-driven, one task at a time.
5. **Screenshots go in the PR and the issue**, from both the admin dashboard and the storefront, plus
   a regression check on both platform themes (`eggs`, `localhost_db`). Store them under
   `docs/screenshots/<feature>/`.
6. **Update seeds** (`apps/sandbox`, `make dev.seed`), the README and the GitHub wiki when a
   feature changes behaviour or setup.
7. **Ask before pushing or opening a PR**, unless the user already said to. The PR description lists
   deviations from the spec, the compliance control families touched, and asks for a security review
   when authN/authZ, crypto, payments or audit logging changed.
8. Don't over-engineer. The user has asked for over-engineering reviews: keep changes small and only
   touch the files the task needs (for example, an Ubuntu-only change must not edit other deploy files).

## Local development

- Settings live in `.local.env` (git-ignored, created from `.local.env.example`). Use it for local
  env, not ad-hoc exports.
- `make dev.setup` builds and starts the stack, migrates and installs themes. `make help` lists all
  targets (`dev.up`, `dev.migrate`, `dev.makemigrations`, `dev.seed schema=<s>`, `dev.web.shell`, ...).
- Tests run inside the web container:
  `docker exec -w /src/backend com.oscar.store python3 manage.py test <apps> --noinput`.
  **Never run two test commands at once**: they share one test database.
- CI (`.github/workflows/`) runs `migrate_schemas --check`, `manage.py test` and theme validation.
  Run `makemigrations --check` before pushing.
- ClamAV's `clamav/clamav:1.4` image is amd64-only. On Apple Silicon, compose pins its platform.
- Rebuilding the web container wipes the dev theme signing key; `ensure_dev_key()` recreates it.
- Celery reads the `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` env vars before its config.
- After LocalStack restarts with `LOCAL_STORAGE=s3`, run `make dev.collectstatic.all`.
- In production, static assets are served by nginx/CDN. Django static and media routes are for
  development only.

## Multi-tenancy and security rules (from past bugs)

- `Tenant` lives in the public schema, which stays on the search path for tenant requests.
  `django.contrib.admin` is in `TENANT_APPS`, so every store domain serves `/admin/`. Public-schema
  models (`Tenant`, `AvailablePaymentGateway`, tiers) must only be editable from the public schema.
  Deny by default.
- Every cache key must include the schema name. Isolation tests must render two stores and show that
  a warm cache never leaks one store's values into the other (see
  `apps/dashboard/settings/tests/` and `apps/dashboard/configurable_menu/tests/utils.py` for
  `TenantTestCase` / `schema_context` patterns).
- Check roles at both the view and the data layer; partner/staff users must not edit store-wide data.
- Secrets (payment keys, SMTP passwords) are encrypted in the database with their own keys,
  never shown in plain text and never logged.
- Store-entered hosts (SMTP, integrations) get strict outbound checks.
- Tag managers and analytics load only through consent-gated integrations, never hardcoded in a theme.
- Invalidate caches on commit (`transaction.on_commit`), not inside the transaction.
- Test data is obviously fake (`ACME-TEST-...`). No real store, customer or vendor data anywhere.

## Layout pointers

- `apps/`: oscar overrides and features (`dashboard/*`, `payment`, `subscriptions` tiers,
  `themes`, `sandbox` seed data, `communication`).
- `multitenancy/`: the tenant model and admin. `e_store_primzel/settings/`: split settings.
- `themes/`: platform themes. `docs/themes.md` covers the theme store and the store-upload pipeline
  (quarantine → lint → ClamAV → sign → review → approve → live).
