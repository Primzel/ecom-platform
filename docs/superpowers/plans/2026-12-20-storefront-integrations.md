# Storefront Integrations and Custom Scripts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Store staff can turn on analytics tools (GA4, GTM, Meta Pixel, TikTok Pixel, Hotjar, Clarity) by ID and add vetted custom scripts from the dashboard. Tags respect shopper consent, receive e-commerce events without personal data, never run on payment pages, and are limited by a Content-Security-Policy.

**Spec:** `docs/superpowers/specs/2026-12-20-storefront-integrations-design.md` (GitHub issue Primzel/ecom-platform#57). Task 10 brings the spec in line with the decisions this plan makes.

**Architecture:**
- **New tenant app** `apps/dashboard/integrations`. Its tables live in each store's schema.
- **Writes** go through `services.py` only. Services check permission, entitlement and version, validate (`validators.py`) and write an append-only `IntegrationEvent`.
- **Storefront:** two template tags, `integrations_head` and `integrations_body`. They ask `services.active_tags(tenant, zone)` what may render on this page. The zone comes from `zones.py` and the provider snippets from `catalog.py`.
- **CSP:** `middleware.py` sets a per-request nonce and adds the CSP header from the tags that actually rendered.
- **Browser side:** one first-party script, `static/integrations/integrations.js`, runs the consent banner, turns on consent-gated tags and sends e-commerce events.
- **Dashboard:** server-rendered Django forms, no JSON API.

**Tech Stack:** Django 5.2, django-oscar 4.0, django-tenants 3.14, Bootstrap 4 (dashboard), plain ES5 JavaScript (storefront).

## Global Constraints

- No new Python or JS dependencies, and no JS build step.
- Branch `feat/storefront-integrations`, cut from `master`. Work in the worktree `.claude/worktrees/storefront-integrations`.
- Permissions: `integrations.manage_integrations` covers catalog tags, consent and activity. `integrations.manage_custom_scripts` covers custom scripts and activity. Neither implies the other. Check in the URL config (`permissions_map`), in every view and again in every service function. Deny by default.
- Entitlements: `integrations.catalog` and `integrations.custom_scripts` are features that default to **off**; the `legacy` tier gets them on. When a key is off, **nothing renders on the storefront** and its hosts leave the CSP.
- Zones: `general` (catalog tags and custom scripts), `checkout` (catalog tags only), `payment` (nothing), `dashboard` (nothing, no CSP header). Any URL name not on an allow-list is treated as `checkout`.
- Catalog IDs must fully match the provider's regex. Templates only ever receive the validated ID, escaped with `escapejs` or `urlencode`.
- Inline custom code: 1 to 20 KB of UTF-8, JavaScript only, and no `<script`, `</script` or `<!--` (case-insensitive).
- `src_url`: `https`, no userinfo, port 443 or none, no IP-literal host, at most 2048 characters, and its host must be covered by `allowed_hosts`.
- `allowed_hosts`: up to 10 lowercase IDNA hostnames, with an optional single leading `*.` followed by at least two labels. Inline scripts may list none; `src` scripts need at least one. A store has at most 20 custom scripts.
- Audit:
  - Every write and every denial creates an `IntegrationEvent` and logs one line on `primzel.audit`: `integrations_audit action=<a> object=<type>:<id> user_id=<id> schema=<schema>`.
  - Never log or store code, URLs, IDs entered by staff, or shopper data. Use field names and a SHA-256 of the code instead.
- E-commerce event payloads may only use these keys:
  - top level: `event`, `ecommerce`
  - `ecommerce`: `currency`, `value`, `items`, `transaction_id`, `tax`, `shipping`
  - each item: `item_id`, `item_name`, `item_category`, `price`, `quantity`
- Storefront cache key: `integrations:v1:<connection.schema_name>`, 5 minutes, cleared on every write. Never build it from request input.
- CSP mode setting: `INTEGRATIONS_CSP_MODE` = `report-only` (default) or `enforce`. Any other value raises `ImproperlyConfigured`.
- Test data is obviously fake: `ACME-TEST`, `G-TEST0001`, `GTM-TEST01`, `example.test`.
- Compliance families touched: AC-3, AC-6, AU-2, AU-12, SI-10, SC-18, PCI DSS 4.0 6.4.3 and 11.6.1. Request a security review before merge.

## How to run things

The app runs in Docker, and the repo is mounted at `/src/backend`. The worktree is inside the repo, so its code is at `/src/backend/.claude/worktrees/storefront-integrations` in the container.

```bash
docker exec -w /src/backend/.claude/worktrees/storefront-integrations com.oscar.store python3 manage.py test apps.dashboard.integrations --noinput
```

```bash
docker exec -w /src/backend/.claude/worktrees/storefront-integrations com.oscar.store python3 manage.py makemigrations integrations
```

```bash
docker exec -w /src/backend/.claude/worktrees/storefront-integrations com.oscar.store python3 manage.py makemigrations --check --dry-run
```

Below, `RUN_TESTS <module>` is short for:
`docker exec -w /src/backend/.claude/worktrees/storefront-integrations com.oscar.store python3 manage.py test <module> --noinput`

## File map

**Create** `apps/dashboard/integrations/`:

| File | Responsibility |
|---|---|
| `__init__.py` | empty |
| `apps.py` | `IntegrationsConfig`: dashboard URLs, permission map, connects signals |
| `constants.py` | Choices, permission names, entitlement keys, limits. No imports from models. |
| `models.py` | `Integration`, `CustomScript`, `ConsentSettings`, `IntegrationEvent` (append-only) |
| `catalog.py` | `Field`, `Provider`, `PROVIDERS`, `get()`, `all_providers()` |
| `validators.py` | Every input rule; raises `ValidationError` |
| `services.py` | Writes (permission, entitlement, version, audit), `stored_config()`, `active_tags()` |
| `zones.py` | `zone_for(request, flatpage=False)` |
| `csp.py` | `new_nonce()`, `header_name()`, `build_policy()` |
| `middleware.py` | `IntegrationsCspMiddleware` |
| `report.py` | `csp_report` view |
| `events.py` | Builds e-commerce events; session queue |
| `signals.py` | `basket_addition` receiver |
| `forms.py`, `views.py` | Dashboard pages |
| `templatetags/__init__.py`, `templatetags/integrations_tags.py` | `integrations_head`, `integrations_body` |
| `templates/integrations/storefront/{head,body,custom_script,consent_banner}.html` | Storefront markup |
| `templates/integrations/providers/{ga4,gtm,meta_pixel,tiktok_pixel,hotjar,clarity}.html` | Provider snippets |
| `templates/oscar/dashboard/integrations/{integration_list,script_list,script_form,script_confirm_delete,consent,activity}.html` | Dashboard pages |
| `static/integrations/integrations.js`, `static/integrations/integrations.css` | Consent banner, activation, events |
| `tests/__init__.py`, `tests/utils.py`, `tests/test_*.py` | Tests |

**Modify:**

| File | Change |
|---|---|
| `apps/subscriptions/registry.py` | Two new keys |
| `apps/subscriptions/paths.py` | Gate `integrations/` dashboard paths |
| `apps/subscriptions/migrations/0006_integrations_legacy.py` (new) | Turn the keys on for `legacy` |
| `apps/dashboard/apps.py` | Mount `integrations/` |
| `e_store_primzel/settings/install_apps.py` | Add the app to `TENANT_APPS` |
| `e_store_primzel/settings/middleware.py` | Add CSP middleware |
| `e_store_primzel/settings/base.py` | CSP settings, dashboard navigation |
| `e_store_primzel/settings/logging.py` | `primzel.integrations` logger |
| `e_store_primzel/urls.py` | `csp-report/` |
| `templates/oscar/base.html`, `templates/localhost_db/templates/oscar/base.html`, `templates/eggs/templates/oscar/egg-base.html` | Template tags |
| `docs/superpowers/specs/2026-12-20-storefront-integrations-design.md` | Bring in line with this plan (Task 10) |

**Merge note:** `feat/payments-dashboard` also edits `OSCAR_DASHBOARD_NAVIGATION` in `e_store_primzel/settings/base.py`. Whichever branch merges second resolves that conflict by keeping both changes.

---

### Task 1: Entitlement keys and dashboard path gating

**Files:**
- Modify: `apps/subscriptions/registry.py` (the `_CATALOGUE` list)
- Modify: `apps/subscriptions/paths.py` (`DASHBOARD_PREFIX_FEATURES`)
- Create: `apps/subscriptions/migrations/0006_integrations_legacy.py`
- Test: `apps/subscriptions/tests/test_integrations_keys.py`

**Interfaces:**
- Produces: entitlement keys `integrations.catalog` and `integrations.custom_scripts` (features, default off, on for `legacy`). `feature_for_path('/dashboard/integrations/scripts/...')` returns `'integrations.custom_scripts'`, and any other `/dashboard/integrations/...` path returns `'integrations.catalog'`.

- [ ] **Step 1: Write the failing test**

`apps/subscriptions/tests/test_integrations_keys.py`:

```python
from django.test import SimpleTestCase

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.subscriptions import registry, resolver
from apps.subscriptions.paths import feature_for_path

KEYS = ('integrations.catalog', 'integrations.custom_scripts')


class IntegrationKeysTests(SimpleTestCase):
    def test_keys_are_features_off_by_default(self):
        for key in KEYS:
            with self.subTest(key=key):
                definition = registry.get(key)
                self.assertIsNotNone(definition)
                self.assertEqual(definition.kind, registry.FEATURE)
                self.assertFalse(definition.default)

    def test_dashboard_paths_are_gated(self):
        self.assertEqual(feature_for_path('/dashboard/integrations/'), 'integrations.catalog')
        self.assertEqual(feature_for_path('/dashboard/integrations/consent/'), 'integrations.catalog')
        self.assertEqual(feature_for_path('/dashboard/integrations/scripts/'), 'integrations.custom_scripts')
        self.assertEqual(feature_for_path('/dashboard/integrations/scripts/3/'), 'integrations.custom_scripts')


class LegacyTierTests(TenantTestCase):
    def test_legacy_tier_has_both_keys_on(self):
        for key in KEYS:
            with self.subTest(key=key):
                self.assertTrue(resolver.has_feature(self.tenant, key))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `RUN_TESTS apps.subscriptions.tests.test_integrations_keys`
Expected: FAIL. `registry.get(...)` returns `None`, and the paths return `None`.

- [ ] **Step 3: Implement**

In `apps/subscriptions/registry.py`, add two rows to the end of `_CATALOGUE`, before `]`:

```python
    ('integrations.catalog', FEATURE, 'Analytics integrations', 'Storefront', False),
    ('integrations.custom_scripts', FEATURE, 'Custom scripts', 'Storefront', False),
```

In `apps/subscriptions/paths.py`, put these two entries **first** in `DASHBOARD_PREFIX_FEATURES`. `feature_for_path` returns the first matching prefix, so the longer one must come first.

```python
DASHBOARD_PREFIX_FEATURES = {
    # Longer prefix first: feature_for_path returns the first match.
    'integrations/scripts/': 'integrations.custom_scripts',
    'integrations/': 'integrations.catalog',
    'banners/': 'dashboard.banners',
    # ... existing entries unchanged ...
}
```

Create `apps/subscriptions/migrations/0006_integrations_legacy.py`:

```python
from django.db import migrations
from django_tenants.utils import get_public_schema_name

KEYS = ('integrations.catalog', 'integrations.custom_scripts')


def forwards(apps, schema_editor):
    if schema_editor.connection.schema_name != get_public_schema_name():
        return
    from apps.subscriptions.sync import sync_entitlements
    Entitlement = apps.get_model('subscriptions', 'Entitlement')
    Tier = apps.get_model('subscriptions', 'Tier')
    TierEntitlement = apps.get_model('subscriptions', 'TierEntitlement')
    # The rows must exist before they can be switched on; post_migrate would create them too late.
    sync_entitlements(Entitlement, Tier, TierEntitlement)
    TierEntitlement.objects.filter(tier__slug='legacy', entitlement__key__in=KEYS).update(enabled=True)


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0005_event_fallback_changed')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
```

- [ ] **Step 4: Run the tests to verify they pass, and check nothing else pinned the key list**

Run: `RUN_TESTS apps.subscriptions`
Expected: all PASS. If a test in `test_registry.py` or `test_seed.py` asserts the exact list or count of keys, add the two new keys to that expectation; change nothing else.

- [ ] **Step 5: Commit**

```bash
git add apps/subscriptions
git commit -m "feat(subscriptions): integrations.catalog and integrations.custom_scripts entitlements"
```

---

### Task 2: App scaffold, constants and models

**Files:**
- Create: `apps/dashboard/integrations/__init__.py` (empty), `apps.py`, `constants.py`, `models.py`, `migrations/__init__.py` (empty), `migrations/0001_initial.py` (generated)
- Create: `apps/dashboard/integrations/tests/__init__.py` (empty), `tests/utils.py`, `tests/test_models.py`
- Modify: `e_store_primzel/settings/install_apps.py`

**Interfaces:**
- Produces: models `Integration`, `CustomScript`, `ConsentSettings` (with `ConsentSettings.current()`), `IntegrationEvent`, and the exception `AppendOnlyError`. Constants are listed in `constants.py` below. Test helpers: `TenantTestCase`, `make_user`, `grant(user, *codenames)`, `manager()`, `scripter()`, `script_data(**overrides)`, `set_feature(tenant, key, enabled)`.

- [ ] **Step 1: Write constants, app config and the test helpers**

`apps/dashboard/integrations/constants.py`:

```python
from django.utils.translation import gettext_lazy as _

FEATURE_CATALOG = 'integrations.catalog'
FEATURE_SCRIPTS = 'integrations.custom_scripts'

PERM_INTEGRATIONS = 'integrations.manage_integrations'
PERM_SCRIPTS = 'integrations.manage_custom_scripts'

PLACEMENT_HEAD, PLACEMENT_BODY_END = 'head', 'body_end'
PLACEMENTS = [(PLACEMENT_HEAD, _('In the page head')), (PLACEMENT_BODY_END, _('At the end of the page'))]

KIND_INLINE, KIND_SRC = 'inline', 'src'
KINDS = [(KIND_INLINE, _('Inline JavaScript')), (KIND_SRC, _('External script URL'))]

NECESSARY, ANALYTICS, MARKETING = 'necessary', 'analytics', 'marketing'
CONSENT_CATEGORIES = [(NECESSARY, _('Necessary (no consent needed)')), (ANALYTICS, _('Analytics')),
                      (MARKETING, _('Marketing'))]

MAX_SCRIPTS = 20
MAX_CODE_BYTES = 20 * 1024
MAX_HOSTS = 10
MAX_URL_LENGTH = 2048

DEFAULT_BANNER_TEXT = _('We use cookies to understand how our store is used and to show relevant ads. '
                        'Choose which cookies you allow.')
```

`apps/dashboard/integrations/apps.py`. URLs come in Task 9; for now the list is empty:

```python
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class IntegrationsConfig(OscarDashboardConfig):
    name = 'apps.dashboard.integrations'
    label = 'integrations'
    verbose_name = _('Integrations')
    namespace = 'integrations'
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        return self.post_process_urls([])
```

`apps/dashboard/integrations/tests/utils.py`:

```python
"""Helpers for integrations tests. All data is obviously fake (ACME-TEST)."""
from django.contrib.auth.models import Permission
from django.core.cache import cache

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, make_user  # noqa: F401


def grant(user, *codenames):
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename, content_type__app_label='integrations'))
    return type(user).objects.get(pk=user.pk)  # fresh instance: Django caches permissions per instance


def manager(username='acme-test-manager'):
    return grant(make_user(username, staff=True), 'manage_integrations')


def scripter(username='acme-test-scripter'):
    return grant(make_user(username, staff=True), 'manage_custom_scripts')


def script_data(**overrides):
    data = {'name': 'ACME-TEST Script', 'placement': 'body_end', 'kind': 'inline',
            'code': "console.log('ACME-TEST');", 'src_url': '', 'allowed_hosts': [],
            'consent_category': 'analytics', 'enabled': True}
    data.update(overrides)
    return data


def set_feature(tenant, key, enabled):
    """Per-store override of one entitlement, then drop cached entitlements and storefront config."""
    from apps.subscriptions.models import Entitlement, TenantEntitlementOverride
    TenantEntitlementOverride.objects.update_or_create(
        tenant=tenant, entitlement=Entitlement.objects.get(key=key),
        defaults={'enabled': enabled, 'limit': 0, 'unlimited': False, 'note': 'ACME-TEST'})
    cache.clear()
```

Add the app to `TENANT_APPS` in `e_store_primzel/settings/install_apps.py`, directly after `'apps.dashboard.banners.apps.BannersConfig',`:

```python
    'apps.dashboard.integrations.apps.IntegrationsConfig',
```

- [ ] **Step 2: Write the failing model tests**

`apps/dashboard/integrations/tests/test_models.py`:

```python
from apps.dashboard.integrations.models import (AppendOnlyError, ConsentSettings, CustomScript, Integration,
                                                IntegrationEvent)
from apps.dashboard.integrations.tests.utils import TenantTestCase


class IntegrationEventTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.event = IntegrationEvent.objects.create(action='integration_saved', object_type='integration',
                                                     object_id='ga4', actor_user_id=1, details={'fields': []})

    def test_save_of_existing_row_is_refused(self):
        self.event.action = 'edited'
        with self.assertRaises(AppendOnlyError):
            self.event.save()

    def test_delete_is_refused(self):
        with self.assertRaises(AppendOnlyError):
            self.event.delete()

    def test_queryset_update_and_delete_are_refused(self):
        with self.assertRaises(AppendOnlyError):
            IntegrationEvent.objects.update(action='edited')
        with self.assertRaises(AppendOnlyError):
            IntegrationEvent.objects.all().delete()
        self.assertEqual(IntegrationEvent.objects.get().action, 'integration_saved')


