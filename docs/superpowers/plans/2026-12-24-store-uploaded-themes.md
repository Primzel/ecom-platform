# Store-uploaded storefront themes: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **About the level of detail:** this plan is written at the level of tasks and interfaces so it fits in a GitHub issue,
> as the external-themes plan was. Each task lists its files, interfaces and the exact tests to write first (TDD). The
> security-critical pieces (store scoping, the template guard, the CSP rule) include their code. When a task starts,
> its implementer expands it into code-level steps (write a failing test, run it, implement, run it, commit).

**Goal:** Store staff with the theme permissions upload their own storefront theme. The platform validates, scans,
signs and reviews every version, and the store makes approved versions live, without weakening tenant isolation or
slowing the storefront.

**Architecture:** A new `store` trust tier in the existing `apps/themes` registry (public schema). Each store theme is
owned by one store (`Theme.owner_tenant`). Uploads land in quarantine and are processed by a Celery task on a
dedicated queue: validate, run the store-tier lint, scan with ClamAV, sign with the store-tier key, then publish to the
existing `ThemeStore`. Store-tier templates render as `StoreTierTemplate`, which reduces the context and guards every
variable lookup. A staff-safe CSP keeps store theme JS out of staff sessions and payment pages. A new tenant app,
`apps.dashboard.store_themes`, holds the permissions and the "My themes" dashboard. The platform reviews versions in
the Django admin.

**Tech stack:** Django 5.2, django-oscar, django-tenants, Celery (Redis), `cryptography` Ed25519 (existing),
ClamAV `clamd` (new container; driven over its socket protocol, with no new Python dependency).

**Spec:** `docs/superpowers/specs/2026-12-24-store-uploaded-themes-design.md`

## Global Constraints

- Branch `store-uploaded-themes`, **cut from `master`**.
- Run tests in the dev container: `docker exec -w /src/backend com.oscar.store python3 manage.py test <label> --noinput`.
- Every test value is obviously fake: stores `ACME-TEST`, theme slugs `acme-test-*`, key ids `acme-test-key-*`, hosts
  `*.example.test`, users `acme-test-*`.
- **Isolation:** store-facing code reads and writes store themes only through `Theme.objects.for_store(tenant)` /
  `ThemeVersion.objects.for_store(tenant)`. The tenant always comes from `connection.tenant`, never from request data.
  Another store's ids return 404.
- **Deny by default, two layers:** views check staff, permission and tier feature; every service function checks
  again. Platform functions run only on the public schema.
- Signature checks can never be turned off. The store-tier key signs `store` packages only, and only that key may sign
  them.
- ClamAV fails closed: an unreachable scanner never marks a package clean.
- The shopper request path gains **no database queries**. Render-time overhead for store-tier stores is at most 3%
  on the catalogue page.
- Never wrap `ThemeTemplateLoader` in `django.template.loaders.cached.Loader`.
- Audit lines go to `primzel.audit` (`themes_audit action=…`) with names, versions, schema names and user ids only:
  never file contents, customer data or upload filenames.
- Paths: `django.utils._os.safe_join` for every join that involves archive or template names.
- Migrations only add. No rows are deleted; versions are archived.
- No new Python dependency. The `clamd` image is new infrastructure and needs an image provenance check.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## File map

```
apps/themes/models.py                      Theme.owner_tenant, tier 'store', new statuses/fields, ThemeUploadJob, for_store managers
apps/themes/migrations/0002_store_tier.py
apps/themes/store_validate.py              store-tier lint: tag libraries, include/extends targets, variables, inline script, JS
apps/themes/safe_template.py               StoreTierTemplate, SafeVariable, context allow-list, shared-model barrier
apps/themes/store_signing.py               load the store-tier key, sign store packages
apps/themes/scan.py                        ClamAV INSTREAM client (unix or TCP socket), fail closed
apps/themes/quarantine.py                  quarantine storage (file:// and s3://), never served
apps/themes/review.py                      review_report: validation summary + diff against the last approved version
apps/themes/store_services.py              upload, process_upload, submit, approve_store, reject, archive, store listings
apps/themes/tasks.py                       Celery: process_store_upload, cleanup_quarantine, enforce_custom_theme_entitlements
apps/themes/services.py                    (modify) refuse store-tier misuse in install/approve/allow/pin; previous-pin fallback
apps/themes/resolver.py                    (modify) preview of unreviewed store versions; reviewer sandbox token
apps/themes/loader.py                      (modify) StoreTierTemplate for store-tier themes
apps/themes/admin.py                       (modify) review queue, approve/reject, sandbox preview link
apps/dashboard/integrations/csp.py         (modify) staff-safe and payment-zone script-src for store-tier themes
apps/dashboard/integrations/middleware.py  (modify) pass theme and staff state to build_policy
apps/dashboard/store_themes/               new tenant app: permissions model, views, forms, urls, templates
apps/subscriptions/registry.py             (modify) custom_themes feature and limits
apps/subscriptions/paths.py                (modify) gate theme/my/ on custom_themes
e_store_primzel/settings/themes.py         (modify) THEME_STORE_* settings, Celery route
e_store_primzel/settings/install_apps.py   (modify) TENANT_APPS += apps.dashboard.store_themes
docker-compose.yml, docker-compose-full.yml (modify) clamd service; celery worker for themes_uploads
docs/themes.md                             (modify) store themes section
```

---

### Task 1: Registry model changes and store scoping

