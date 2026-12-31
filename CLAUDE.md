# CLAUDE.md

Multi-tenant storefront platform: Django Oscar with django-tenants. Each store is a PostgreSQL schema; the public
schema holds the platform (tenants, themes, subscriptions, mail). Storefront look comes from signed, versioned theme
packages (`themes/`, `apps/themes/`, `docs/themes.md`).

## Ground rules

- The repo is **public**. Code, tests, commits, screenshots and docs may contain only obviously fake data
  (`ACME-TEST-…`, `@example.test`). No customer, prospect or vendor names, real pricing, PII or secrets.
- Never weaken tenant isolation, auth, signing, audit logging or input validation, in tests or dev either. Every
  query, cache key and path stays scoped to the current tenant.
- Branch new work from a freshly fetched `master`, never from another feature branch. No force-push.
- Changes to auth, sessions, crypto, payments or audit logging: call out the security impact in the PR.

## Local environment

Everything runs in docker-compose (`make dev.setup` the first time). The app container is `com.oscar.store`, code
at `/src/backend`:

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py <command>
docker exec -w /src/backend com.oscar.store python3 manage.py tenant_command shell --schema=<schema> -c "..."
```

- Seed a sandbox store with `make dev.seed` (ACME-TEST data only).
- Storefronts are served on port 8081 as `<store-domain>.localhost:8081`. A second domain on the same tenant gives
  separate cookies, which is handy for signed-out checks.

## Tests

```bash
docker exec -e POSTGRES_DB_NAME=<unique_name> -w /src/backend com.oscar.store \
  python3 manage.py test <labels> --noinput
```

- **Always pass a unique `POSTGRES_DB_NAME`** (the test DB becomes `test_<name>`). `settings/env/local.py` ignores
  `POSTGRES_TEST_DB_NAME`, so two runs without it share one test database and destroy each other mid-run.
- The test runner (`apps.themes.testing.ThemeAwareTestRunner`) publishes every theme in `themes/` to a temporary
  store and reads templates from disk: don't edit templates while a suite is running.
- Theme-facing suites: `apps.themes apps.checkout apps.mail apps.catalogue.tests.test_listing
  apps.dashboard.settings.tests.test_templates apps.dashboard.settings.tests.test_footer_rendering
  apps.dashboard.announcements.tests.test_storefront apps.dashboard.integrations.tests.test_rendering
  apps.dashboard.integrations.tests.test_store_theme_csp apps.dashboard.configurable_menu.tests.test_menu_tags`
  (about 13 minutes). Eggs page tests live in `apps/checkout/tests/test_eggs_order_totals.py`.

## Themes

Read `docs/themes.md` before changing anything under `themes/` or `apps/themes/`. To create a new theme, use the
`new-theme` skill (`.claude/skills/new-theme/`).

- **Stores don't render from the deployed code.** Each store is pinned to an exact version of a signed package in
  the theme store. Deploying new templates changes nothing until that version is published, installed, approved and
  made live for the store.
- **Bump `version` in `theme.json` in every PR that changes a theme.** A published version can never be overwritten:
  publishing the same version again is refused, and `setup-production.sh --publish-themes` only prints a warning, so
  the deploy looks fine while stores keep the old package.
- Template lookup: theme → platform `templates/` → app and Oscar templates. Anything a theme doesn't ship falls back
  to stock Oscar, which is usually unstyled in a custom theme; check pages you haven't overridden.
- `template_tags` in `theme.json` must list every library the templates `{% load %}`, and only libraries in
  `THEME_ALLOWED_TAG_LIBRARIES` (`e_store_primzel/settings/themes.py`) are accepted. Use `{% theme_static %}` for the
  theme's own files, `{% static %}` only for platform and Oscar files.
- Validate: `manage.py theme build themes/<name>`, then delete the `<name>-<version>.zip` it writes to the repo root.
  CI runs the same check (`.github/workflows/themes-validate.yml`).
- Dev loop: `manage.py theme dev <name> --schema=<schema>` (or `make dev.theme name=<name> schema=<schema>`) publishes
  `<version>-dev.<n>` on each save, signed with this machine's dev key, and pins that store. `--once` publishes once.
- **Eggs** (`themes/eggs`) is Cartzilla on Bootstrap 4 with `czi-*` icons. It does not load Font Awesome or Oscar's
  jQuery datetimepicker, so stock Oscar markup using `fa-*` icons, Bootstrap 3 classes (`has-error`, `help-block`)
  or `data-behaviours` widgets renders broken there. Follow Cartzilla's patterns.
- Server publishing: values in `/etc/primzel/app.env` are single-quoted (`KEY='value'`); strip the quotes when reading
  them (`env_get` in `deploy/ubuntu/setup-production.sh`), or the signing key id won't match a trusted key.

## Pull requests

- Before opening one, create the GitHub issue it fixes.
- UI changes: attach before/after screenshots (ACME-TEST data only) under `docs/screenshots/<topic>/` and link them
  in the PR body.
