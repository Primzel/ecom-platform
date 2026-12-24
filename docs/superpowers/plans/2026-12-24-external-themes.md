# External, versioned storefront themes: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **About the level of detail:** this plan is written at the level of tasks and interfaces so it fits in a GitHub issue.
> Each task lists its files, interfaces and the exact tests to write first (TDD). When a task starts, its
> implementer expands it into code-level steps (write a failing test, run it, implement, run it, commit).

**Goal:** Load storefront themes from an external, storage-neutral store as signed, versioned packages pinned per
tenant, with no rebuild or restart to install, switch or roll back a theme.

**Architecture:** A new shared app `apps/themes` holds the registry (public schema), a pluggable `ThemeStore`
(`file://`, `s3://`), a per-instance `LocalThemeCache` that verifies and unpacks packages, a `ThemeTemplateLoader`
that replaces `PrimzelTemplateLoader`, and a pluggable `AssetTarget` for nginx or CDN delivery. Existing themes move to
`themes/` and are packaged by CI.

**Tech stack:** Django 5.2, django-oscar, django-tenants, `cryptography` (Ed25519), boto3, `packaging`, LocalStack for S3 tests.

**Spec:** `docs/superpowers/specs/2026-12-24-external-themes-design.md`

## Global Constraints

- Branch `external-themes`, **cut from `master`**.
- Run tests in the dev container: `docker exec -w /src/backend com.oscar.store python3 manage.py test <label> --noinput`.
- Every test value is obviously fake: theme names `acme-test-theme`, `acme-test-partner`; key ids `acme-test-key-*`; hosts `*.example.test`.
- Signature checks can never be turned off: no setting, flag or environment variable may skip them.
- Deny by default. Views use `StaffRequiredMixin` / `JsonApiView` (tenant) or superuser-only admin (platform), and every service function checks permission again.
- Audit lines go to the `primzel.audit` logger and carry names, versions, schema names and user ids only.
- Cache keys include `connection.schema_name`. Never wrap `ThemeTemplateLoader` in `django.template.loaders.cached.Loader`.
- Paths: `django.utils._os.safe_join` for every join that involves archive or template names.
- Migrations are additive only in release 1.
- The only new dependency is `packaging` (explicit pin). No `watchdog`; use polling.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## File map

```
apps/themes/__init__.py, apps.py, errors.py, models.py, migrations/0001_initial.py
apps/themes/manifest.py, validate.py, package.py, signing.py
apps/themes/store/__init__.py (ThemeStore, get_store), store/filesystem.py, store/s3.py
apps/themes/assets/__init__.py (AssetTarget, get_asset_target, theme_asset_url), assets/filesystem.py, assets/s3.py
apps/themes/cache.py, resolver.py, loader.py, services.py
apps/themes/templatetags/theme_tags.py
apps/themes/views.py, urls.py, forms.py, admin.py
apps/themes/templates/themes/dashboard/theme_chooser.html, themes/preview_banner.html
apps/themes/management/commands/theme.py
apps/themes/testing.py
apps/themes/tests/test_*.py
e_store_primzel/settings/themes.py            (new: THEME_* settings)
e_store_primzel/settings/templates.py         (loader swap)
e_store_primzel/settings/multitenant.py       (drop templates/%s/static)
e_store_primzel/settings/install_apps.py      (SHARED_APPS += apps.themes)
themes/eggs/**, themes/localhost_db/**        (git mv + theme.json)
nginx/conf.d/default.conf, docker-compose.yml, Dockerfile/entrypoint, .dockerignore, requirements
```

---

### Task 1: App skeleton, settings, errors, models

**Files:** Create `apps/themes/{__init__,apps,errors,models}.py`, `migrations/0001_initial.py`, `e_store_primzel/settings/themes.py`, `apps/themes/tests/test_models.py`. Modify `install_apps.py` (SHARED_APPS), the settings `__init__` to import `themes.py`.