**Files:** Modify `apps/themes/models.py`, `apps/themes/testing.py` (teardown also removes store-tier rows). Create
`apps/themes/migrations/0002_store_tier.py`, `apps/themes/tests/test_store_models.py`.

**Produces:**
- `Theme.TIER_STORE = 'store'` added to `TIERS`.
- `Theme.owner_tenant = ForeignKey('multitenancy.Tenant', null=True, blank=True, on_delete=PROTECT, related_name='owned_themes')`.
- Check constraint `themes_store_tier_has_owner`:
  `Q(tier='store', owner_tenant__isnull=False) | (~Q(tier='store') & Q(owner_tenant__isnull=True))`.
- `ThemeVersion` statuses `STATUS_SUBMITTED='submitted'`, `STATUS_REJECTED='rejected'`, `STATUS_ARCHIVED='archived'`.
  New fields: `submitted_at`, `reviewed_by_id` (int), `reviewed_at`, `review_note` (text, blank),
  `review_report` (JSON, default dict), `uploaded_by_id` (int, null).
- `ThemeUploadJob(id UUID pk, tenant FK PROTECT, theme FK null, status queued|processing|succeeded|failed, errors JSON list, uploaded_by_id, quarantine_key, created_at, finished_at)`.
- Managers:

```python
class ThemeQuerySet(models.QuerySet):
    def for_store(self, tenant):
        """Store-tier themes owned by `tenant`. The only way store-facing code may read store themes."""
        if tenant is None or getattr(tenant, 'pk', None) is None:
            return self.none()
        return self.filter(tier=Theme.TIER_STORE, owner_tenant_id=tenant.pk)


class ThemeVersionQuerySet(models.QuerySet):
    def for_store(self, tenant):
        if tenant is None or getattr(tenant, 'pk', None) is None:
            return self.none()
        return self.filter(theme__tier=Theme.TIER_STORE, theme__owner_tenant_id=tenant.pk)

# Theme.objects = ThemeQuerySet.as_manager(); ThemeVersion.objects = ThemeVersionQuerySet.as_manager()
# ThemeUploadJob.objects gets the same for_store(tenant) → filter(tenant_id=tenant.pk).
```

- Helper `store_theme_name(tenant, display_name) -> str`: `f's{tenant.pk}-{slugify(display_name)}'`, cut to 50
  characters, matching `manifest.NAME_RE`. It falls back to `f's{tenant.pk}-theme'` when the slug is empty.

**Tests first:**
- [ ] The constraint rejects a `store` theme without an owner and a `platform` theme with one (`IntegrityError`).
- [ ] With two ACME-TEST tenants, `for_store(a)` never returns b's themes, versions or jobs. `for_store(None)` is empty.
- [ ] `store_theme_name` output always matches `NAME_RE`, is at most 50 characters, and starts with `s<pk>-`.
- [ ] The migration only adds: a 0001-era row still loads and `status` keeps its value.
- [ ] Commit.

### Task 2: Entitlements and store permissions

**Files:** Modify `apps/subscriptions/registry.py` (`_CATALOGUE`), `apps/subscriptions/paths.py`,
`e_store_primzel/settings/install_apps.py`. Create `apps/dashboard/store_themes/{__init__,apps,models,constants}.py`,
`migrations/0001_initial.py`, `tests/test_permissions.py`.

**Produces:**
- Registry rows, deny by default:
  - `('themes.custom_themes', FEATURE, 'Custom themes', 'Storefront', False)`
  - `('themes.custom_themes_max', LIMIT, 'Custom themes', 'Limits', 0)`
  - `('themes.custom_theme_versions_kept', LIMIT, 'Custom theme versions kept', 'Limits', 0)`
  - `('themes.custom_theme_max_bytes', LIMIT, 'Custom theme upload size (bytes)', 'Limits', 0)`
  - `('themes.custom_theme_uploads_per_hour', LIMIT, 'Custom theme uploads per hour', 'Limits', 0)`
- A data migration in `apps/subscriptions` gives the seeded `legacy` tier `custom_themes=False`, so existing stores
  stay off. Tiers are switched on by hand later (rollout step 3).
- `DASHBOARD_PREFIX_FEATURES['theme/my/'] = 'themes.custom_themes'`, placed before any `theme/` entry.
- `constants.py`: `PERM_UPLOAD = 'store_themes.upload_store_theme'`, `PERM_PUBLISH = 'store_themes.publish_store_theme'`,
  `FEATURE = 'themes.custom_themes'`, and the limit keys.
- `models.py`: an unmanaged model that only carries the permissions, so they exist in every store schema:

```python
class StoreThemeAccess(models.Model):
    """No table. Carries the store-schema permissions for custom themes."""
    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ('upload_store_theme', _('Can upload, preview and submit custom themes')),
            ('publish_store_theme', _('Can make approved custom themes live and roll them back')),
        ]
```

- `apps.dashboard.store_themes` is added to `TENANT_APPS`.

**Tests first:**
- [ ] Both permissions exist in a store schema after `migrate_schemas`, and not in `public`.
- [ ] An active store superuser passes `has_perm` for both. Plain staff pass neither until a group grants them.
- [ ] `feature_for_path('/dashboard/theme/my/')` returns `'themes.custom_themes'`, and `/dashboard/theme/` stays ungated.
- [ ] A new tenant on the default tier has the feature off and every limit at 0.
- [ ] Commit.

### Task 3: Store-tier lint