class ConsentSettingsTests(TenantTestCase):
    def test_current_returns_unsaved_defaults_without_writing(self):
        settings = ConsentSettings.current()
        self.assertIsNone(settings.pk)
        self.assertTrue(settings.banner_enabled)
        self.assertEqual(settings.consent_version, 1)
        self.assertEqual(ConsentSettings.objects.count(), 0)

    def test_current_returns_the_saved_row(self):
        ConsentSettings.objects.create(pk=1, banner_enabled=False)
        self.assertFalse(ConsentSettings.current().banner_enabled)


class DefaultsTests(TenantTestCase):
    def test_new_rows_start_at_version_1_and_disabled(self):
        integration = Integration.objects.create(provider='ga4')
        script = CustomScript.objects.create(name='ACME-TEST', placement='head', kind='inline', code='1;')
        self.assertEqual((integration.version, integration.enabled), (1, False))
        self.assertEqual((script.version, script.enabled), (1, False))
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_models`
Expected: FAIL with `ImportError` (models not defined).

- [ ] **Step 4: Implement models and generate the migration**

`apps/dashboard/integrations/models.py`:

```python
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import (CONSENT_CATEGORIES, DEFAULT_BANNER_TEXT, KIND_INLINE, KINDS,
                                                   NECESSARY, PLACEMENT_BODY_END, PLACEMENTS)


class Integration(models.Model):
    """One catalog provider for this store. `config` holds validated IDs only."""
    provider = models.CharField(max_length=40, unique=True)
    config = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')

    class Meta:
        permissions = [
            ('manage_integrations', _('Can manage storefront integrations and cookie consent')),
            ('manage_custom_scripts', _('Can manage custom storefront scripts')),
        ]


class CustomScript(models.Model):
    name = models.CharField(max_length=100)
    placement = models.CharField(max_length=10, choices=PLACEMENTS, default=PLACEMENT_BODY_END)
    kind = models.CharField(max_length=10, choices=KINDS, default=KIND_INLINE)
    code = models.TextField(blank=True)
    src_url = models.CharField(max_length=2048, blank=True)
    allowed_hosts = models.JSONField(default=list, blank=True)
    consent_category = models.CharField(max_length=10, choices=CONSENT_CATEGORIES, default=NECESSARY)
    enabled = models.BooleanField(default=False)
    display_order = models.PositiveIntegerField(default=0)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')


class ConsentSettings(models.Model):
    """At most one row (pk=1)."""
    banner_enabled = models.BooleanField(default=True)
    banner_text = models.CharField(max_length=500, default=DEFAULT_BANNER_TEXT)
    privacy_url = models.CharField(max_length=2048, blank=True)
    consent_version = models.PositiveIntegerField(default=1)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='integrations_consent_singleton')]

    @classmethod
    def current(cls):
        """The saved row, or unsaved defaults. Never writes: the storefront calls this."""
        return cls.objects.filter(pk=1).first() or cls()


class AppendOnlyError(Exception):
    pass


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError('IntegrationEvent rows cannot be changed')

    def delete(self):
        raise AppendOnlyError('IntegrationEvent rows cannot be deleted')


class IntegrationEvent(models.Model):
    """Audit trail. Field names and hashes only: never code, URLs, IDs or shopper data."""
    action = models.CharField(max_length=40)
    object_type = models.CharField(max_length=20)
    object_id = models.CharField(max_length=40, blank=True)
    actor_user_id = models.PositiveIntegerField(null=True, blank=True)  # not a FK: survives user deletion
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AppendOnlyQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError('IntegrationEvent rows cannot be changed')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError('IntegrationEvent rows cannot be deleted')
```

Generate the migration:

```bash
docker exec -w /src/backend/.claude/worktrees/storefront-integrations com.oscar.store python3 manage.py makemigrations integrations
```

Expected: `apps/dashboard/integrations/migrations/0001_initial.py` is created with the four models, the two permissions and the check constraint.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_models`
Expected: PASS (6 tests).

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/integrations e_store_primzel/settings/install_apps.py
git commit -m "feat(integrations): app scaffold, models and append-only audit events"
```

---

### Task 3: Provider catalog

**Files:**
- Create: `apps/dashboard/integrations/catalog.py`
- Test: `apps/dashboard/integrations/tests/test_catalog.py`

**Interfaces:**
- Consumes: `constants.ANALYTICS`, `constants.MARKETING`.
- Produces:
  - `Field(name: str, label: str, pattern: re.Pattern, help_text: str)`
  - `Provider(key, label, fields: tuple[Field], consent_category, script_sources, connect_sources, frame_sources, template)`. The `*_sources` fields are tuples of CSP source expressions.
  - `PROVIDERS: dict[str, Provider]`
  - `get(key) -> Provider | None` and `all_providers() -> list[Provider]` (in display order).
  - Provider keys: `ga4`, `gtm`, `meta_pixel`, `tiktok_pixel`, `hotjar`, `clarity`.

- [ ] **Step 1: Write the failing test**

`apps/dashboard/integrations/tests/test_catalog.py`:

```python
import re

from django.template.loader import get_template
from django.test import SimpleTestCase

from apps.dashboard.integrations import catalog

SOURCE = re.compile(r'(https|wss)://(\*\.)?[a-z0-9.-]+\.[a-z]{2,}')
GOOD = {'ga4': 'G-TEST0001', 'gtm': 'GTM-TEST01', 'meta_pixel': '1234567890123', 'tiktok_pixel': 'ACMETEST0000000000AB',
        'hotjar': '1234567', 'clarity': 'acmetest01'}
BAD = ['', ' G-TEST0001', 'G-TEST0001\n', "G-1');alert(1);//", '<script>', 'GTM-TEST01"', '../x']


class CatalogTests(SimpleTestCase):
    def test_v1_providers(self):
        self.assertEqual([p.key for p in catalog.all_providers()], list(GOOD))

    def test_each_provider_accepts_a_good_id_and_rejects_bad_ones(self):
        for provider in catalog.all_providers():
            field = provider.fields[0]
            with self.subTest(provider=provider.key):
                self.assertTrue(field.pattern.fullmatch(GOOD[provider.key]))
                for value in BAD:
                    self.assertIsNone(field.pattern.fullmatch(value), value)

    def test_sources_are_plain_csp_host_sources(self):
        for provider in catalog.all_providers():
            for source in provider.script_sources + provider.connect_sources + provider.frame_sources:
                with self.subTest(provider=provider.key, source=source):
                    self.assertTrue(SOURCE.fullmatch(source))

    def test_templates_exist(self):
        for provider in catalog.all_providers():
            get_template(provider.template)

    def test_unknown_key(self):
        self.assertIsNone(catalog.get('acme-test-unknown'))
```

`test_templates_exist` passes only after Task 7 adds the templates. Until then, run the other tests in this module by name.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_catalog`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement**

`apps/dashboard/integrations/catalog.py`:

```python
"""Providers the platform knows. Declared in code only: staff pick from this list and enter an ID."""
import re
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import ANALYTICS, MARKETING


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    pattern: re.Pattern
    help_text: str


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    fields: tuple
    consent_category: str
    script_sources: tuple
    connect_sources: tuple
    frame_sources: tuple
    template: str


def _field(name, label, pattern, help_text):
    # ASCII classes only; fullmatch is used everywhere, so no anchors are needed.
    return Field(name, label, re.compile(pattern), help_text)


_PROVIDERS = [
    Provider('ga4', _('Google Analytics 4'),
             (_field('measurement_id', _('Measurement ID'), r'G-[A-Z0-9]{4,12}', _('For example G-AB12CD34EF.')),),
             ANALYTICS,
             ('https://www.googletagmanager.com',),
             ('https://*.google-analytics.com', 'https://*.analytics.google.com', 'https://www.googletagmanager.com'),
             (),
             'integrations/providers/ga4.html'),
    # GTM can load any tag, including advertising ones, so it waits for marketing consent.
    Provider('gtm', _('Google Tag Manager'),
             (_field('container_id', _('Container ID'), r'GTM-[A-Z0-9]{4,10}', _('For example GTM-AB12CD3.')),),
             MARKETING,
             ('https://www.googletagmanager.com',),
             ('https://*.google-analytics.com', 'https://*.analytics.google.com', 'https://www.googletagmanager.com'),
             ('https://www.googletagmanager.com',),
             'integrations/providers/gtm.html'),
    Provider('meta_pixel', _('Meta Pixel'),
             (_field('pixel_id', _('Pixel ID'), r'[0-9]{10,20}', _('The numeric ID from Events Manager.')),),
             MARKETING,
             ('https://connect.facebook.net',),
             ('https://www.facebook.com', 'https://connect.facebook.net'),
             (),
             'integrations/providers/meta_pixel.html'),
    Provider('tiktok_pixel', _('TikTok Pixel'),
             (_field('pixel_id', _('Pixel ID'), r'[A-Z0-9]{20}', _('20 capital letters and digits.')),),
             MARKETING,
             ('https://analytics.tiktok.com',),
             ('https://analytics.tiktok.com',),
             (),
             'integrations/providers/tiktok_pixel.html'),
    Provider('hotjar', _('Hotjar'),
             (_field('site_id', _('Site ID'), r'[0-9]{5,10}', _('The numeric site ID.')),),
             ANALYTICS,
             ('https://static.hotjar.com', 'https://script.hotjar.com'),
             ('https://*.hotjar.com', 'https://*.hotjar.io', 'wss://*.hotjar.com'),
             ('https://vars.hotjar.com',),
             'integrations/providers/hotjar.html'),
    Provider('clarity', _('Microsoft Clarity'),
             (_field('project_id', _('Project ID'), r'[a-z0-9]{8,12}', _('Lowercase letters and digits.')),),
             ANALYTICS,
             ('https://www.clarity.ms', 'https://*.clarity.ms'),
             ('https://*.clarity.ms', 'https://c.bing.com'),
             (),
             'integrations/providers/clarity.html'),
]

PROVIDERS = {provider.key: provider for provider in _PROVIDERS}


def get(key):
    return PROVIDERS.get(key)


def all_providers():
    return list(_PROVIDERS)
```

- [ ] **Step 4: Run the tests to verify they pass, except the template one**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_catalog.CatalogTests.test_v1_providers apps.dashboard.integrations.tests.test_catalog.CatalogTests.test_each_provider_accepts_a_good_id_and_rejects_bad_ones apps.dashboard.integrations.tests.test_catalog.CatalogTests.test_sources_are_plain_csp_host_sources apps.dashboard.integrations.tests.test_catalog.CatalogTests.test_unknown_key`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/integrations/catalog.py apps/dashboard/integrations/tests/test_catalog.py
git commit -m "feat(integrations): provider catalog with ID formats and CSP sources"
```

---

### Task 4: Validators

**Files:**
- Create: `apps/dashboard/integrations/validators.py`
- Test: `apps/dashboard/integrations/tests/test_validators.py`

**Interfaces:**
- Consumes: `catalog.Provider`, and constants `MAX_CODE_BYTES`, `MAX_HOSTS`, `MAX_URL_LENGTH`.
- Produces (each raises `django.core.exceptions.ValidationError`):
  - `validate_provider_config(provider, config) -> dict`. Raises with an error dict keyed by field name.
  - `normalise_host(value) -> str`
  - `validate_hosts(values, required: bool) -> list[str]`
  - `host_allowed(host, patterns) -> bool` (does not raise)
  - `validate_src_url(url, hosts) -> str`
  - `validate_code(code) -> str`
  - `validate_name(value) -> str`
  - `validate_banner_text(value) -> str`
  - `validate_privacy_url(value) -> str`

- [ ] **Step 1: Write the failing test**

`apps/dashboard/integrations/tests/test_validators.py`:

```python
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from apps.dashboard.integrations import catalog, validators as v


class ProviderConfigTests(SimpleTestCase):
    def setUp(self):
        self.ga4 = catalog.get('ga4')

    def test_valid(self):
        self.assertEqual(v.validate_provider_config(self.ga4, {'measurement_id': 'G-TEST0001'}),
                         {'measurement_id': 'G-TEST0001'})

    def test_bad_value_is_keyed_by_field(self):
        with self.assertRaises(ValidationError) as caught:
            v.validate_provider_config(self.ga4, {'measurement_id': "G-1');alert(1)//"})
        self.assertIn('measurement_id', caught.exception.message_dict)

    def test_extra_or_missing_keys_or_non_dict(self):
        for config in ({}, {'measurement_id': 'G-TEST0001', 'extra': 'x'}, ['G-TEST0001'], None,
                       {'measurement_id': 12345}):
            with self.subTest(config=config), self.assertRaises(ValidationError):
                v.validate_provider_config(self.ga4, config)


class HostTests(SimpleTestCase):
    def test_normalises(self):
        self.assertEqual(v.normalise_host(' Widget.Example.Test '), 'widget.example.test')
        self.assertEqual(v.normalise_host('*.example.test'), '*.example.test')
        self.assertEqual(v.normalise_host('bücher.example.test'), 'xn--bcher-kva.example.test')

    def test_rejects(self):
        for value in ('', 'localhost', '*.test', '*', '*.*.example.test', 'example.test:443', 'https://example.test',
                      '127.0.0.1', '[::1]', 'exa mple.test', '-bad.example.test', 'example.test/path',
                      'a' * 64 + '.example.test', None, 7):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.normalise_host(value)

    def test_list_rules(self):
        self.assertEqual(v.validate_hosts([], required=False), [])
        self.assertEqual(v.validate_hosts(['a.example.test', 'A.example.test'], required=True), ['a.example.test'])
        with self.assertRaises(ValidationError):
            v.validate_hosts([], required=True)
        with self.assertRaises(ValidationError):
            v.validate_hosts(['h{}.example.test'.format(i) for i in range(11)], required=False)
        with self.assertRaises(ValidationError):
            v.validate_hosts('a.example.test', required=False)

    def test_host_allowed(self):
        self.assertTrue(v.host_allowed('cdn.example.test', ['cdn.example.test']))
        self.assertTrue(v.host_allowed('a.cdn.example.test', ['*.cdn.example.test']))
        self.assertFalse(v.host_allowed('cdn.example.test', ['*.cdn.example.test']))
        self.assertFalse(v.host_allowed('evilcdn.example.test', ['*.cdn.example.test']))
        self.assertFalse(v.host_allowed('cdn.example.test.evil.test', ['cdn.example.test']))


class SrcUrlTests(SimpleTestCase):
    HOSTS = ['cdn.example.test']

    def test_valid(self):
        url = 'https://cdn.example.test/widget.js?v=1'
        self.assertEqual(v.validate_src_url(url, self.HOSTS), url)
        self.assertEqual(v.validate_src_url('https://cdn.example.test:443/w.js', self.HOSTS),
                         'https://cdn.example.test:443/w.js')

    def test_rejects(self):
        for url in ('http://cdn.example.test/w.js', 'https://other.example.test/w.js', '//cdn.example.test/w.js',
                    'https://user:pw@cdn.example.test/w.js', 'https://cdn.example.test:8443/w.js',
                    'https://127.0.0.1/w.js', ' https://cdn.example.test/w.js', 'https://cdn.example.test/w.js\n',
                    'https://cdn.example.test\\@evil.test/w.js', 'javascript:alert(1)', 'data:text/javascript,1',
                    'https://cdn.example.test/' + 'a' * 2048, '', None):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                v.validate_src_url(url, self.HOSTS)


class CodeTests(SimpleTestCase):
    def test_valid_is_returned_unchanged(self):
        code = "  window.acmeTest = 1;\n"
        self.assertEqual(v.validate_code(code), code)

    def test_rejects(self):
        for code in ('', '   ', '</script><img src=x onerror=alert(1)>', '</SCRIPT >', '<script>1</script>',
                     '<!-- x', 'a\x00b', 'x' * (20 * 1024 + 1), None):
            with self.subTest(code=(code or '')[:20]), self.assertRaises(ValidationError):
                v.validate_code(code)

    def test_limit_counts_bytes(self):
        v.validate_code('x' * (20 * 1024))
        with self.assertRaises(ValidationError):
            v.validate_code('é' * (10 * 1024 + 1))  # 2 bytes each


class TextTests(SimpleTestCase):
    def test_name(self):
        self.assertEqual(v.validate_name('  ACME-TEST  '), 'ACME-TEST')
        for value in ('', ' ', 'a' * 101, 'a\nb', None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_name(value)

    def test_banner_text(self):
        self.assertEqual(v.validate_banner_text('ACME-TEST cookies'), 'ACME-TEST cookies')
        for value in ('', 'a' * 501, None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_banner_text(value)

    def test_privacy_url(self):
        for value in ('', '/privacy/', 'https://example.test/privacy'):
            with self.subTest(value=value):
                self.assertEqual(v.validate_privacy_url(value), value)
        for value in ('javascript:alert(1)', '//evil.test', 'http://example.test', '/a\\b', 'https://u@example.test',
                      'privacy', '/a b', None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                v.validate_privacy_url(value)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_validators`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement**

`apps/dashboard/integrations/validators.py`:

```python
"""Every rule for staff input. Services call these before saving and again before rendering."""
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from apps.dashboard.integrations.constants import MAX_CODE_BYTES, MAX_HOSTS, MAX_URL_LENGTH

_LABEL = r'(?!-)[a-z0-9-]{1,63}(?<!-)'
_HOST = re.compile(_LABEL + r'(?:\.' + _LABEL + r')+')
_NUMERIC_HOST = re.compile(r'[0-9.]+')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
FORBIDDEN_IN_CODE = ('<script', '</script', '<!--')


def validate_provider_config(provider, config):
    names = [field.name for field in provider.fields]
    if not isinstance(config, dict) or sorted(config) != sorted(names):
        raise ValidationError({names[0]: [_('Enter the %(label)s.') % {'label': provider.fields[0].label}]})
    errors, cleaned = {}, {}
    for field in provider.fields:
        value = config[field.name]
        if isinstance(value, str) and field.pattern.fullmatch(value):
            cleaned[field.name] = value
        else:
            errors[field.name] = [_('This is not a valid %(label)s. %(help)s')
                                  % {'label': field.label, 'help': field.help_text}]
    if errors:
        raise ValidationError(errors)
    return cleaned


def normalise_host(value):
    if not isinstance(value, str):
        raise ValidationError(_('Enter a host name.'))
    host = value.strip().lower()
    wildcard = host.startswith('*.')
    bare = host[2:] if wildcard else host
    try:
        bare = bare.encode('idna').decode('ascii')
    except UnicodeError:
        raise ValidationError(_('"%(host)s" is not a valid host name.') % {'host': value})
    if not _HOST.fullmatch(bare) or _NUMERIC_HOST.fullmatch(bare) or (wildcard and bare.count('.') < 1):
        raise ValidationError(_('"%(host)s" is not a valid host name. Use a name such as cdn.example.com '
                                'or *.example.com, without https:// or a path.') % {'host': value})
    return ('*.' if wildcard else '') + bare


def validate_hosts(values, required):
    if not isinstance(values, list):
        raise ValidationError(_('Enter one host per line.'))
    hosts = []
    for value in values:
        host = normalise_host(value)
        if host not in hosts:
            hosts.append(host)
    if required and not hosts:
        raise ValidationError(_('List the host the script loads from.'))
    if len(hosts) > MAX_HOSTS:
        raise ValidationError(_('List at most %(max)s hosts.') % {'max': MAX_HOSTS})
    return hosts


def host_allowed(host, patterns):
    for pattern in patterns:
        if pattern.startswith('*.'):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return True
        elif host == pattern:
            return True
    return False


def validate_src_url(url, hosts):
    message = _('Enter an https:// address on one of the allowed hosts.')
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH or url != url.strip() \
            or _CONTROL.search(url) or '\\' in url or ' ' in url:
        raise ValidationError(message)
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ValidationError(message)
    if parts.scheme != 'https' or '@' in parts.netloc or port not in (None, 443) or not parts.hostname:
        raise ValidationError(message)
    try:
        host = normalise_host(parts.hostname)
    except ValidationError:
        raise ValidationError(message)
    if not host_allowed(host, hosts):
        raise ValidationError(message)
    return url


def validate_code(code):
    if not isinstance(code, str) or not code.strip():
        raise ValidationError(_('Enter the JavaScript to run.'))
    if len(code.encode('utf-8')) > MAX_CODE_BYTES:
        raise ValidationError(_('Scripts can be at most 20 KB.'))
    if '\x00' in code:
        raise ValidationError(_('The script contains characters that are not allowed.'))
    lowered = code.lower()
    if any(token in lowered for token in FORBIDDEN_IN_CODE):
        raise ValidationError(_('Paste JavaScript only, without <script> tags or HTML comments.'))
    return code


def validate_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100 or _CONTROL.search(value):
        raise ValidationError(_('Enter a name of up to 100 characters.'))
    return value.strip()


def validate_banner_text(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 500:
        raise ValidationError(_('Enter up to 500 characters.'))
    return value.strip()


def validate_privacy_url(value):
    message = _('Enter an https:// address or a path on this store, such as /privacy/.')
    if not isinstance(value, str):
        raise ValidationError(message)
    if value == '':
        return value
    if value != value.strip() or _CONTROL.search(value) or '\\' in value or ' ' in value \
            or len(value) > MAX_URL_LENGTH:
        raise ValidationError(message)
    if value.startswith('/'):
        if value.startswith('//'):
            raise ValidationError(message)
        return value
    parts = urlsplit(value)
    if parts.scheme != 'https' or not parts.hostname or '@' in parts.netloc:
        raise ValidationError(message)
    return value
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_validators`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/integrations/validators.py apps/dashboard/integrations/tests/test_validators.py
git commit -m "feat(integrations): input validators for IDs, hosts, script URLs and code"
```

---

### Task 5: Services (writes, audit, storefront reads)

**Files:**
- Create: `apps/dashboard/integrations/services.py`
- Create: `apps/dashboard/integrations/zones.py`. Only the constants for now; `zone_for` comes in Task 6.
- Modify: `e_store_primzel/settings/logging.py` (add the `primzel.integrations` logger)
- Test: `apps/dashboard/integrations/tests/test_services.py`

**Interfaces:**
- Consumes: models, `catalog`, `validators`, constants, `apps.subscriptions.guards.require_feature(tenant, key)`, `apps.subscriptions.resolver.has_feature(tenant, key)`, `apps.dashboard.ajax.{ActionError, ConflictError, InvalidData}`.
- Produces:
  - `zones.GENERAL`, `zones.CHECKOUT`, `zones.PAYMENT`, `zones.DASHBOARD` (strings)
  - `services.StaleError(ConflictError)`
  - `services.require(user, perm) -> None`. Raises `PermissionDenied` and records a `denied` event.
  - `services.save_integration(provider_key, data: {'enabled': bool, 'config': dict}, version, user) -> Integration`
  - `services.create_script(data, user, acknowledged) -> CustomScript`
  - `services.update_script(script_id, version, data, user, acknowledged) -> CustomScript`
  - `services.delete_script(script_id, version, user) -> None`
  - `services.save_consent(data: {'banner_enabled', 'banner_text', 'privacy_url', 'reprompt'}, version, user) -> ConsentSettings`
  - `services.cache_key() -> str` and `services.stored_config() -> dict`
  - `services.ActiveTags(integrations: tuple[(Provider, dict)], scripts: tuple[dict], consent: dict)` with property `has_any`
  - `services.EMPTY_TAGS`
  - `services.active_tags(tenant, zone) -> ActiveTags`
  - A script row dict has the keys `id`, `placement`, `kind`, `code`, `src_url`, `allowed_hosts`, `consent_category`.
  - The consent dict has the keys `banner_enabled`, `banner_text`, `privacy_url`, `consent_version`.
  - A `version` argument may be `None`, `''` or an int-like value. `None` and `''` mean "never saved".

- [ ] **Step 1: Write the zone constants and the logger**

`apps/dashboard/integrations/zones.py`:

```python
"""Which kind of page a request is, and so which tags may run on it."""
GENERAL = 'general'      # catalogue, basket, CMS pages: catalog tags and custom scripts
CHECKOUT = 'checkout'    # checkout steps, account, login: catalog tags only
PAYMENT = 'payment'      # payment forms and gateway callbacks: nothing
DASHBOARD = 'dashboard'  # dashboard and admin: nothing, and no CSP header
```

In `e_store_primzel/settings/logging.py`, add this entry under `'loggers'`, after `'primzel.subscriptions'`:

```python
        # CSP violation reports and skipped integration rows (ids only, no content).
        'primzel.integrations': {
            'handlers': ['console', 'logstash'],
            'level': 'INFO',
            'propagate': False,
        },
```

- [ ] **Step 2: Write the failing tests**

`apps/dashboard/integrations/tests/test_services.py`:

```python
import hashlib

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.integrations import services, zones
from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent
from apps.dashboard.integrations.tests.utils import (TenantTestCase, make_user, manager, script_data, scripter,
                                                     set_feature)
from apps.subscriptions.guards import FeatureDisabled

GA4 = {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}


class PermissionTests(TenantTestCase):
    def test_every_write_denies_users_without_the_permission(self):
        plain_staff = make_user('acme-test-staff', staff=True)
        inactive = manager('acme-test-inactive')
        inactive.is_active = False
        inactive.save()
        not_staff = manager('acme-test-not-staff')
        not_staff.is_staff = False
        not_staff.save()
        script = CustomScript.objects.create(name='ACME-TEST', code='1;')
        integrations_only = manager('acme-test-integrations-only')
        scripts_only = scripter('acme-test-scripts-only')
        cases = [
            (lambda u: services.save_integration('ga4', GA4, None, u), [plain_staff, inactive, not_staff, scripts_only]),
            (lambda u: services.save_consent({'banner_enabled': True, 'banner_text': 'x', 'privacy_url': '',
                                              'reprompt': False}, None, u), [plain_staff, scripts_only]),
            (lambda u: services.create_script(script_data(), u, True), [plain_staff, integrations_only]),
            (lambda u: services.update_script(script.pk, 1, script_data(), u, True), [plain_staff, integrations_only]),
            (lambda u: services.delete_script(script.pk, 1, u), [plain_staff, integrations_only]),
        ]
        for call, users in cases:
            for user in users + [None, AnonymousUser()]:
                with self.subTest(user=getattr(user, 'username', user)), self.assertRaises(PermissionDenied):
                    call(user)
        self.assertEqual(Integration.objects.count(), 0)
        self.assertEqual(CustomScript.objects.get().version, 1)
        self.assertTrue(IntegrationEvent.objects.filter(action='denied').exists())

    def test_entitlement_off_blocks_writes(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        with self.assertRaises(FeatureDisabled):
            services.save_integration('ga4', GA4, None, manager())
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        with self.assertRaises(FeatureDisabled):
            services.create_script(script_data(), scripter(), True)


class IntegrationWriteTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.user = manager()

    def test_create_then_update_bumps_version_and_audits(self):
        row = services.save_integration('ga4', GA4, None, self.user)
        self.assertEqual((row.version, row.enabled, row.config), (1, True, {'measurement_id': 'G-TEST0001'}))
        row = services.save_integration('ga4', {'enabled': False, 'config': GA4['config']}, 1, self.user)
        self.assertEqual(row.version, 2)
        events = list(IntegrationEvent.objects.filter(action='integration_saved').order_by('pk'))
        self.assertEqual([e.details['fields'] for e in events], [['config', 'enabled'], ['enabled']])
        self.assertNotIn('G-TEST0001', str([e.details for e in events]))

    def test_stale_version(self):
        services.save_integration('ga4', GA4, None, self.user)
        for version in (None, '', 0, 2, 'x'):
            with self.subTest(version=version), self.assertRaises(services.StaleError):
                services.save_integration('ga4', GA4, version, self.user)

    def test_invalid_id_is_keyed_by_field(self):
        with self.assertRaises(InvalidData) as caught:
            services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'nope'}}, None, self.user)
        self.assertIn('measurement_id', caught.exception.errors)

    def test_disabled_with_blank_id_saves_empty_config(self):
        row = services.save_integration('ga4', {'enabled': False, 'config': {'measurement_id': ''}}, None, self.user)
        self.assertEqual(row.config, {})

    def test_unknown_provider(self):
        with self.assertRaises(Integration.DoesNotExist):
            services.save_integration('acme-test-unknown', GA4, None, self.user)


class ScriptWriteTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.user = scripter()

    def test_create_requires_acknowledgement(self):
        with self.assertRaises(InvalidData) as caught:
            services.create_script(script_data(), self.user, False)
        self.assertIn('acknowledge', caught.exception.errors)

    def test_create_audits_hash_not_code(self):
        script = services.create_script(script_data(), self.user, True)
        event = IntegrationEvent.objects.get(action='script_created')
        self.assertEqual(event.object_id, str(script.pk))
        self.assertEqual(event.details['content_sha256'], hashlib.sha256(script.code.encode()).hexdigest())
        self.assertNotIn('ACME-TEST', str(event.details))

    def test_field_errors(self):
        bad = script_data(name='', kind='src', src_url='http://cdn.example.test/w.js', allowed_hosts=['cdn.example.test'],
                          placement='footer', consent_category='other')
        with self.assertRaises(InvalidData) as caught:
            services.create_script(bad, self.user, True)
        self.assertEqual(set(caught.exception.errors), {'name', 'src_url', 'placement', 'consent_category'})

    def test_src_script_clears_code_and_needs_a_host(self):
        script = services.create_script(script_data(kind='src', code='ignored;',
                                                    src_url='https://cdn.example.test/w.js',
                                                    allowed_hosts=['cdn.example.test']), self.user, True)
        self.assertEqual(script.code, '')
        with self.assertRaises(InvalidData) as caught:
            services.create_script(script_data(kind='src', src_url='https://cdn.example.test/w.js'), self.user, True)
        self.assertIn('allowed_hosts', caught.exception.errors)

    def test_limit(self):
        CustomScript.objects.bulk_create([CustomScript(name='ACME-TEST', code='1;') for _ in range(20)])
        with self.assertRaises(ActionError):
            services.create_script(script_data(), self.user, True)

    def test_update_and_delete_check_version(self):
        script = services.create_script(script_data(), self.user, True)
        with self.assertRaises(services.StaleError):
            services.update_script(script.pk, 2, script_data(name='ACME-TEST 2'), self.user, True)
        script = services.update_script(script.pk, 1, script_data(name='ACME-TEST 2'), self.user, True)
        self.assertEqual((script.name, script.version), ('ACME-TEST 2', 2))
        with self.assertRaises(services.StaleError):
            services.delete_script(script.pk, 1, self.user)
        services.delete_script(script.pk, 2, self.user)
        self.assertFalse(CustomScript.objects.exists())
        self.assertTrue(IntegrationEvent.objects.filter(action='script_deleted').exists())


class ConsentWriteTests(TenantTestCase):
    def test_save_and_reprompt(self):
        user = manager()
        data = {'banner_enabled': True, 'banner_text': 'ACME-TEST cookies', 'privacy_url': '/privacy/',
                'reprompt': False}
        consent = services.save_consent(data, None, user)
        self.assertEqual((consent.version, consent.consent_version), (1, 1))
        consent = services.save_consent(dict(data, reprompt=True), 1, user)
        self.assertEqual((consent.version, consent.consent_version), (2, 2))
        with self.assertRaises(InvalidData) as caught:
            services.save_consent(dict(data, privacy_url='javascript:alert(1)'), 2, user)
        self.assertIn('privacy_url', caught.exception.errors)


class ActiveTagsTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        services.save_integration('ga4', GA4, None, manager())
        self.script = services.create_script(script_data(), scripter(), True)

    def test_zones(self):
        general = services.active_tags(self.tenant, zones.GENERAL)
        self.assertEqual([p.key for p, _ in general.integrations], ['ga4'])
        self.assertEqual([s['id'] for s in general.scripts], [self.script.pk])
        checkout = services.active_tags(self.tenant, zones.CHECKOUT)
        self.assertEqual(([p.key for p, _ in checkout.integrations], checkout.scripts), (['ga4'], ()))
        for zone in (zones.PAYMENT, zones.DASHBOARD):
            with self.subTest(zone=zone):
                self.assertFalse(services.active_tags(self.tenant, zone).has_any)

    def test_entitlements_off_render_nothing(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        self.assertFalse(services.active_tags(self.tenant, zones.GENERAL).has_any)

    def test_rows_invalid_at_render_time_are_skipped(self):
        Integration.objects.filter(provider='ga4').update(config={'measurement_id': '<bad>'})
        CustomScript.objects.filter(pk=self.script.pk).update(code='</script>')
        cache.clear()
        with self.assertLogs('primzel.integrations', 'WARNING'):
            self.assertFalse(services.active_tags(self.tenant, zones.GENERAL).has_any)

    def test_cache_is_per_schema_and_cleared_on_write(self):
        self.assertEqual(services.cache_key(), 'integrations:v1:{}'.format(connection.schema_name))
        services.active_tags(self.tenant, zones.GENERAL)
        self.assertIsNotNone(cache.get(services.cache_key()))
        services.save_integration('ga4', {'enabled': False, 'config': GA4['config']}, 1, manager('acme-test-m2'))
        self.assertIsNone(cache.get(services.cache_key()))
        self.assertEqual(services.active_tags(self.tenant, zones.GENERAL).integrations, ())

    def test_consent_defaults_without_a_row(self):
        self.assertFalse(ConsentSettings.objects.exists())
        consent = services.active_tags(self.tenant, zones.GENERAL).consent
        self.assertEqual((consent['banner_enabled'], consent['consent_version']), (True, 1))
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_services`
Expected: FAIL with `ImportError` (`services` missing).

- [ ] **Step 4: Implement**

`apps/dashboard/integrations/services.py`:

```python
"""Reads and writes for storefront integrations. Views stay thin; every rule lives here.

Every write: checks the user's permission (again, after the view), the store's entitlement, and the version the
page last saw (409 on mismatch); validates; bumps the version; records an IntegrationEvent; clears the cache.
"""
import hashlib
import logging
from dataclasses import dataclass

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils.translation import gettext as _, gettext_lazy
from django_tenants.utils import get_public_schema_name

from apps.dashboard.ajax import ActionError, ConflictError, InvalidData
from apps.dashboard.integrations import catalog, validators, zones
from apps.dashboard.integrations.constants import (CONSENT_CATEGORIES, FEATURE_CATALOG, FEATURE_SCRIPTS, KIND_INLINE,
                                                   KIND_SRC, KINDS, MAX_SCRIPTS, PERM_INTEGRATIONS, PERM_SCRIPTS,
                                                   PLACEMENTS)
from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent
from apps.subscriptions.guards import require_feature
from apps.subscriptions.resolver import has_feature

audit_logger = logging.getLogger('primzel.audit')
logger = logging.getLogger('primzel.integrations')

CACHE_SECONDS = 300
SCRIPT_FIELDS = ('name', 'placement', 'kind', 'code', 'src_url', 'allowed_hosts', 'consent_category', 'enabled')


class StaleError(ConflictError):
    message = gettext_lazy('Changed by someone else. Reload to see their version; your changes were not saved.')


# ---------- audit and checks ----------

def _record(action, user, object_type, object_id='', **details):
    user_id = getattr(user, 'pk', None)
    IntegrationEvent.objects.create(action=action, object_type=object_type, object_id=str(object_id),
                                    actor_user_id=user_id, details=details)
    audit_logger.info('integrations_audit action=%s object=%s:%s user_id=%s schema=%s', action, object_type,
                      object_id or '-', user_id, connection.schema_name)


def require(user, perm):
    """Data-layer authorisation, in addition to the views': deny unless active staff with the permission."""
    allowed = (user is not None and user.is_authenticated and user.is_active and user.is_staff
               and user.has_perm(perm))
    if not allowed:
        _record('denied', user if getattr(user, 'is_authenticated', False) else None, 'permission', '',
                permission=perm)
        raise PermissionDenied


def _parse_version(value):
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise StaleError()


def _check_version(obj, version):
    """`obj` is None when no row exists yet; then the page must not have sent a version."""
    version = _parse_version(version)
    if obj is None:
        if version is not None:
            raise StaleError()
    elif version != obj.version:
        raise StaleError()


def _sha256(text):
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def cache_key():
    return 'integrations:v1:{}'.format(connection.schema_name)


def _invalidate():
    cache.delete(cache_key())


def _changed(obj, values):
    return sorted(name for name, value in values.items() if obj.pk is None or getattr(obj, name) != value)


# ---------- catalog integrations ----------

def save_integration(provider_key, data, version, user):
    require(user, PERM_INTEGRATIONS)
    require_feature(connection.tenant, FEATURE_CATALOG)
    provider = catalog.get(provider_key)
    if provider is None:
        raise Integration.DoesNotExist
    enabled = bool(data.get('enabled'))
    submitted = data.get('config') if isinstance(data.get('config'), dict) else {}
    raw = {field.name: submitted.get(field.name, '') for field in provider.fields}
    if enabled or any(raw.values()):
        try:
            config = validators.validate_provider_config(provider, raw)
        except ValidationError as error:
            raise InvalidData(error.message_dict)
    else:
        config = {}
    try:
        with transaction.atomic():
            obj = Integration.objects.select_for_update().filter(provider=provider.key).first()
            _check_version(obj, version)
            obj = obj or Integration(provider=provider.key, version=0)
            fields = _changed(obj, {'enabled': enabled, 'config': config})
            obj.enabled, obj.config, obj.updated_by = enabled, config, user
            obj.version += 1
            obj.save()
            _record('integration_saved', user, 'integration', provider.key, fields=fields)
    except IntegrityError:  # two first saves at once
        raise StaleError()
    _invalidate()
    return obj


# ---------- custom scripts ----------

def _clean_script(data):
    errors, cleaned = {}, {}

    def run(field, fn):
        try:
            cleaned[field] = fn()
        except ValidationError as error:
            errors[field] = error.messages

    def choice(field, choices):
        value = data.get(field)
        if value not in dict(choices):
            raise ValidationError(_('Select a valid choice.'))
        return value

    run('name', lambda: validators.validate_name(data.get('name')))
    run('placement', lambda: choice('placement', PLACEMENTS))
    run('kind', lambda: choice('kind', KINDS))
    run('consent_category', lambda: choice('consent_category', CONSENT_CATEGORIES))
    kind = cleaned.get('kind')
    run('allowed_hosts', lambda: validators.validate_hosts(data.get('allowed_hosts', []), required=kind == KIND_SRC))
    if kind == KIND_INLINE:
        run('code', lambda: validators.validate_code(data.get('code')))
        cleaned['src_url'] = ''
    elif kind == KIND_SRC:
        cleaned['code'] = ''
        if 'allowed_hosts' in cleaned:
            run('src_url', lambda: validators.validate_src_url(data.get('src_url'), cleaned['allowed_hosts']))
    cleaned['enabled'] = bool(data.get('enabled'))
    if errors:
        raise InvalidData(errors)
    return cleaned


def _check_acknowledged(acknowledged):
    if not acknowledged:
        raise InvalidData({'acknowledge': [_('Confirm that you understand this code runs in shoppers\' browsers.')]})


def _script_write_checks(user, data, acknowledged):
    require(user, PERM_SCRIPTS)
    require_feature(connection.tenant, FEATURE_SCRIPTS)
    cleaned = _clean_script(data)
    _check_acknowledged(acknowledged)
    return cleaned


def create_script(data, user, acknowledged):
    cleaned = _script_write_checks(user, data, acknowledged)
    with transaction.atomic():
        # Lock the existing rows so two creates can't both pass the limit.
        if len(list(CustomScript.objects.select_for_update().values_list('pk', flat=True))) >= MAX_SCRIPTS:
            raise ActionError(_('A store can have at most %(max)s custom scripts.') % {'max': MAX_SCRIPTS})
        script = CustomScript(updated_by=user, version=1, **cleaned)
        script.save()
        _record('script_created', user, 'script', script.pk, fields=sorted(cleaned),
                content_sha256=_sha256(script.code or script.src_url))
    _invalidate()
    return script


def update_script(script_id, version, data, user, acknowledged):
    cleaned = _script_write_checks(user, data, acknowledged)
    with transaction.atomic():
        script = CustomScript.objects.select_for_update().get(pk=script_id)
        _check_version(script, version)
        fields = _changed(script, cleaned)
        for name, value in cleaned.items():
            setattr(script, name, value)
        script.updated_by = user
        script.version += 1
        script.save()
        _record('script_updated', user, 'script', script.pk, fields=fields,
                content_sha256=_sha256(script.code or script.src_url))
    _invalidate()
    return script


def delete_script(script_id, version, user):
    require(user, PERM_SCRIPTS)
    require_feature(connection.tenant, FEATURE_SCRIPTS)
    with transaction.atomic():
        script = CustomScript.objects.select_for_update().get(pk=script_id)
        _check_version(script, version)
        digest = _sha256(script.code or script.src_url)
        script.delete()
        _record('script_deleted', user, 'script', script_id, content_sha256=digest)
    _invalidate()


# ---------- consent ----------

def save_consent(data, version, user):
    require(user, PERM_INTEGRATIONS)
    require_feature(connection.tenant, FEATURE_CATALOG)
    errors, cleaned = {}, {'banner_enabled': bool(data.get('banner_enabled'))}
    for field, fn in (('banner_text', validators.validate_banner_text),
                      ('privacy_url', validators.validate_privacy_url)):
        try:
            cleaned[field] = fn(data.get(field))
        except ValidationError as error:
            errors[field] = error.messages
    if errors:
        raise InvalidData(errors)
    try:
        with transaction.atomic():
            obj = ConsentSettings.objects.select_for_update().filter(pk=1).first()
            _check_version(obj, version)
            obj = obj or ConsentSettings(pk=1, version=0, consent_version=1)
            fields = _changed(obj, cleaned)
            for name, value in cleaned.items():
                setattr(obj, name, value)
            if data.get('reprompt') and obj.version:
                obj.consent_version += 1
                fields.append('consent_version')
            obj.updated_by = user
            obj.version += 1
            obj.save()
            _record('consent_saved', user, 'consent', 1, fields=fields)
    except IntegrityError:
        raise StaleError()
    _invalidate()
    return obj


# ---------- storefront reads ----------

def _consent_dict(consent):
    return {'banner_enabled': consent.banner_enabled, 'banner_text': str(consent.banner_text),
            'privacy_url': consent.privacy_url, 'consent_version': consent.consent_version}


def stored_config():
    """Enabled rows for this store, cached per schema. Not yet filtered by entitlement or zone."""
    key = cache_key()
    value = cache.get(key)
    if value is None:
        value = {
            'integrations': [{'id': row.pk, 'provider': row.provider, 'config': row.config}
                             for row in Integration.objects.filter(enabled=True).order_by('provider')],
            'scripts': [{'id': s.pk, 'placement': s.placement, 'kind': s.kind, 'code': s.code, 'src_url': s.src_url,
                         'allowed_hosts': s.allowed_hosts, 'consent_category': s.consent_category}
                        for s in CustomScript.objects.filter(enabled=True).order_by('display_order', 'pk')],
            'consent': _consent_dict(ConsentSettings.current()),
        }
        cache.set(key, value, CACHE_SECONDS)
    return value


@dataclass(frozen=True)
class ActiveTags:
    integrations: tuple  # of (Provider, validated config dict)
    scripts: tuple       # of script dicts
    consent: dict

    @property
    def has_any(self):
        return bool(self.integrations or self.scripts)


EMPTY_TAGS = ActiveTags((), (), _consent_dict(ConsentSettings()))


def _valid_script(row):
    hosts = validators.validate_hosts(row['allowed_hosts'], required=row['kind'] == KIND_SRC)
    if row['kind'] == KIND_INLINE:
        validators.validate_code(row['code'])
    elif row['kind'] == KIND_SRC:
        validators.validate_src_url(row['src_url'], hosts)
    else:
        raise ValidationError('kind')
    return dict(row, allowed_hosts=hosts)


def active_tags(tenant, zone):
    """What may render on a page of this zone: entitlement, zone and a fresh validation of every row."""
    if tenant is None or tenant.schema_name == get_public_schema_name() or zone not in (zones.GENERAL, zones.CHECKOUT):
        return EMPTY_TAGS
    data = stored_config()
    integrations, scripts = [], []
    if has_feature(tenant, FEATURE_CATALOG):
        for row in data['integrations']:
            provider = catalog.get(row['provider'])
            try:
                if provider is None:
                    raise ValidationError('unknown provider')
                integrations.append((provider, validators.validate_provider_config(provider, row['config'])))
            except ValidationError:
                logger.warning('integration_skipped id=%s schema=%s', row['id'], connection.schema_name)
    if zone == zones.GENERAL and has_feature(tenant, FEATURE_SCRIPTS):
        for row in data['scripts']:
            try:
                scripts.append(_valid_script(row))
            except ValidationError:
                logger.warning('custom_script_skipped id=%s schema=%s', row['id'], connection.schema_name)
    return ActiveTags(tuple(integrations), tuple(scripts), data['consent'])
```

Two details the tests rely on:
- `create_script` builds `CustomScript(**cleaned)`, and `cleaned` contains exactly `SCRIPT_FIELDS`. A field that failed validation never gets this far, because `_clean_script` raises `InvalidData` first.
- In `save_consent`, `reprompt` only bumps `consent_version` when a row already exists. `obj.version` is `0` for a new row.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_services`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/integrations e_store_primzel/settings/logging.py
git commit -m "feat(integrations): services with permission, entitlement and version checks, audit and render reads"
```

---

### Task 6: Zones, CSP header and violation reports

**Files:**
- Modify: `apps/dashboard/integrations/zones.py` (add `zone_for`)
- Create: `apps/dashboard/integrations/csp.py`, `middleware.py`, `report.py`
- Modify: `e_store_primzel/settings/base.py` (CSP settings), `e_store_primzel/settings/middleware.py`, `e_store_primzel/urls.py`
- Test: `apps/dashboard/integrations/tests/test_zones.py`, `tests/test_csp.py`

**Interfaces:**
- Consumes: `services.ActiveTags`, `services.EMPTY_TAGS`, `apps.subscriptions.paths.dashboard_root()`, `admin_root()`.
- Produces:
  - `zones.zone_for(request, flatpage=False) -> str`, plus `zones.GENERAL_URL_NAMES` and `zones.PAYMENT_URL_NAMES`
  - `csp.new_nonce() -> str`, `csp.header_name() -> str`, `csp.build_policy(nonce, zone, tags) -> str`
  - `middleware.IntegrationsCspMiddleware`. It sets `request.csp_nonce` and reads `request.integrations_zone` and `request.integrations_tags` if a template tag set them.
  - The URL name `csp-report`.
  - Settings `INTEGRATIONS_CSP_MODE`, `INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES` and `INTEGRATIONS_CSP_PAYMENT_SOURCES`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/integrations/tests/test_zones.py`:

```python
from django.test import RequestFactory, SimpleTestCase
from django.urls import URLResolver, get_resolver, resolve, reverse

from apps.dashboard.integrations import zones


def all_view_names(resolver=None, prefix=''):
    resolver = resolver or get_resolver()
    names = set()
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            names |= all_view_names(pattern, prefix + (pattern.namespace + ':' if pattern.namespace else ''))
        elif pattern.name:
            names.add(prefix + pattern.name)
    return names


def request_for(path):
    request = RequestFactory().get(path)
    try:
        request.resolver_match = resolve(path)
    except Exception:
        request.resolver_match = None
    return request


class ZoneTests(SimpleTestCase):
    def test_allow_listed_names_exist(self):
        missing = (zones.GENERAL_URL_NAMES | zones.PAYMENT_URL_NAMES) - all_view_names()
        self.assertEqual(missing, set())

    def test_zones(self):
        cases = {
            reverse('catalogue:index'): zones.GENERAL,
            reverse('basket:summary'): zones.GENERAL,
            reverse('checkout:shipping-address'): zones.CHECKOUT,
            reverse('checkout:thank-you'): zones.CHECKOUT,
            reverse('customer:login'): zones.CHECKOUT,
            reverse('checkout:payment-details'): zones.PAYMENT,
            reverse('checkout:preview'): zones.PAYMENT,
            '/ipn/acme-test/1/acme-test/': zones.PAYMENT,
            reverse('dashboard:index'): zones.DASHBOARD,
            '/admin/': zones.DASHBOARD,
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(zones.zone_for(request_for(path)), expected)

    def test_unknown_pages_default_to_checkout_and_flatpages_are_general(self):
        request = request_for('/acme-test-no-such-page/')
        self.assertEqual(zones.zone_for(request), zones.CHECKOUT)
        self.assertEqual(zones.zone_for(request, flatpage=True), zones.GENERAL)
```

`apps/dashboard/integrations/tests/test_csp.py`:

```python
import json

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.integrations import catalog, csp, services, zones
from apps.dashboard.integrations.middleware import IntegrationsCspMiddleware
from apps.dashboard.integrations.tests.utils import TenantTestCase

GA4_TAGS = services.ActiveTags(((catalog.get('ga4'), {'measurement_id': 'G-TEST0001'}),),
                               ({'id': 1, 'placement': 'head', 'kind': 'src', 'code': '',
                                 'src_url': 'https://cdn.example.test/w.js', 'allowed_hosts': ['cdn.example.test'],
                                 'consent_category': 'necessary'},),
                               services.EMPTY_TAGS.consent)


def directives(policy):
    return {part.split()[0]: part.split()[1:] for part in policy.split('; ')}


class PolicyTests(TenantTestCase):
    def test_nonce_is_random_and_long(self):
        self.assertNotEqual(csp.new_nonce(), csp.new_nonce())
        self.assertGreaterEqual(len(csp.new_nonce()), 22)

    def test_general_zone_includes_provider_and_script_hosts(self):
        d = directives(csp.build_policy('acme-test-nonce', zones.GENERAL, GA4_TAGS))
        self.assertIn("'nonce-acme-test-nonce'", d['script-src'])
        self.assertIn('https://www.googletagmanager.com', d['script-src'])
        self.assertIn('https://cdn.example.test', d['script-src'])
        self.assertEqual(d['object-src'], ["'none'"])
        self.assertEqual(d['base-uri'], ["'self'"])
        self.assertEqual(d['report-uri'], [reverse('csp-report')])

    def test_payment_zone_has_no_third_party_tag_hosts(self):
        d = directives(csp.build_policy('n', zones.PAYMENT, GA4_TAGS))
        everything = ' '.join(d['script-src'] + d['connect-src'] + d['frame-src'])
        self.assertNotIn('googletagmanager', everything)
        self.assertNotIn('cdn.example.test', everything)

    @override_settings(INTEGRATIONS_CSP_MODE='enforce')
    def test_enforce_header(self):
        self.assertEqual(csp.header_name(), 'Content-Security-Policy')

    @override_settings(INTEGRATIONS_CSP_MODE='off')
    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ImproperlyConfigured):
            csp.header_name()


class MiddlewareTests(TenantTestCase):
    def run_middleware(self, path, response):
        request = RequestFactory().get(path)

        def view(req):
            req.resolver_match = resolve(path)
            return response
        result = IntegrationsCspMiddleware(view)(request)
        return request, result

    def test_storefront_html_gets_report_only_header_with_the_request_nonce(self):
        request, response = self.run_middleware(reverse('catalogue:index'), HttpResponse('<html></html>'))
        policy = response['Content-Security-Policy-Report-Only']
        self.assertIn("'nonce-{}'".format(request.csp_nonce), policy)

    def test_dashboard_and_non_html_get_no_header(self):
        _, response = self.run_middleware(reverse('dashboard:index'), HttpResponse('<html></html>'))
        self.assertNotIn('Content-Security-Policy-Report-Only', response)
        _, response = self.run_middleware(reverse('catalogue:index'), JsonResponse({}))
        self.assertNotIn('Content-Security-Policy-Report-Only', response)


class ReportTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.client = TenantClient(self.tenant)

    def post(self, body, **extra):
        return self.client.post(reverse('csp-report'), data=body, content_type='application/csp-report', **extra)

    def test_logs_directive_and_urls_without_query(self):
        report = {'csp-report': {'effective-directive': 'script-src',
                                 'blocked-uri': 'https://evil.example.test/x.js?token=ACME-TEST-SECRET',
                                 'document-uri': 'https://shop.example.test/basket/?session=ACME-TEST-SECRET'}}
        with self.assertLogs('primzel.integrations', 'INFO') as logs:
            response = self.post(json.dumps(report))
        self.assertEqual(response.status_code, 204)
        line = ' '.join(logs.output)
        self.assertIn('https://evil.example.test/x.js', line)
        self.assertNotIn('ACME-TEST-SECRET', line)

    def test_rejects_bad_body_get_and_too_large(self):
        self.assertEqual(self.post('not json').status_code, 400)
        self.assertEqual(self.client.get(reverse('csp-report')).status_code, 405)
        self.assertEqual(self.post('x' * 9000).status_code, 413)

    def test_rate_limited(self):
        statuses = [self.post('{}').status_code for _ in range(25)]
        self.assertIn(429, statuses)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_zones apps.dashboard.integrations.tests.test_csp`
Expected: FAIL (`zone_for`, `csp` and the middleware are missing).

- [ ] **Step 3: Implement**

Append to `apps/dashboard/integrations/zones.py`:

```python
from apps.subscriptions.paths import admin_root, dashboard_root  # noqa: E402

# Allow-lists. A page not listed here is treated as CHECKOUT (catalog tags only): restrictive by default.
GENERAL_URL_NAMES = frozenset({
    'home', 'catalogue:index', 'catalogue:detail', 'catalogue:category', 'catalogue:range', 'basket:summary',
    'search:search', 'offer:list', 'offer:detail',
})
PAYMENT_URL_NAMES = frozenset({'checkout:payment-method', 'checkout:payment-details', 'checkout:preview'})
PAYMENT_PATH_PREFIXES = ('/ipn/',)


def zone_for(request, flatpage=False):
    path = request.path_info
    admin = admin_root()
    if path.startswith(dashboard_root()) or (admin and path.startswith(admin)):
        return DASHBOARD
    if path.startswith(PAYMENT_PATH_PREFIXES):
        return PAYMENT
    match = getattr(request, 'resolver_match', None)
    name = match.view_name if match else None
    if name in PAYMENT_URL_NAMES:
        return PAYMENT
    if name in GENERAL_URL_NAMES or (match is None and flatpage):
        return GENERAL
    return CHECKOUT
```

`apps/dashboard/integrations/csp.py`:

```python
"""Content-Security-Policy for storefront pages, built from the tags that page is allowed to run."""
import secrets

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

from apps.dashboard.integrations import zones

MODES = {'report-only': 'Content-Security-Policy-Report-Only', 'enforce': 'Content-Security-Policy'}


def new_nonce():
    return secrets.token_urlsafe(16)  # 128 bits


def header_name():
    mode = settings.INTEGRATIONS_CSP_MODE
    if mode not in MODES:
        raise ImproperlyConfigured('INTEGRATIONS_CSP_MODE must be one of: ' + ', '.join(MODES))
    return MODES[mode]


def _unique(values):
    return list(dict.fromkeys(values))


def build_policy(nonce, zone, tags):
    base = list(settings.INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES)
    script = ["'self'", "'nonce-{}'".format(nonce)] + base
    connect, frame = ["'self'"], ["'self'"]
    if zone == zones.PAYMENT:
        payment = list(settings.INTEGRATIONS_CSP_PAYMENT_SOURCES)
        script, connect, frame = script + payment, connect + payment, frame + payment
    else:
        for provider, _config in tags.integrations:
            script += provider.script_sources
            connect += provider.connect_sources
            frame += provider.frame_sources
        for row in tags.scripts:
            hosts = ['https://' + host for host in row['allowed_hosts']]
            script, connect, frame = script + hosts, connect + hosts, frame + hosts
    directives = [('script-src', script), ('connect-src', connect), ('frame-src', frame),
                  ('object-src', ["'none'"]), ('base-uri', ["'self'"]), ('report-uri', [reverse('csp-report')])]
    return '; '.join('{} {}'.format(name, ' '.join(_unique(values))) for name, values in directives)
```

`apps/dashboard/integrations/middleware.py`:

```python
from apps.dashboard.integrations import csp, services, zones


class IntegrationsCspMiddleware:
    """Sets request.csp_nonce for templates, then adds the CSP header to storefront HTML responses.

    The integrations template tags store the zone and tags they rendered on the request, so the header matches
    the page. Pages without the tags get the base policy. Dashboard and admin pages are left unchanged.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = csp.new_nonce()
        response = self.get_response(request)
        if 'text/html' not in response.get('Content-Type', ''):
            return response
        zone = getattr(request, 'integrations_zone', None) or zones.zone_for(request)
        if zone == zones.DASHBOARD:
            return response
        tags = getattr(request, 'integrations_tags', None) or services.EMPTY_TAGS
        response[csp.header_name()] = csp.build_policy(request.csp_nonce, zone, tags)
        return response
```

`apps/dashboard/integrations/report.py`:

```python
"""Receives CSP violation reports. Logs the directive and URLs without query strings; nothing else."""
import hashlib
import json
import logging
from urllib.parse import urlsplit

from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger('primzel.integrations')
MAX_REPORT_BYTES = 8 * 1024
LIMIT_PER_MINUTE = 20


def _clean_url(value):
    if not isinstance(value, str):
        return '-'
    if value in ('inline', 'eval', 'self', 'data', 'blob'):
        return value
    parts = urlsplit(value)
    cleaned = '{}://{}{}'.format(parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path) if parts.scheme else '-'
    return ''.join(ch for ch in cleaned if ch.isprintable() and not ch.isspace())[:200]


def _clean_token(value):
    return ''.join(ch for ch in str(value or '-') if ch.isalnum() or ch in '-_')[:40] or '-'


@csrf_exempt
@require_POST
def csp_report(request):
    # Hash the address: the cache key must not hold personal data.
    client = hashlib.sha256(request.META.get('REMOTE_ADDR', '-').encode()).hexdigest()[:32]
    key = 'csp-report:{}:{}'.format(connection.schema_name, client)
    cache.add(key, 0, 60)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add and incr
        count = 1
    if count > LIMIT_PER_MINUTE:
        return HttpResponse(status=429)
    try:
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        length = MAX_REPORT_BYTES + 1
    if length > MAX_REPORT_BYTES:
        return HttpResponse(status=413)
    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
        report = body.get('csp-report', {}) if isinstance(body, dict) else None
        if not isinstance(report, dict):
            raise ValueError
    except (UnicodeDecodeError, ValueError):
        return HttpResponse(status=400)
    logger.info('csp_violation directive=%s blocked=%s document=%s schema=%s',
                _clean_token(report.get('effective-directive') or report.get('violated-directive')),
                _clean_url(report.get('blocked-uri')), _clean_url(report.get('document-uri')),
                connection.schema_name)
    return HttpResponse(status=204)
```

In `e_store_primzel/settings/base.py`, add after `SUBSCRIPTIONS_STRICT_KEYS = DEBUG`:

```python
# Storefront Content-Security-Policy (apps/dashboard/integrations). 'report-only' until theme inline scripts
# carry the nonce; then 'enforce'. Any other value fails at the first storefront request.
INTEGRATIONS_CSP_MODE = os.getenv('INTEGRATIONS_CSP_MODE', 'report-only')
# Script sources every storefront page needs (Oscar's base template loads jQuery from this CDN).
INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES = ['https://ajax.googleapis.com']
# The only third-party sources allowed on payment pages.
INTEGRATIONS_CSP_PAYMENT_SOURCES = ['https://js.stripe.com', 'https://api.stripe.com', 'https://www.paypal.com',
                                    'https://www.paypalobjects.com']
```

In `e_store_primzel/settings/middleware.py`, add the middleware directly after `'django.middleware.security.SecurityMiddleware',`:

```python
    'apps.dashboard.integrations.middleware.IntegrationsCspMiddleware',
```

In `e_store_primzel/urls.py`, import the view and add the route **before** the Oscar include:

```python
from apps.dashboard.integrations.report import csp_report
```

```python
    path('csp-report/', csp_report, name='csp-report'),
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_zones apps.dashboard.integrations.tests.test_csp`
Expected: PASS. If `test_allow_listed_names_exist` reports a missing name, Oscar's URL names in this project differ: fix the name in `GENERAL_URL_NAMES` to the real one shown by `all_view_names()`, and don't remove the test.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/integrations e_store_primzel/settings/base.py e_store_primzel/settings/middleware.py e_store_primzel/urls.py
git commit -m "feat(integrations): page zones, per-request nonce CSP (report-only) and violation reports"
```

---

### Task 7: Storefront rendering, consent banner and theme hooks

**Files:**
- Create: `apps/dashboard/integrations/templatetags/__init__.py` (empty), `templatetags/integrations_tags.py`
- Create: `templates/integrations/storefront/head.html`, `body.html`, `custom_script.html`, `consent_banner.html`
- Create: `templates/integrations/providers/ga4.html`, `gtm.html`, `meta_pixel.html`, `tiktok_pixel.html`, `hotjar.html`, `clarity.html`
- Create: `static/integrations/integrations.js`, `static/integrations/integrations.css`
- Modify: `templates/oscar/base.html`, `templates/localhost_db/templates/oscar/base.html`, `templates/eggs/templates/oscar/egg-base.html`
- Test: `apps/dashboard/integrations/tests/test_rendering.py`

All paths under `templates/` and `static/` in the first two lists are inside `apps/dashboard/integrations/`.

**Interfaces:**
- Consumes: `services.active_tags`, `services.EMPTY_TAGS`, `zones.zone_for`, `request.csp_nonce`.
- Produces:
  - Template tags `{% integrations_head %}` and `{% integrations_body %}` in library `integrations_tags`.
  - `integrations_tags.prepare(context) -> request | None`. It sets `request.integrations_zone` and `request.integrations_tags` once per request.
  - `integrations_body` calls `events.page_events(request, context, zone)`. Task 8 creates `events.py`; until then this step adds a stub returning `[]`.
  - JSON blocks `#integrations-config` (`{gated, consentVersion, providers: {key: category}}`) and `#integrations-events` (a list).

- [ ] **Step 1: Write the failing test**

`apps/dashboard/integrations/tests/test_rendering.py`:

```python
import json
import re

from django.core.cache import cache
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.dashboard.integrations import services
from apps.dashboard.integrations.tests.utils import TenantTestCase, manager, script_data, scripter, set_feature

PAGE = Template('{% load integrations_tags %}<head>{% integrations_head %}</head><body>{% integrations_body %}</body>')
NONCE = 'acme-test-nonce'


class RenderingTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.manager = manager()
        services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}, None,
                                  self.manager)
        services.create_script(script_data(code="window.acmeTest = 'ACME-TEST-INLINE';"), scripter(), True)

    def render(self, path, **context):
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        request.tenant = self.tenant
        request.csp_nonce = NONCE
        request.session = {}
        html = PAGE.render(Context(dict(context, request=request)))
        return request, html

    def assert_nothing_rendered(self, html):
        # Included templates end with a newline, so compare content, not exact text.
        self.assertNotIn('<script', html)
        self.assertNotIn('integrations-consent', html)

    def test_general_page_renders_catalog_and_custom_with_nonce_and_consent_gating(self):
        request, html = self.render(reverse('catalogue:index'))
        self.assertIn('googletagmanager.com/gtag/js?id=G-TEST0001', html)
        self.assertIn('ACME-TEST-INLINE', html)
        executable = [tag for tag in re.findall(r'<script\b[^>]*>', html) if 'application/json' not in tag]
        self.assertTrue(executable)
        for tag in executable:
            self.assertIn('nonce="{}"'.format(NONCE), tag)
        self.assertIn('data-consent="analytics"', html)  # GA4 and the custom script wait for consent
        self.assertIn('id="integrations-consent"', html)
        config = json.loads(re.search(r'id="integrations-config"[^>]*>(.*?)</script>', html).group(1))
        self.assertEqual(config, {'gated': True, 'consentVersion': 1, 'providers': {'ga4': 'analytics'}})
        self.assertEqual(request.integrations_zone, 'general')

    def test_checkout_page_has_no_custom_scripts(self):
        _, html = self.render(reverse('checkout:shipping-address'))
        self.assertIn('G-TEST0001', html)
        self.assertNotIn('ACME-TEST-INLINE', html)

    def test_payment_and_dashboard_pages_render_nothing(self):
        for path in (reverse('checkout:payment-details'), reverse('dashboard:index')):
            with self.subTest(path=path):
                _, html = self.render(path)
                self.assert_nothing_rendered(html)

    def test_banner_off_loads_tags_without_gating(self):
        services.save_consent({'banner_enabled': False, 'banner_text': 'ACME-TEST', 'privacy_url': '',
                               'reprompt': False}, None, self.manager)
        _, html = self.render(reverse('catalogue:index'))
        self.assertNotIn('type="text/plain"', html)
        self.assertNotIn('id="integrations-consent"', html)

    def test_entitlement_off_renders_nothing(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        _, html = self.render(reverse('catalogue:index'))
        self.assert_nothing_rendered(html)

    def test_banner_text_is_escaped(self):
        services.save_consent({'banner_enabled': True, 'banner_text': '<img src=x onerror=alert(1)>',
                               'privacy_url': '', 'reprompt': False}, None, self.manager)
        _, html = self.render(reverse('catalogue:index'))
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x', html)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_rendering`
Expected: FAIL with `TemplateSyntaxError: 'integrations_tags' is not a registered tag library`.

- [ ] **Step 3: Implement the template tags**

Create the events stub `apps/dashboard/integrations/events.py`. Task 8 replaces it:

```python
def page_events(request, context, zone):
    return []
```

`apps/dashboard/integrations/templatetags/integrations_tags.py`:

```python
from django import template
from django.db import connection

from apps.dashboard.integrations import events, services, zones

register = template.Library()


def prepare(context):
    """Work out this page's zone and allowed tags once per request, and keep them for the CSP middleware."""
    request = context.get('request')
    if request is None:
        return None
    if not hasattr(request, 'integrations_tags'):
        zone = zones.zone_for(request, flatpage='flatpage' in context)
        tenant = getattr(request, 'tenant', None) or getattr(connection, 'tenant', None)
        request.integrations_zone = zone
        request.integrations_tags = services.active_tags(tenant, zone)
    return request


def _base(request):
    tags = request.integrations_tags
    return {'show': tags.has_any, 'nonce': getattr(request, 'csp_nonce', ''), 'gated': tags.consent['banner_enabled']}


@register.inclusion_tag('integrations/storefront/head.html', takes_context=True)
def integrations_head(context):
    request = prepare(context)
    if request is None:
        return {'show': False}
    data = _base(request)
    tags = request.integrations_tags
    data['providers'] = [{'template': provider.template, 'category': provider.consent_category, 'config': config}
                         for provider, config in tags.integrations]
    data['scripts'] = [s for s in tags.scripts if s['placement'] == 'head']
    return data


@register.inclusion_tag('integrations/storefront/body.html', takes_context=True)
def integrations_body(context):
    request = prepare(context)
    if request is None:
        return {'show': False}
    data = _base(request)
    if not data['show']:
        return data
    tags = request.integrations_tags
    consent = tags.consent
    data.update(
        scripts=[s for s in tags.scripts if s['placement'] == 'body_end'],
        config={'gated': data['gated'], 'consentVersion': consent['consent_version'],
                'providers': {provider.key: provider.consent_category for provider, _ in tags.integrations}},
        events=events.page_events(request, context, request.integrations_zone) if tags.integrations else [],
        banner_text=consent['banner_text'], privacy_url=consent['privacy_url'],
    )
    return data
```

- [ ] **Step 4: Write the storefront templates**

`templates/integrations/storefront/head.html`:

```django
{% if show %}
<script nonce="{{ nonce }}">
window.dataLayer = window.dataLayer || [];
window.gtag = window.gtag || function () { window.dataLayer.push(arguments); };
{% if gated %}gtag('consent', 'default', {ad_storage: 'denied', analytics_storage: 'denied', ad_user_data: 'denied', ad_personalization: 'denied', wait_for_update: 500});
{% else %}gtag('consent', 'default', {ad_storage: 'granted', analytics_storage: 'granted', ad_user_data: 'granted', ad_personalization: 'granted'});
{% endif %}</script>
{% for provider in providers %}{% include provider.template with config=provider.config category=provider.category %}{% endfor %}
{% for script in scripts %}{% include "integrations/storefront/custom_script.html" %}{% endfor %}
{% endif %}
```

`templates/integrations/storefront/custom_script.html`. The code was validated when saved and again before rendering: it contains no `<script`, `</script` or `<!--`.

```django
{% if script.kind == 'src' %}<script nonce="{{ nonce }}" src="{{ script.src_url }}" data-custom-script="{{ script.id }}"{% if gated and script.consent_category != 'necessary' %} type="text/plain" data-consent="{{ script.consent_category }}"{% endif %}></script>
{% else %}<script nonce="{{ nonce }}" data-custom-script="{{ script.id }}"{% if gated and script.consent_category != 'necessary' %} type="text/plain" data-consent="{{ script.consent_category }}"{% endif %}>{{ script.code|safe }}</script>
{% endif %}
```

`templates/integrations/storefront/body.html`:

```django
{% load static %}{% if show %}
{% for script in scripts %}{% include "integrations/storefront/custom_script.html" %}{% endfor %}
{{ config|json_script:"integrations-config" }}
{{ events|json_script:"integrations-events" }}
{% if gated %}{% include "integrations/storefront/consent_banner.html" %}{% endif %}
<link rel="stylesheet" href="{% static 'integrations/integrations.css' %}">
<script nonce="{{ nonce }}" src="{% static 'integrations/integrations.js' %}" defer></script>
{% endif %}
```

`templates/integrations/storefront/consent_banner.html`:

```django
{% load i18n %}<div class="integrations-consent" id="integrations-consent" role="dialog" aria-live="polite" aria-label="{% trans 'Cookie choices' %}" hidden>
  <p>{{ banner_text }}{% if privacy_url %} <a href="{{ privacy_url }}">{% trans "Privacy policy" %}</a>{% endif %}</p>
  <div id="integrations-consent-choices" hidden>
    <label><input type="checkbox" name="analytics"> {% trans "Analytics" %}</label>
    <label><input type="checkbox" name="marketing"> {% trans "Marketing" %}</label>
  </div>
  <button type="button" data-consent-action="reject">{% trans "Reject all" %}</button>
  <button type="button" data-consent-action="customise">{% trans "Choose" %}</button>
  <button type="button" data-consent-action="save" hidden>{% trans "Save choices" %}</button>
  <button type="button" data-consent-action="accept">{% trans "Accept all" %}</button>
</div>
<button type="button" class="integrations-consent-reopen" data-consent-open hidden>{% trans "Cookie settings" %}</button>
```

The provider templates follow. Each one receives `config` (validated IDs), `nonce`, `gated` and `category`. Values go into JS strings through `escapejs` and into URLs through `urlencode`, even though they already match strict regexes.

`templates/integrations/providers/ga4.html`:

```django
<script nonce="{{ nonce }}" async src="https://www.googletagmanager.com/gtag/js?id={{ config.measurement_id|urlencode }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}></script>
<script nonce="{{ nonce }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}>
gtag('js', new Date());
gtag('config', '{{ config.measurement_id|escapejs }}');
</script>
```

`templates/integrations/providers/gtm.html`:

```django
<script nonce="{{ nonce }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}>
(function (w, d, s, l, i) {
  w[l] = w[l] || []; w[l].push({'gtm.start': new Date().getTime(), event: 'gtm.js'});
  var f = d.getElementsByTagName(s)[0], j = d.createElement(s);
  j.async = true; j.nonce = '{{ nonce }}';
  j.src = 'https://www.googletagmanager.com/gtm.js?id=' + encodeURIComponent(i);
  f.parentNode.insertBefore(j, f);
})(window, document, 'script', 'dataLayer', '{{ config.container_id|escapejs }}');
</script>
```

`templates/integrations/providers/meta_pixel.html`:

```django
<script nonce="{{ nonce }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}>
!function (f, b, e, v, n, t, s) {
  if (f.fbq) return; n = f.fbq = function () { n.callMethod ? n.callMethod.apply(n, arguments) : n.queue.push(arguments); };
  if (!f._fbq) f._fbq = n; n.push = n; n.loaded = !0; n.version = '2.0'; n.queue = [];
  t = b.createElement(e); t.async = !0; t.nonce = '{{ nonce }}'; t.src = v;
  s = b.getElementsByTagName(e)[0]; s.parentNode.insertBefore(t, s);
}(window, document, 'script', 'https://connect.facebook.net/en_US/fbevents.js');
fbq('init', '{{ config.pixel_id|escapejs }}');
fbq('track', 'PageView');
</script>
```

`templates/integrations/providers/tiktok_pixel.html`:

```django
<script nonce="{{ nonce }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}>
!function (w, d, t) {
  w.TiktokAnalyticsObject = t; var ttq = w[t] = w[t] || [];
  ttq.methods = ['page', 'track', 'identify', 'instances', 'debug', 'on', 'off', 'once', 'ready', 'alias', 'group', 'enableCookie', 'disableCookie'];
  ttq.setAndDefer = function (o, m) { o[m] = function () { o.push([m].concat(Array.prototype.slice.call(arguments, 0))); }; };
  for (var i = 0; i < ttq.methods.length; i++) ttq.setAndDefer(ttq, ttq.methods[i]);
  ttq.load = function (id) {
    var s = d.createElement('script'); s.async = !0; s.nonce = '{{ nonce }}';
    s.src = 'https://analytics.tiktok.com/i18n/pixel/events.js?sdkid=' + encodeURIComponent(id) + '&lib=' + t;
    var x = d.getElementsByTagName('script')[0]; x.parentNode.insertBefore(s, x);
  };
  ttq.load('{{ config.pixel_id|escapejs }}'); ttq.page();
}(window, document, 'ttq');
</script>
```

`templates/integrations/providers/hotjar.html`:

```django
<script nonce="{{ nonce }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}>
(function (h, o, t, j, a, r) {
  h.hj = h.hj || function () { (h.hj.q = h.hj.q || []).push(arguments); };
  h._hjSettings = {hjid: parseInt('{{ config.site_id|escapejs }}', 10), hjsv: 6};
  a = o.getElementsByTagName('head')[0]; r = o.createElement('script'); r.async = 1; r.nonce = '{{ nonce }}';
  r.src = t + h._hjSettings.hjid + j + h._hjSettings.hjsv; a.appendChild(r);
})(window, document, 'https://static.hotjar.com/c/hotjar-', '.js?sv=');
</script>
```

`templates/integrations/providers/clarity.html`:

```django
<script nonce="{{ nonce }}"{% if gated %} type="text/plain" data-consent="{{ category }}"{% endif %}>
(function (c, l, a, r, i, t, y) {
  c[a] = c[a] || function () { (c[a].q = c[a].q || []).push(arguments); };
  t = l.createElement(r); t.async = 1; t.nonce = '{{ nonce }}';
  t.src = 'https://www.clarity.ms/tag/' + encodeURIComponent(i);
  y = l.getElementsByTagName(r)[0]; y.parentNode.insertBefore(t, y);
})(window, document, 'clarity', 'script', '{{ config.project_id|escapejs }}');
</script>
```

- [ ] **Step 5: Write the static files**

`static/integrations/integrations.js`:

```javascript
/* Storefront integrations: consent banner, consent-gated tags and e-commerce events. No dependencies. */
(function () {
  'use strict';
  var COOKIE = 'store_consent';
  var MAX_AGE = 180 * 24 * 3600;

  function readJson(id) {
    var el = document.getElementById(id);
    if (!el) { return null; }
    try { return JSON.parse(el.textContent); } catch (e) { return null; }
  }

  var config = readJson('integrations-config');
  if (!config) { return; }

  function readConsent() {
    if (!config.gated) { return {a: true, m: true}; }
    var match = document.cookie.match(/(?:^|;\s*)store_consent=([^;]*)/);
    if (!match) { return null; }
    var value;
    try { value = JSON.parse(decodeURIComponent(match[1])); } catch (e) { return null; }
    if (!value || value.v !== config.consentVersion) { return null; }
    return {a: value.a === true, m: value.m === true};
  }

  function writeConsent(c) {
    var value = encodeURIComponent(JSON.stringify({v: config.consentVersion, a: c.a, m: c.m}));
    document.cookie = COOKIE + '=' + value + ';path=/;max-age=' + MAX_AGE + ';SameSite=Lax' +
      (location.protocol === 'https:' ? ';Secure' : '');
  }

  function granted(c, category) {
    return category === 'necessary' || (category === 'analytics' && c.a) || (category === 'marketing' && c.m);
  }

  function activate(c) {
    var nodes = document.querySelectorAll('script[type="text/plain"][data-consent]');
    Array.prototype.forEach.call(nodes, function (old) {
      if (!granted(c, old.getAttribute('data-consent'))) { return; }
      var s = document.createElement('script');
      Array.prototype.forEach.call(old.attributes, function (attr) {
        if (attr.name !== 'type' && attr.name !== 'data-consent' && attr.name !== 'nonce') {
          s.setAttribute(attr.name, attr.value);
        }
      });
      s.nonce = old.nonce; // browsers hide the nonce attribute; the property still holds it
      if (!old.src) { s.text = old.text; }
      old.parentNode.replaceChild(s, old);
    });
    if (typeof window.gtag === 'function') {
      window.gtag('consent', 'update', {
        analytics_storage: c.a ? 'granted' : 'denied', ad_storage: c.m ? 'granted' : 'denied',
        ad_user_data: c.m ? 'granted' : 'denied', ad_personalization: c.m ? 'granted' : 'denied'
      });
    }
  }

  function ids(e) { return e.ecommerce.items.map(function (i) { return i.item_id; }); }

  var ADAPTERS = {
    ga4: function (e) { window.gtag('event', e.event, e.ecommerce); },
    meta_pixel: function (e) {
      var name = {view_item: 'ViewContent', add_to_cart: 'AddToCart', begin_checkout: 'InitiateCheckout',
                  purchase: 'Purchase'}[e.event];
      if (name && window.fbq) {
        window.fbq('track', name, {value: Number(e.ecommerce.value), currency: e.ecommerce.currency,
                                   content_ids: ids(e), content_type: 'product'});
      }
    },
    tiktok_pixel: function (e) {
      var name = {view_item: 'ViewContent', add_to_cart: 'AddToCart', begin_checkout: 'InitiateCheckout',
                  purchase: 'CompletePayment'}[e.event];
      if (name && window.ttq) {
        window.ttq.track(name, {value: Number(e.ecommerce.value), currency: e.ecommerce.currency,
          contents: e.ecommerce.items.map(function (i) {
            return {content_id: i.item_id, quantity: i.quantity, price: Number(i.price)};
          })});
      }
    }
  };

  var sent = false;
  function sendEvents(c) {
    if (sent) { return; }
    sent = true;
    var events = readJson('integrations-events') || [];
    window.dataLayer = window.dataLayer || [];
    events.forEach(function (e) {
      if (config.providers.gtm && granted(c, config.providers.gtm)) {
        window.dataLayer.push({ecommerce: null});
        window.dataLayer.push(e);
      }
      Object.keys(ADAPTERS).forEach(function (key) {
        if (config.providers[key] && granted(c, config.providers[key])) {
          try { ADAPTERS[key](e); } catch (err) { /* a vendor error must not break the page */ }
        }
      });
    });
  }

  function setup() {
    var banner = document.getElementById('integrations-consent');
    var reopen = document.querySelector('[data-consent-open]');
    var current = readConsent();
    if (current) {
      activate(current);
      sendEvents(current);
      if (reopen) { reopen.hidden = false; }
    } else if (banner) {
      banner.hidden = false;
    }
    if (!banner) { return; }

    function choose(choice) {
      var changing = current !== null;
      writeConsent(choice);
      if (changing) { location.reload(); return; } // scripts already running can't be unloaded
      current = choice;
      banner.hidden = true;
      if (reopen) { reopen.hidden = false; }
      activate(choice);
      sendEvents(choice);
    }

    if (reopen) {
      reopen.addEventListener('click', function () {
        banner.querySelector('input[name="analytics"]').checked = !!(current && current.a);
        banner.querySelector('input[name="marketing"]').checked = !!(current && current.m);
        banner.hidden = false;
        reopen.hidden = true;
      });
    }
    banner.addEventListener('click', function (event) {
      var action = event.target.getAttribute && event.target.getAttribute('data-consent-action');
      if (action === 'accept') { choose({a: true, m: true}); }
      else if (action === 'reject') { choose({a: false, m: false}); }
      else if (action === 'customise') {
        document.getElementById('integrations-consent-choices').hidden = false;
        banner.querySelector('[data-consent-action="save"]').hidden = false;
      } else if (action === 'save') {
        choose({a: banner.querySelector('input[name="analytics"]').checked,
                m: banner.querySelector('input[name="marketing"]').checked});
      }
    });
  }

  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', setup); } else { setup(); }
})();
```

`static/integrations/integrations.css`:

```css
.integrations-consent { position: fixed; left: 1rem; right: 1rem; bottom: 1rem; z-index: 1080; max-width: 40rem;
  margin: 0 auto; padding: 1rem; background: #fff; color: #222; border: 1px solid #ccc; border-radius: .5rem;
  box-shadow: 0 .5rem 1.5rem rgba(0, 0, 0, .15); font-size: .9rem; }
.integrations-consent[hidden], .integrations-consent [hidden], .integrations-consent-reopen[hidden] { display: none; }
.integrations-consent label { margin-right: 1rem; }
.integrations-consent button { margin: .5rem .5rem 0 0; }
.integrations-consent-reopen { position: fixed; left: .5rem; bottom: .5rem; z-index: 1070; font-size: .75rem;
  background: #fff; color: #222; border: 1px solid #ccc; border-radius: .25rem; padding: .25rem .5rem; }
```

- [ ] **Step 6: Hook the tags into the themes**

The overrides below replace Oscar's default `tracking` block. That block only renders when `GOOGLE_ANALYTICS_ID` is set, and this project never sets it.

In `templates/oscar/base.html` **and** `templates/localhost_db/templates/oscar/base.html`:
- Add `{% load integrations_tags %}` after the existing `{% load %}` lines.
- Append these two blocks to the end of the file:

```django
{% block tracking %}{% integrations_head %}{% endblock %}

{% block cdn_scripts %}{{ block.super }}{% integrations_body %}{% endblock %}
```

In `templates/eggs/templates/oscar/egg-base.html`:
- Add `{% load integrations_tags %}` after `{% load image_tags %}`.
- Replace the existing `tracking` block:

```django
    {% block tracking %}
    {# Default to using Google analytics #}
    {% include "oscar/partials/google_analytics.html" %}
    {% endblock %}
```

with:

```django
    {% block tracking %}{% integrations_head %}{% endblock %}
```

- Insert `{% integrations_body %}` on the line directly before `</body>`.

- [ ] **Step 7: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_rendering apps.dashboard.integrations.tests.test_catalog`
Expected: PASS, including `test_templates_exist` from Task 3.

- [ ] **Step 8: Commit**

```bash
git add apps/dashboard/integrations templates/oscar/base.html templates/localhost_db/templates/oscar/base.html templates/eggs/templates/oscar/egg-base.html
git commit -m "feat(integrations): storefront tags, provider snippets, consent banner and theme hooks"
```

---

### Task 8: E-commerce events

**Files:**
- Modify: `apps/dashboard/integrations/events.py` (replace the stub)
- Create: `apps/dashboard/integrations/signals.py`
- Modify: `apps/dashboard/integrations/apps.py` (connect signals in `ready`)
- Test: `apps/dashboard/integrations/tests/test_events.py`

**Interfaces:**
- Consumes: `request.strategy` and `request.basket` (Oscar `BasketMiddleware`), `request.session`, `services.active_tags`, `zones`. Oscar's `basket_addition` signal sends `(sender, product, user, request)`.
- Produces:
  - `events.ALLOWED_EVENT_KEYS`, `events.ALLOWED_ECOMMERCE_KEYS`, `events.ALLOWED_ITEM_KEYS`
  - `events.view_item(request, product) -> dict | None`
  - `events.queue_add_to_cart(request, product) -> None`
  - `events.begin_checkout(request) -> dict | None`
  - `events.purchase(request, order) -> dict | None`
  - `events.page_events(request, context, zone) -> list[dict]`

- [ ] **Step 1: Write the failing test**

`apps/dashboard/integrations/tests/test_events.py`:

```python
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.dashboard.integrations import events, zones
from apps.dashboard.integrations.tests.utils import TenantTestCase, make_user
from apps.dashboard.configurable_menu.tests.utils import make_category, make_product

PII = ('acme-test-shopper', 'example.test', 'ACME-TEST Street', '555')


def price(amount='9.99', currency='USD'):
    return SimpleNamespace(exists=True, is_tax_known=True, incl_tax=Decimal(amount), excl_tax=Decimal(amount),
                           currency=currency)


class EventTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.product = make_product('ACME-TEST Product')
        self.product.upc = 'ACME-TEST-001'
        self.product.save()
        self.product.categories.add(make_category('ACME-TEST Category'))
        self.shopper = make_user('acme-test-shopper')

    def request(self, path):
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        request.session = {}
        request.user = self.shopper
        request.strategy = mock.Mock()
        request.strategy.fetch_for_product.return_value = SimpleNamespace(price=price())
        return request

    def assert_allowed_keys(self, event):
        self.assertLessEqual(set(event), events.ALLOWED_EVENT_KEYS)
        self.assertLessEqual(set(event['ecommerce']), events.ALLOWED_ECOMMERCE_KEYS)
        for item in event['ecommerce']['items']:
            self.assertLessEqual(set(item), events.ALLOWED_ITEM_KEYS)
        text = json.dumps(event)
        for value in PII:
            self.assertNotIn(value, text)

    def test_view_item(self):
        request = self.request(reverse('catalogue:index'))
        event = events.view_item(request, self.product)
        self.assertEqual(event['event'], 'view_item')
        self.assertEqual(event['ecommerce']['items'][0],
                         {'item_id': 'ACME-TEST-001', 'item_name': 'ACME-TEST Product',
                          'item_category': 'ACME-TEST Category', 'price': '9.99', 'quantity': 1})
        self.assert_allowed_keys(event)

    def test_add_to_cart_is_queued_then_emitted_once(self):
        request = self.request(reverse('basket:summary'))
        request.POST = {'quantity': '3'}
        events.queue_add_to_cart(request, self.product)
        emitted = events.page_events(request, {}, zones.GENERAL)
        self.assertEqual([e['event'] for e in emitted], ['add_to_cart'])
        self.assertEqual(emitted[0]['ecommerce']['items'][0]['quantity'], 3)
        self.assertEqual(events.page_events(request, {}, zones.GENERAL), [])

    def test_queue_is_kept_on_payment_pages(self):
        request = self.request(reverse('basket:summary'))
        events.queue_add_to_cart(request, self.product)
        self.assertEqual(events.page_events(request, {}, zones.PAYMENT), [])
        self.assertEqual(len(request.session[events.SESSION_QUEUE]), 1)

    def test_purchase_once_per_order_and_no_pii(self):
        line = SimpleNamespace(upc='ACME-TEST-001', product_id=self.product.pk, title='ACME-TEST Product',
                               quantity=2, unit_price_incl_tax=Decimal('9.99'), category='')
        order = SimpleNamespace(number='ACME-TEST-100001', currency='USD', total_incl_tax=Decimal('24.98'),
                                total_excl_tax=Decimal('20.00'), shipping_incl_tax=Decimal('5.00'),
                                email='acme-test-shopper@example.test',
                                lines=SimpleNamespace(all=lambda: [line]))
        request = self.request(reverse('checkout:thank-you'))
        first = events.page_events(request, {'order': order}, zones.CHECKOUT)
        self.assertEqual([e['event'] for e in first], ['purchase'])
        self.assertEqual(first[0]['ecommerce']['transaction_id'], 'ACME-TEST-100001')
        self.assertEqual(first[0]['ecommerce']['tax'], '4.98')
        self.assert_allowed_keys(first[0])
        self.assertEqual(events.page_events(request, {'order': order}, zones.CHECKOUT), [])
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_events`
Expected: FAIL (`AttributeError`: `events` has no `view_item`).

- [ ] **Step 3: Implement**

Replace `apps/dashboard/integrations/events.py`:

```python
"""Standard e-commerce events for catalog integrations.

Only product and order facts: never the shopper's name, email, address, phone, customer id or IP.
"""
from decimal import Decimal, InvalidOperation

from apps.dashboard.integrations import zones

ALLOWED_EVENT_KEYS = frozenset({'event', 'ecommerce'})
ALLOWED_ECOMMERCE_KEYS = frozenset({'currency', 'value', 'items', 'transaction_id', 'tax', 'shipping'})
ALLOWED_ITEM_KEYS = frozenset({'item_id', 'item_name', 'item_category', 'price', 'quantity'})

SESSION_QUEUE = 'integrations_events'
SESSION_PURCHASES = 'integrations_purchases'
SESSION_CHECKOUT = 'integrations_checkout_basket'
MAX_QUEUE, MAX_PURCHASES = 10, 20


def _money(value):
    try:
        return str(Decimal(value).quantize(Decimal('0.01')))
    except (TypeError, InvalidOperation):
        return '0.00'


def _quantity(value):
    try:
        return min(max(int(value), 1), 999)
    except (TypeError, ValueError):
        return 1


def _category(product):
    category = product.get_categories().first()
    return category.name if category else ''


def _product_item(product, price, quantity=1):
    return {'item_id': product.upc or str(product.pk), 'item_name': product.get_title(),
            'item_category': _category(product), 'price': _money(price), 'quantity': _quantity(quantity)}


def _price(request, product):
    price = request.strategy.fetch_for_product(product).price
    if not price.exists:
        return None, None
    return (price.incl_tax if price.is_tax_known else price.excl_tax), price.currency


def _event(name, currency, value, items, **extra):
    ecommerce = {'currency': currency, 'value': _money(value), 'items': items}
    ecommerce.update(extra)
    return {'event': name, 'ecommerce': ecommerce}


def view_item(request, product):
    price, currency = _price(request, product)
    if currency is None:
        return None
    return _event('view_item', currency, price, [_product_item(product, price)])


def queue_add_to_cart(request, product):
    price, currency = _price(request, product)
    if currency is None:
        return
    quantity = _quantity(getattr(request, 'POST', {}).get('quantity', 1))
    event = _event('add_to_cart', currency, Decimal(price) * quantity, [_product_item(product, price, quantity)])
    queue = list(request.session.get(SESSION_QUEUE, []))[-(MAX_QUEUE - 1):]
    request.session[SESSION_QUEUE] = queue + [event]


def begin_checkout(request):
    basket = getattr(request, 'basket', None)
    if basket is None or basket.is_empty or request.session.get(SESSION_CHECKOUT) == basket.id:
        return None
    request.session[SESSION_CHECKOUT] = basket.id
    items = [_product_item(line.product,
                           line.unit_price_incl_tax if line.is_tax_known else line.unit_price_excl_tax,
                           line.quantity)
             for line in basket.all_lines()]
    value = basket.total_incl_tax if basket.is_tax_known else basket.total_excl_tax
    return _event('begin_checkout', basket.currency, value, items)


def purchase(request, order):
    done = list(request.session.get(SESSION_PURCHASES, []))
    if order.number in done:
        return None
    request.session[SESSION_PURCHASES] = (done + [order.number])[-MAX_PURCHASES:]
    items = [{'item_id': line.upc or (str(line.product_id) if line.product_id else ''), 'item_name': line.title,
              'item_category': '', 'price': _money(line.unit_price_incl_tax), 'quantity': _quantity(line.quantity)}
             for line in order.lines.all()]
    return _event('purchase', order.currency, order.total_incl_tax, items, transaction_id=order.number,
                  tax=_money(order.total_incl_tax - order.total_excl_tax), shipping=_money(order.shipping_incl_tax))


def page_events(request, context, zone):
    if zone not in (zones.GENERAL, zones.CHECKOUT):
        return []  # leave queued events for the next page where tags run
    found = list(request.session.pop(SESSION_QUEUE, []))
    match = getattr(request, 'resolver_match', None)
    name = match.view_name if match else None
    if name == 'catalogue:detail' and context.get('product') is not None:
        found.append(view_item(request, context['product']))
    elif name == 'checkout:shipping-address':
        found.append(begin_checkout(request))
    elif name == 'checkout:thank-you' and context.get('order') is not None:
        found.append(purchase(request, context['order']))
    return [event for event in found if event]
```

`apps/dashboard/integrations/signals.py`:

```python
import logging

from django.db import connection
from django.dispatch import receiver
from oscar.apps.basket.signals import basket_addition

from apps.dashboard.integrations import events, services, zones

logger = logging.getLogger('primzel.integrations')


@receiver(basket_addition, dispatch_uid='integrations_add_to_cart')
def queue_add_to_cart(sender, product, user, request, **kwargs):
    """Queue an add_to_cart event for the next page view, only when this store runs catalog integrations."""
    try:
        tenant = getattr(request, 'tenant', None) or getattr(connection, 'tenant', None)
        if services.active_tags(tenant, zones.GENERAL).integrations:
            events.queue_add_to_cart(request, product)
    except Exception:  # analytics must never break adding to the basket
        logger.warning('add_to_cart_event_failed schema=%s', connection.schema_name)
```

In `apps/dashboard/integrations/apps.py`, add a `ready` method to `IntegrationsConfig`:

```python
    def ready(self):
        super().ready()
        from apps.dashboard.integrations import signals  # noqa: F401 (connects receivers)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_events apps.dashboard.integrations.tests.test_rendering`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/integrations
git commit -m "feat(integrations): e-commerce events (view, add to cart, checkout, purchase) without shopper data"
```

---

### Task 9: Dashboard pages

**Files:**
- Create: `apps/dashboard/integrations/forms.py`, `views.py`
- Create: `apps/dashboard/integrations/templates/oscar/dashboard/integrations/integration_list.html`, `script_list.html`, `script_form.html`, `script_confirm_delete.html`, `consent.html`, `activity.html`
- Modify: `apps/dashboard/integrations/apps.py` (URLs and `permissions_map`), `apps/dashboard/apps.py` (mount), `e_store_primzel/settings/base.py` (navigation)
- Test: `apps/dashboard/integrations/tests/test_views.py`

**Interfaces:**
- Consumes: every write function in `services`, plus `catalog.all_providers()` and `catalog.get()`.
- Produces URL names under `dashboard:integrations:`:
  - `integration-list` (GET)
  - `integration-update` (POST, arg `provider`)
  - `script-list`, `script-create`, `script-update` (arg `script_id`), `script-delete` (arg `script_id`)
  - `consent`, `activity`

- [ ] **Step 1: Write the failing test**

`apps/dashboard/integrations/tests/test_views.py`:

```python
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration
from apps.dashboard.integrations.tests.utils import TenantTestCase, make_user, manager, scripter, set_feature

NS = 'dashboard:integrations:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)

    def as_user(self, user):
        self.client.force_login(user)
        return self.client


class AccessTests(ViewTestCase):
    def test_permissions_per_page(self):
        script = CustomScript.objects.create(name='ACME-TEST', code='1;')
        integration_pages = [reverse(NS + 'integration-list'), reverse(NS + 'consent')]
        script_pages = [reverse(NS + 'script-list'), reverse(NS + 'script-create'),
                        reverse(NS + 'script-update', args=(script.pk,)),
                        reverse(NS + 'script-delete', args=(script.pk,))]
        plain = self.as_user(make_user('acme-test-staff', staff=True))
        for url in integration_pages + script_pages + [reverse(NS + 'activity')]:
            with self.subTest(user='plain staff', url=url):
                self.assertIn(plain.get(url).status_code, (302, 403))
        client = self.as_user(manager())
        for url in integration_pages + [reverse(NS + 'activity')]:
            self.assertEqual(client.get(url).status_code, 200, url)
        for url in script_pages:
            self.assertIn(client.get(url).status_code, (302, 403), url)
        client = self.as_user(scripter())
        for url in script_pages + [reverse(NS + 'activity')]:
            self.assertEqual(client.get(url).status_code, 200, url)
        for url in integration_pages:
            self.assertIn(client.get(url).status_code, (302, 403), url)

    def test_entitlement_off_shows_upgrade_page(self):
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        response = self.as_user(scripter()).get(reverse(NS + 'script-list'))
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'subscriptions/upgrade.html')