**Produces:**
- `errors.py`: `ThemeError(Exception)` and its subclasses `ManifestInvalid`, `PackageInvalid`, `SignatureInvalid`, `VersionExists`, `VersionNotFound`, `ThemeUnavailable`, `IncompatiblePlatform`, `PinConflict`, `NotAllowed`.
- The models `Theme`, `ThemeVersion` (`STATUS_INSTALLED/APPROVED/REVOKED`), `TenantThemeAllowance` and `TenantThemePin`, exactly as in the spec.
- Settings, with their defaults:
  - `THEME_STORE = env('THEME_STORE', 'file://<BASE_DIR>/.theme-store')`
  - `THEME_CACHE_DIR = env(..., '<BASE_DIR>/.theme-cache')`
  - `THEME_ASSET_TARGET = env(..., 'cache')`
  - `THEME_ASSET_URL = env(..., '/theme-assets/')`
  - `THEME_SERVE_ASSETS = DEBUG`
  - `THEME_TRUSTED_KEYS = json.loads(env('THEME_TRUSTED_KEYS', '{}'))`, in the shape `{key_id: {"public_key": b64, "tier": "platform"|"partner"}}`
  - `THEME_ALLOWED_TAG_LIBRARIES`: the libraries the eggs templates load today plus `theme_tags`
  - `THEME_MAX_FILES = 5000`
  - `THEME_MAX_UNPACKED_BYTES = 100 * 1024 * 1024`

**Tests first:**
- [ ] `(theme, version)` is unique, so creating a duplicate raises `IntegrityError`.
- [ ] `TenantThemePin` is one per tenant.
- [ ] The migration applies to the public schema only: the table exists in `public` and not in a tenant schema.
- [ ] Commit.

### Task 2: Manifest and package validation

**Files:** Create `manifest.py`, `validate.py`, `tests/test_manifest.py`, `tests/test_validate.py`.

**Produces:**
- `Manifest` (frozen dataclass): `name, version, display_name, author, tier, platform, parent, template_tags, preview`. `parse_manifest(raw: bytes) -> Manifest` raises `ManifestInvalid`.
- `check_platform(manifest, platform_version: str)` raises `IncompatiblePlatform`. Uses `packaging.specifiers`.
- `validate_entries(entries: Iterable[ZipInfo]) -> None` raises `PackageInvalid`.
- `validate_template_loads(manifest, templates: dict[str, str]) -> None`
- `validate_svg(path: str, data: bytes) -> None`

**Tests first:**
- [ ] Rejected manifests: a bad name, non-semver version, unknown tier, `parent` not null, `template_tags` outside the allow-list, an unknown `schema`.
- [ ] Rejected entries: `../x`, `/abs`, a symlink (external attributes), a `.py` file, a file outside `templates/` and `static/`, a duplicate name, too many files, too many bytes, a compression ratio above 100.
- [ ] A template that `{% load %}`s a library missing from `template_tags` is rejected. Multi-library `{% load a b %}` is handled.
- [ ] SVGs containing `<script`, `onload=` or `javascript:` are rejected, and a clean SVG passes.
- [ ] The platform range `>=0.1,<1` accepts `0.1.1` and rejects `1.0.0`.
- [ ] Add `packaging` to `requirements` with an explicit pin. Commit.

### Task 3: Signing and reproducible packages

**Files:** Create `signing.py`, `package.py`, `tests/test_signing.py`, `tests/test_package.py`.

**Produces:**
- `generate_keypair() -> tuple[bytes, bytes]` (private PEM, public base64).
- `sign(private_pem, key_id, digest: bytes) -> bytes`, which returns the JSON signature.
- `verify(signature: bytes, digest: bytes, *, expected_tier: str) -> str`. It returns the key_id, and raises `SignatureInvalid` for an unknown key, a tier mismatch or a bad signature. Keys come from `settings.THEME_TRUSTED_KEYS`.
- `build_package(source_dir: Path, version_override: str | None = None) -> tuple[Manifest, bytes]`. Reproducible, and it runs every validator.
- `read_package(data: bytes) -> tuple[Manifest, zipfile.ZipFile]`, which validates.
- `sha256(data) -> str`.

**Tests first:**
- [ ] Building the same source twice gives identical bytes.
- [ ] Signing then verifying round-trips. Verification fails for one flipped byte, an untrusted key_id, and a `partner` key on a `platform` manifest.
- [ ] `build_package` on a fixture theme `acme-test-theme` (in `apps/themes/tests/fixtures/`) gives a zip that holds only the allowed entries.
- [ ] Commit.

### Task 4: Theme stores (file and S3)

**Files:** Create `store/__init__.py`, `store/filesystem.py`, `store/s3.py`, `tests/test_store.py`, `tests/test_store_s3.py`.

