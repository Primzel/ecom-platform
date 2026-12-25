# Storefront themes

Storefront themes are **signed, versioned packages**, loaded from a **theme store** outside the app image. Each store
is **pinned to an exact version**. You can install a theme, switch a store to it and roll it back without a rebuild or
a restart.

Design: `docs/superpowers/specs/2026-12-24-external-themes-design.md`.

## How it fits together

```
themes/<name>/            source: theme.json, templates/, static/
   │  manage.py theme publish   (CI with the platform key; the dev loop with your dev key)
   ▼
THEME_STORE               <name>/<version>/package.zip + .sig    (immutable)
   │  install (verify) → approve → allow for a store → the store picks it (or a platform admin pins it)
   ▼
THEME_CACHE_DIR           one verified, unpacked copy per version on each instance
   ▼
templates                 theme → platform templates/ → app templates
{% theme_static %}        THEME_ASSET_URL + <name>/<version>/<path>
```

## Writing a theme

`themes/<name>/theme.json`:

```json
{
  "schema": 1,
  "name": "eggs",
  "version": "1.1.0",
  "display_name": "Eggs",
  "author": "Platform Team",
  "tier": "platform",
  "platform": ">=0.1,<1",
  "parent": null,
  "template_tags": ["i18n", "static", "theme_tags", "menu_tags"],
  "preview": null
}
```

- Use `{% load theme_tags %}` and `{% theme_static "path/under/static" %}` for the theme's own files. `{% static %}`
  is for platform and Oscar files only.
- `template_tags` must list every library the templates load. Only libraries in `THEME_ALLOWED_TAG_LIBRARIES` are
  accepted, and `{% debug %}` is never allowed.
- Only these files are accepted: `templates/` (`.html`, `.txt`) and `static/` (css, js, images, fonts, `.less`,
  `.scss`). Python files, symlinks and SVGs containing script are rejected.
- Bump `version` for every release. A published version can never be overwritten.

Check a theme locally: `python3 manage.py theme build themes/<name>`. CI runs the same check
(`.github/workflows/themes-validate.yml`).

## Dev loop

```bash
make dev.themes                         # first time: publish, install and pin every theme in themes/
make dev.theme name=eggs schema=<schema> # then: edit themes/eggs, save, reload the page
```

The first run creates a per-machine dev signing key at `~/.config/primzel/theme-dev-key` (permissions 0600, outside the
repo). It is trusted only while `THEME_TRUST_DEV_KEY` is on, which needs `DEBUG`. Each save publishes
`<version>-dev.<n>`. Signature checks stay on in every environment.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `THEME_STORE` | `file://<repo>/.theme-store` | `file:///path` or `s3://bucket/prefix[?endpoint=http://host:port]` |
| `THEME_CACHE_DIR` | `<repo>/.theme-cache` | Local disk on each instance (EBS, `emptyDir`, a VPS disk) |
| `THEME_ASSET_TARGET` | `cache` | `cache` (dev), `file:///var/www/theme-assets` (nginx) or `s3://bucket/prefix` (CDN) |
| `THEME_ASSET_URL` | `/theme-assets/` | Public URL of the asset target |
| `THEME_SERVE_ASSETS` | `DEBUG` | Django serves `/theme-assets/` from the cache (dev and test only) |
| `THEME_TRUSTED_KEYS` | `{}` | JSON: `{"<key_id>": {"public_key": "<base64>", "tier": "platform"\|"partner"}}` |
| `THEME_TRUST_DEV_KEY` | `DEBUG` | Trust this machine's dev key (dev only) |

S3 credentials come from boto3's normal credential chain (environment, instance role, IRSA). They never go in the URL.

### Deployment examples

| Deployment | `THEME_STORE` | `THEME_ASSET_TARGET` / `THEME_ASSET_URL` |
|---|---|---|
| Single VPS | `file:///srv/themes` | `file:///var/www/theme-assets` / `/theme-assets/` (nginx) |
| EC2 fleet | `file:///mnt/efs/themes` or `s3://…` | `file:///mnt/efs/theme-assets` / `/theme-assets/` |
| Kubernetes | `s3://…` (MinIO, AWS, GCS…) | `s3://…` / `https://<cdn-host>/theme-assets/` |
| Air-gapped install | `file://` on a mounted volume | `file://` / `/theme-assets/` |
| Local and LocalStack | `s3://themes-dev?endpoint=http://com.localstack.s3:4566` | `cache` |