**Files:** Create `apps/themes/store_validate.py`, `apps/themes/tests/test_store_validate.py`, and fixtures
`apps/themes/tests/fixtures/acme-test-store-theme/` plus `fixtures/hostile/*.html`. Modify
`e_store_primzel/settings/themes.py`.

**Produces:**
- Setting `THEME_STORE_ALLOWED_TAG_LIBRARIES = frozenset({'i18n', 'l10n', 'static', 'theme_tags', 'menu_tags', 'banner_tags', 'category_tags', 'currency_filters', 'image_tags', 'product_tags', 'purchase_info_tags', 'basket_tags', 'display_tags', 'string_filters'})`.
  A startup check asserts it is a subset of `THEME_ALLOWED_TAG_LIBRARIES`.
- Setting `THEME_STORE_PUBLIC_TEMPLATES`: the platform templates a store theme may `{% extends %}` or `{% include %}`
  (start with `base.html`, `layout.html`, `oscar/layout.html`, `oscar/partials/*.html`). Glob patterns, matched with
  `fnmatch`.
- `validate_store_package(manifest, files: dict[str, bytes]) -> list[LintError]`, where
  `LintError(path: str, line: int, rule: str, message: str)` is a frozen dataclass. It never raises on bad content and
  collects every error. Rules:
  - `tag-library`: a `{% load %}` outside `THEME_STORE_ALLOWED_TAG_LIBRARIES`.
  - `forbidden-tag`: `debug`, `ssi`, `templatetag`.
  - `include-target`: `{% include %}` or `{% extends %}` with a non-literal argument, or a literal that is neither a
    file in the package's `templates/` nor matched by `THEME_STORE_PUBLIC_TEMPLATES`. Anything under `admin/`,
    `dashboard/` or `oscar/dashboard/` is always refused.
  - `variable`: compile each template with a lint-only `Engine` (store libraries only; nothing is rendered). Walk the
    nodelist with `safe_template.iter_variables()` (Task 4), and refuse any lookup part for which
    `safe_template.is_denied_name(part)` is true.
  - `inline-script`: a `<script>` element with a non-empty body, any `on[a-z]+=` attribute, `javascript:` in an
    attribute, or a `{% csp_nonce %}`/`request.csp_nonce` use.
  - `js-pattern`: in `static/**/*.js`, the substrings `eval(`, `new Function(`, `document.cookie`, `importScripts(`.
- `LintError`s are stored in `ThemeUploadJob.errors` as dicts.

**Tests first:**
- [ ] The fixture store theme passes with no errors.
- [ ] Each hostile fixture yields exactly its rule:
  - `{{ request.tenant.schema_name }}`, `{{ product._meta }}`, `{{ product.objects }}`, `{{ request.session }}`,
    `{{ request.META }}` → `variable`;
  - `{% include "admin/base.html" %}`, `{% include some_var %}`, `{% extends "dashboard/layout.html" %}` →
    `include-target`;
  - `{% ssi "/etc/passwd" %}`, `{% debug %}` → `forbidden-tag`;
  - `{% load admin_list %}` → `tag-library`;
  - `<script>alert(1)</script>`, `<img onerror=x>`, `<a href="javascript:x">` → `inline-script`;
  - `static/js/a.js` containing `eval(` → `js-pattern`.
- [ ] Error line numbers point at the offending line.
- [ ] Commit.

### Task 4: Store-tier template guard (`safe_template.py`) and loader

**Files:** Create `apps/themes/safe_template.py`, `apps/themes/tests/test_safe_template.py`. Modify
`apps/themes/loader.py`, `e_store_primzel/settings/themes.py`.

**Produces (code):**

```python
"""Render-time guard for store-tier templates. Store templates are untrusted: they see a reduced context, and every
variable lookup refuses private names, dangerous attributes and anything in the public (shared) schema."""
import logging

from django.conf import settings
from django.db import models
from django.template.base import FilterExpression, Template, Variable

logger = logging.getLogger('primzel.themes')

DENIED_NAMES = frozenset({'objects', 'tenant', 'schema_name', 'session', 'META', 'COOKIES', 'password',
                          'site', 'domain_url', 'domains'})
_logged = set()


def is_denied_name(part):
    return part.startswith('_') or part in DENIED_NAMES


def touches_shared_schema(value):
    """True for a model instance, queryset or manager of an app that lives only in the public schema."""
    model = None
    if isinstance(value, models.Model):
        model = type(value)
    elif isinstance(value, (models.QuerySet, models.Manager)):
        model = value.model
    return model is not None and model._meta.app_label in settings.THEME_SHARED_ONLY_APP_LABELS


class SafeVariable(Variable):
    """Variable whose lookups refuse denied names and any step into or out of a shared-schema object."""

    def _resolve_lookup(self, context):
        for part in self.lookups or ():
            if is_denied_name(part):
                return self._refuse(context, part)
        value = super()._resolve_lookup(context)
        # Re-walk the chain so an intermediate shared object is refused too.
        current = context
        for index, part in enumerate(self.lookups or ()):
            current = Variable('.'.join(self.lookups[:index + 1]))._resolve_lookup(context) if index else \
                context.get(part)
            if touches_shared_schema(current) or getattr(current, 'alters_data', False):
                return self._refuse(context, part)
        return value

    def _refuse(self, context, part):
        template = getattr(getattr(context, 'template', None), 'origin', None)
        key = (getattr(template, 'name', '-'), self.var, part)
        if key not in _logged:
            _logged.add(key)
            logger.warning('store_theme_lookup_refused template=%s variable=%s', key[0], self.var)
        return ''
```