class IntegrationPageTests(ViewTestCase):
    def test_save_and_errors(self):
        client = self.as_user(manager())
        url = reverse(NS + 'integration-update', args=('ga4',))
        response = client.post(url, {'ga4-enabled': 'on', 'ga4-measurement_id': 'G-TEST0001', 'ga4-version': ''})
        self.assertRedirects(response, reverse(NS + 'integration-list'), fetch_redirect_response=False)
        self.assertEqual(Integration.objects.get(provider='ga4').config, {'measurement_id': 'G-TEST0001'})
        response = client.post(url, {'ga4-enabled': 'on', 'ga4-measurement_id': 'bad', 'ga4-version': '1'})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'not a valid', status_code=400)
        response = client.post(url, {'ga4-enabled': 'on', 'ga4-measurement_id': 'G-TEST0002', 'ga4-version': '7'})
        self.assertRedirects(response, reverse(NS + 'integration-list'), fetch_redirect_response=False)
        self.assertEqual(Integration.objects.get(provider='ga4').config, {'measurement_id': 'G-TEST0001'})

    def test_unknown_provider_is_404(self):
        response = self.as_user(manager()).post(reverse(NS + 'integration-update', args=('acme-test',)), {})
        self.assertEqual(response.status_code, 404)


class ScriptPageTests(ViewTestCase):
    def form(self, **overrides):
        data = {'name': 'ACME-TEST Script', 'placement': 'body_end', 'kind': 'inline', 'code': 'window.acme = 1;',
                'src_url': '', 'allowed_hosts': '', 'consent_category': 'analytics', 'enabled': 'on',
                'acknowledge': 'on', 'version': ''}
        data.update(overrides)
        return data

    def test_create_update_delete(self):
        client = self.as_user(scripter())
        response = client.post(reverse(NS + 'script-create'), self.form())
        self.assertRedirects(response, reverse(NS + 'script-list'), fetch_redirect_response=False)
        script = CustomScript.objects.get()
        response = client.post(reverse(NS + 'script-update', args=(script.pk,)),
                               self.form(name='ACME-TEST Renamed', version='1'))
        self.assertRedirects(response, reverse(NS + 'script-list'), fetch_redirect_response=False)
        response = client.post(reverse(NS + 'script-delete', args=(script.pk,)), {'version': '2'})
        self.assertRedirects(response, reverse(NS + 'script-list'), fetch_redirect_response=False)
        self.assertFalse(CustomScript.objects.exists())

    def test_without_acknowledgement_or_with_script_tag(self):
        client = self.as_user(scripter())
        response = client.post(reverse(NS + 'script-create'), self.form(acknowledge=''))
        self.assertEqual(response.status_code, 400)
        response = client.post(reverse(NS + 'script-create'), self.form(code='<script>alert(1)</script>'))
        self.assertContains(response, 'without &lt;script&gt; tags', status_code=400)
        self.assertFalse(CustomScript.objects.exists())


