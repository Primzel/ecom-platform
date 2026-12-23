# External, versioned storefront themes: design

**Status:** groomed, awaiting review · **Date:** 2026-12-24

## Problem

A storefront theme today is a folder inside the app image: `templates/<name>/templates` and `templates/<name>/static`.
`Tenant.template_dir_name` picks one per tenant. As a result:

- Adding or changing a theme needs a new image build and deploy.
- `PrimzelTemplateLoader` caches each schema's template folders for the life of the process, so a theme switch needs a restart.
- Static files reach production through `collectstatic`, plus one nginx `server` block per tenant
  (`nginx/conf.d/default.conf`).
- There is no versioning, no rollback, no integrity check and no audit trail for theme changes.

We plan a theme marketplace, partner themes, merchant uploads and a theme editor later on. This project builds the
groundwork all of those need, without tying the platform to any one cloud provider.

## Goals

1. Load themes from **outside the image**, through a storage-neutral store: a local folder (VPS, a mounted volume,
   AWS EFS, an air-gapped install) or any S3-compatible service (AWS S3, MinIO, LocalStack, R2, GCS in S3 mode).
2. Themes are **versioned, signed, immutable packages**. Each tenant is **pinned to an exact version**, with one-click
   rollback.
3. **No restart and no rebuild** to install a theme, switch a tenant's theme or roll it back.
4. Production serves theme assets from **an HTTP server (nginx) or a CDN**. Dev and test serve them through Django.
5. A **one-command dev loop** (`manage.py theme dev <name>`): save a file, reload the page.
6. Existing themes (`eggs`, `localhost_db`) move to `themes/` in this repo (history kept) and become packages.

## Non-goals (later sub-projects)

- Trust tiers C and D: merchant uploads and the public marketplace. The package format reserves room for them.
- A theme editor in the dashboard.
- Parent or child themes. `theme.json` reserves a `parent` field, which must be `null` for now.
- Release channels or automatic updates.
- A sandboxed template engine.
- A Redis pub/sub broadcast to warm the cache (see "Delivery to instances").

## Decisions (from grooming)

| # | Decision |
|---|---|
| D1 | Trust tiers for now: **platform** (our team) and **partner** (vetted, reviewed). Both are Django templates with guardrails. |
| D2 | Delivery: **theme store plus a local cache on each instance**. Backends: `file://` and `s3://` (custom endpoint supported). |
| D3 | Pinning: **exact version per tenant**, keeping the previous pin for rollback. |
| D4 | Assets: published once per version to an **asset target** (a folder for nginx, or an S3 bucket for a CDN). Dev and test serve them through Django. |
| D5 | Who decides: **platform admins** install, approve and allow themes per tenant. **Tenant admins** choose from their allowed list, with a preview. Everything is audit-logged. |
| D6 | Template lookup order stays fixed: **theme, then platform templates (`templates/`), then app templates**. |
| D7 | Existing themes **move** to `themes/<name>/` with `git mv` (history kept), are packaged by CI and left out of the image. |
| D8 | Themes live in **this repo**, under `themes/`. |
| D9 | Fetching: **download on first request**, plus warm-up when an instance starts and when a version is installed or pinned. |
| D10 | **Signature checks are always on, in every environment.** Dev uses a per-machine dev key created automatically and trusted only in dev settings. |
| D11 | SVGs are allowed, but any SVG containing `<script`, `on*=` event attributes or `javascript:` URLs is rejected. |

## Architecture

```
themes/<name>/                 theme source (theme.json, templates/, static/)
        │  manage.py theme build + sign (CI; the dev command locally)
        ▼
ThemeStore  (file:// | s3://)  <name>/<version>/package.zip + package.zip.sig   (immutable)
        │  install (platform admin) → ThemeVersion row; assets published to AssetTarget
        ▼
LocalThemeCache (per instance) <THEME_CACHE_DIR>/<name>/<version>/{templates,static}
        │  checks signature + SHA-256, unpacks safely, renames into place
        ▼
ThemeTemplateLoader → theme templates → platform templates → app templates
theme_static tag    → <THEME_ASSET_URL><name>/<version>/<path>
```