> Implementer note: the re-walk above resolves the chain twice. In step 3 of this task, replace it with a single pass
> that copies `Variable._resolve_lookup`'s loop from the pinned Django version and checks each intermediate `current`
> inline. Keep the same tests. That single pass is what the 3% budget in Task 13 measures.

```python
def iter_variables(nodelist):
    """Every Variable in a compiled nodelist: {{ }}, filter arguments, tag arguments, if-conditions."""
    seen = set()

    def walk(obj, depth=0):
        if depth > 12 or id(obj) in seen:
            return
        seen.add(id(obj))
        if isinstance(obj, Variable):
            yield obj
        elif isinstance(obj, FilterExpression):
            if isinstance(obj.var, Variable):
                yield obj.var
            for _func, args in obj.filters:
                for lookup, arg in args:
                    if lookup:
                        yield arg
        elif isinstance(obj, (list, tuple, set)):
            for item in obj:
                yield from walk(item, depth + 1)
        elif isinstance(obj, dict):
            for item in obj.values():
                yield from walk(item, depth + 1)
        elif hasattr(obj, '__dict__') and type(obj).__module__.startswith(('django.template', 'oscar', 'apps.')):
            for item in vars(obj).values():
                yield from walk(item, depth + 1)

    yield from walk(nodelist)


class StoreTierTemplate(Template):
    """A template from a store-tier theme. Its variables are SafeVariables; it renders with a reduced context."""

    def compile_nodelist(self):
        nodelist = super().compile_nodelist()
        for variable in iter_variables(nodelist):
            variable.__class__ = SafeVariable
        return nodelist

    def _render(self, context):
        allowed = settings.THEME_STORE_CONTEXT_ROOTS
        flat = context.flatten()
        reduced = {name: value for name, value in flat.items()
                   if name in allowed and not touches_shared_schema(value)}
        with context.push():  # keep render_context and block context; hide everything else
            for name in flat:
                if name not in reduced:
                    context[name] = None
            context.update(reduced)
            return super()._render(context)
```

- Setting `THEME_SHARED_ONLY_APP_LABELS = frozenset({'multitenancy', 'themes', 'subscriptions', 'sites', 'django_tenants'})`.
  A test asserts it covers every app in `SHARED_APPS` that isn't also in `TENANT_APPS`, so a new shared app can't be
  missed.
- Setting `THEME_STORE_CONTEXT_ROOTS = frozenset({'True', 'False', 'None', 'product', 'products', 'category', 'page_obj', 'paginator', 'basket', 'order', 'store_settings', 'menus', 'banners', 'messages', 'csrf_token', 'LANGUAGE_CODE', 'request', 'user', 'form', 'view', 'block', 'theme_preview'})`.
  The exact list is tuned in step 5 by rendering every storefront URL with the fixture store theme, and is final only
  when Task 13's page tests pass.
- `loader.ThemeTemplateLoader.get_template(...)`: when `active_theme().theme.tier == 'store'`, templates found in the
  theme folder are built as `StoreTierTemplate(contents, origin, name, engine)`. Platform-folder templates are
  unchanged, but they render inside the reduced context whenever a store template includes or extends them.

**Tests first:**
- [ ] With an ACME-TEST store theme active, `{{ request.tenant }}`, `{{ request.tenant.schema_name }}`,
  `{{ product._meta.db_table }}`, `{{ basket.objects.all }}`, `{{ user.password }}` and `{{ request.session.keys }}`
  render empty.
- [ ] A shared-model barrier test: put a `Tenant` and a `ThemeVersion` into the context under allowed names, reach one
  through a tenant-model FK (a fake model in the test app with an FK to `Tenant`), and check every route renders empty.
- [ ] `{% for p in products %}{{ p.title }}{% endfor %}` and `{% with t=product.title %}{{ t }}{% endwith %}` work.
- [ ] A root name outside the allow-list (`settings`, `perms`, `sandbox_secret` in the fixture context) renders empty.
- [ ] Platform and partner themes are unaffected: the same templates render the full context (regression test).
- [ ] `iter_variables` finds the variables in `if`, `for`, `with`, `include … with`, and filter arguments, and in a
  tag from every library in `THEME_STORE_ALLOWED_TAG_LIBRARIES` (one fixture template per library).
- [ ] A refusal is logged once per (template, variable), not once per render.
- [ ] Commit.

### Task 5: Store-tier signing key

**Files:** Create `apps/themes/store_signing.py`, `apps/themes/tests/test_store_signing.py`. Modify
`e_store_primzel/settings/themes.py`, `apps/themes/services.py`, `apps/themes/testing.py`.

**Produces:**
- Settings: `THEME_STORE_SIGNING_KEY_ID` (env, no default), `THEME_STORE_SIGNING_KEY_FILE` (env, path to the PEM
  mounted from the secrets store). No key material is ever in settings or the repo.
- `store_signing.sign_store_package(package: bytes) -> bytes`:
  - reads the key file on each call;
  - refuses with `ImproperlyConfigured` unless `THEME_TRUSTED_KEYS[key_id]['tier'] == 'store'`;
  - otherwise returns `signing.sign(private_pem, key_id, digest(package))`.
- `services._install` refuses any package whose manifest tier is `store`, with
  `NotAllowed('Store themes are installed only through the upload pipeline.')`. The platform `install` command can
  never register a store theme.