**Produces:**
- The `ThemeStore` protocol (see the spec).
- `FileSystemStore(root: Path)`, which writes to a temporary file and then uses `os.replace`, and refuses to overwrite.
- `S3Store(bucket, prefix, endpoint_url=None)` using the boto3 default credential chain. It refuses to overwrite by checking `head_object` first, plus `IfNoneMatch='*'` where the service supports it.
- `get_store(url: str | None = None) -> ThemeStore`, which parses `file://` and `s3://bucket/prefix?endpoint=…` and rejects any other scheme.

**Tests first:**
- [ ] Shared contract tests, run against both backends: put/get round-trip, `VersionExists` on a second put, `VersionNotFound`, `versions()` sorted by semver.
- [ ] `get_store` parses both URL forms and rejects `http://` and `ftp://`.
- [ ] The S3 tests run against LocalStack (`AWS_S3_ENDPOINT_URL`) and are skipped when it can't be reached.
- [ ] Commit.

### Task 5: Local cache

**Files:** Create `cache.py`, `tests/test_cache.py`.

**Consumes:** `get_store`, `read_package`, `verify`, `sha256`, `ThemeVersion`.

**Produces:** `LocalThemeCache(root: Path, store: ThemeStore)` with:
- `ensure(name, version) -> Path`. It locks, re-checks, fetches, verifies the signature against the tier from `Theme.tier`, checks the SHA-256 against `ThemeVersion.sha256`, unpacks into a temp folder, writes `.ok`, and renames into place.
- `path(name, version) -> Path | None`
- `get_cache() -> LocalThemeCache`, a process-wide singleton built from settings.

**Tests first:**
- [ ] A first `ensure` fetches and unpacks. A second makes no store call (use a mock store that counts calls).
- [ ] A tampered package raises `SignatureInvalid`, leaves no final directory, and logs an audit line `result=error`.
- [ ] A SHA-256 mismatch with the recorded row raises `ThemeUnavailable`.
- [ ] A store failure raises `ThemeUnavailable`.
- [ ] Concurrent `ensure` calls from two threads unpack only once.
- [ ] A leftover `.tmp-*` from a crashed run is ignored and cleaned up.
- [ ] Commit.

### Task 6: Asset targets and `{% theme_static %}`

**Files:** Create `assets/__init__.py`, `assets/filesystem.py`, `assets/s3.py`, `templatetags/theme_tags.py`, `tests/test_assets.py`.

**Produces:**
- `AssetTarget.publish(name, version, root: Path) -> None`, which does nothing if the version is already published.
- `get_asset_target()`, which handles `cache` (no-op), `file://` and `s3://`.
- `theme_asset_url(name, version, path) -> str`. It rejects `..`, and URL-quotes the path.
- `{% theme_static "path" %}` reads the active theme from `context['request']`.

**Tests first:**
- [ ] The file target copies `static/**` to `<root>/<name>/<version>/`, and a second publish is a no-op.
- [ ] The S3 target uploads with `Cache-Control: public, max-age=31536000, immutable` and the right `Content-Type` (LocalStack, skip if unreachable).
- [ ] `theme_asset_url('eggs','1.0.0','css/a b.css')` gives `/theme-assets/eggs/1.0.0/css/a%20b.css`, and `..` is rejected.
- [ ] Commit.

### Task 7: Services (install, approve, revoke, allow, pin, rollback, preview) and audit

**Files:** Create `services.py`, `tests/test_services.py`.

**Consumes:** Tasks 2–6.

**Produces:**
- `install(name, version, *, user)`, superuser only. Fetches, verifies, checks the platform version, creates the `Theme` if missing and a `ThemeVersion` with status `installed`, publishes the assets, and warms the cache.
- `approve(theme_version, *, user)` and `revoke(theme_version, *, user)`, superuser only. `revoke` raises `PinConflict(count)` if any tenant is pinned to that version.
- `allow(tenant, theme, *, user)` and `disallow(tenant, theme, *, user)`, superuser only. `disallow` raises `PinConflict` if the tenant is pinned to that theme.
- `pin(theme_version, *, user, lock_version)`. For **the current tenant only**, staff only. The version must be approved and allowed. Raises `PinConflict` on a stale `lock_version`. Stores the previous version, deletes `themes:pin:<schema>` from the cache, and warms the cache.
- `rollback(*, user, lock_version)`, current tenant, staff only.
- `start_preview(request, theme_version)` and `end_preview(request)`.
- `audit(action, *, theme, version, user, result)`.