### Django app `apps/themes` (in SHARED_APPS; tables live in the public schema)

| Module | Responsibility |
|---|---|
| `models.py` | `Theme`, `ThemeVersion`, `TenantThemeAllowance`, `TenantThemePin` |
| `manifest.py` | Parse and validate `theme.json` |
| `validate.py` | File-type allow-list, size and count limits, path safety, `{% load %}` allow-list, SVG checks |
| `package.py` | Reproducible zip build, safe reading, SHA-256 |
| `signing.py` | Ed25519 sign and verify (the `cryptography` package), trusted-key registry, dev key creation |
| `store/` | `ThemeStore` interface, `FileSystemStore`, `S3Store`, `get_store()` built from `THEME_STORE` |
| `assets/` | `AssetTarget` interface, `FileSystemAssetTarget`, `S3AssetTarget`, `theme_asset_url()` |
| `cache.py` | `LocalThemeCache.ensure(name, version) -> Path`: locks, checks, unpacks, renames into place |
| `resolver.py` | `active_theme(request)`: the preview pin, then the tenant pin, then the legacy fallback. Resolved once per request by `ActiveThemeMiddleware`. |
| `loader.py` | `ThemeTemplateLoader`, which replaces `multitenancy.template_loaders.PrimzelTemplateLoader` |
| `services.py` | install, approve, revoke, allow and disallow, pin, rollback, preview. The only code that writes, and it writes the audit events. |
| `templatetags/theme_tags.py` | `{% theme_static %}` |
| `views.py`, `urls.py` | Tenant-dashboard theme chooser and preview. A dev-only asset view. |
| `admin.py` | Platform-admin screens: themes, versions, allowances |
| `management/commands/theme.py` | `keygen`, `build`, `publish`, `install`, `warm`, `dev`, `migrate-legacy` |

### Models (public schema)

- `Theme`: `name` (slug, unique), `display_name`, `tier` (`platform` | `partner`), `created_at`.
- `ThemeVersion`: `theme` (FK), `version` (semver string), `manifest` (JSON), `sha256`, `key_id`,
  `status` (`installed` → `approved` → `revoked`), `installed_by_id`, `installed_at`, `approved_at`.
  Unique on (`theme`, `version`). Rows are never deleted; revoking is a status change.
- `TenantThemeAllowance`: (`tenant`, `theme`), unique. Lists the themes a tenant admin may choose from.
- `TenantThemePin`: `tenant` (one-to-one), `version` (FK to ThemeVersion), `previous_version` (FK, nullable),
  `changed_by_id`, `changed_at`, `lock_version` (an integer for optimistic locking, as the store settings use).

Invariants, enforced in `services.py` and covered by tests:
- A pin may only point to an **approved** version of a theme the tenant is **allowed** to use.
- Revoking a version that a tenant is pinned to is refused. The admin must move those tenants first; the error lists
  how many tenants are affected, not who they are.
- Removing a tenant's allowance for a theme it is pinned to is refused.

### Package format

`theme.json`:
```json
{
  "schema": 1,
  "name": "eggs",
  "version": "1.0.0",
  "display_name": "Eggs",
  "author": "Platform Team",
  "tier": "platform",
  "platform": ">=0.1,<1",
  "parent": null,
  "template_tags": ["i18n", "static", "theme_tags", "image_tags", "menu_tags"],
  "preview": "static/preview.png"
}
```
- `name`: `^[a-z][a-z0-9_-]{1,49}$`. `version`: strict semver (`X.Y.Z`).
- `platform`: a PEP 440 version specifier, checked against the repo's `VERSION` file at install time.
- `tier` must equal the tier of the signing key.
- `template_tags` must cover every library the theme's templates load, and must be a subset of
  `THEME_ALLOWED_TAG_LIBRARIES`.