**Before you turn on a CDN or bucket asset target for any government or defence store,** get data-residency
sign-off. The folder target needs none.

Run `python3 manage.py theme warm` before the app server starts (docker-compose does this). It fills the cache with
every pinned version, so first requests don't wait for a download.

## Operations

```bash
python3 manage.py theme keygen --key-id platform-2027 --tier platform --out /secure/platform.pem
python3 manage.py theme publish themes/eggs --key /secure/platform.pem --key-id platform-2027
python3 manage.py theme install eggs 1.1.0
python3 manage.py theme approve eggs 1.1.0
python3 manage.py theme migrate-legacy     # one-off at cutover: pin stores still on Tenant.template_dir_name
```

- **Platform admins** (Django admin on the platform host): install from the store, approve or revoke versions, and
  choose which themes each store may use. A version can't be revoked while any store is pinned to it.
- **Store staff** (Dashboard → Settings → Storefront theme): preview (only they see it), make a version live, or go
  back to the previous version.
- Every change is written to the `primzel.audit` log (`themes_audit action=…`), with names, versions, schema and user
  id only. Commands log `user_id=None`.

## Rollout (release 1)

1. Publish `eggs@1.0.0` and `localhost_db@1.0.0` to each environment's store, signed with the platform key, before
   deploying.
2. Deploy. Run `theme install` and `theme approve` for both. Stores keep rendering through the legacy
   `template_dir_name` fallback.
3. Run `theme migrate-legacy`, which gives every such store an exact pin.
4. Add the nginx `location /theme-assets/` (see `nginx/conf.d/default.conf`) or set up the CDN.

To roll back, redeploy the previous image: it still contains the themes, and `template_dir_name` is unchanged.

## Store themes

Stores on a tier with the `themes.custom_themes` feature can upload their own themes. Every upload is linted, scanned
for malware, signed by the platform with the store-tier key, previewed by the store and approved by a platform
reviewer before it can go live. Design: `docs/superpowers/specs/2026-12-24-store-uploaded-themes-design.md`.

### Permissions

Store side (Dashboard → Settings → Storefront theme → **My themes**). Each action is checked in the view and again in
`apps.themes.store_services`:

| Permission | Allows |
|---|---|
| `store_themes.upload_store_theme` | Upload a version, preview it (with its JS, for the uploader only), submit it for review |
| `store_themes.publish_store_theme` | Make an approved version live, roll back to the previous pin |

Either permission can read the store's own themes and upload jobs. The tier must also have `themes.custom_themes`;
the limits `custom_themes_max`, `custom_theme_versions_kept`, `custom_theme_max_bytes` and
`custom_theme_uploads_per_hour` apply. All of them default to off or 0.

Platform side (Django admin, public schema, platform admin host only): active superusers or staff with
`themes.review_store_theme` see the review queue and can approve, reject (a note is required) or revoke. A store's own
superuser can never act on the platform registry.

### Tier keys

| Tier | Signed by | May sign |
|---|---|---|
| `platform` | Platform key, in CI | Platform themes |
| `partner` | A partner's key | That partner's themes |
| `store` | The platform's **store key**, server-side in the `themes_uploads` worker | Store uploads only |

The store key is the only key trusted with tier `store`, and it can't sign platform or partner packages. Signature
checks are always on. Create it once per environment:

```bash
python3 manage.py theme keygen --key-id acme-test-key-store-2027 --tier store --out /secure/store.pem
```

Put the private PEM in the secrets store (`primzel/<env>/theme-store-signing-key`), never in git or a parameter file,
and delete the local copy. Add the printed JSON line to `THEME_TRUSTED_KEYS` (`primzel/<env>/theme-trusted-keys`) next
to the platform key, and set `THEME_STORE_SIGNING_KEY_ID` to the key id. Key ids may use letters, digits, `.`, `_` and
`-` (at most 64 characters).

**Locally**, `make dev.store_key` makes a dev-only store key in `.theme-keys/` (git- and docker-ignored; folder 0700,
file 0600; the private key is never printed) and shows the `THEME_STORE_SIGNING_KEY_ID`,
`THEME_STORE_SIGNING_KEY_FILE` and `THEME_TRUSTED_KEYS` lines to put in `.local.env`. Recreate web and the themes
worker afterwards. Never use a dev key anywhere else.