class ConsentPageTests(ViewTestCase):
    def test_save(self):
        client = self.as_user(manager())
        response = client.post(reverse(NS + 'consent'), {'banner_enabled': 'on', 'banner_text': 'ACME-TEST cookies',
                                                         'privacy_url': '/privacy/', 'version': ''})
        self.assertRedirects(response, reverse(NS + 'consent'), fetch_redirect_response=False)
        self.assertEqual(ConsentSettings.objects.get().privacy_url, '/privacy/')
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_views`
Expected: FAIL with `NoReverseMatch`.

- [ ] **Step 3: Implement the forms**

`apps/dashboard/integrations/forms.py`:

```python
"""Collect input for the dashboard pages. Validation rules live in validators/services; forms only shape data."""
from django import forms
from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import (ANALYTICS, CONSENT_CATEGORIES, KIND_INLINE, KINDS,
                                                   PLACEMENT_BODY_END, PLACEMENTS)


class IntegrationForm(forms.Form):
    enabled = forms.BooleanField(required=False, label=_('Enabled'))
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, provider, *args, **kwargs):
        kwargs.setdefault('prefix', provider.key)
        super().__init__(*args, **kwargs)
        self.provider = provider
        for field in provider.fields:
            self.fields[field.name] = forms.CharField(label=field.label, required=False, max_length=64,
                                                      help_text=field.help_text)

    @staticmethod
    def initial_for(provider, row):
        if row is None:
            return {'enabled': False, 'version': ''}
        initial = {'enabled': row.enabled, 'version': row.version}
        initial.update(row.config)
        return initial

    def service_data(self):
        return {'enabled': self.cleaned_data['enabled'],
                'config': {field.name: self.cleaned_data[field.name].strip() for field in self.provider.fields}}