The zip `<name>-<version>.zip` contains only `theme.json`, `templates/**` and `static/**`.
- Allowed template files: `.html`, `.txt`.
- Allowed static files: `.css .js .map .png .jpg .jpeg .gif .svg .webp .ico .woff .woff2 .ttf .eot .less .scss`.
- Rejected: symlinks, absolute paths, `..` segments, duplicate entries, any other file type, more than
  `THEME_MAX_FILES` files (default 5000), more than `THEME_MAX_UNPACKED_BYTES` unpacked (default 100 MB), or a
  compression ratio above 100:1 for any single entry.
- Builds are reproducible: entries are sorted, timestamps fixed (1980-01-01), and permissions fixed at 0644.

The signature file `<zip>.sig` holds JSON `{"key_id": "...", "alg": "ed25519", "sig": "<base64 over the zip's SHA-256 digest>"}`.

### Store layout and interface

`<root>/<name>/<version>/package.zip` and `package.zip.sig`. Writes go to a temporary key first, and
**overwriting an existing version is refused**.

```python
class ThemeStore(Protocol):
    def put(self, name: str, version: str, package: bytes, signature: bytes) -> None: ...  # raises VersionExists
    def get(self, name: str, version: str) -> tuple[bytes, bytes]: ...                     # raises VersionNotFound
    def exists(self, name: str, version: str) -> bool: ...
    def versions(self, name: str) -> list[str]: ...
```

`THEME_STORE` examples: `file:///srv/themes`, `file:///mnt/efs/themes`,
`s3://themes-bucket/prefix`, `s3://themes-dev?endpoint=http://localstack:4566`.
S3 credentials come from boto3's normal credential chain (environment, instance role, IRSA). They never appear in the URL.

### Delivery to instances (cache)

`LocalThemeCache.ensure(name, version)`:
1. If `<cache>/<name>/<version>/.ok` exists, return the path immediately.
2. Otherwise take an exclusive `fcntl.flock` on `<cache>/<name>/<version>.lock`, which serialises workers on the same
   host, and check again.
3. Fetch from the store. Verify the signature with a key that is trusted **and** whose tier matches. Check the SHA-256
   against `ThemeVersion.sha256`. Validate the archive again.
4. Unpack into `<cache>/.tmp-<uuid>`, write `.ok`, and `os.rename` it to the final path (atomic on one filesystem).
5. Any failure raises `ThemeUnavailable`. Nothing partly unpacked is ever left at the final path.

Warm-up:
- **When an instance starts:** `manage.py theme warm` runs in the container entrypoint before the app server starts.
  It calls `ensure()` for every version that any tenant is pinned to.