### Upload rules

Packages are zip files with a `theme.json` declaring `"tier": "store"`. The platform overwrites `name` (it becomes
`s<store id>-<slug>`) and `tier`. The usual package rules apply (paths, file types, sizes, zip bombs, SVG script,
`THEME_MAX_FILES`, `THEME_MAX_UNPACKED_BYTES`), plus a version that is newer than the theme's last one. The upload size
is the smaller of the plan's `custom_theme_max_bytes` and `THEME_CLAMD_STREAM_MAX_BYTES`.

**Template names.** A store theme may ship only templates matching `THEME_STORE_TEMPLATE_ALLOW` (storefront layouts,
`oscar/catalogue|basket|checkout|customer|offer|search|promotions|wishlists/**`, the four password-reset pages,
`flatpages/**`, and the theme's own `theme/**`, `partials/**`, `layout/**`). `THEME_STORE_REFUSED_TEMPLATES` always
wins: `admin/**`, `dashboard/**`, `oscar/dashboard/**`, `registration/**` and the error pages (400, 403, 403_csrf,
404, 500, Oscar's error.html). The loader enforces the same lists at render time: a store-tier lookup of any other
name falls through to the platform template. Dashboard and admin paths (the same `zones.is_dashboard_path` test the CSP
uses) never get a store-tier theme at all: no pin, preview or sandbox applies there.

**No SVG.** Store packages may not contain `.svg` files (rule `svg`, also refused when publishing assets). Platform and
partner themes still pass `validate_svg`, which is a filter for known script vectors, not a sanitiser.

Store templates are linted with `apps/themes/store_validate.py`. Errors show the file, line and rule:

| Rule | Refuses |
|---|---|
| `manifest-tier` | A `theme.json` without `"tier": "store"` |
| `package-too-large` | Templates totalling more than `THEME_STORE_MAX_TEMPLATE_TOTAL_BYTES` (5 MiB) |
| `file-too-large` | A template over `THEME_STORE_MAX_TEMPLATE_BYTES` (512 KiB) |
| `line-too-long` | Lines over 8192 characters |
| `encoding` | Templates that are not UTF-8 |
| `syntax` | Templates that don't compile with the store tag libraries |
| `variable` | Variable lookups the render guard would refuse (`_private`, `objects`, `tenant`, `session`, `META`, `password`, …) |
| `tag-library` | `{% load %}` of a library outside `THEME_STORE_ALLOWED_TAG_LIBRARIES` |
| `forbidden-tag` | `{% debug %}`, `{% ssi %}`, `{% templatetag %}`, `{% querystring %}` |
| `forbidden-filter` | `pprint`, `stringformat`, and `dictsort`/`dictsortreversed` by a dotted key |
| `include-target` | `{% include %}` / `{% extends %}` of anything except the theme's own templates and `THEME_STORE_PUBLIC_TEMPLATES` (never `admin/`, `dashboard/`, `oscar/dashboard/`) |
| `platform-template` | A template matching `THEME_STORE_PLATFORM_TEMPLATES` (payment pages) |
| `template-path` | A template outside `THEME_STORE_TEMPLATE_ALLOW`, or matching `THEME_STORE_REFUSED_TEMPLATES` |
| `svg` | Any `static/**.svg` file |
| `script-block` | Overriding a block in `THEME_STORE_SCRIPT_BLOCKS` (rendered inside a platform `<script>`) |
| `inline-script` | `<script>` with a body, `on*=` handlers, `javascript:`/`vbscript:` URLs, `srcdoc`, the CSP nonce tag |
| `external-source` | `<script src>` outside the theme's and the platform's static files |
| `js-pattern` | `eval(`, `new Function(`, `Function(`, `document.cookie`, `importScripts(` in static `.js` files |
| `unsafe-output` | `\|safe` in attributes or `<title>`, `\|safeseq`, `{% autoescape off %}` |
| `dynamic-markup` | Tag or attribute names built from template output, `{% filter %}`, template output in `<script>`, URL attributes not starting with `{% url %}`, `{% static %}` or a trusted URL |
| `literal-markup` | String literals containing `<`, `>` or script schemes (`javascript:`, `vbscript:`, `srcdoc=`) |
| `forbidden-markup` | HTML comments, `<!DOCTYPE>` anywhere but the start, CDATA, processing instructions, `<noscript>`, `<textarea>`, `<style>`, `<iframe>`, `<object>`, `<embed>`, `<template>`, … |
| `forbidden-element` | `<base>`, `<meta http-equiv>` |
| `form-action` | Form `action=` that is not relative (`/`, `?`, `#`, `{% url %}` or empty) |
| `unclosed-tag` | A `{%`, `{{` or `{#` not closed on the same line |

The pipeline adds `version-not-newer`, `name-taken`, `malware` (ClamAV found something, or a scan limit was hit),
`quarantine-tenant`, `too-many-errors` and `internal-error`.

### Review flow

1. **Upload.** The request checks size, zip magic and rate, streams the file to `THEME_QUARANTINE`
   (`<tenant id>/<uuid>.zip`, never served), creates a job and returns `202`.
2. **Process** (`themes.process_store_upload`, queue `themes_uploads`): validate, lint, scan the zip and every entry
   with clamd, sign with the store key, publish to `THEME_STORE`, record the review report. An unreachable scanner is
   retried with backoff for up to an hour, then the job fails. It is never treated as clean. The quarantine file is
   deleted on success; failed uploads are removed by the daily cleanup after 24 hours.
3. **Preview.** The version is *Ready to preview*. Only the uploader and holders of the publish permission may
   preview it (re-checked on every request); the uploader with its JS, publishers without. Its static files are
   **not published** yet: preview and sandbox pages load them from `/theme-preview-assets/<version id>/…`, an
   authenticated view that serves them only to that uploader's preview or that version's reviewer sandbox, with
   `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, `X-Frame-Options: DENY` and, for anything
   but JS and CSS, `Content-Security-Policy: sandbox; default-src 'none'`.
4. **Submit** → *In review*. Reviewers see the store's schema name, version, lint summary, scan result and the diff
   against the last approved version, and preview it on the ACME-TEST sandbox store (`THEME_REVIEW_SANDBOX_SCHEMA`)
   through a 15-minute signed link. No real store data reaches a reviewer.
5. **Approve** (the version becomes allowed for that store only; its static files are published to
   `THEME_ASSET_TARGET` after the approval commits, audited `publish_assets`) or **Reject** with a note. Reject and
   revoke remove published files (`unpublish_assets`).
6. **Make live** (`publish_store_theme`). **Roll back** moves the pin back. Versions are archived, never deleted.

Every step writes a `themes_audit` line to `primzel.audit`, with names, versions, schema and user id, and never file
contents or upload filenames.

### CSP on store-tier pages

- The policy is **always enforcing** on a store-tier page, whatever `INTEGRATIONS_CSP_MODE` says.
- **No `'self'` in `script-src` or `style-src`.** Both name the static prefix and the prefix of the one version being
  served (`<THEME_ASSET_URL><name>/<version>/` when approved, `/theme-preview-assets/<id>/` for an unreviewed preview),
  so another version's or another store's files under the same origin can't be loaded. `script-src` keeps the nonce
  and approved integrations, with no `unsafe-eval`.
- **The static prefix** is the real base URL of the store's static storage (`static_source` in
  `apps/dashboard/integrations/csp.py`): with the S3 storages, `<bucket URL>/<store>/static/`; with local storages,
  `STATIC_URL` on the site. It is never the store's media prefix `<store>/`, where staff-uploaded (unreviewed) files
  live. The source is dropped (fail closed: the page loses the platform CSS and JS rather than the header gaining a
  directive or another store's folder), with a warning logged once per store per process and without tenant data,
  when:
  - the base is not a plain `http(s)://host[:port]/path/`. With `AWS_S3_CUSTOM_DOMAIN` set, django-storages leaves
    `'`, `*`, `!`, `(` and `)` unencoded, so a store name with `'` or `*` hits this. A signed URL (query string)
    does too: keep `AWS_QUERYSTRING_AUTH` unset, because `settings/aws.py` reads any non-empty value, even `False`,
    as true;
  - the S3 path is not exactly `[/<bucket>]/<store>/static/`;
  - the store name is not one path segment (contains `/` or `\`, or is `.`, `..` or empty). The S3 storages refuse
    to build a key prefix from such a name at all (`backends.storage_backends.store_segment`), so its media and
    static operations fail too. Otherwise a store named `<other store>/static` on a shared bucket would put its media
    under the other store's script-allowed static prefix. Before deploying, check that no store name contains `/` or
    `\`; rename any that does (its existing media keys stay where they are).
- **`THEME_ASSET_URL` must not lie under the static prefix.** The system check `integrations.E002` compares it with
  `STATIC_URL`; each store-tier response compares it with the real prefix and fails (500) if they overlap, since the
  check has no tenant. Do not point `THEME_ASSET_URL` at a store bucket.
- **Store JS runs only on `GENERAL` pages.** Login, register, password reset, checkout and payment pages get no theme
  prefix in `script-src`. Payment pages also drop it from `style-src` and `font-src`.
- **Every directive is named:** `default-src 'self'`, `img-src` (`'self'`, `data:`, the static and media origins, the
  store's own S3 bucket host and `THEME_STORE_CSP_IMG_SOURCES`), `connect-src` (`'self'` plus approved integrations),
  `font-src`, `frame-src`, `object-src 'none'`, `base-uri 'self'`, `form-action 'self'` (plus the Easypaisa endpoint on
  payment pages) and `frame-ancestors 'self'`.
- **Staff** (any session that can reach the dashboard): no theme prefix in `script-src`, so store theme JS never runs
  as staff. The one exception is the uploader previewing their own version on `GENERAL` pages. To see the live store as
  shoppers do, use a private window.
- **Payment pages** (`PAYMENT` zone): store theme scripts are never allowed, for anyone, and the templates in
  `THEME_STORE_PLATFORM_TEMPLATES` always come from the platform, whatever the store theme ships (PCI DSS 6.4.3;
  `apps/themes/tests/test_store_pci_e2e.py` renders them through the real views). A store layout in the page's chain
  may still *name* its files; the header is what stops them loading.
- **Dashboard and admin HTML** gets `X-Frame-Options: DENY`, `frame-ancestors 'none'` and
  `Cross-Origin-Opener-Policy: same-origin` (the banner and menu previews, framed by the dashboard itself, keep
  `SAMEORIGIN` / `frame-ancestors 'self'`).
- **What the policy does not stop.** Store JS on a shopper page runs on the store's origin. It can read that page and
  anything the shopper's session can fetch from `'self'` and send data out through allowed `connect-src`/`img-src`
  hosts or by navigating the top window (CSP has no navigation control). It can also `window.open` a same-origin page
  in a new tab and read it if that page isn't isolated: dashboard and admin pages are (COOP `same-origin`), storefront
  pages are not. Lint, review and the per-version prefix reduce this; they do not remove it.
- **Follow-up (not implemented): a cookieless asset origin.** Serving `THEME_ASSET_URL` from a separate, cookieless
  origin would keep uploaded files off the store origin entirely. Until then, `/theme-assets/` responses must carry
  `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox; default-src 'none'` and
  `X-Frame-Options: DENY` (nginx: `nginx/conf.d/default.conf`; S3/CDN: set the same three as response headers in the
  CDN's response-headers policy, and serve `Content-Type` from the file extension, never from upload metadata).

### What a store template can reach

A store template renders with only the context names in `THEME_STORE_CONTEXT_ROOTS` (catalogue objects, basket,
the shopper's own order and addresses, store settings, menus, messages, `request`, `user`, `form`, …). Other names
render empty. Every lookup refuses names starting with `_`, `objects`, `tenant`, `schema_name`, `session`, `META`,
`COOKIES`, `password`, `site`, `domain_url`, `domains`, methods marked `alters_data`, and any step into or out of a
model, queryset or manager of a public-schema app (`THEME_SHARED_ONLY_APP_LABELS`). Rows owned by a shopper
(addresses, wishlists, orders) render only for that shopper. Platform template tags receive real objects, but an
argument a store template passes to a tag (simple and inclusion tags, Oscar's custom tags, `{% url %}`'s view name)
must be one the guard would print: anything else (another shopper's row, an address, a user) reaches the tag as `''`.
Any exception raised while rendering a store-tier template (`NoReverseMatch` included) is logged (`primzel.themes`)
with the exception class and template name only, and replaced by a generic `StoreRenderError` with no message from
the original and no cause or context, so Django's error page, logs and Sentry never see the original message. (With
`DEBUG` on, Django's error page still lists frame variables, as for any error: development only.) The guard adds no
database queries.

### Incident takedown (IR-4)

When a live store theme is found to be malicious, a platform operator takes it down on the **public schema**:

```bash
python3 manage.py theme takedown --version <version id> --reason "<ticket id>"
```

or **Takedown** on the version's page in the store theme review admin (needs the review permission). Synchronously, in
one transaction: every store pinned to the version moves back to its previous version if that is an approved platform
or partner theme it may use, otherwise its pin is cleared (platform templates); the version is revoked (the reason is
kept in its review note, never in the audit line), and it is dropped from any rollback slot. Then its published files
are removed and the compiled template cache and the local package cache are cleared. Audited `takedown_repin`,
`takedown` and `unpublish_assets`. Web requests on every process re-read the pin, so the next request anywhere is
served without the version. Only renders outside a request (emails, Celery tasks) may keep the old resolution, for up
to the loader's 30-second memo (`OUTSIDE_REQUEST_MEMO_SECONDS`). Record the time of the command in the incident
ticket. If the file removal fails, the command says so: run it again.

### Store offboarding (GDPR / contract end)

Before a store's tenant is deleted, remove its store themes:

```bash
python3 manage.py theme purge_store --schema <schema> --dry-run   # lists what would go
python3 manage.py theme purge_store --schema <schema> --yes       # does it
```

Public schema, platform operator only. Turn the store's `themes.custom_themes` feature off first: the purge refuses
while it is on (`--force-feature-on` overrides, and is recorded in the audit line). The purge holds the store's tenant
row lock (the lock the upload commit takes) for its whole database step, so an upload that finishes processing
meanwhile either commits before it or finds its job gone. In that one transaction it unpins the store and deletes
every store-tier theme, version and upload job the store owns. Only after that commits does it remove their signed
packages, published files, local cache folders and quarantined uploads, so a purge that fails changes nothing. Every
step is audited after the commit (`purge_unpin`, `purge_version`, `purge_job`, `purge_store`; a file that could not be
removed is `result=error` on its line and `files_failed` on the summary: remove it by hand). Other stores' rows and
files are never touched. Audit lines are kept under the normal log retention; they hold names, versions, schema and
ids only.

### Known limitations

- Most `eggs` pages don't compile at store tier: they load tag libraries outside `THEME_STORE_ALLOWED_TAG_LIBRARIES`.
  Start a store theme from the public templates, not by copying `eggs`.
- The wishlist button can't be used: `wishlist_tags` isn't a store library.
- `upsell_messages` isn't a context root and must stay out: it reaches offers, then vouchers, then voucher codes.
- `subscriptions/powered_by.html` can't be included: it isn't a public template.
- `reviewer_name` renders on approved product reviews, as on Oscar's own product page.

### Store theme settings

| Setting | Default | Meaning |
|---|---|---|
| `THEME_STORE_SIGNING_KEY_ID` | empty | Key id of the store key; must be in `THEME_TRUSTED_KEYS` with tier `store` |
| `THEME_STORE_SIGNING_KEY_FILE` | empty | Path to the store key's private PEM, mounted from the secrets store. Both empty: uploads can't be signed |
| `THEME_QUARANTINE` | `file://<repo>/.theme-quarantine` | Where uploads wait. `file://` or `s3://`; must not overlap `THEME_STORE`, the cache or served paths (check `themes.E002`). `s3://` wherever web and the worker don't share a disk |
| `THEME_CLAMD_ADDRESS` | `tcp://clamd:3310` | Self-hosted clamd, `tcp://host:port` or `unix:///path` |
| `THEME_CLAMD_TIMEOUT` | `30` | Socket timeout in seconds. clamd's `MaxScanTime` (25 s) stays below it |
| `THEME_CLAMD_STREAM_MAX_BYTES` | 25 MiB | Largest buffer sent to clamd, and the upload size ceiling. Keep below clamd's `StreamMaxLength` (32M) and nginx's limit |
| `THEME_REVIEW_SANDBOX_SCHEMA` | `acme_test_sandbox` | Dedicated ACME-TEST store for reviews. Never public (check `themes.W004`), never a real store |
| `THEME_STORE_ALLOWED_TAG_LIBRARIES` | in settings | Libraries a store template may load (subset of `THEME_ALLOWED_TAG_LIBRARIES`) |
| `THEME_STORE_CONTEXT_ROOTS` | in settings | Context names a store template can see |
| `THEME_STORE_PUBLIC_TEMPLATES` | `base.html`, `layout.html`, `oscar/layout.html`, `oscar/partials/*.html` | Platform templates a store template may extend or include |
| `THEME_STORE_SCRIPT_BLOCKS` | `onbodyload`, `extratracking` | Blocks rendered inside platform `<script>` elements; store themes can't override them |
| `THEME_STORE_PLATFORM_TEMPLATES` | checkout payment templates | Always rendered from the platform on store-tier stores |
| `THEME_STORE_TEMPLATE_ALLOW` | storefront globs, in settings | Template names a store theme may ship (lint `template-path`, loader) |
| `THEME_STORE_REFUSED_TEMPLATES` | admin, dashboard, registration, error pages | Never shipped or overridden by a store theme; wins over the allow-list |
| `THEME_STORE_CSP_IMG_SOURCES` | empty (env, comma-separated) | Extra `img-src` origins on store-tier pages, e.g. a media CDN. Each one is somewhere theme JS can send data |
| `THEME_COMPILED_TEMPLATE_CACHE_SIZE` | `512` | Compiled store templates kept per process (LRU, keyed by content digest); 0 keeps none |

### Deploying store themes

**Infrastructure** (`cloudformation/`, `deploy.sh`):

- `ThemesWorkerTaskDefinition` / `ThemesWorkerService`: a Celery worker on `-Q themes_uploads` (concurrency per
  environment, `ThemesWorkerConcurrency` in `parameters/<env>/task-definitions.json`; prefetch 1) with a **clamd sidecar**. The worker reaches clamd on `127.0.0.1:3310` inside the task; clamd listens on
  loopback only and the security group has no ingress for 3310. Only this task gets the store signing key, and it gets no `PAYMENT_SECRET_KEYS` (none of its tasks touch payment data). Logs go to
  `/primzel/<env>/celery-worker-themes` and `/primzel/<env>/clamd`. Beat (already deployed) schedules the daily
  quarantine cleanup and entitlement enforcement on the same queue.
- Sizing: one worker task per environment. Uploads are rare (at most 10 per store per hour, and every version waits
  for review), so a short queue is fine. Dev and stage run 3 GB with one upload at a time. Production runs 4 GB with
  two at a time (`parameters/production/task-definitions.json`). clamd's signature database needs about 1.5 GB of
  that. If uploads wait more than a few minutes, raise `ThemesWorkerDesiredCount` (`parameters/<env>/service.json`)
  or the concurrency. A stopped task loses nothing: the upload task is `acks_late`, so it waits in the queue.
- `deploy.sh` reads these from the environment (nothing identifying is committed): `THEME_STORE_URL`,
  `THEME_QUARANTINE_URL` (both `s3://`, in buckets named `primzel-<env>-*` so the task role can reach them),
  `THEME_TRUSTED_KEYS_ARN`, `THEME_STORE_SIGNING_KEY_ARN` (Secrets Manager, under `primzel/<env>/`),
  `THEME_STORE_SIGNING_KEY_ID`, `CLAMD_IMAGE_URI`, and optionally `THEME_ASSET_TARGET` / `THEME_ASSET_URL`.
  A bucket or CDN asset target for government or defence stores needs data-residency sign-off first.
- **Deploy gate:** after migrations, `deploy.sh` runs, as one one-off task, `manage.py migrate_schemas --check` (any
  unapplied migration fails) and then `manage.py check --database default --tag database --fail-level WARNING`. Any
  warning or error stops the deploy before services update: for example `themes.W003` (platform themes using reserved
  store names) or `themes.E003` (the theme registry couldn't be read, so the check couldn't run).

**Static files** (this release moves them). With the S3 storages (`settings/aws.py`), collected static files now live
under `<store>/static/` in each store's bucket, apart from media (still `<store>/`); only collectstatic writes there.
Every page of the new image (all tiers, not only store themes) points at the new prefix, so **collectstatic must run
for every store on the new image before its services take traffic**, or pages reference files not yet uploaded. It
runs once per schema, each in its own process, never with `--all-schemas` (that reuses one collectstatic instance and
skips every file after the first store as already copied).

- **Production / stage / dev on AWS:** deploy this release with `--collectstatic` (or `COLLECTSTATIC=1`):

  ```bash
  ./deploy.sh <env> --stack app --tag <tag> --run-migrations --collectstatic
  ```

  `deploy.sh` then registers the new task definitions, runs migrations, runs the release checks, then runs one one-off
  task on the new image that calls `manage.py collectstatic_schemas --noinput --schema=<schema>` for every tenant
  schema, each as its own process, and only then updates the services. Every schema is attempted. If any fails, the
  task exits non-zero, the deploy stops, and the services keep the previous image (which still serves the old files),
  so fix the cause and rerun the same command. The task waits up to about an hour. Without the flag, `deploy.sh`
  behaves as before and runs no collectstatic. Later releases only need the flag when static files change.
- **Locally:** `make dev.collectstatic.all`.

Old files under `<store>/` (outside `static/`) stay where they are: the previous image, the documented rollback,
still serves them. Remove them only after the rollback window has passed. Nothing is deleted by this release.

Possible follow-up (not implemented): a release check that fails when `<store>/static/staticfiles.json` is missing for
any store, so a deploy without collectstatic fails closed. It would fail every deploy until collectstatic has run, so
it needs its own rollout.

**The clamd image.** Pin it by digest and verify it before the first deploy:

```bash
docker pull clamav/clamav:1.4
docker image inspect clamav/clamav:1.4 --format '{{index .RepoDigests 0}}'      # clamav/clamav@sha256:<digest>
docker build -f clamav/Dockerfile --build-arg CLAMAV_IMAGE=clamav/clamav@sha256:<digest> -t <ecr-repo>:clamd-1.4 clamav/
docker run --rm <ecr-repo>:clamd-1.4                                             # expect "socket found, clamd started"
docker push <ecr-repo>:clamd-1.4                                                 # then use <ecr-repo>@sha256:<pushed digest>
```

Before trusting it, check provenance: the image is the official `clamav/clamav` repository on Docker Hub, the digest
matches the one published for the tag, and the entrypoint behaviour this setup relies on holds. **Verify against the
pinned digest** (not yet verified; written without the image): the entrypoint keeps the mounted or copied
`/etc/clamav/clamd.conf`, starts clamd, waits for its `LocalSocket`, and clamd then drops to `User clamav`;
`clamdscan --ping` is available for the healthcheck; clamd logs to stdout without a `LogFile`. Update the digest on each
ClamAV release.

**freshclam egress.** freshclam downloads signature updates from ClamAV's public mirrors over the NAT gateway
(outbound only; no upload content leaves the task). That outbound access still needs **residency and egress sign-off
for government and defence tenants**. The alternative is a private signature mirror inside the environment
(`DatabaseMirror` / `PrivateMirror` in freshclam's configuration), which is also the option for air-gapped installs.

**nginx.** Where nginx fronts the app, `location /dashboard/theme/my/` needs `client_max_body_size 27m`
(25 MiB scanner limit + 1 MiB multipart overhead + margin; see `nginx/conf.d/default.conf`). The ALB in the AWS
deployment has no body limit; the view enforces the size itself.

### Rollout

0. **Prerequisites.** The deploy parameters are required, so these must exist first: the store key in the secrets
   store and `THEME_TRUSTED_KEYS` (with the store key, tier `store`) as a secret; the `s3://` theme store and
   quarantine locations (buckets `primzel-<env>-*`, public access blocked); the clamd image built from a pinned digest
   and pushed to the private registry. Export their values for `deploy.sh`.
1. Deploy the migrations. They only add, so the previous image keeps working. Deploy this release with
   `deploy.sh ... --collectstatic` so every store's static files are uploaded before the services move (see
   **Static files** above).
2. Deploy clamd and the `themes_uploads` worker with the key and settings from step 0.
3. Ship with `themes.custom_themes` enabled on **no** tier. Turn it on for the ACME-TEST sandbox store first, then for
   chosen tiers.
4. **Rollback:** turn `themes.custom_themes` off for every tier. Pins move as on a downgrade. Store-tier rows, packages
   and jobs stay, unused. Redeploying the previous image also works, because the migrations only add.