- `services.approve` refuses store-tier versions (they go through `store_services.approve_store`, Task 8).
  `services.allow` refuses a store-tier theme for any tenant but its owner.
- `ThemeTestMixin` gets a third key, `acme-test-key-store` (tier `store`), and the matching settings.

**Tests first:**
- [ ] The store key signs a store package, and the cache verifies it with `expected_tier='store'`.
- [ ] A platform key signing a `store` manifest, or the store key signing a `platform` manifest, is refused at
  install and in the cache.
- [ ] A misconfigured key id (missing, or not tier `store`) raises `ImproperlyConfigured`, and nothing is signed.
- [ ] `services.install` of a store-tier package from the store is refused. `services.approve` on a store version is
  refused. `allow(other_tenant, store_theme)` is refused and audited `result=denied`.
- [ ] Commit.

### Task 6: ClamAV client

**Files:** Create `apps/themes/scan.py`, `apps/themes/tests/test_scan.py`. Modify `e_store_primzel/settings/themes.py`,
`docker-compose.yml`, `docker-compose-full.yml`.

**Produces:**
- Setting `THEME_CLAMD_ADDRESS` (`unix:///run/clamav/clamd.sock` or `tcp://clamd:3310`, default
  `tcp://clamd:3310`), and `THEME_CLAMD_TIMEOUT = 30`.
- `scan_bytes(data: bytes) -> ScanResult`, where `ScanResult(clean: bool, signature: str | None)`:
  - implements clamd `zINSTREAM` (4-byte big-endian chunk lengths, a zero-length terminator) and parses
    `stream: OK` or `stream: <name> FOUND`;
  - any socket error, timeout, `ERROR` reply or unparseable reply raises `ScannerUnavailable(ThemeError)`;
  - it never returns `clean=True` on error.
- `scan_package(package: bytes, entries: dict[str, bytes]) -> ScanResult`: scans the whole zip and every entry, and
  stops at the first hit.
- A `clamd` service in docker-compose. Use the official ClamAV image pinned by digest, with a freshclam volume. It is
  reachable only on the internal network.

**Tests first:**
- [ ] With a fake clamd (a socket server thread in the test): `OK` → clean, `Eicar-Signature FOUND` → not clean with
  that signature name, `ERROR` → `ScannerUnavailable`, connection refused → `ScannerUnavailable`, timeout →
  `ScannerUnavailable`.
- [ ] Integration (skipped unless clamd is reachable): the EICAR test string is detected.
- [ ] Commit.

### Task 7: Quarantine storage and review report

**Files:** Create `apps/themes/quarantine.py`, `apps/themes/review.py`, `apps/themes/tests/test_quarantine.py`,
`apps/themes/tests/test_review.py`. Modify `e_store_primzel/settings/themes.py`.

**Produces:**
- Setting `THEME_QUARANTINE` (default `file://<BASE_DIR>/.theme-quarantine`; `s3://bucket/prefix[?endpoint=…]` in
  multi-instance deployments, a different prefix from `THEME_STORE`). Not served by nginx, Django or the CDN.
- `get_quarantine()` returns an object with `put(tenant_id: int, data_stream, max_bytes: int) -> str` (key
  `"<tenant_id>/<uuid>.zip"`; it streams and raises `PackageInvalid` the moment `max_bytes` is exceeded, deleting the
  partial file), `get(key) -> bytes`, `delete(key)` and `older_than(hours) -> list[str]`.
- `quarantine.tenant_of(key) -> int`: parses and checks the key format; anything else raises `PackageInvalid`.
- `review.build_report(new_files: dict[str, bytes], previous_files: dict[str, bytes] | None, lint: list, scan: ScanResult) -> dict`:
  text files (`.html .txt .css .js .scss .less .map`) get a unified diff, capped at 2,000 lines per file and 20,000
  in total, with a truncation flag. Binaries are listed by path, SHA-256 and size. The report stores no other
  content.

**Tests first:**
- [ ] `put` over `max_bytes` raises and leaves no file. Keys always start with the given tenant id.
  `tenant_of('../x')` raises.