class CustomScriptForm(forms.Form):
    name = forms.CharField(label=_('Name'), max_length=100)
    placement = forms.ChoiceField(label=_('Where it loads'), choices=PLACEMENTS)
    kind = forms.ChoiceField(label=_('Type'), choices=KINDS, widget=forms.RadioSelect)
    code = forms.CharField(label=_('JavaScript'), required=False, strip=False,
                           widget=forms.Textarea(attrs={'rows': 12, 'spellcheck': 'false',
                                                        'class': 'text-monospace'}),
                           help_text=_('JavaScript only, without <script> tags. Up to 20 KB.'))
    src_url = forms.CharField(label=_('Script URL'), required=False, max_length=2048,
                              help_text=_('An https:// address on one of the allowed hosts.'))
    allowed_hosts = forms.CharField(label=_('Allowed hosts'), required=False,
                                    widget=forms.Textarea(attrs={'rows': 3}),
                                    help_text=_('One per line, such as cdn.example.com or *.example.com. The script '
                                                'may load from and send data to these hosts only.'))
    consent_category = forms.ChoiceField(label=_('Cookie category'), choices=CONSENT_CATEGORIES)
    enabled = forms.BooleanField(label=_('Enabled'), required=False)
    acknowledge = forms.BooleanField(label=_('I understand this code runs in every shopper\'s browser on catalogue '
                                             'and basket pages, and that I am responsible for what it does.'),
                                     required=False)
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    @staticmethod
    def initial_for(script):
        if script is None:
            return {'placement': PLACEMENT_BODY_END, 'kind': KIND_INLINE, 'consent_category': ANALYTICS,
                    'enabled': True, 'version': ''}
        return {'name': script.name, 'placement': script.placement, 'kind': script.kind, 'code': script.code,
                'src_url': script.src_url, 'allowed_hosts': '\n'.join(script.allowed_hosts),
                'consent_category': script.consent_category, 'enabled': script.enabled, 'version': script.version}

    def service_data(self):
        data = {name: self.cleaned_data[name] for name in
                ('name', 'placement', 'kind', 'code', 'src_url', 'consent_category', 'enabled')}
        data['allowed_hosts'] = [line.strip() for line in self.cleaned_data['allowed_hosts'].splitlines()
                                 if line.strip()]
        return data


class ConsentForm(forms.Form):
    banner_enabled = forms.BooleanField(label=_('Show the cookie banner'), required=False,
                                        help_text=_('Turn off only if you collect consent another way. While it is '
                                                    'off, every tag loads without asking shoppers.'))
    banner_text = forms.CharField(label=_('Banner text'), max_length=500, widget=forms.Textarea(attrs={'rows': 3}))
    privacy_url = forms.CharField(label=_('Privacy policy link'), required=False, max_length=2048)
    reprompt = forms.BooleanField(label=_('Ask every shopper again'), required=False,
                                  help_text=_('Use after adding a tool that needs new consent.'))
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    @staticmethod
    def initial_for(consent):
        return {'banner_enabled': consent.banner_enabled, 'banner_text': consent.banner_text,
                'privacy_url': consent.privacy_url, 'version': consent.version if consent.pk else ''}