- **On install, approve, pin or rollback:** the service calls `ensure()` on the instance handling that request.
  Other instances download the version on their first request for it (decision D9's fallback).
- A Redis pub/sub broadcast to warm every instance is **left out on purpose (YAGNI)**. Add it only if first-request
  delays show up in practice.

### Request path

1. `resolver.active_theme(request)` returns `(name, version)`:
   1. If the user is an authenticated, active staff user of this tenant and their session has a `theme_preview` entry
      for a version that is approved and allowed for this tenant, use that version.
   2. Otherwise use the tenant's `TenantThemePin`, read with one indexed query per request and **not cached**. The
      platform has no shared cache (`CACHES` is unset, so each process would have its own), and a per-process cache
      would let some workers serve an old theme after a change. Every worker and instance sees a change on its next
      request. `ActiveThemeMiddleware` resolves once per request and keeps the result in a context variable for the
      loader and `{% theme_static %}`; outside a request (Celery emails, commands) the pin is used, never a preview.
   3. Otherwise, during the transition only, use the **legacy fallback**: if `Tenant.template_dir_name` is set, the
      newest approved version of a theme with that name.
   4. Otherwise, no theme, and lookup goes straight to the platform templates.
2. `ThemeTemplateLoader.get_template_sources(name)` yields `<cache>/<theme>/<version>/templates/<name>` after
   `ensure()`, using Django's `safe_join`.
3. `{% theme_static "css/main.css" %}` gives `THEME_ASSET_URL + "<theme>/<version>/css/main.css"`.
   `{% static %}` stays available, for platform assets only.

**Template caching rule:** never wrap `ThemeTemplateLoader` in `django.template.loaders.cached.Loader`. That loader
keys on template name only, so it would serve one tenant's theme to another tenant. Templates are read from local
disk on each render, exactly as they are today. If template caching is needed later, it must be keyed by
`(theme, version, template_name)`.

### Assets

`AssetTarget.publish(name, version, files)` runs **once, at install**, writing to
`<target>/<name>/<version>/<path>`. Already-published versions are left alone.

| Environment | `THEME_ASSET_TARGET` | Served by | `THEME_ASSET_URL` |
|---|---|---|---|
| Production VPS or EC2 | `file:///var/www/theme-assets` (local disk or EFS) | nginx `location /theme-assets/` with `Cache-Control: public, max-age=31536000, immutable` | `/theme-assets/` |
| Production with a CDN | `s3://assets-bucket/theme-assets` | the CDN in front of the bucket | `https://<cdn-host>/theme-assets/` |
| Dev and test | `cache` (no publishing) | the Django view `themes.views.dev_asset`, mounted only when `THEME_SERVE_ASSETS=True` | `/theme-assets/` |

nginx gets **one** `location /theme-assets/` block for all tenants. The per-tenant `/static/` blocks stay until
release 2.

**Deployment gate:** turning on a CDN or bucket asset target for any government or defence tenant needs
data-residency sign-off first. The folder target needs none.

### Platform-admin and tenant-admin flows

- **Platform admin** (Django admin on the public schema, superusers only):
  - Install a version from the store: verify, create a `ThemeVersion` with status `installed`, publish its assets.
  - Approve it, revoke it, and edit the allowed themes per tenant. Each is a single admin action, and no form exposes
    raw paths.
- **Tenant admin** (Oscar dashboard, under Settings → Theme; staff only):
  - The page lists the allowed themes and their approved versions, with preview images.
  - **Preview** stores the chosen version in the staff user's session. Only staff see it, the page shows a banner,
    and "Exit preview" clears it.
  - **Apply** sets the pin, sending the `lock_version` the page last saw. If someone else changed it meanwhile, the
    response is a 409, as on the store settings page.
  - **Rollback** swaps the current and previous pins.
- Authorization is deny-by-default at **two** layers. Views use `StaffRequiredMixin` / `JsonApiView`, or superuser-only
  admin. Every service function checks permission again (`_require_staff` or `_require_superuser`) and checks that the
  target tenant is the current tenant. A tenant admin can never read or change another tenant's allowances or pin.

### Audit

`primzel.audit` logger, ids and names only, never file contents:
`themes_audit action=<install|approve|revoke|allow|disallow|pin|rollback|preview_start|preview_end> theme=<name> version=<v> tenant_schema=<schema> user_id=<id> result=<ok|denied|error>`.
Denied attempts are logged too. Retention and immutability follow the existing audit pipeline (logstash); this
project doesn't change them.

### Security notes and control families

- **Integrity (SI-7, CM-14 signed components):** packages are checked when installed **and** every time they're
  unpacked into a cache, against a trusted, tier-matched Ed25519 key and the recorded SHA-256. There is no switch to
  turn checking off.
- **Keys (SC-12, SC-13):** the `cryptography` package only, no homemade crypto. The platform private key lives in the
  CI secret store. Partner public keys are listed in `THEME_TRUSTED_KEYS` from the environment or secrets. The dev
  private key lives in `~/.config/primzel/theme-dev-key` outside the repo, and its public key is trusted only in dev
  settings.
- **Configuration control (CM-2, CM-3, CM-5):** immutable versions, exact pins, approval before use, and rollback.
- **Audit (AU-2, AU-3, AU-12):** see Audit.
- **Access (AC-3, AC-6):** the two authorization layers above, deny by default.
- **Supply chain (SR-3, SR-4):** tier-bound signing keys, and the manifest declares the tag libraries a theme uses.
- **Untrusted input:** archive entries, manifests and SVGs are validated. Paths are joined with `safe_join` and checked
  for zip-slip. Templates autoescape, and themes can't load tag libraries outside the allow-list.
- **Tenant isolation:** the pin is read for the current tenant only (no shared cache keys); assets contain no tenant data (they're per theme
  version, not per tenant); preview checks the tenant and staff membership; template caching follows the rule above.
- **New dependency:** `packaging` (PyPA, widely used, already pulled in by other packages). It gets an explicit pin
  for version-specifier checks. No other new dependencies: file watching uses polling, and locking uses `fcntl`.

**Recommend a security review** before merge. The change touches template loading, which affects authorization
paths, plus signing and key handling and audit logging.

### Errors

| Situation | Behaviour |
|---|---|
| Store unreachable on first request, version not cached | `ThemeUnavailable`, which renders the platform's plain `500.html`, and the request is logged. Cached versions keep working. |
| Signature or checksum mismatch | Install is refused. In the cache, `ThemeUnavailable` plus an audit event `result=error`. |
| Template missing from the theme | Lookup continues to platform templates (fixed order D6). |
| Incompatible `platform` range | Install is refused with a clear message. |
| Republishing an existing version | `VersionExists`. Bump the version. |
| Two admins change a pin at once | 409 conflict; reload to see the other change. |

### Dev loop and tests

- `make dev.up` mounts `./themes` and a store folder. Dev settings: `THEME_STORE=file:///src/backend/.theme-store`,
  `THEME_SERVE_ASSETS=True`, and the dev key trusted.
- `manage.py theme dev eggs`:
  - The first run creates the dev key.
  - On each change it builds the theme with version `<manifest version>-dev.<n>`, signs it with the dev key and
    publishes it, then installs, approves and pins it for the tenant given with `--schema`.
  - Polling every 0.5 s picks up file changes.
  - Without `--schema` it only publishes.
- Tests use a temporary `file://` store and a test key pair generated per run. `ThemeTestMixin` (in
  `apps/themes/testing.py`) publishes the themes in `themes/` and pins the test tenant. Fixture themes use names like
  `acme-test-theme`.
- An integration test runs `S3Store` and `S3AssetTarget` against LocalStack in docker-compose. It's skipped when
  LocalStack isn't reachable.

## Migration and rollout (reversible)

**Release 1:**
1. `git mv templates/eggs themes/eggs` and `git mv templates/localhost_db themes/localhost_db`; add `theme.json`
   (version `1.0.0`) to each; switch theme-owned `{% static %}` calls to `{% theme_static %}`.
2. Remove the `MULTITENANT_TEMPLATE_DIRS` and `MULTITENANT_STATICFILES_DIRS` entries that point at `templates/%s`, and
   replace `PrimzelTemplateLoader` with `ThemeTemplateLoader`. Add `themes/` to `.dockerignore`.
3. CI builds, signs and publishes `eggs@1.0.0` and `localhost_db@1.0.0` to each environment's store **before** the
   app deploy.
4. Deploy. Run `manage.py theme install` and `approve` for both. Tenants keep rendering through the legacy fallback
   (`template_dir_name`).
5. Run `manage.py theme migrate-legacy`. For every tenant with `template_dir_name`, it creates the allowance and an
   exact pin. It's idempotent, and it reports counts only.
6. Add the nginx `location /theme-assets/` block.

**Rollback of release 1:** redeploy the previous image. That image still contains the themes, and `template_dir_name`
is unchanged, so it works straight away. The new tables are left unused.

**Release 2** (after cutover is confirmed): remove the legacy fallback, `Tenant.template_dir_name`, the root-level
`template_loader.py` (unused), `multitenancy.template_loaders`, and the per-tenant nginx `/static/` blocks. This is a
separate change that needs its own approval, because it includes dropping a column.

## Success criteria

- A new version of a theme can be published, installed, approved and pinned for one tenant, and goes live with no
  deploy and no restart. Rolling it back restores the previous version straight away.
- Switching tenant A's theme never changes what tenant B sees (there's a test for this).
- The same code works with `file://` (VPS, EFS, dev) and `s3://` (LocalStack in CI).
- A package that is tampered with, unsigned, or signed with the wrong tier's key is refused at install and in the
  cache.
- `manage.py theme dev eggs` shows a saved template change on the next page reload.
- Every existing storefront test passes, with eggs loaded as a package.