- [ ] The S3 quarantine round-trips against LocalStack (skipped when LocalStack isn't reachable).
- [ ] The report shows added, changed and removed files, and truncates huge diffs. Binaries are shown by hash only.
- [ ] Commit.

### Task 8: Store services

**Files:** Create `apps/themes/store_services.py`, `apps/themes/tests/test_store_services.py`. Modify
`apps/themes/audit.py` (new actions), `apps/themes/errors.py` (`UploadRejected`, `ScannerUnavailable`, `LimitExceeded`).

**Produces (all store functions take `user` and use `connection.tenant`; every one audits, allowed or denied):**
- `_require_store_perm(user, perm, action)`: on a store schema only. Requires an active, authenticated staff user who
  passes `has_perm(perm)` and a tier with `themes.custom_themes`. Otherwise it audits `result=denied` and raises
  `PermissionDenied`.
- `start_upload(fileobj, size: int, *, user) -> ThemeUploadJob`: permission `PERM_UPLOAD`. It checks `size` against
  `custom_theme_max_bytes` and the upload rate (count of the store's jobs in the last hour against
  `custom_theme_uploads_per_hour`), and the zip magic bytes. It then writes to quarantine, creates the job
  (`queued`), queues `tasks.process_store_upload.delay(str(job.pk))` on transaction commit, and audits `upload`.
- `process_upload(job_id: str) -> None` (the task body; runs on the public schema):
  1. Lock the job row and require `queued`. Check `quarantine.tenant_of(job.quarantine_key) == job.tenant_id`.
  2. `read_package` → `validate_entries` → `validate_store_package`.
  3. `scan_package`.
  4. Rewrite the manifest (`name = store_theme_name(...)`, reusing the existing theme's name if the store already owns
     one with the same slug; `tier='store'`).
  5. Check that the version is greater than every existing version of that theme.
  6. Check `custom_themes_max` and `custom_theme_versions_kept` (archive the oldest unpinned `installed`/`rejected`
     version, or fail if none can be archived).
  7. `build_package` → `sign_store_package` → `get_store().put`.
  8. Create the `ThemeVersion(status='installed', uploaded_by_id=job.uploaded_by_id, review_report=…)`.
  9. Publish the assets, delete the quarantine file, and mark the job `succeeded`.

  Any `ThemeError` marks the job `failed`, with errors as `{path, line, rule, message}` dicts and no stack traces.
  `ScannerUnavailable` is re-raised so Celery retries it.
- `submit(version, *, user)`: permission `PERM_UPLOAD`; the version is looked up with `for_store`; `installed` →
  `submitted`; audits `submit`.
- `store_versions(tenant)` and `store_jobs(tenant)`: paginated querysets built on `for_store`, with
  `select_related('theme')`.
- `get_store_version(pk, tenant) -> ThemeVersion`: `for_store(tenant).get(pk=pk)`, raising `Http404` when missing.
- Platform side (public schema; superuser or `themes.review_store_theme`, via `_require_platform_reviewer`):
  - `approve_store(version, *, user)`: `submitted` → `approved`. In the same transaction it creates the
    `TenantThemeAllowance(version.theme.owner_tenant, version.theme)` and warms the cache.
  - `reject(version, note, *, user)`: `submitted` → `rejected`; a non-empty note is required.
  - `review_queue()`: `submitted` versions, oldest first.
- Pinning reuses `services.pin` and `services.rollback`. Add a guard there: for a store-tier version, require
  `PERM_PUBLISH` and `theme.owner_tenant_id == connection.tenant.pk`.

**Tests first:**
- [ ] The happy path: upload → job succeeds → `installed` → submit → approve → allowance for the owner only → pin
  works.
- [ ] Each failure marks the job failed with the right rule and keeps no version: a lint error, malware (fake
  scanner), and a lower or equal version. A full cap with nothing to archive fails. A full cap with an archivable
  version archives the oldest unpinned one.
- [ ] Scanner unavailable → the job stays `processing` and `ScannerUnavailable` is raised (Celery retries).
- [ ] Isolation: store B's staff calling `submit`, `get_store_version`, `pin` or `rollback` with store A's version id
  get 404 or `NotAllowed`, and the attempt is audited `denied`. A job whose quarantine key names another tenant fails.
- [ ] Authorization matrix at the service layer: no permission, upload only, publish only, both, feature off, public
  schema, store superuser calling `approve_store`. Every denied case raises and audits.
- [ ] Audit lines carry ids, names, versions and schema only (assert there is no filename or content).
- [ ] Commit.

### Task 9: Celery tasks and queue

**Files:** Create `apps/themes/tasks.py`, `apps/themes/tests/test_tasks.py`. Modify `e_store_primzel/settings/themes.py`
(routes, beat), `docker-compose*.yml` (a worker consuming `themes_uploads`).

**Produces:**
- `process_store_upload(job_id)`: `@shared_task(bind=True, queue='themes_uploads', acks_late=True, autoretry_for=(ScannerUnavailable,), retry_backoff=30, retry_backoff_max=600, max_retries=8)`.
  After the last retry, it marks the job `failed` with rule `scanner-unavailable`.
- `cleanup_quarantine()`: daily. Deletes quarantine keys older than 24 hours whose job is `failed` (successful jobs
  have already deleted theirs).
- `enforce_custom_theme_entitlements()`: daily, and also called from the subscriptions `_tier_changed` signal on
  commit. For each tenant pinned to a store-tier version whose entitlements no longer include `custom_themes`, it
  calls `services.admin_pin` to the previous non-store version, or else clears the pin to platform templates. Audited
  as `action=entitlement_unpin` with `user_id=None`. Grace is respected because `has_feature` already applies the
  tier's grace period.
- `CELERY_TASK_ROUTES = {'apps.themes.tasks.*': {'queue': 'themes_uploads'}}`.

**Tests first:**
- [ ] Eager mode: the task runs `process_upload`. Retries happen for `ScannerUnavailable`, and the final failure marks
  the job.
- [ ] Cleanup removes only failed keys older than 24 hours.
- [ ] Turning the feature off moves a store-tier pin to the previous platform version and leaves other stores alone.
- [ ] Commit.

### Task 10: Resolver: previews, fallback and reviewer sandbox

**Files:** Modify `apps/themes/resolver.py`, `apps/themes/services.py` (`start_preview`), `apps/themes/loader.py`.
Create `apps/themes/tests/test_store_resolver.py`.

**Produces:**
- `_preview_theme`: store-tier versions in `installed`, `submitted` or `approved` may be previewed by staff with
  `PERM_UPLOAD` of the **owning** store (checked with `for_store(tenant)`). Platform and partner rules are unchanged.
- `preview_runs_js(request, version) -> bool`: true only when the version is store-tier and
  `version.uploaded_by_id == request.user.pk`. It is stored on the request for the CSP (Task 11).
- Fallback: in `ThemeTemplateLoader.get_dirs`, if `ensure()` raises `ThemeUnavailable` **for a store-tier version**,
  log it, try the pin's `previous_version`, then platform templates. Platform and partner versions keep raising, as
  #85 decided.
- Reviewer sandbox: `services.sandbox_preview_url(version, *, user) -> str` (platform reviewer only) signs
  `{'v': version.pk}` with `django.core.signing.TimestampSigner(salt='themes.review')`. It returns
  `https://<sandbox domain>/?theme_review=<token>`, where the sandbox schema is `settings.THEME_REVIEW_SANDBOX_SCHEMA`
  (default `acme_test_sandbox`). The resolver accepts the token **only** on that schema, only within 15 minutes, and
  only for a `submitted` or `approved` store version. The token carries no data beyond the version id.

**Tests first:**
- [ ] The owner's upload-permission staff can preview an `installed` version. Store B's staff can't preview store A's
  version, even with the id in the session.
- [ ] `preview_runs_js` is true for the uploader only.
- [ ] Store-tier fallback: a missing package → previous pin → platform templates, with no 500. A platform-tier
  missing package still raises.
- [ ] Sandbox token: accepted on the sandbox schema, refused on any other schema, refused after 15 minutes, refused
  for `installed` versions, refused when tampered with.
- [ ] Commit.

### Task 11: Staff-safe and payment-zone CSP

**Files:** Modify `apps/dashboard/integrations/csp.py`, `apps/dashboard/integrations/middleware.py`. Create
`apps/dashboard/integrations/tests/test_store_theme_csp.py`.

**Produces (code):**

```python
def _origin(request):
    return '{}://{}'.format(request.scheme, request.get_host())  # get_host is checked against ALLOWED_HOSTS


def _asset_prefix(request, name, version=None):
    base = settings.THEME_ASSET_URL
    if not base.startswith(('http://', 'https://')):
        base = _origin(request) + base
    return base + name + '/' + (version + '/' if version else '')


def store_theme_script_policy(request, nonce, zone, theme_version):
    """script-src for a page rendered with a store-tier theme, or None to keep the normal policy.

    Store theme JS never runs in a staff session (except the uploader previewing their own version) or on payment
    pages. 'self' would allow every same-origin path, so it is replaced by explicit path sources that leave the
    store theme's asset prefix out. Store templates cannot carry inline script (lint), so the nonce only admits
    platform inline script."""
    if theme_version is None or theme_version.theme.tier != 'store':
        return None
    user = getattr(request, 'user', None)
    staff = bool(user and user.is_authenticated and user.is_staff)
    if not staff and zone != zones.PAYMENT:
        return None
    sources = [_origin(request) + settings.STATIC_URL, "'nonce-{}'".format(nonce)]
    sources += list(settings.INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES)
    if zone != zones.PAYMENT and getattr(request, 'theme_preview_runs_js', False):
        sources.append(_asset_prefix(request, theme_version.theme.name, theme_version.version))
    return sources
```

- `build_policy(nonce, zone, tags, *, request=None, theme_version=None)`: when `store_theme_script_policy` returns a
  list, it is used as the base `script-src`, with payment and integration sources added by the existing zone rules.
  In `PAYMENT` the base is the restricted list plus the payment sources.
- `header_name(theme_version=None)`: returns the **enforcing** header whenever the theme is store-tier, whatever
  `INTEGRATIONS_CSP_MODE` says.
- The middleware passes `request` and `resolver.active_theme()`.

**Tests first:**
- [ ] Staff session + store theme + `GENERAL`: `script-src` has no `'self'` and no `/theme-assets/s<pk>-…` prefix,
  but has `/static/` and the nonce. The header is enforcing.
- [ ] The uploader previewing their own version gets exactly `/theme-assets/<name>/<version>/`. Another staff user
  previewing the same version doesn't.
- [ ] Shopper + store theme + `GENERAL`/`CHECKOUT`: `'self'` is present, there's no `unsafe-eval`, `connect-src` is
  `'self'` plus integrations, and the header is enforcing.
- [ ] Shopper + store theme + `PAYMENT`: no `'self'`, no store prefix.
- [ ] Platform or partner theme: the policy is byte-for-byte unchanged (regression).
- [ ] Page test: every platform `<script src>` on the home, catalogue, basket, checkout and payment pages matches a
  source in the restricted list. This catches same-origin scripts outside `/static/` (for example a JS i18n view).
- [ ] Commit.

### Task 12: "My themes" dashboard (store)

**Files:** Create `apps/dashboard/store_themes/{views,forms,urls}.py`,
`templates/store_themes/{my_themes,version_detail,_status_badge}.html`, `tests/test_views.py`. Modify
`apps/dashboard/apps.py` (mount at `theme/my/`), `apps/themes/templates/themes/dashboard/theme_chooser.html`
(a tab link, shown only with the permission and feature).

**Produces:**
- `MyThemesView(StaffRequiredMixin, View)`:
  - **GET:** the store's themes and versions (20 per page), the latest jobs, limits and usage.
  - **POST upload:** `UploadForm` (a `FileField`, with the `.zip` extension checked, though the server trusts magic
    bytes, not the name) → `store_services.start_upload`.
  - Returns 202 with the job id for AJAX, or a redirect with a message.
  - It checks `has_perm(PERM_UPLOAD)` and the feature in `dispatch`. Without the feature it renders the upsell; without
    the permission, 403.
- `JobStatusView`: JSON `{status, errors}` for `for_store(tenant)` jobs only. Another store's job id returns 404.
- `VersionActionView`: POST `preview|submit|make_live|rollback`, which dispatches to the services. `make_live` and
  `rollback` need `PERM_PUBLISH` and send the `lock_version` (stale → 409).
- Templates show status badges, the reviewer's note on `rejected`, lint errors as file:line rule message, and never
  echo file contents.
- Upload size is enforced again in the view by `Content-Length`, before reading the body. A body larger than
  `custom_theme_max_bytes + 1 MB` is rejected early with 413.

**Tests first:**
- [ ] The permission matrix at the view layer (no permission, upload only, publish only, both, feature off): the
  expected status codes and buttons.
- [ ] Isolation: store B's staff get 404 on store A's job, version detail and version actions.
- [ ] Upload over the limit → 413, and no quarantine file is written.
- [ ] `make_live` with a stale `lock_version` → 409.
- [ ] The page never renders a template's source (assert the fixture's marker string is absent).
- [ ] Commit.