**Tests first:**
- [ ] Every function denies anonymous users, inactive users and non-staff users, and the platform functions also deny staff who aren't superusers. Each denial writes an audit line `result=denied`.
- [ ] Pinning an unapproved, revoked or not-allowed version raises `NotAllowed`.
- [ ] A stale `lock_version` raises `PinConflict`.
- [ ] Rollback swaps the current and previous versions.
- [ ] Revoking a pinned version raises `PinConflict` with a count, and the message contains no tenant names.
- [ ] A pin in tenant A doesn't change tenant B's pin or cache key.
- [ ] Audit lines contain no file contents and no email addresses (assert on the log records).
- [ ] Commit.

### Task 8: Resolver and `ThemeTemplateLoader` (the switch-over)

**Files:** Create `resolver.py`, `loader.py`, `tests/test_resolver.py`, `tests/test_loader.py`. Modify `e_store_primzel/settings/templates.py`: replace `multitenancy.template_loaders.PrimzelTemplateLoader` with `apps.themes.loader.ThemeTemplateLoader` and remove `MULTITENANT_TEMPLATE_DIRS`.

**Produces:**
- `active_theme(request=None) -> tuple[str, str] | None`: preview, then pin (cached), then the legacy `template_dir_name` fallback (the newest approved version), then `None`. If there's no request, it uses `connection.tenant`.
- `ThemeTemplateLoader(Loader)`, whose `get_template_sources` yields at most one `Origin` under the cache path, built with `safe_join`. If `ensure()` raises `ThemeUnavailable`, the error is logged and passed up (the request fails cleanly rather than showing the wrong theme).

**Tests first:**
- [ ] A template in the theme wins over the platform template. A template missing from the theme falls through to `templates/`, then to the app's own templates.
- [ ] Tenant A pinned to `acme-test-theme@1.0.0` and tenant B pinned to `@1.1.0` each render their own version within one process, with no restart.
- [ ] Changing the pin takes effect on the next render, because the cache key is deleted.
- [ ] Preview applies only to staff of the same tenant: anonymous users and other tenants' sessions are ignored.
- [ ] The legacy fallback resolves `template_dir_name='acme-test-theme'` to the newest approved version.
- [ ] A template name containing `../` is rejected (no Origin is yielded).
- [ ] A test that fails if `TEMPLATES[0]['OPTIONS']['loaders']` contains `django.template.loaders.cached.Loader` wrapping the theme loader.
- [ ] Commit.

### Task 9: Move existing themes into packages, and the test harness

**Files:**
- `git mv templates/eggs themes/eggs` and `git mv templates/localhost_db themes/localhost_db`.
- Create `themes/eggs/theme.json` and `themes/localhost_db/theme.json` (version `1.0.0`, tier `platform`).
- Create `apps/themes/testing.py`.
- Modify the theme templates' own `{% static %}` calls to use `{% theme_static %}`. There are about 21 in eggs: change only those that point at the theme's own `static/`.
- Modify `multitenant.py`: remove the `templates/%s/static` finder entry.
- Modify `apps/dashboard/configurable_menu/tests/utils.py` (`TenantTestCase`) so it mixes in `ThemeTestMixin`.

**Produces:** `ThemeTestMixin`, which per test run:
- creates a test key pair and trusts it, using `override_settings`;
- builds and publishes each `themes/*` into a temporary `file://` store;
- installs and approves them;
- pins the test tenant according to its `template_dir_name`.