```

- [ ] **Step 4: Implement the views**

`apps/dashboard/integrations/views.py`:

```python
"""Integrations dashboard pages. Server-rendered forms; every write goes through services."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import ListView

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.integrations import catalog, services
from apps.dashboard.integrations.constants import PERM_INTEGRATIONS, PERM_SCRIPTS
from apps.dashboard.integrations.forms import ConsentForm, CustomScriptForm, IntegrationForm
from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent

NS = 'dashboard:integrations:'
T = 'oscar/dashboard/integrations/'


class PermissionMixin:
    """Deny unless active staff with any of `permissions`. Also enforced by permissions_map and by services."""
    permissions = ()

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not (user.is_authenticated and user.is_active and user.is_staff
                and any(user.has_perm(perm) for perm in self.permissions)):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def _apply_errors(form, errors):
    for field, field_messages in errors.items():
        for message in field_messages:
            form.add_error(field if field in form.fields else None, message)


class IntegrationListView(PermissionMixin, View):
    permissions = (PERM_INTEGRATIONS,)
    http_method_names = ['get']

    def get(self, request):
        return self.render_page(request)

    def render_page(self, request, bound=None, status=200):
        rows = {row.provider: row for row in Integration.objects.all()}
        cards = []
        for provider in catalog.all_providers():
            row = rows.get(provider.key)
            if bound is not None and bound.provider.key == provider.key:
                form = bound
            else:
                form = IntegrationForm(provider, initial=IntegrationForm.initial_for(provider, row))
            cards.append({'provider': provider, 'form': form, 'row': row})
        return render(request, T + 'integration_list.html', {'cards': cards}, status=status)


class IntegrationUpdateView(IntegrationListView):
    http_method_names = ['post']

    def post(self, request, provider):
        provider = catalog.get(provider)
        if provider is None:
            raise Http404
        form = IntegrationForm(provider, request.POST)
        if not form.is_valid():
            return self.render_page(request, bound=form, status=400)
        try:
            services.save_integration(provider.key, form.service_data(), form.cleaned_data['version'], request.user)
        except InvalidData as error:
            _apply_errors(form, error.errors)
            return self.render_page(request, bound=form, status=400)
        except services.StaleError as error:
            messages.error(request, error.message)
            return redirect(NS + 'integration-list')
        messages.success(request, _('%(name)s saved.') % {'name': provider.label})
        return redirect(NS + 'integration-list')


class ScriptListView(PermissionMixin, ListView):
    permissions = (PERM_SCRIPTS,)
    template_name = T + 'script_list.html'
    context_object_name = 'scripts'

    def get_queryset(self):
        return CustomScript.objects.order_by('display_order', 'pk')


class ScriptFormView(PermissionMixin, View):
    permissions = (PERM_SCRIPTS,)
    http_method_names = ['get', 'post']

    def get(self, request, script_id=None):
        script = get_object_or_404(CustomScript, pk=script_id) if script_id else None
        return self.render_page(request, CustomScriptForm(initial=CustomScriptForm.initial_for(script)), script)

    def post(self, request, script_id=None):
        script = get_object_or_404(CustomScript, pk=script_id) if script_id else None
        form = CustomScriptForm(request.POST)
        if not form.is_valid():
            return self.render_page(request, form, script, status=400)
        data, acknowledged = form.service_data(), form.cleaned_data['acknowledge']
        try:
            if script is None:
                services.create_script(data, request.user, acknowledged)
            else:
                services.update_script(script.pk, form.cleaned_data['version'], data, request.user, acknowledged)
        except InvalidData as error:
            _apply_errors(form, error.errors)
            return self.render_page(request, form, script, status=400)
        except ActionError as error:
            form.add_error(None, str(error))
            return self.render_page(request, form, script, status=400)
        except services.StaleError as error:
            messages.error(request, error.message)
            return redirect(NS + 'script-list')
        messages.success(request, _('Script saved.'))
        return redirect(NS + 'script-list')

    def render_page(self, request, form, script, status=200):
        return render(request, T + 'script_form.html', {'form': form, 'script': script}, status=status)


class ScriptDeleteView(PermissionMixin, View):
    permissions = (PERM_SCRIPTS,)
    http_method_names = ['get', 'post']

    def get(self, request, script_id):
        script = get_object_or_404(CustomScript, pk=script_id)
        return render(request, T + 'script_confirm_delete.html', {'script': script})

    def post(self, request, script_id):
        try:
            services.delete_script(script_id, request.POST.get('version'), request.user)
        except CustomScript.DoesNotExist:
            raise Http404
        except services.StaleError as error:
            messages.error(request, error.message)
            return redirect(NS + 'script-list')
        messages.success(request, _('Script deleted.'))
        return redirect(NS + 'script-list')


class ConsentView(PermissionMixin, View):
    permissions = (PERM_INTEGRATIONS,)
    http_method_names = ['get', 'post']

    def get(self, request):
        form = ConsentForm(initial=ConsentForm.initial_for(ConsentSettings.current()))
        return render(request, T + 'consent.html', {'form': form})

    def post(self, request):
        form = ConsentForm(request.POST)
        if form.is_valid():
            data = {name: form.cleaned_data[name] for name in ('banner_enabled', 'banner_text', 'privacy_url',
                                                                'reprompt')}
            try:
                services.save_consent(data, form.cleaned_data['version'], request.user)
            except InvalidData as error:
                _apply_errors(form, error.errors)
            except services.StaleError as error:
                messages.error(request, error.message)
                return redirect(NS + 'consent')
            else:
                messages.success(request, _('Cookie consent settings saved.'))
                return redirect(NS + 'consent')
        return render(request, T + 'consent.html', {'form': form}, status=400)


class ActivityView(PermissionMixin, ListView):
    permissions = (PERM_INTEGRATIONS, PERM_SCRIPTS)
    template_name = T + 'activity.html'
    context_object_name = 'events'
    paginate_by = 50

    def get_queryset(self):
        return IntegrationEvent.objects.order_by('-created_at', '-pk')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ids = {event.actor_user_id for event in ctx['events'] if event.actor_user_id}
        names = dict(get_user_model().objects.filter(pk__in=ids).values_list('pk', 'username'))
        for event in ctx['events']:
            event.actor_name = names.get(event.actor_user_id, '-')
        return ctx
```

- [ ] **Step 5: Wire up the URLs, permissions, mount and navigation**

Replace `get_urls` and `permissions_map` in `apps/dashboard/integrations/apps.py`. Oscar reads a list as "all of these" and a two-item tuple of lists as "either list".

```python
    _INTEGRATIONS = ['is_staff', 'integrations.manage_integrations']
    _SCRIPTS = ['is_staff', 'integrations.manage_custom_scripts']
    permissions_map = {
        'integration-list': _INTEGRATIONS,
        'integration-update': _INTEGRATIONS,
        'consent': _INTEGRATIONS,
        'script-list': _SCRIPTS,
        'script-create': _SCRIPTS,
        'script-update': _SCRIPTS,
        'script-delete': _SCRIPTS,
        'activity': (_INTEGRATIONS, _SCRIPTS),
    }

    def get_urls(self):
        from django.urls import path

        from apps.dashboard.integrations import views
        urls = [
            path('', views.IntegrationListView.as_view(), name='integration-list'),
            path('providers/<slug:provider>/', views.IntegrationUpdateView.as_view(), name='integration-update'),
            path('consent/', views.ConsentView.as_view(), name='consent'),
            path('activity/', views.ActivityView.as_view(), name='activity'),
            path('scripts/', views.ScriptListView.as_view(), name='script-list'),
            path('scripts/new/', views.ScriptFormView.as_view(), name='script-create'),
            path('scripts/<int:script_id>/', views.ScriptFormView.as_view(), name='script-update'),
            path('scripts/<int:script_id>/delete/', views.ScriptDeleteView.as_view(), name='script-delete'),
        ]
        return self.post_process_urls(urls)
```

In `apps/dashboard/apps.py`:
- In `ready()`, add `self.integrations_app = django_apps.get_app_config('integrations')`.
- In `get_urls()`, add this after the `plan/` entry:

```python
            path('integrations/',
                 include((self.integrations_app.urls[0], 'integrations'), namespace='integrations')),
```

In `e_store_primzel/settings/base.py`, add these items to the `Settings` `children` list, after `Banners`:

```python
            {
                'label': _('Integrations'),
                'url_name': 'dashboard:integrations:integration-list',
            },
            {
                'label': _('Custom scripts'),
                'url_name': 'dashboard:integrations:script-list',
            },
            {
                'label': _('Cookie consent'),
                'url_name': 'dashboard:integrations:consent',
            },
            {
                'label': _('Integration activity'),
                'url_name': 'dashboard:integrations:activity',
            },
```

- [ ] **Step 6: Write the dashboard templates**

All six templates go in `apps/dashboard/integrations/templates/oscar/dashboard/integrations/`.

`integration_list.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Integrations" %} | {{ block.super }}{% endblock %}
{% block headertext %}{% trans "Integrations" %}{% endblock %}
{% block dashboard_content %}
  <p class="text-muted">{% trans "Analytics and marketing tools for your storefront. They load on catalogue, basket and checkout pages, never on payment pages. While the cookie banner is on, each tool waits until the shopper allows its cookie category." %}</p>
  <div class="row">
    {% for card in cards %}
      <div class="col-md-6 mb-3">
        <div class="card card-body h-100">
          <form method="post" action="{% url 'dashboard:integrations:integration-update' card.provider.key %}" novalidate>
            {% csrf_token %}
            <h3 class="h5">{{ card.provider.label }} <small class="text-muted">· {{ card.provider.consent_category|capfirst }}</small></h3>
            {% include "oscar/dashboard/partials/form_fields.html" with form=card.form %}
            <button class="btn btn-primary" type="submit">{% trans "Save" %}</button>
            {% if card.row %}<small class="text-muted ml-2">{% blocktrans with when=card.row.updated_at %}Last saved {{ when }}{% endblocktrans %}</small>{% endif %}
          </form>
        </div>
      </div>
    {% endfor %}
  </div>
{% endblock %}
```

`script_list.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Custom scripts" %} | {{ block.super }}{% endblock %}
{% block headertext %}{% trans "Custom scripts" %}{% endblock %}
{% block dashboard_content %}
  <div class="alert alert-warning">{% trans "Custom scripts run in every shopper's browser on catalogue, basket and content pages. They never run on checkout, account or payment pages." %}</div>
  <p><a class="btn btn-primary" href="{% url 'dashboard:integrations:script-create' %}">{% trans "Add script" %}</a></p>
  <table class="table table-striped table-bordered">
    <thead><tr><th>{% trans "Name" %}</th><th>{% trans "Type" %}</th><th>{% trans "Where" %}</th><th>{% trans "Cookie category" %}</th><th>{% trans "Enabled" %}</th><th>{% trans "Last saved" %}</th><th></th></tr></thead>
    <tbody>
      {% for script in scripts %}
        <tr>
          <td>{{ script.name }}</td><td>{{ script.get_kind_display }}</td><td>{{ script.get_placement_display }}</td>
          <td>{{ script.get_consent_category_display }}</td><td>{{ script.enabled|yesno }}</td>
          <td>{{ script.updated_at }}{% if script.updated_by %} · {{ script.updated_by.get_username }}{% endif %}</td>
          <td><a href="{% url 'dashboard:integrations:script-update' script.pk %}">{% trans "Edit" %}</a> ·
              <a href="{% url 'dashboard:integrations:script-delete' script.pk %}">{% trans "Delete" %}</a></td>
        </tr>
      {% empty %}
        <tr><td colspan="7">{% trans "No custom scripts yet." %}</td></tr>
      {% endfor %}
    </tbody>
  </table>
{% endblock %}
```

`script_form.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% if script %}{{ script.name }}{% else %}{% trans "Add script" %}{% endif %} | {{ block.super }}{% endblock %}
{% block headertext %}{% if script %}{% trans "Edit script" %}{% else %}{% trans "Add script" %}{% endif %}{% endblock %}
{% block dashboard_content %}
  <div class="alert alert-warning">{% trans "This code runs in every shopper's browser. It can read the page and send data to the hosts you allow. Only add code from a provider you trust." %}</div>
  <form method="post" novalidate class="card card-body">
    {% csrf_token %}
    {% include "oscar/dashboard/partials/form_fields.html" with form=form %}
    <div>
      <button class="btn btn-primary" type="submit">{% trans "Save" %}</button>
      <a class="btn btn-secondary" href="{% url 'dashboard:integrations:script-list' %}">{% trans "Cancel" %}</a>
    </div>
  </form>
{% endblock %}
```

`script_confirm_delete.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Delete script" %} | {{ block.super }}{% endblock %}
{% block headertext %}{% trans "Delete script" %}{% endblock %}
{% block dashboard_content %}
  <form method="post" class="card card-body">
    {% csrf_token %}
    <input type="hidden" name="version" value="{{ script.version }}">
    <p>{% blocktrans with name=script.name %}Delete "{{ name }}"? It stops running on your storefront within five minutes.{% endblocktrans %}</p>
    <div>
      <button class="btn btn-danger" type="submit">{% trans "Delete" %}</button>
      <a class="btn btn-secondary" href="{% url 'dashboard:integrations:script-list' %}">{% trans "Cancel" %}</a>
    </div>
  </form>
{% endblock %}
```

`consent.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Cookie consent" %} | {{ block.super }}{% endblock %}
{% block headertext %}{% trans "Cookie consent" %}{% endblock %}
{% block dashboard_content %}
  <form method="post" novalidate class="card card-body">
    {% csrf_token %}
    {% include "oscar/dashboard/partials/form_fields.html" with form=form %}
    <div><button class="btn btn-primary" type="submit">{% trans "Save" %}</button></div>
  </form>
{% endblock %}
```

`activity.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Integration activity" %} | {{ block.super }}{% endblock %}
{% block headertext %}{% trans "Integration activity" %}{% endblock %}
{% block dashboard_content %}
  <table class="table table-striped table-bordered">
    <thead><tr><th>{% trans "When" %}</th><th>{% trans "Who" %}</th><th>{% trans "What" %}</th><th>{% trans "Item" %}</th><th>{% trans "Fields" %}</th></tr></thead>
    <tbody>
      {% for event in events %}
        <tr>
          <td>{{ event.created_at }}</td><td>{{ event.actor_name }}</td><td>{{ event.action }}</td>
          <td>{{ event.object_type }}{% if event.object_id %} {{ event.object_id }}{% endif %}</td>
          <td>{{ event.details.fields|join:", " }}</td>
        </tr>
      {% empty %}
        <tr><td colspan="5">{% trans "No changes yet." %}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  {% include "oscar/dashboard/partials/pagination.html" %}
{% endblock %}
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_views`
Expected: PASS. Both included partials, `oscar/dashboard/partials/form_fields.html` and `oscar/dashboard/partials/pagination.html`, ship with the installed Oscar 4.

- [ ] **Step 8: Commit**

```bash
git add apps/dashboard/integrations apps/dashboard/apps.py e_store_primzel/settings/base.py
git commit -m "feat(integrations): dashboard pages for integrations, custom scripts, cookie consent and activity"
```

---

### Task 10: Tenant isolation, spec alignment, full run and manual check

**Files:**
- Create: `apps/dashboard/integrations/tests/test_isolation.py`
- Modify: `docs/superpowers/specs/2026-12-20-storefront-integrations-design.md`

- [ ] **Step 1: Write the isolation test**

This test switches between two schemas, the way `apps/subscriptions/tests` handle a second store. If that suite has a helper that creates a second tenant, use it instead of the inline setup below.

`apps/dashboard/integrations/tests/test_isolation.py`:

```python
import datetime

from django.core.cache import cache
from django.db import connection
from django_tenants.utils import get_tenant_model, schema_context

from apps.dashboard.integrations import services, zones
from apps.dashboard.integrations.tests.utils import TenantTestCase, manager
from apps.subscriptions.testing import put_on_unlimited_tier


class IsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with schema_context('public'):
            cls.other = get_tenant_model()(schema_name='acme_test_other', name='ACME-TEST Other',
                                           paid_until=datetime.date(2099, 1, 1), on_trial=False)
            cls.other.save(verbosity=0)  # creates and migrates the schema
            put_on_unlimited_tier(cls.other)

    @classmethod
    def tearDownClass(cls):
        with schema_context('public'):
            cls.other.delete(force_drop=True)
        super().tearDownClass()

    def test_one_store_never_sees_another_stores_tags(self):
        cache.clear()
        services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}, None,
                                  manager())
        self.assertTrue(services.active_tags(self.tenant, zones.GENERAL).has_any)
        with schema_context(self.other.schema_name):
            connection.set_tenant(self.other)
            try:
                self.assertFalse(services.active_tags(self.other, zones.GENERAL).has_any)
                self.assertNotEqual(services.cache_key(), 'integrations:v1:{}'.format(self.tenant.schema_name))
            finally:
                connection.set_tenant(self.tenant)
```

- [ ] **Step 2: Run it**

Run: `RUN_TESTS apps.dashboard.integrations.tests.test_isolation`
Expected: PASS. If tenant creation needs other fields, look at how `apps/subscriptions/tests/utils.py` creates a second tenant, copy those fields, and keep the assertions unchanged.

- [ ] **Step 3: Bring the spec in line with this plan**

Edit `docs/superpowers/specs/2026-12-20-storefront-integrations-design.md`:

1. **Zones table:** add a row `dashboard` (dashboard and admin pages: nothing renders, no CSP header). Change the `payment` row's pages to "payment method, payment details, order preview, and `/ipn/` gateway callbacks".
2. **Validation, inline `code`:** "1–20 KB; JavaScript only: must not contain `<script`, `</script` or `<!--` (case-insensitive). Stored as entered."
3. **Validation, `allowed_hosts`:** "0–10 for inline scripts, 1–10 for `src` scripts".
4. **CSP section:** the directives are `script-src`, `connect-src`, `frame-src`, `object-src 'none'`, `base-uri 'self'` and `report-uri`. There is **no `img-src`**, because store media and CDN hosts vary. Payment pages allow only the sources in `INTEGRATIONS_CSP_PAYMENT_SOURCES`.
5. **Catalog:** GTM waits for **marketing** consent, because it can load advertising tags. `noscript` fallbacks are not rendered. In enforce mode, tags that GTM itself loads need their hosts in the CSP; that is a follow-up.
6. **Consent:** a "Cookie settings" button lets a shopper change their choice. Changing an earlier choice reloads the page.
7. **Dashboard:** the activity page sits under the `integrations.catalog` entitlement.
8. **Status line:** "approved; implementation plan in `docs/superpowers/plans/2026-12-20-storefront-integrations.md`".

- [ ] **Step 4: Run the whole suite and the migration check**

Run: `RUN_TESTS apps.dashboard.integrations apps.subscriptions apps.dashboard.banners apps.dashboard.settings apps.dashboard.plan`
Expected: all PASS.

Then run this, and expect "No changes detected":

```bash
docker exec -w /src/backend/.claude/worktrees/storefront-integrations com.oscar.store python3 manage.py makemigrations --check --dry-run
```

- [ ] **Step 5: Manual check in the running app**

The running app serves the main checkout, not this worktree. Do this check after merging into a branch the container runs, or by pointing a dev server at the worktree.

1. As a store user with both permissions, open **Settings → Integrations**. Enable GA4 with `G-TEST0001` and save.
2. Open a catalogue page in a private window. You should see:
   - the consent banner;
   - a `Content-Security-Policy-Report-Only` header that contains `'nonce-…'` and `https://www.googletagmanager.com`;
   - in the page source, a GA4 `<script type="text/plain" data-consent="analytics">` tag.
3. Click **Accept all**. The GA4 tag becomes an executable script, and the request to `gtag/js?id=G-TEST0001` appears in the network panel.
4. Open the payment details step of checkout. It has no GA4 tag and no custom script, and its CSP lists only payment gateway sources.
5. Add a custom inline script and confirm it runs on the basket page but not on `/checkout/`.
6. Check **Integration activity**: it lists each change with field names only.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/integrations/tests/test_isolation.py docs/superpowers/specs/2026-12-20-storefront-integrations-design.md
git commit -m "test(integrations): tenant isolation; docs: align spec with the implementation plan"
```

---

## Follow-ups (not in this plan)

- Add the nonce to theme inline scripts, then switch `INTEGRATIONS_CSP_MODE` to `enforce` per environment.
- Add CSP sources for tags that GTM loads (for example, a per-store list of extra hosts under GTM).
- Server-side tracking (GA4 Measurement Protocol, Meta Conversions API).