### Task 13: Platform review admin

**Files:** Modify `apps/themes/admin.py`. Create `apps/themes/templates/themes/admin/review_detail.html`,
`apps/themes/tests/test_review_admin.py`.

**Produces:**
- A proxy model `StoreThemeReview(ThemeVersion)` with its own `ModelAdmin`. The queryset is
  `review_queue()` plus filters for `approved`, `rejected` and `archived` store versions.
- Access: `PublicSchemaOnlyMixin`-style checks (public schema, platform host) and superuser or
  `themes.review_store_theme`. Add `Meta.permissions = [('review_store_theme', 'Can review store themes')]` on the
  proxy.
- The detail page renders `review_report` (validation summary, scan result, diffs with autoescaping; never a rendered
  template) and the store's **schema name** only. Buttons: **Approve**, **Reject** (with a required note) and
  **Open sandbox preview** (`sandbox_preview_url`).
- The existing `ThemeVersionAdmin` excludes store-tier versions from its approve and revoke actions. Revoking a store
  version stays possible there, with the existing pinned-version guard.

**Tests first:**
- [ ] The admin is unavailable on a store schema, to a store superuser and on a non-platform host.
- [ ] A reviewer with the permission (not a superuser) can approve and reject. Reject without a note shows an error.
- [ ] Diff content is autoescaped (a fixture with `<script>` in a diff shows as text).
- [ ] Commit.