**Tests first:**
- [ ] `manage.py theme build themes/eggs` passes validation, which proves the real theme is a valid package. Remove or exclude any file the allow-list rejects (for example the one `.less` file, if it isn't needed).
- [ ] **The whole existing test suite passes** (`apps.catalogue`, `apps.dashboard.*`, `apps.checkout`, …), with eggs loaded from the package.
- [ ] Commit, as a pure move commit first and then a separate change commit, so `git log --follow` stays readable.

### Task 10: The `theme` management command and the dev loop

**Files:** Create `management/commands/theme.py`, `tests/test_command.py`. Modify `docker-compose.yml` (mount `./themes`; dev `THEME_*` settings), the `Makefile` (`dev.theme name=eggs schema=<schema>`), `.gitignore` (`.theme-store/`, `.theme-cache/`).

**Produces:** the subcommands
- `keygen --key-id ID --tier T [--out PATH]`
- `build SRC [--out FILE]`
- `publish SRC --key PATH --key-id ID`
- `install NAME VERSION`
- `approve NAME VERSION`
- `warm`
- `migrate-legacy`
- `dev NAME [--schema S]`

`dev` creates `~/.config/primzel/theme-dev-key` on first run, then every 0.5 s polls the modification times in `themes/NAME`. On a change it builds `X.Y.Z-dev.<n>`, signs, publishes, installs, approves and (with `--schema`) pins. Ctrl-C exits cleanly. Dev settings trust the dev public key read from that file.

**Tests first:**
- [ ] `build` then `publish` then `install` then `approve` works end to end on `acme-test-theme`.
- [ ] `migrate-legacy` is idempotent, creates allowances and pins, and prints counts only.
- [ ] `warm` calls `ensure` for each pinned version.
- [ ] `dev` runs one iteration (a test hook limits it to one loop) and publishes `-dev.1`, and a second change gives `-dev.2`.
- [ ] Commit.

### Task 11: Tenant dashboard chooser, preview, and platform admin

**Files:** Create `views.py`, `urls.py`, `forms.py`, `admin.py`, `templates/themes/dashboard/theme_chooser.html`, `templates/themes/preview_banner.html`, `tests/test_views.py`, `tests/test_admin.py`. Modify the dashboard navigation (Settings → Theme) and the storefront base layout to include the preview banner.

**Produces:**
- Tenant views (staff only): list the allowed themes and approved versions, preview, exit preview, apply (with `lock_version`), rollback. JSON actions follow the `apps.dashboard.ajax` pattern (409 on conflict).
- Platform admin (superuser, public schema): `Theme` and `ThemeVersion` admin with install, approve and revoke actions, and an inline for allowances per tenant.
- `dev_asset(request, name, version, path)` serves files from the cache. It's mounted only when `THEME_SERVE_ASSETS` is set, and returns 404 otherwise.

**Tests first:**
- [ ] Anonymous users get a redirect or 403. Non-staff get 403. Staff see only their own tenant's allowances.
- [ ] Applying a version that isn't allowed gives 403. A stale `lock_version` gives 409.
- [ ] The preview banner appears only for the previewing staff user.
- [ ] Admin actions are superuser-only.
- [ ] Every value shown is autoescaped, with no `|safe`.
- [ ] `dev_asset` refuses `..` and returns 404 when `THEME_SERVE_ASSETS=False`.
- [ ] Commit.

### Task 12: Deployment wiring and docs

**Files:**
- Modify `nginx/conf.d/default.conf`: add one `location /theme-assets/ { alias /var/www/theme-assets/; add_header Cache-Control "public, max-age=31536000, immutable"; }`.
- Modify the Dockerfile and entrypoint: run `manage.py theme warm` before the app server starts.
- Modify `.dockerignore` (`themes/`, `.theme-store/`, `.theme-cache/`).
- Add a CI job: build, sign (platform key from the CI secret store) and publish the themes whose `theme.json` version changed.
- Create `docs/themes.md`, covering authoring, the dev loop, the settings matrix (VPS, EFS, S3/MinIO, LocalStack, air-gapped) and the CDN data-residency gate.

**Tests first:**
- [ ] `docker build` produces an image with no `themes/` folder.
- [ ] On `make dev.setup`, a fresh container warms and serves eggs.
- [ ] A smoke test: the storefront home page renders and a `/theme-assets/eggs/1.0.0/...` asset returns 200 through nginx in docker-compose.
- [ ] Commit.

---

## Rollout checklist (release 1)
- [ ] Publish `eggs@1.0.0` and `localhost_db@1.0.0` to each environment's store before deploying.
- [ ] Deploy, then `theme install` and `approve` both, then `theme migrate-legacy`.
- [ ] Add the nginx `/theme-assets/` location.
- [ ] Check the storefronts. Rollback is redeploying the previous image (themes are still in it, and `template_dir_name` is untouched).
- [ ] Security review signed off: template loading, signing and keys, audit.

## Release 2 (separate issue, needs its own approval)
Remove the legacy fallback, `Tenant.template_dir_name` (dropping the column), the root `template_loader.py`,
`multitenancy/template_loaders.py` and the per-tenant nginx `/static/` blocks.