### Task 14: Isolation, performance and end-to-end tests

**Files:** Create `apps/themes/tests/test_store_isolation.py`, `apps/themes/tests/test_store_performance.py`,
`apps/themes/tests/test_store_e2e.py`.

**Produces and tests:**
- [ ] **Code-scan test:** parse every module under `apps/dashboard/store_themes/` plus `apps/themes/store_services.py`
  and `apps/themes/tasks.py` with `ast`. Fail if any `Theme.objects` / `ThemeVersion.objects` / `ThemeUploadJob.objects`
  attribute chain is used without `.for_store(` (allowing the platform-only functions listed by name).
- [ ] **Two-store render test:** store A pins its store theme. Store B's home and catalogue render with B's theme,
  with no A marker string, and vice versa. Run it on one process, in both orders.
- [ ] **End to end:** upload (eager Celery, fake scanner) → preview → submit → approve (platform) → make live →
  storefront shows the marker → roll back → marker gone.
- [ ] **Query count:** `assertNumQueries` on the home and catalogue pages is the same with a platform theme and with a
  store theme.
- [ ] **Render budget:** render the catalogue listing 200 times with a platform theme and with the same templates as a
  store theme, take the median, and require `store <= platform * 1.03`. Tagged `perf` and run in CI on the theme job.
- [ ] Commit.

### Task 15: Deployment wiring and docs

**Files:** Modify `docs/themes.md`, `docker-compose.yml`, `docker-compose-full.yml`, the deployment docs and
`cloudformation/` (if it defines the worker services), and `.env` examples (variable names only, no values).

**Produces:**
- `docs/themes.md` gets a "Store themes" section: permissions, tier keys, the upload rules (with the lint rule list),
  the review flow, the CSP behaviour for staff, and the settings table (`THEME_STORE_SIGNING_KEY_ID`,
  `THEME_STORE_SIGNING_KEY_FILE`, `THEME_QUARANTINE`, `THEME_CLAMD_ADDRESS`, `THEME_REVIEW_SANDBOX_SCHEMA`,
  `THEME_STORE_ALLOWED_TAG_LIBRARIES`, `THEME_STORE_CONTEXT_ROOTS`, `THEME_STORE_PUBLIC_TEMPLATES`).
- `manage.py theme keygen --tier store` documented for generating the store key, which is stored in the secrets
  store.
- Rollout steps from the spec, ending with the feature off on every tier.
- [ ] `make dev.up` brings up clamd and the `themes_uploads` worker. The end-to-end test passes in the dev container.
- [ ] Commit.

---

## Execution order and review gates

Tasks 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8 → 9 → 10 → 11 → 12 → 13 → 14 → 15. Tasks 3–7 depend only on Task 1 and can run
in parallel. **A security review is required** after Tasks 4, 8 and 11 (template guard, services, CSP), and before
merge. Control families: AC-3, AC-6, AU-2, AU-3, AU-12, CM-3, CM-5, CM-14, SI-3, SI-7, SI-10, SC-12, SC-13, SR-3,
SR-4; PCI DSS 6.4.3.
