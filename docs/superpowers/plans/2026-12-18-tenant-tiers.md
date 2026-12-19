# Tenant Tiers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put every store (tenant) on a tier that platform admins configure in the Django admin. The tier controls which features the store can use and how many products, categories, staff users and custom domains it can have. It also covers per-store overrides, a grace period with fallback, suspension, and a Plan & usage page for store staff. Spec: `docs/superpowers/specs/2026-12-18-tenant-tiers-design.md` (GitHub issue Primzel/ecom-platform#54).

**Architecture:**
- **New shared app** `apps/subscriptions` (in `SHARED_APPS` only, so tables live in the public schema).
  - A code **registry** declares every entitlement key, and a sync copies it into the `Entitlement` table.
  - A **resolver** computes a tenant's effective values (tier → override → fallback when expired → registry default) and caches them per schema.
  - **Guards**, **signals** and one **middleware** enforce them.
  - **Services** make every lifecycle change and write an append-only `SubscriptionEvent` plus an audit log line.
- **New tenant app** `apps/dashboard/plan` provides the Plan & usage page.
- **Small edits** to checkout, the two importers, the dashboard layout and the egg theme footer.

**Tech Stack:** Django 5.2, django-oscar 4.0, django-tenants 3.14, Bootstrap 4, Django's default cache (`LocMemCache` locally).

## Global Constraints

- No new Python or JS dependencies, and no JS build step.
- `apps.subscriptions` is in `SHARED_APPS` only. `apps.dashboard.plan` is in `PRIMZEL_APPS` (tenant apps).
- **Every admin class in `apps.subscriptions` works only on the public schema** (`connection.schema_name == get_public_schema_name()`) and only for superusers or users with `subscriptions.manage_subscriptions`. Store-domain admins must never see or change tiers. Deny by default.
- Store requests always take the tenant from `connection.tenant` / `request.tenant`, never from request input. Cache keys are `entitlements:v1:<generation>:<schema_name>` and `entitlements:usage:<schema_name>`.
- The public schema tenant is never gated.
- Defaults deny: a missing value is the registry default (feature off, limit 0 unless the registry says otherwise). A tenant with no subscription gets the fallback tier. In production an unknown key is off / 0; with `SUBSCRIPTIONS_STRICT_KEYS=True` (tests, and `DEBUG`) it raises `ImproperlyConfigured`.
- Soft block: only *creates* are limited. Edits and deletes are never blocked. Nothing is deleted or unpublished by this feature.
- `SubscriptionEvent` is append-only: `save()` on an existing row and `delete()` raise. The admin has no add, change or delete permission for it.
- Audit log line on logger `primzel.audit`, exactly: `subscription_audit action=<action> keys=<sorted comma-separated keys or -> tenant=<schema_name> actor_id=<id or ->`. Logs never contain notes, reasons, usernames, email addresses or other personal data.
- `USE_TZ = False`: dates and date-times are naive. "Today" always comes from `apps.subscriptions.status.today()`, so tests can patch it.
- Mutations use POST with CSRF.
- Synthetic test data is obviously fake (`ACME-TEST …`, `@example.test`).
- Migrations only add rows and tables. Existing data is not changed or deleted. `Tenant.paid_until` / `on_trial` stay.

### Deviations from the spec (decided while planning)

1. Dashboard features are gated by **URL path prefix under the dashboard root** (for example `offers/`), not by URL namespace, because Oscar's own dashboard apps are included without a namespace.
2. Unlimited is an explicit `unlimited` boolean on value rows (default `False`) rather than `limit = NULL`, so a blank admin row can never mean unlimited.
3. The registry default is not stored in the `Entitlement` table; the registry in code is the single source.
4. Actors are stored as `actor_id` + `actor_label` (not a foreign key), because `auth_user` lives in each tenant schema.
5. Bulk admin actions are left out. Each subscription has its own Extend grace / Suspend / Unsuspend pages.
6. The custom-domain limit is enforced by a `pre_save` guard on `Domain`, because no Domain admin exists today.

## How to run things

Create the branch from `feat/tenant-tiers` (it holds the spec). The app runs in Docker, with the code mounted at `/src/backend` in container `com.oscar.store`.

```bash
# all tests for this feature
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions apps.dashboard.plan apps.checkout --noinput
# one module
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_resolver --noinput
# whole suite (run at the end)
docker exec -w /src/backend com.oscar.store python3 manage.py test --noinput
# migration check
docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run
```

Tests use `django_tenants` test cases through the project's base `apps.dashboard.configurable_menu.tests.utils.TenantTestCase`. Use `django_tenants.test.client.TenantClient(self.tenant)` for HTTP tests.

## File structure

| File | Responsibility |
|---|---|
| `apps/subscriptions/__init__.py`, `apps.py` | `SubscriptionsConfig`; connects signals and the post-migrate sync in `ready()` |
| `apps/subscriptions/registry.py` | `FEATURE`, `LIMIT`, `Definition`, `register()`, `get()`, `all_definitions()`, the first-version catalogue |
| `apps/subscriptions/models.py` | `Entitlement`, `Tier`, `TierEntitlement`, `TenantSubscription`, `TenantEntitlementOverride`, `SubscriptionEvent`, `SubscriptionSettings` |
| `apps/subscriptions/migrations/0001_initial.py` | Schema (generated) |
| `apps/subscriptions/migrations/0002_seed.py` | Entitlements, Legacy + Free tiers, a subscription per existing tenant |
| `apps/subscriptions/sync.py` | `sync_entitlements()` |
| `apps/subscriptions/management/commands/sync_entitlements.py` | Runs the sync by hand |
| `apps/subscriptions/status.py` | `today()`, status constants, `status_of()` |
| `apps/subscriptions/resolver.py` | `Entitlements`, `get_entitlements()`, `has_feature()`, `get_limit()`, cache helpers |
| `apps/subscriptions/usage.py` | `count_usage()`, `usage_for()`, `limit_rows()`, `banner_for()` |
| `apps/subscriptions/guards.py` | `FeatureDisabled`, `LimitReached`, `require_feature()`, `check_can_create()` |
| `apps/subscriptions/signals.py` | Cache invalidation; `pre_save` guards for Product, Category, User, Domain; new tier rows |
| `apps/subscriptions/services.py` | `assign_tier`, `extend_grace`, `suspend`, `unsuspend`, `set_override`, `remove_override`, `needs_attention` |
| `apps/subscriptions/paths.py` | `DASHBOARD_PREFIX_FEATURES`, `feature_for_path()`, `is_always_allowed()` |
| `apps/subscriptions/middleware.py` | `TierMiddleware` |
| `apps/subscriptions/admin.py`, `admin_forms.py` | Public-schema-only platform admin |
| `apps/subscriptions/templatetags/subscription_tags.py` | `feature_locked`, `has_entitlement`, `plan_banner`, `subscriptions_attention` |
| `apps/subscriptions/templates/subscriptions/*.html` | Upgrade page, store unavailable page, powered-by partial, banner, admin action form |
| `apps/subscriptions/testing.py` | `put_on_unlimited_tier()` for other apps' tests |
| `apps/subscriptions/tests/…` | Tests |
| `apps/dashboard/plan/…` | Plan & usage page app |
| `templates/admin/index.html` | Adds the Needs attention block to the admin index |
| `templates/oscar/dashboard/layout.html` | Nav lock icons and plan banner |
| `apps/checkout/gateways.py` (new), `apps/checkout/views.py`, `apps/checkout/applicator.py`, `apps/dashboard/settings/context_processors.py` | Payment gateway gating |
| `utils/prestashop/importer.py`, `apps/dashboard/catalogue/management/commands/import_from_prestashop.py`, `import_from_woocommerce.py`, `celery_tasks/wordpress_import_tasks.py` | Importer gating |
| `templates/eggs/templates/oscar/egg-base.html`, `templates/localhost_db/templates/oscar/layout.html` | Powered-by credit |
| `e_store_primzel/settings/install_apps.py`, `middleware.py`, `base.py` | Registration, middleware, nav item, `SUBSCRIPTIONS_STRICT_KEYS` |
| `apps/dashboard/configurable_menu/tests/utils.py` | Base test case puts its tenant on the Legacy tier |

---

### Task 1: App skeleton and entitlement registry

**Files:**
- Create: `apps/subscriptions/__init__.py` (empty), `apps/subscriptions/apps.py`, `apps/subscriptions/registry.py`, `apps/subscriptions/tests/__init__.py` (empty), `apps/subscriptions/tests/test_registry.py`
- Modify: `e_store_primzel/settings/install_apps.py` (`SHARED_APPS`), `e_store_primzel/settings/base.py` (add `SUBSCRIPTIONS_STRICT_KEYS`)

**Interfaces:**
- Produces: `registry.FEATURE = 'feature'`, `registry.LIMIT = 'limit'`, `registry.Definition(key, kind, label, group, default, display_order, description)`, `registry.register(key, kind, label, group, default, description='') -> Definition`, `registry.get(key) -> Definition | None`, `registry.all_definitions() -> list[Definition]` (in registration order). A limit default of `None` means unlimited.

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_registry.py`

```python
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from apps.subscriptions import registry


class RegistryTests(SimpleTestCase):
    def test_catalogue_keys_are_registered(self):
        keys = [d.key for d in registry.all_definitions()]
        for key in ('dashboard.banners', 'catalogue.max_products', 'payments.gateway.cod',
                    'branding.remove_powered_by', 'domains.max_custom'):
            self.assertIn(key, keys)
        self.assertEqual(len(keys), len(set(keys)))

    def test_defaults_deny_except_cod(self):
        for d in registry.all_definitions():
            if d.key == 'payments.gateway.cod':
                self.assertIs(d.default, True)
            elif d.kind == registry.FEATURE:
                self.assertIs(d.default, False, d.key)
            else:
                self.assertEqual(d.default, 0, d.key)

    def test_get(self):
        self.assertEqual(registry.get('catalogue.max_products').kind, registry.LIMIT)
        self.assertIsNone(registry.get('acme-test.unknown'))

    def test_register_rejects_duplicates_and_bad_values(self):
        with self.assertRaises(ImproperlyConfigured):
            registry.register('dashboard.banners', registry.FEATURE, 'x', 'x', False)
        with self.assertRaises(ImproperlyConfigured):
            registry.register('acme-test.bad-kind', 'other', 'x', 'x', False)
        with self.assertRaises(ImproperlyConfigured):
            registry.register('acme-test.bad-feature', registry.FEATURE, 'x', 'x', 1)
        with self.assertRaises(ImproperlyConfigured):
            registry.register('acme-test.bad-limit', registry.LIMIT, 'x', 'x', -1)
        self.assertIsNone(registry.get('acme-test.bad-limit'))
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_registry --noinput`
Expected: an error, because `apps.subscriptions` is not installed or cannot be imported.

- [ ] **Step 3: Write the app config** — `apps/subscriptions/apps.py`

```python
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class SubscriptionsConfig(AppConfig):
    name = 'apps.subscriptions'
    label = 'subscriptions'
    verbose_name = _('Tiers and subscriptions')
    default_auto_field = 'django.db.models.AutoField'
```

(Task 4 adds `ready()`.)

- [ ] **Step 4: Write the registry** — `apps/subscriptions/registry.py`

```python
"""Every entitlement the code enforces is declared here, and only here.

Admins set values per tier in the platform admin; they cannot create keys. A key with no
value for a tier falls back to `default` (deny by default: feature off, limit 0).
"""
from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured

FEATURE = 'feature'
LIMIT = 'limit'


@dataclass(frozen=True)
class Definition:
    key: str
    kind: str
    label: str
    group: str
    default: object  # bool for features; int >= 0, or None for unlimited, for limits
    display_order: int
    description: str = ''


_REGISTRY = {}


def register(key, kind, label, group, default, description=''):
    if key in _REGISTRY:
        raise ImproperlyConfigured('Entitlement {} is registered twice.'.format(key))
    if kind == FEATURE:
        if not isinstance(default, bool):
            raise ImproperlyConfigured('Feature {} needs a bool default.'.format(key))
    elif kind == LIMIT:
        if default is not None and (isinstance(default, bool) or not isinstance(default, int) or default < 0):
            raise ImproperlyConfigured('Limit {} needs an int >= 0 or None default.'.format(key))
    else:
        raise ImproperlyConfigured('Entitlement {} has unknown kind {!r}.'.format(key, kind))
    definition = Definition(key, kind, label, group, default, len(_REGISTRY), description)
    _REGISTRY[key] = definition
    return definition


def get(key):
    return _REGISTRY.get(key)


def all_definitions():
    return list(_REGISTRY.values())


# --- First-version catalogue (spec: "Entitlement catalogue") ---------------------------------
_CATALOGUE = [
    ('dashboard.banners', FEATURE, 'Banners editor', 'Dashboard', False),
    ('dashboard.navigation_menus', FEATURE, 'Navigation menu editor', 'Dashboard', False),
    ('dashboard.pages', FEATURE, 'Pages', 'Dashboard', False),
    ('dashboard.offers', FEATURE, 'Offers and ranges', 'Dashboard', False),
    ('dashboard.vouchers', FEATURE, 'Vouchers', 'Dashboard', False),
    ('dashboard.reviews', FEATURE, 'Reviews', 'Dashboard', False),
    ('dashboard.reports', FEATURE, 'Reports', 'Dashboard', False),
    ('dashboard.communications', FEATURE, 'Email templates', 'Dashboard', False),
    ('catalogue.import_prestashop', FEATURE, 'PrestaShop import', 'Catalogue', False),
    ('catalogue.import_woocommerce', FEATURE, 'WooCommerce import', 'Catalogue', False),
    ('payments.gateway.cod', FEATURE, 'Cash on delivery', 'Payments', True),
    ('payments.gateway.stripe', FEATURE, 'Stripe', 'Payments', False),
    ('payments.gateway.paypal', FEATURE, 'PayPal', 'Payments', False),
    ('payments.gateway.easypaisa', FEATURE, 'Easypaisa', 'Payments', False),
    ('branding.remove_powered_by', FEATURE, 'Remove "Powered by" credit', 'Branding and support', False),
    ('support.priority', FEATURE, 'Priority support', 'Branding and support', False),
    ('catalogue.max_products', LIMIT, 'Products', 'Limits', 0),
    ('catalogue.max_categories', LIMIT, 'Categories', 'Limits', 0),
    ('staff.max_users', LIMIT, 'Staff users', 'Limits', 0),
    ('domains.max_custom', LIMIT, 'Custom domains', 'Limits', 0),
]

for _key, _kind, _label, _group, _default in _CATALOGUE:
    register(_key, _kind, _label, _group, _default)
```

- [ ] **Step 5: Register the app and the strict-keys setting**

In `e_store_primzel/settings/install_apps.py`, add `'apps.subscriptions'` to `SHARED_APPS` right after `'multitenancy'`:

```python
SHARED_APPS = [
    'django_tenants',
    'multitenancy',
    'apps.subscriptions',
    'django.contrib.sites',
```

At the end of `e_store_primzel/settings/base.py`, add:

```python
# Unknown entitlement keys raise instead of being treated as "off" (always on in tests).
SUBSCRIPTIONS_STRICT_KEYS = DEBUG
```

If `DEBUG` is not defined in `base.py`, use `SUBSCRIPTIONS_STRICT_KEYS = globals().get('DEBUG', False)`.

- [ ] **Step 6: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_registry --noinput`
Expected: 4 tests, OK.

- [ ] **Step 7: Commit**

```bash
git add apps/subscriptions e_store_primzel/settings/install_apps.py e_store_primzel/settings/base.py
git commit -m "feat(subscriptions): app skeleton and entitlement registry"
```

---

### Task 2: Models and schema migration

**Files:**
- Create: `apps/subscriptions/models.py`, `apps/subscriptions/migrations/__init__.py`, `apps/subscriptions/migrations/0001_initial.py` (generated), `apps/subscriptions/tests/test_models.py`

**Interfaces:**
- Consumes: `registry.FEATURE`, `registry.LIMIT`.
- Produces:
  - `Entitlement(key, kind, label, description, group, display_order, is_active)`
  - `Tier(name, slug, description, is_public, is_fallback, is_trial, grace_days, display_order, created_at, updated_at)`, plus `Tier.fallback() -> Tier | None`
  - `TierEntitlement(tier, entitlement, enabled, limit, unlimited).value()`
  - `TenantSubscription(tenant, tier, current_period_end, grace_until, billing_cycle, suspended_at, suspended_reason, updated_at)` (related name `tenant.subscription`; `save()` fills `grace_until`)
  - `TenantEntitlementOverride(tenant, entitlement, enabled, limit, unlimited, expires_at, note, created_by_id, created_by_label, created_at)` with `.value()` and `.is_live(today)`
  - `SubscriptionEvent(tenant, action, details, actor_id, actor_label, note, created_at)` (append-only)
  - `SubscriptionSettings.load()`
  - permission `subscriptions.manage_subscriptions`

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_models.py`

```python
import datetime

from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.subscriptions.models import (Entitlement, SubscriptionEvent, SubscriptionSettings, Tier,
                                       TierEntitlement)
from apps.subscriptions.registry import FEATURE, LIMIT


class ModelTests(TestCase):
    def setUp(self):
        self.feature = Entitlement.objects.create(key='acme-test.feature', kind=FEATURE, label='F', group='G')
        self.limit = Entitlement.objects.create(key='acme-test.limit', kind=LIMIT, label='L', group='G')
        self.tier = Tier.objects.create(name='ACME-TEST Tier', slug='acme-test-tier')

    def test_value_by_kind(self):
        self.assertIs(TierEntitlement(tier=self.tier, entitlement=self.feature, enabled=True).value(), True)
        self.assertEqual(TierEntitlement(tier=self.tier, entitlement=self.limit, limit=5).value(), 5)
        self.assertIsNone(TierEntitlement(tier=self.tier, entitlement=self.limit, limit=5, unlimited=True).value())

    def test_blank_limit_row_is_zero_not_unlimited(self):
        self.assertEqual(TierEntitlement(tier=self.tier, entitlement=self.limit).value(), 0)

    def test_only_one_fallback_tier(self):
        Tier.objects.filter(is_fallback=True).update(is_fallback=False)
        Tier.objects.create(name='ACME-TEST A', slug='acme-test-a', is_fallback=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Tier.objects.create(name='ACME-TEST B', slug='acme-test-b', is_fallback=True)

    def test_event_is_append_only(self):
        event = SubscriptionEvent(tenant_id=1, action='migrated', actor_label='system')
        event.save()
        event.note = 'changed'
        with self.assertRaises(ValueError):
            event.save()
        with self.assertRaises(ValueError):
            event.delete()

    def test_settings_singleton(self):
        first = SubscriptionSettings.load()
        first.upgrade_url = 'https://example.test/pricing'
        first.save()
        self.assertEqual(SubscriptionSettings.load().upgrade_url, 'https://example.test/pricing')
        self.assertEqual(SubscriptionSettings.objects.count(), 1)

    def test_grace_until_defaults_from_tier(self):
        from apps.subscriptions.models import TenantSubscription
        sub = TenantSubscription(tier=Tier(grace_days=7), current_period_end=datetime.date(2030, 1, 1))
        sub.fill_grace_until()
        self.assertEqual(sub.grace_until, datetime.date(2030, 1, 8))
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_models --noinput`
Expected: ImportError for `apps.subscriptions.models`.

- [ ] **Step 3: Write the models** — `apps/subscriptions/models.py`

```python
import datetime

from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.subscriptions.registry import FEATURE, LIMIT

KIND_CHOICES = [(FEATURE, _('Feature')), (LIMIT, _('Limit'))]


class Entitlement(models.Model):
    """Synced from apps.subscriptions.registry. Admins may edit label, description and order only."""
    key = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    label = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    group = models.CharField(max_length=100)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ('group', 'display_order', 'key')

    def __str__(self):
        return '{} ({})'.format(self.label, self.key)


class Tier(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    is_public = models.BooleanField(default=False, help_text=_('Listed on the marketing site (later).'))
    is_fallback = models.BooleanField(default=False, help_text=_('Used by stores whose subscription expired.'))
    is_trial = models.BooleanField(default=False)
    grace_days = models.PositiveSmallIntegerField(default=7)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('display_order', 'name')
        constraints = [
            models.UniqueConstraint(fields=['is_fallback'], condition=Q(is_fallback=True), name='one_fallback_tier'),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def fallback(cls):
        return cls.objects.filter(is_fallback=True).first()


class EntitlementValue(models.Model):
    enabled = models.BooleanField(default=False)
    limit = models.PositiveIntegerField(default=0)
    unlimited = models.BooleanField(default=False)

    class Meta:
        abstract = True

    def value(self):
        if self.entitlement.kind == FEATURE:
            return self.enabled
        return None if self.unlimited else self.limit


class TierEntitlement(EntitlementValue):
    tier = models.ForeignKey(Tier, on_delete=models.CASCADE, related_name='values')
    entitlement = models.ForeignKey(Entitlement, on_delete=models.PROTECT, related_name='tier_values')

    class Meta:
        unique_together = ('tier', 'entitlement')
        ordering = ('entitlement__group', 'entitlement__display_order')


class TenantSubscription(models.Model):
    MONTHLY, ANNUAL = 'monthly', 'annual'
    tenant = models.OneToOneField('multitenancy.Tenant', on_delete=models.CASCADE, related_name='subscription')
    tier = models.ForeignKey(Tier, on_delete=models.PROTECT, related_name='subscriptions')
    current_period_end = models.DateField()
    grace_until = models.DateField(null=True, blank=True)
    billing_cycle = models.CharField(max_length=10, choices=[(MONTHLY, _('Monthly')), (ANNUAL, _('Annual'))],
                                     default=MONTHLY, help_text=_('Informational only; nothing is billed.'))
    suspended_at = models.DateTimeField(null=True, blank=True)
    suspended_reason = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [('manage_subscriptions', 'Can manage tiers and subscriptions')]

    def __str__(self):
        return '{} → {}'.format(self.tenant.name, self.tier.name)

    def fill_grace_until(self):
        if self.grace_until is None:
            self.grace_until = self.current_period_end + datetime.timedelta(days=self.tier.grace_days)

    def save(self, *args, **kwargs):
        self.fill_grace_until()
        super().save(*args, **kwargs)


class TenantEntitlementOverride(EntitlementValue):
    tenant = models.ForeignKey('multitenancy.Tenant', on_delete=models.CASCADE, related_name='entitlement_overrides')
    entitlement = models.ForeignKey(Entitlement, on_delete=models.PROTECT, related_name='overrides')
    expires_at = models.DateField(null=True, blank=True)
    note = models.TextField()
    created_by_id = models.PositiveIntegerField(null=True, blank=True)
    created_by_label = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('tenant', 'entitlement')

    def is_live(self, today):
        return self.expires_at is None or self.expires_at >= today


class SubscriptionEvent(models.Model):
    ACTIONS = ['migrated', 'created', 'tier_changed', 'renewed', 'grace_extended', 'suspended', 'unsuspended',
               'override_set', 'override_removed']
    # Kept when a tenant is deleted: no database constraint, no cascade.
    tenant = models.ForeignKey('multitenancy.Tenant', on_delete=models.DO_NOTHING, db_constraint=False,
                               related_name='subscription_events')
    action = models.CharField(max_length=30, choices=[(a, a) for a in ACTIONS])
    details = models.JSONField(default=dict, blank=True)
    actor_id = models.PositiveIntegerField(null=True, blank=True)
    actor_label = models.CharField(max_length=150, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at', '-id')

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError('Subscription events are append-only.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Subscription events are append-only.')


class SubscriptionSettings(models.Model):
    upgrade_url = models.URLField(blank=True, help_text=_('Where "Upgrade" buttons link to.'))
    alert_days_before_end = models.PositiveSmallIntegerField(default=7)

    class Meta:
        verbose_name_plural = 'subscription settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj
```

- [ ] **Step 4: Generate the migration and make it depend on every multitenancy leaf**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations subscriptions`

Open `apps/subscriptions/migrations/0001_initial.py`. Make sure its `dependencies` list holds the latest multitenancy migrations. The multitenancy history has two `0003` files, so list all three that are applied:

```python
    dependencies = [
        ('multitenancy', '0002_auto_20200306_0930'),
        ('multitenancy', '0003_tenant_s3_bucket_name'),
        ('multitenancy', '0003_tenant_template_dir_name'),
    ]
```

- [ ] **Step 5: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_models --noinput`
Expected: 6 tests, OK.

- [ ] **Step 6: Commit**

```bash
git add apps/subscriptions
git commit -m "feat(subscriptions): tier, subscription, override and event models"
```

---

### Task 3: Registry sync and seed migration

**Files:**
- Create: `apps/subscriptions/sync.py`, `apps/subscriptions/management/__init__.py`, `apps/subscriptions/management/commands/__init__.py`, `apps/subscriptions/management/commands/sync_entitlements.py`, `apps/subscriptions/migrations/0002_seed.py`, `apps/subscriptions/testing.py`, `apps/subscriptions/tests/test_seed.py`
- Modify: `apps/subscriptions/apps.py` (`ready()`), `apps/dashboard/configurable_menu/tests/utils.py`

**Interfaces:**
- Consumes: the registry and models.
- Produces:
  - `sync.sync_entitlements(entitlement_model=None, tier_model=None, value_model=None) -> dict` with keys `created`, `updated`, `deactivated`, `rows`
  - `sync.default_row_values(definition) -> dict(enabled, limit, unlimited)`
  - `testing.put_on_unlimited_tier(tenant)`
  - tier slugs `legacy` (private, everything unlimited) and `free` (fallback)

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_seed.py`

```python
from django.test import TestCase

from apps.subscriptions import registry
from apps.subscriptions.models import Entitlement, Tier, TierEntitlement
from apps.subscriptions.sync import sync_entitlements


class SeedTests(TestCase):
    def test_migration_seeded_every_key_and_both_tiers(self):
        keys = set(Entitlement.objects.filter(is_active=True).values_list('key', flat=True))
        self.assertEqual(keys, {d.key for d in registry.all_definitions()})
        legacy = Tier.objects.get(slug='legacy')
        free = Tier.objects.get(slug='free')
        self.assertTrue(free.is_fallback)
        self.assertFalse(legacy.is_public)
        for row in TierEntitlement.objects.filter(tier=legacy).select_related('entitlement'):
            self.assertIn(row.value(), (True, None), row.entitlement.key)
        free_values = {r.entitlement.key: r.value() for r in free.values.select_related('entitlement')}
        self.assertEqual(free_values['catalogue.max_products'], 25)
        self.assertEqual(free_values['catalogue.max_categories'], 10)
        self.assertEqual(free_values['staff.max_users'], 2)
        self.assertEqual(free_values['domains.max_custom'], 0)
        self.assertIs(free_values['payments.gateway.cod'], True)
        self.assertIs(free_values['dashboard.banners'], False)

    def test_sync_deactivates_unknown_keys_and_fills_missing_rows(self):
        stale = Entitlement.objects.create(key='acme-test.removed', kind=registry.FEATURE, label='x', group='x')
        tier = Tier.objects.create(name='ACME-TEST New', slug='acme-test-new')
        TierEntitlement.objects.filter(tier=tier).delete()
        result = sync_entitlements()
        stale.refresh_from_db()
        self.assertFalse(stale.is_active)
        self.assertEqual(result['deactivated'], 1)
        self.assertEqual(tier.values.count(), len(registry.all_definitions()))
        products = tier.values.get(entitlement__key='catalogue.max_products')
        self.assertEqual(products.value(), 0)

    def test_sync_keeps_admin_edited_labels(self):
        Entitlement.objects.filter(key='dashboard.banners').update(label='ACME-TEST Label')
        sync_entitlements()
        self.assertEqual(Entitlement.objects.get(key='dashboard.banners').label, 'ACME-TEST Label')
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_seed --noinput`
Expected: ImportError for `apps.subscriptions.sync`.

- [ ] **Step 3: Write the sync** — `apps/subscriptions/sync.py`

The model arguments let the data migration pass its historical models.

```python
from apps.subscriptions import registry


def default_row_values(definition):
    if definition.kind == registry.FEATURE:
        return {'enabled': definition.default, 'limit': 0, 'unlimited': False}
    if definition.default is None:
        return {'enabled': False, 'limit': 0, 'unlimited': True}
    return {'enabled': False, 'limit': definition.default, 'unlimited': False}


def sync_entitlements(entitlement_model=None, tier_model=None, value_model=None):
    """Copy the registry into the Entitlement table and give every tier a row for every active key.

    Labels, descriptions and order are only set when a key is created, so admin edits stay.
    Keys no longer in the registry are deactivated, never deleted.
    """
    if entitlement_model is None:
        from apps.subscriptions.models import Entitlement as entitlement_model, Tier as tier_model, \
            TierEntitlement as value_model
    result = {'created': 0, 'updated': 0, 'deactivated': 0, 'rows': 0}
    definitions = registry.all_definitions()
    by_key = {}
    for d in definitions:
        obj, created = entitlement_model.objects.get_or_create(
            key=d.key, defaults={'kind': d.kind, 'label': d.label, 'group': d.group,
                                 'display_order': d.display_order, 'description': d.description})
        if not created and (obj.kind != d.kind or obj.group != d.group or not obj.is_active):
            obj.kind, obj.group, obj.is_active = d.kind, d.group, True
            obj.save(update_fields=['kind', 'group', 'is_active'])
            result['updated'] += 1
        result['created'] += int(created)
        by_key[d.key] = (obj, d)
    result['deactivated'] = (entitlement_model.objects.filter(is_active=True)
                             .exclude(key__in=list(by_key)).update(is_active=False))
    for tier in tier_model.objects.all():
        for obj, d in by_key.values():
            _, created = value_model.objects.get_or_create(tier=tier, entitlement=obj,
                                                           defaults=default_row_values(d))
            result['rows'] += int(created)
    return result


def sync_on_migrate(**kwargs):
    from django.db import connection
    from django_tenants.utils import get_public_schema_name
    if connection.schema_name == get_public_schema_name():
        sync_entitlements()
```

- [ ] **Step 4: Write the command** — `apps/subscriptions/management/commands/sync_entitlements.py`

```python
from django.core.management import BaseCommand

from apps.subscriptions.sync import sync_entitlements


class Command(BaseCommand):
    help = 'Copy the entitlement registry into the database (runs automatically after migrate).'

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS('Entitlements synced: {}'.format(sync_entitlements())))
```

- [ ] **Step 5: Connect the post-migrate sync** — replace `apps/subscriptions/apps.py`

```python
from django.apps import AppConfig
from django.db.models.signals import post_migrate
from django.utils.translation import gettext_lazy as _


class SubscriptionsConfig(AppConfig):
    name = 'apps.subscriptions'
    label = 'subscriptions'
    verbose_name = _('Tiers and subscriptions')
    default_auto_field = 'django.db.models.AutoField'

    def ready(self):
        from apps.subscriptions.sync import sync_on_migrate
        post_migrate.connect(sync_on_migrate, sender=self, dispatch_uid='subscriptions_sync')
```

- [ ] **Step 6: Write the seed migration** — `apps/subscriptions/migrations/0002_seed.py`

```python
import datetime

from django.db import migrations
from django_tenants.utils import get_public_schema_name

FREE_VALUES = {
    'payments.gateway.cod': {'enabled': True},
    'catalogue.max_products': {'limit': 25},
    'catalogue.max_categories': {'limit': 10},
    'staff.max_users': {'limit': 2},
    'domains.max_custom': {'limit': 0},
}


def forwards(apps, schema_editor):
    if schema_editor.connection.schema_name != get_public_schema_name():
        return
    from apps.subscriptions import registry
    from apps.subscriptions.sync import sync_entitlements
    Entitlement = apps.get_model('subscriptions', 'Entitlement')
    Tier = apps.get_model('subscriptions', 'Tier')
    TierEntitlement = apps.get_model('subscriptions', 'TierEntitlement')
    TenantSubscription = apps.get_model('subscriptions', 'TenantSubscription')
    SubscriptionEvent = apps.get_model('subscriptions', 'SubscriptionEvent')
    Tenant = apps.get_model('multitenancy', 'Tenant')

    legacy, _ = Tier.objects.get_or_create(slug='legacy', defaults={
        'name': 'Legacy', 'description': 'Everything on, no limits. For stores that existed before tiers.',
        'is_public': False, 'display_order': 100})
    free, _ = Tier.objects.get_or_create(slug='free', defaults={
        'name': 'Free', 'description': 'Fallback for stores whose subscription has ended.',
        'is_fallback': True, 'display_order': 0})
    sync_entitlements(Entitlement, Tier, TierEntitlement)

    for d in registry.all_definitions():
        TierEntitlement.objects.filter(tier=legacy, entitlement__key=d.key).update(
            enabled=True, unlimited=d.kind == registry.LIMIT, limit=0)
        values = {'enabled': False, 'limit': 0, 'unlimited': False}
        values.update(FREE_VALUES.get(d.key, {}))
        TierEntitlement.objects.filter(tier=free, entitlement__key=d.key).update(**values)

    today = datetime.date.today()
    for tenant in Tenant.objects.exclude(schema_name=get_public_schema_name()):
        if TenantSubscription.objects.filter(tenant=tenant).exists():
            continue
        period_end = tenant.paid_until if tenant.paid_until and tenant.paid_until >= today \
            else today + datetime.timedelta(days=30)
        TenantSubscription.objects.create(tenant=tenant, tier=legacy, current_period_end=period_end,
                                          grace_until=period_end + datetime.timedelta(days=7))
        SubscriptionEvent.objects.create(tenant=tenant, action='migrated', actor_label='migration',
                                         details={'new_tier': 'legacy', 'current_period_end': period_end.isoformat()})


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0001_initial')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
```

- [ ] **Step 7: Write the test helper** — `apps/subscriptions/testing.py`

```python
import datetime


def put_on_unlimited_tier(tenant):
    """For other apps' tests: put the test tenant on the seeded Legacy tier (everything on, unlimited)."""
    from django.core.cache import cache

    from apps.subscriptions.models import TenantSubscription, Tier
    TenantSubscription.objects.update_or_create(tenant=tenant, defaults={
        'tier': Tier.objects.get(slug='legacy'),
        'current_period_end': datetime.date(2099, 1, 1),
        'grace_until': datetime.date(2099, 1, 8),
        'suspended_at': None,
    })
    cache.clear()
```

- [ ] **Step 8: Keep every existing test suite on the Legacy tier**

In `apps/dashboard/configurable_menu/tests/utils.py`, add this classmethod to `TenantTestCase`, below `setup_tenant`:

```python
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(cls.tenant)
```

- [ ] **Step 9: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions --noinput`
Expected: every test in `apps.subscriptions` passes (registry, models, seed).

- [ ] **Step 10: Commit**

```bash
git add apps/subscriptions apps/dashboard/configurable_menu/tests/utils.py
git commit -m "feat(subscriptions): registry sync, Legacy and Free tiers, subscriptions for existing stores"
```

---

### Task 4: Status and resolver with caching

**Files:**
- Create: `apps/subscriptions/status.py`, `apps/subscriptions/resolver.py`, `apps/subscriptions/signals.py`, `apps/subscriptions/tests/utils.py`, `apps/subscriptions/tests/test_resolver.py`
- Modify: `apps/subscriptions/apps.py` (import signals in `ready()`)

**Interfaces:**
- Consumes: the models, the registry, the Free and Legacy tiers.
- Produces:
  - `status.today() -> date`
  - `status.TRIAL, ACTIVE, GRACE, EXPIRED, SUSPENDED, NONE, PUBLIC` (strings)
  - `status.status_of(subscription, today=None) -> str`
  - `resolver.Entitlements(status, tier_name, tier_slug, current_period_end, grace_until, values)` with `.has_feature(key) -> bool` and `.limit(key) -> int | None`
  - `resolver.get_entitlements(tenant) -> Entitlements`
  - `resolver.has_feature(tenant, key) -> bool`
  - `resolver.get_limit(tenant, key) -> int | None`
  - `resolver.invalidate_tenant(tenant)`, `resolver.bump_generation()`
  - test helpers `SubscriptionTestCase`, `make_tier`, `set_value`, `subscribe`, `patch_today`

- [ ] **Step 1: Write the test helpers** — `apps/subscriptions/tests/utils.py`

```python
"""Helpers for subscription tests. All data is obviously fake (ACME-TEST)."""
import datetime
from unittest import mock

from django.core.cache import cache
from django.test import override_settings

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, make_category, make_product, make_user  # noqa: F401
from apps.subscriptions.models import Entitlement, TenantSubscription, Tier, TierEntitlement

TODAY = datetime.date(2030, 6, 15)


@override_settings(SUBSCRIPTIONS_STRICT_KEYS=True)
class SubscriptionTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = patch_today(TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)


def patch_today(day):
    return mock.patch('apps.subscriptions.status.today', return_value=day)


def make_tier(slug='acme-test-tier', **fields):
    fields.setdefault('name', 'ACME-TEST {}'.format(slug))
    tier = Tier.objects.create(slug=slug, **fields)
    # New tiers deny everything; let tests create staff users. Guard tests set their own staff limit.
    set_value(tier, 'staff.max_users', unlimited=True)
    return tier


def set_value(tier, key, enabled=False, limit=0, unlimited=False):
    row, _ = TierEntitlement.objects.update_or_create(
        tier=tier, entitlement=Entitlement.objects.get(key=key),
        defaults={'enabled': enabled, 'limit': limit, 'unlimited': unlimited})
    return row


def subscribe(tenant, tier, period_end=TODAY + datetime.timedelta(days=30), grace_until=None, **fields):
    TenantSubscription.objects.filter(tenant=tenant).delete()
    return TenantSubscription.objects.create(tenant=tenant, tier=tier, current_period_end=period_end,
                                             grace_until=grace_until, **fields)
```

- [ ] **Step 2: Write the failing test** — `apps/subscriptions/tests/test_resolver.py`

```python
import datetime

from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from django_tenants.utils import get_tenant_model

from apps.subscriptions import resolver, status
from apps.subscriptions.models import Entitlement, TenantEntitlementOverride, TenantSubscription, Tier
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, set_value, subscribe

DAY = datetime.timedelta(days=1)


class StatusTests(SubscriptionTestCase):
    def test_statuses_from_dates(self):
        tier = make_tier()
        sub = subscribe(self.tenant, tier, period_end=TODAY, grace_until=TODAY + 3 * DAY)
        self.assertEqual(status.status_of(sub), status.ACTIVE)
        self.assertEqual(status.status_of(sub, TODAY + DAY), status.GRACE)
        self.assertEqual(status.status_of(sub, TODAY + 4 * DAY), status.EXPIRED)
        tier.is_trial = True
        self.assertEqual(status.status_of(sub), status.TRIAL)
        sub.suspended_at = datetime.datetime(2030, 6, 1)
        self.assertEqual(status.status_of(sub), status.SUSPENDED)
        self.assertEqual(status.status_of(None), status.NONE)


class ResolverTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'dashboard.banners', enabled=True)
        set_value(self.tier, 'catalogue.max_products', limit=100)
        self.sub = subscribe(self.tenant, self.tier)

    def test_tier_values(self):
        self.assertTrue(resolver.has_feature(self.tenant, 'dashboard.banners'))
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        self.assertEqual(resolver.get_entitlements(self.tenant).status, status.ACTIVE)

    def test_override_wins_until_it_expires(self):
        TenantEntitlementOverride.objects.create(
            tenant=self.tenant, entitlement=Entitlement.objects.get(key='catalogue.max_products'),
            limit=2000, expires_at=TODAY, note='ACME-TEST deal')
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 2000)
        TenantEntitlementOverride.objects.update(expires_at=TODAY - DAY)
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)

    def test_expired_uses_fallback_and_ignores_overrides(self):
        TenantEntitlementOverride.objects.create(
            tenant=self.tenant, entitlement=Entitlement.objects.get(key='dashboard.banners'), enabled=True,
            note='ACME-TEST deal')
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - 10 * DAY,
                                                                 grace_until=TODAY - DAY)
        ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.EXPIRED)
        self.assertEqual(ents.tier_slug, Tier.fallback().slug)
        self.assertFalse(ents.has_feature('dashboard.banners'))
        self.assertEqual(ents.limit('catalogue.max_products'), 25)

    def test_no_subscription_uses_fallback(self):
        TenantSubscription.objects.filter(tenant=self.tenant).delete()
        ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.NONE)
        self.assertEqual(ents.limit('catalogue.max_products'), 25)

    def test_suspended_turns_everything_off(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(suspended_at=datetime.datetime(2030, 6, 1))
        ents = resolver.get_entitlements(self.tenant)
        self.assertEqual(ents.status, status.SUSPENDED)
        self.assertFalse(ents.has_feature('payments.gateway.cod'))
        self.assertEqual(ents.limit('catalogue.max_products'), 0)

    def test_missing_value_uses_registry_default(self):
        self.tier.values.filter(entitlement__key='payments.gateway.cod').delete()
        self.assertTrue(resolver.has_feature(self.tenant, 'payments.gateway.cod'))

    def test_public_tenant_is_unrestricted(self):
        public = get_tenant_model()(schema_name='public')
        self.assertTrue(resolver.has_feature(public, 'dashboard.banners'))
        self.assertIsNone(resolver.get_limit(public, 'catalogue.max_products'))

    def test_unknown_key(self):
        with self.assertRaises(ImproperlyConfigured):
            resolver.has_feature(self.tenant, 'acme-test.unknown')
        with self.assertRaises(ImproperlyConfigured):
            resolver.get_limit(self.tenant, 'dashboard.banners')  # wrong kind
        with override_settings(SUBSCRIPTIONS_STRICT_KEYS=False):
            self.assertFalse(resolver.has_feature(self.tenant, 'acme-test.unknown'))
            self.assertEqual(resolver.get_limit(self.tenant, 'acme-test.unknown'), 0)

    def test_cache_is_cleared_on_changes(self):
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 100)
        set_value(self.tier, 'catalogue.max_products', limit=5)  # tier change: all tenants
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 5)
        TenantEntitlementOverride.objects.create(
            tenant=self.tenant, entitlement=Entitlement.objects.get(key='catalogue.max_products'), limit=7,
            note='ACME-TEST')  # tenant change
        self.assertEqual(resolver.get_limit(self.tenant, 'catalogue.max_products'), 7)
        self.sub.refresh_from_db()
        self.sub.tier = Tier.objects.get(slug='legacy')
        self.sub.save()
        TenantEntitlementOverride.objects.all().delete()
        self.assertIsNone(resolver.get_limit(self.tenant, 'catalogue.max_products'))
```

- [ ] **Step 3: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_resolver --noinput`
Expected: ImportError for `apps.subscriptions.status`.

- [ ] **Step 4: Write the status helpers** — `apps/subscriptions/status.py`

```python
import datetime

TRIAL, ACTIVE, GRACE, EXPIRED, SUSPENDED, NONE, PUBLIC = (
    'trial', 'active', 'grace', 'expired', 'suspended', 'none', 'public')


def today():
    """The one place "today" comes from (USE_TZ is False). Tests patch this."""
    return datetime.date.today()


def status_of(subscription, day=None):
    if subscription is None:
        return NONE
    day = day or today()
    if subscription.suspended_at:
        return SUSPENDED
    if day <= subscription.current_period_end:
        return TRIAL if subscription.tier.is_trial else ACTIVE
    if subscription.grace_until and day <= subscription.grace_until:
        return GRACE
    return EXPIRED
```

- [ ] **Step 5: Write the resolver** — `apps/subscriptions/resolver.py`

```python
from dataclasses import dataclass, field

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import registry, status

CACHE_TTL = 300
GENERATION_KEY = 'entitlements:generation'


@dataclass(frozen=True)
class Entitlements:
    status: str
    tier_name: str = ''
    tier_slug: str = ''
    current_period_end: object = None
    grace_until: object = None
    values: dict = field(default_factory=dict)

    def has_feature(self, key):
        if not _known(key, registry.FEATURE):
            return False
        return bool(self.values.get(key))

    def limit(self, key):
        if not _known(key, registry.LIMIT):
            return 0
        return self.values.get(key, 0)


def _known(key, kind):
    definition = registry.get(key)
    if definition is not None and definition.kind == kind:
        return True
    if getattr(settings, 'SUBSCRIPTIONS_STRICT_KEYS', False):
        raise ImproperlyConfigured('Unknown {} entitlement: {}'.format(kind, key))
    return False


def _generation():
    return cache.get_or_set(GENERATION_KEY, 1, None)


def _cache_key(schema_name):
    return 'entitlements:v1:{}:{}'.format(_generation(), schema_name)


def bump_generation():
    """Clear every tenant's cached values (a tier or entitlement changed)."""
    try:
        cache.incr(GENERATION_KEY)
    except ValueError:
        cache.set(GENERATION_KEY, 2, None)


def invalidate_tenant(tenant):
    cache.delete(_cache_key(tenant.schema_name))
    cache.delete('entitlements:usage:{}'.format(tenant.schema_name))


def _unrestricted():
    return Entitlements(status=status.PUBLIC, values={
        d.key: (True if d.kind == registry.FEATURE else None) for d in registry.all_definitions()})


def get_entitlements(tenant):
    if tenant.schema_name == get_public_schema_name():
        return _unrestricted()
    key = _cache_key(tenant.schema_name)
    result = cache.get(key)
    if result is None:
        result = _resolve(tenant)
        cache.set(key, result, CACHE_TTL)
    return result


def _resolve(tenant):
    from apps.subscriptions.models import TenantEntitlementOverride, TenantSubscription, Tier, TierEntitlement
    day = status.today()
    sub = TenantSubscription.objects.select_related('tier').filter(tenant_id=tenant.pk).first()
    state = status.status_of(sub, day)
    values = {d.key: d.default for d in registry.all_definitions()}

    if state == status.SUSPENDED:
        values = {d.key: (False if d.kind == registry.FEATURE else 0) for d in registry.all_definitions()}
        return Entitlements(state, sub.tier.name, sub.tier.slug, sub.current_period_end, sub.grace_until, values)

    use_overrides = state not in (status.EXPIRED, status.NONE)
    tier = sub.tier if use_overrides else Tier.fallback()
    if tier is not None:
        rows = TierEntitlement.objects.filter(tier=tier, entitlement__is_active=True).select_related('entitlement')
        for row in rows:
            if row.entitlement.key in values:
                values[row.entitlement.key] = row.value()
    if use_overrides:
        overrides = TenantEntitlementOverride.objects.filter(
            tenant_id=tenant.pk, entitlement__is_active=True).select_related('entitlement')
        for override in overrides:
            if override.is_live(day) and override.entitlement.key in values:
                values[override.entitlement.key] = override.value()
    return Entitlements(
        status=state, tier_name=tier.name if tier else '', tier_slug=tier.slug if tier else '',
        current_period_end=sub.current_period_end if sub else None,
        grace_until=sub.grace_until if sub else None, values=values)


def has_feature(tenant, key):
    return get_entitlements(tenant).has_feature(key)


def get_limit(tenant, key):
    return get_entitlements(tenant).limit(key)
```

- [ ] **Step 6: Write the cache-invalidation signals** — `apps/subscriptions/signals.py`

(Task 5 adds the guard handlers to this file.)

```python
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.subscriptions import resolver
from apps.subscriptions.models import (Entitlement, TenantEntitlementOverride, TenantSubscription, Tier,
                                       TierEntitlement)


@receiver([post_save, post_delete], sender=Tier, dispatch_uid='subs_tier_changed')
@receiver([post_save, post_delete], sender=TierEntitlement, dispatch_uid='subs_tier_value_changed')
@receiver([post_save, post_delete], sender=Entitlement, dispatch_uid='subs_entitlement_changed')
def _tier_changed(**kwargs):
    resolver.bump_generation()


@receiver([post_save, post_delete], sender=TenantSubscription, dispatch_uid='subs_subscription_changed')
@receiver([post_save, post_delete], sender=TenantEntitlementOverride, dispatch_uid='subs_override_changed')
def _tenant_changed(instance, **kwargs):
    resolver.invalidate_tenant(instance.tenant)


@receiver(post_save, sender=Tier, dispatch_uid='subs_new_tier_rows')
def _new_tier_rows(instance, created, raw=False, **kwargs):
    """A new tier gets one row per active key, with registry defaults (deny by default)."""
    if not created or raw:
        return
    from apps.subscriptions import registry
    from apps.subscriptions.sync import default_row_values
    for entitlement in Entitlement.objects.filter(is_active=True):
        definition = registry.get(entitlement.key)
        if definition is not None:
            TierEntitlement.objects.get_or_create(tier=instance, entitlement=entitlement,
                                                  defaults=default_row_values(definition))
```

Note: the new-tier signal also fills rows for tiers created in tests (`make_tier`), so `set_value` updates existing rows.

- [ ] **Step 7: Import the signals in `ready()`**

In `apps/subscriptions/apps.py`, add this as the first line of `ready()`:

```python
        from apps.subscriptions import signals  # noqa: F401
```

- [ ] **Step 8: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions --noinput`
Expected: all pass. `test_sync_deactivates_unknown_keys_and_fills_missing_rows` still passes, because it deletes the auto-created rows before calling the sync.

- [ ] **Step 9: Commit**

```bash
git add apps/subscriptions
git commit -m "feat(subscriptions): status from dates and cached entitlement resolver"
```

---

### Task 5: Usage counts, guards and limit enforcement on create

**Files:**
- Create: `apps/subscriptions/usage.py`, `apps/subscriptions/guards.py`, `apps/subscriptions/tests/test_guards.py`
- Modify: `apps/subscriptions/signals.py` (append the guards), `apps/subscriptions/apps.py` (connect the guards in `ready()`)

**Interfaces:**
- Consumes: the resolver.
- Produces:
  - `usage.COUNTED_LIMITS` (tuple of keys)
  - `usage.count_usage(tenant, key) -> int` (never cached)
  - `usage.usage_for(tenant) -> dict[key, int]` (cached for 60 s)
  - `guards.FeatureDisabled(key)` (a subclass of `PermissionDenied`, with `.key`)
  - `guards.LimitReached(key, limit)` (a subclass of `ValidationError`, with `.key` and `.limit_value`)
  - `guards.require_feature(tenant, key)`, `guards.check_can_create(tenant, key)`
  - `signals.connect_guards()`

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_guards.py`

```python
from django.contrib.auth import get_user_model
from django_tenants.utils import get_tenant_domain_model
from oscar.core.loading import get_model

from apps.subscriptions.guards import FeatureDisabled, LimitReached, check_can_create, require_feature
from apps.subscriptions.tests.utils import (SubscriptionTestCase, make_category, make_product, make_tier, make_user,
                                            set_value, subscribe)
from apps.subscriptions.usage import count_usage

Product = get_model('catalogue', 'Product')


class GuardTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'catalogue.max_products', limit=2)
        set_value(self.tier, 'catalogue.max_categories', limit=1)
        set_value(self.tier, 'staff.max_users', limit=1)
        set_value(self.tier, 'domains.max_custom', limit=0)
        subscribe(self.tenant, self.tier)

    def test_require_feature(self):
        with self.assertRaises(FeatureDisabled):
            require_feature(self.tenant, 'dashboard.banners')
        set_value(self.tier, 'dashboard.banners', enabled=True)
        require_feature(self.tenant, 'dashboard.banners')

    def test_product_limit_blocks_create_only(self):
        first = make_product('ACME-TEST 1')
        make_product('ACME-TEST 2')
        with self.assertRaises(LimitReached) as ctx:
            make_product('ACME-TEST 3')
        self.assertEqual(ctx.exception.limit_value, 2)
        first.title = 'ACME-TEST edited'
        first.save()  # edits are never blocked
        first.delete()  # deletes are never blocked
        make_product('ACME-TEST 3')

    def test_child_products_are_not_counted(self):
        parent = make_product('ACME-TEST parent')
        parent.structure = Product.PARENT
        parent.save()
        Product.objects.create(parent=parent, structure=Product.CHILD, title='ACME-TEST child')
        self.assertEqual(count_usage(self.tenant, 'catalogue.max_products'), 1)

    def test_category_limit(self):
        make_category('ACME-TEST A')
        with self.assertRaises(LimitReached):
            make_category('ACME-TEST B')

    def test_staff_limit_on_create_and_promotion(self):
        make_user('acme-test-staff-1', staff=True)
        customer = make_user('acme-test-customer')
        customer.is_staff = True
        with self.assertRaises(LimitReached):
            customer.save()
        with self.assertRaises(LimitReached):
            make_user('acme-test-staff-2', staff=True)
        get_user_model().objects.filter(username='acme-test-staff-1').update(is_active=False)
        make_user('acme-test-staff-3', staff=True)

    def test_custom_domain_limit(self):
        Domain = get_tenant_domain_model()
        with self.assertRaises(LimitReached):
            Domain.objects.create(tenant=self.tenant, domain='acme-test-extra.example.test', is_primary=False)

    def test_check_can_create_unlimited(self):
        set_value(self.tier, 'catalogue.max_products', unlimited=True)
        for n in range(3):
            make_product('ACME-TEST {}'.format(n))
        check_can_create(self.tenant, 'catalogue.max_products')
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_guards --noinput`
Expected: ImportError for `apps.subscriptions.guards`.

- [ ] **Step 3: Write the usage counters** — `apps/subscriptions/usage.py`

(Task 9 adds the plan helpers to this file.)

```python
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django_tenants.utils import get_tenant_domain_model
from oscar.core.loading import get_model

USAGE_TTL = 60


def _products(tenant):
    Product = get_model('catalogue', 'Product')
    return Product.objects.exclude(structure=Product.CHILD).count()


def _categories(tenant):
    return get_model('catalogue', 'Category').objects.count()


def _staff(tenant):
    return get_user_model().objects.filter(is_staff=True, is_active=True).count()


def _domains(tenant):
    return get_tenant_domain_model().objects.filter(tenant_id=tenant.pk, is_primary=False).count()


_COUNTERS = {
    'catalogue.max_products': _products,
    'catalogue.max_categories': _categories,
    'staff.max_users': _staff,
    'domains.max_custom': _domains,
}
COUNTED_LIMITS = tuple(_COUNTERS)


def count_usage(tenant, key):
    """Current count for a limit, read from the current schema. Not cached (used by guards)."""
    return _COUNTERS[key](tenant)


def usage_for(tenant):
    key = 'entitlements:usage:{}'.format(tenant.schema_name)
    usage = cache.get(key)
    if usage is None:
        usage = {name: count_usage(tenant, name) for name in COUNTED_LIMITS}
        cache.set(key, usage, USAGE_TTL)
    return usage
```

- [ ] **Step 4: Write the guards** — `apps/subscriptions/guards.py`

```python
import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _

from apps.subscriptions import registry, resolver
from apps.subscriptions.usage import count_usage

logger = logging.getLogger('primzel.subscriptions')


class FeatureDisabled(PermissionDenied):
    def __init__(self, key):
        super().__init__(key)
        self.key = key


class LimitReached(ValidationError):
    def __init__(self, key, limit_value):
        definition = registry.get(key)
        label = definition.label.lower() if definition else key
        super().__init__(_("You've reached your plan's limit of %(limit)s %(label)s. Upgrade to add more.")
                         % {'limit': limit_value, 'label': label})
        self.key = key
        self.limit_value = limit_value


def require_feature(tenant, key):
    if not resolver.has_feature(tenant, key):
        logger.info('feature_blocked key=%s schema=%s', key, tenant.schema_name)
        raise FeatureDisabled(key)


def check_can_create(tenant, key):
    limit_value = resolver.get_limit(tenant, key)
    if limit_value is None:
        return
    if count_usage(tenant, key) >= limit_value:
        logger.info('limit_blocked key=%s schema=%s', key, tenant.schema_name)
        raise LimitReached(key, limit_value)
```

- [ ] **Step 5: Append the guard handlers** — at the end of `apps/subscriptions/signals.py`

```python
# --- Limit guards: checked on every create, whatever the code path (dashboard, importers, admin, shell) ---
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.models.signals import pre_save  # noqa: E402
from django_tenants.utils import get_public_schema_name, get_tenant_domain_model  # noqa: E402
from oscar.core.loading import get_model  # noqa: E402


def _current_tenant():
    tenant = getattr(connection, 'tenant', None)
    if tenant is None or tenant.schema_name == get_public_schema_name():
        return None
    return tenant


def _guard(key, instance, raw):
    from apps.subscriptions.guards import check_can_create
    if raw or not instance._state.adding:
        return
    tenant = _current_tenant()
    if tenant is not None:
        check_can_create(tenant, key)


def guard_product(sender, instance, raw=False, **kwargs):
    if instance.structure != sender.CHILD:
        _guard('catalogue.max_products', instance, raw)


def guard_category(sender, instance, raw=False, **kwargs):
    _guard('catalogue.max_categories', instance, raw)


def guard_staff_user(sender, instance, raw=False, **kwargs):
    from apps.subscriptions.guards import check_can_create
    if raw or not (instance.is_staff and instance.is_active):
        return
    if not instance._state.adding:
        before = sender.objects.filter(pk=instance.pk).values_list('is_staff', 'is_active').first()
        if before and before[0] and before[1]:
            return  # already counted
    tenant = _current_tenant()
    if tenant is not None:
        check_can_create(tenant, 'staff.max_users')


def guard_domain(sender, instance, raw=False, **kwargs):
    from apps.subscriptions.guards import check_can_create
    if raw or not instance._state.adding or instance.is_primary:
        return
    tenant = instance.tenant
    if tenant.schema_name != get_public_schema_name():
        check_can_create(tenant, 'domains.max_custom')


def connect_guards():
    pre_save.connect(guard_product, sender=get_model('catalogue', 'Product'), dispatch_uid='subs_guard_product')
    pre_save.connect(guard_category, sender=get_model('catalogue', 'Category'), dispatch_uid='subs_guard_category')
    pre_save.connect(guard_staff_user, sender=get_user_model(), dispatch_uid='subs_guard_staff')
    pre_save.connect(guard_domain, sender=get_tenant_domain_model(), dispatch_uid='subs_guard_domain')
```

- [ ] **Step 6: Connect the guards in `ready()`**

In `apps/subscriptions/apps.py`, add this to `ready()` after the signals import:

```python
        signals.connect_guards()
```

Change the import line to `from apps.subscriptions import signals`, without the `# noqa`.

- [ ] **Step 7: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions --noinput`
Expected: all pass.

- [ ] **Step 8: Run the existing suites to confirm the Legacy tier keeps them green**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard --noinput`
Expected: the same result as on `master` (no new failures).

- [ ] **Step 9: Commit**

```bash
git add apps/subscriptions
git commit -m "feat(subscriptions): usage counts and limit guards on product, category, staff and domain create"
```

---

### Task 6: Lifecycle services and audit

**Files:**
- Create: `apps/subscriptions/services.py`, `apps/subscriptions/tests/test_services.py`

**Interfaces:**
- Consumes: the models, `status`, `resolver.invalidate_tenant`, `SubscriptionSettings.load()`.
- Produces (each takes `actor`, a user or `None`, and raises `django.core.exceptions.ValidationError` on bad input):
  - `assign_tier(tenant, tier, current_period_end, billing_cycle, actor, note='') -> TenantSubscription`
  - `extend_grace(subscription, until, actor, note)`
  - `suspend(subscription, actor, reason)`
  - `unsuspend(subscription, actor, note)`
  - `set_override(tenant, entitlement, actor, note, enabled=False, limit=0, unlimited=False, expires_at=None) -> TenantEntitlementOverride`
  - `remove_override(override, actor, note)`
  - `needs_attention() -> list[dict(tenant, subscription, status)]`

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_services.py`

```python
import datetime

from django.core.exceptions import ValidationError

from apps.subscriptions import services, status
from apps.subscriptions.models import Entitlement, SubscriptionEvent, TenantSubscription, Tier
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, make_user, subscribe

DAY = datetime.timedelta(days=1)


class ServiceTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user('acme-test-admin', staff=True)
        self.tier = make_tier()

    def test_assign_tier_creates_then_changes_with_events_and_audit(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            sub = services.assign_tier(self.tenant, self.tier, TODAY + 30 * DAY, 'annual', self.admin)
        self.assertEqual(sub.grace_until, TODAY + 37 * DAY)
        line = logs.output[0]
        self.assertIn('subscription_audit action=tier_changed keys=- tenant={} actor_id={}'.format(
            self.tenant.schema_name, self.admin.pk), line)
        services.assign_tier(self.tenant, self.tier, TODAY + 60 * DAY, 'annual', self.admin)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first().action, 'renewed')

    def test_extend_grace_needs_future_date_and_note(self):
        sub = subscribe(self.tenant, self.tier, period_end=TODAY - 10 * DAY, grace_until=TODAY - DAY)
        with self.assertRaises(ValidationError):
            services.extend_grace(sub, TODAY, self.admin, 'ACME-TEST')
        with self.assertRaises(ValidationError):
            services.extend_grace(sub, TODAY + 5 * DAY, self.admin, '  ')
        services.extend_grace(sub, TODAY + 5 * DAY, self.admin, 'ACME-TEST promise to pay')
        sub.refresh_from_db()
        self.assertEqual(status.status_of(sub), status.GRACE)
        self.assertEqual(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first().action, 'grace_extended')

    def test_suspend_and_unsuspend(self):
        sub = subscribe(self.tenant, self.tier)
        with self.assertRaises(ValidationError):
            services.suspend(sub, self.admin, '')
        services.suspend(sub, self.admin, 'ACME-TEST unpaid')
        self.assertEqual(status.status_of(TenantSubscription.objects.get(pk=sub.pk)), status.SUSPENDED)
        services.unsuspend(sub, self.admin, 'ACME-TEST paid')
        self.assertIsNone(TenantSubscription.objects.get(pk=sub.pk).suspended_at)

    def test_overrides(self):
        subscribe(self.tenant, self.tier)
        products = Entitlement.objects.get(key='catalogue.max_products')
        with self.assertRaises(ValidationError):
            services.set_override(self.tenant, products, self.admin, '', limit=10)
        override = services.set_override(self.tenant, products, self.admin, 'ACME-TEST deal', limit=10,
                                          expires_at=TODAY + 90 * DAY)
        self.assertEqual(override.created_by_id, self.admin.pk)
        services.remove_override(override, self.admin, 'ACME-TEST ended')
        actions = list(SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).values_list('action', flat=True))
        self.assertEqual(actions[:2], ['override_removed', 'override_set'])

    def test_audit_never_logs_notes(self):
        sub = subscribe(self.tenant, self.tier)
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.suspend(sub, self.admin, 'ACME-TEST secret reason')
        self.assertNotIn('secret', ''.join(logs.output))

    def test_needs_attention(self):
        subscribe(self.tenant, self.tier, period_end=TODAY + 3 * DAY)
        rows = services.needs_attention()
        self.assertEqual([r['tenant'].pk for r in rows], [self.tenant.pk])
        TenantSubscription.objects.filter(tenant=self.tenant).update(current_period_end=TODAY + 60 * DAY,
                                                                     grace_until=TODAY + 67 * DAY)
        self.assertEqual(services.needs_attention(), [])
        TenantSubscription.objects.filter(tenant=self.tenant).delete()
        self.assertEqual(services.needs_attention()[0]['status'], status.NONE)
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_services --noinput`
Expected: ImportError for `apps.subscriptions.services`.

- [ ] **Step 3: Write the services** — `apps/subscriptions/services.py`

```python
"""Every change to a subscription or override goes through here: validated, evented, audited."""
import datetime
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django_tenants.utils import get_public_schema_name, get_tenant_model

from apps.subscriptions import resolver, status
from apps.subscriptions.models import (SubscriptionEvent, SubscriptionSettings, TenantEntitlementOverride,
                                       TenantSubscription)

audit_log = logging.getLogger('primzel.audit')


def _actor(user):
    if user is None or not getattr(user, 'pk', None):
        return None, 'system'
    return user.pk, user.get_username()


def _require_text(value, field):
    if not (value or '').strip():
        raise ValidationError({field: _('This field is required.')})
    return value.strip()


def _record(tenant, action, actor, note='', keys=(), **details):
    actor_id, actor_label = _actor(actor)
    if keys:
        details['keys'] = sorted(keys)
    SubscriptionEvent.objects.create(tenant_id=tenant.pk, action=action, details=details, actor_id=actor_id,
                                     actor_label=actor_label, note=note)
    audit_log.info('subscription_audit action=%s keys=%s tenant=%s actor_id=%s', action,
                   ','.join(sorted(keys)) or '-', tenant.schema_name, actor_id or '-')
    resolver.invalidate_tenant(tenant)


@transaction.atomic
def assign_tier(tenant, tier, current_period_end, billing_cycle, actor, note=''):
    sub = TenantSubscription.objects.select_for_update().select_related('tier').filter(tenant=tenant).first()
    if sub is None:
        sub = TenantSubscription(tenant=tenant)
        action, old_slug = 'tier_changed', ''
    else:
        old_slug = sub.tier.slug
        action = 'renewed' if old_slug == tier.slug else 'tier_changed'
    sub.tier = tier
    sub.current_period_end = current_period_end
    sub.billing_cycle = billing_cycle
    sub.grace_until = None  # recomputed from the tier's grace_days
    sub.save()
    _record(tenant, action, actor, note, old_tier=old_slug, new_tier=tier.slug,
            current_period_end=current_period_end.isoformat())
    return sub


@transaction.atomic
def extend_grace(subscription, until, actor, note):
    note = _require_text(note, 'note')
    if until is None or until <= status.today():
        raise ValidationError({'until': _('Choose a date after today.')})
    subscription.grace_until = until
    subscription.save(update_fields=['grace_until', 'updated_at'])
    _record(subscription.tenant, 'grace_extended', actor, note, grace_until=until.isoformat())


@transaction.atomic
def suspend(subscription, actor, reason):
    reason = _require_text(reason, 'reason')
    subscription.suspended_at = datetime.datetime.now()
    subscription.suspended_reason = reason
    subscription.save(update_fields=['suspended_at', 'suspended_reason', 'updated_at'])
    _record(subscription.tenant, 'suspended', actor, reason)


@transaction.atomic
def unsuspend(subscription, actor, note):
    note = _require_text(note, 'note')
    subscription.suspended_at = None
    subscription.save(update_fields=['suspended_at', 'updated_at'])
    _record(subscription.tenant, 'unsuspended', actor, note)


@transaction.atomic
def set_override(tenant, entitlement, actor, note, enabled=False, limit=0, unlimited=False, expires_at=None):
    note = _require_text(note, 'note')
    actor_id, actor_label = _actor(actor)
    override, _created = TenantEntitlementOverride.objects.update_or_create(
        tenant=tenant, entitlement=entitlement,
        defaults={'enabled': enabled, 'limit': limit or 0, 'unlimited': unlimited, 'expires_at': expires_at,
                  'note': note, 'created_by_id': actor_id, 'created_by_label': actor_label})
    _record(tenant, 'override_set', actor, note, keys=[entitlement.key],
            expires_at=expires_at.isoformat() if expires_at else None)
    return override


@transaction.atomic
def remove_override(override, actor, note):
    note = _require_text(note, 'note')
    tenant, key = override.tenant, override.entitlement.key
    override.delete()
    _record(tenant, 'override_removed', actor, note, keys=[key])


def needs_attention():
    """Stores ending soon, in grace, expired (not suspended), or with no subscription."""
    day = status.today()
    horizon = day + datetime.timedelta(days=SubscriptionSettings.load().alert_days_before_end)
    rows = []
    tenants = get_tenant_model().objects.exclude(schema_name=get_public_schema_name()).order_by('name')
    subs = {s.tenant_id: s for s in TenantSubscription.objects.select_related('tier')}
    for tenant in tenants:
        sub = subs.get(tenant.pk)
        state = status.status_of(sub, day)
        if state in (status.GRACE, status.EXPIRED, status.NONE) or (
                state in (status.ACTIVE, status.TRIAL) and sub.current_period_end <= horizon):
            rows.append({'tenant': tenant, 'subscription': sub, 'status': state})
    return rows
```

- [ ] **Step 4: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_services --noinput`
Expected: 6 tests, OK.

- [ ] **Step 5: Commit**

```bash
git add apps/subscriptions
git commit -m "feat(subscriptions): lifecycle services with append-only events and audit log"
```

---

### Task 7: Middleware: dashboard gating, suspension, upgrade page

**Files:**
- Create: `apps/subscriptions/paths.py`, `apps/subscriptions/middleware.py`, `apps/subscriptions/templates/subscriptions/upgrade.html`, `apps/subscriptions/templates/subscriptions/store_unavailable.html`, `apps/subscriptions/tests/test_middleware.py`
- Modify: `e_store_primzel/settings/middleware.py`

**Interfaces:**
- Consumes: `resolver.get_entitlements`, `guards.FeatureDisabled`, `guards.LimitReached`, `SubscriptionSettings.load()`, `registry.get`.
- Produces:
  - `paths.DASHBOARD_PREFIX_FEATURES: dict[str, str]`
  - `paths.feature_for_path(path) -> str | None`
  - `paths.is_always_allowed(path) -> bool`
  - `middleware.TierMiddleware`, which sets `request.entitlements`
  - `middleware.upgrade_response(request, key) -> HttpResponse` (403)
  - URL name `dashboard:plan:plan` is used, and created in Task 9. Until Task 9 lands, `is_always_allowed` must tolerate `NoReverseMatch`.

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_middleware.py`

```python
import datetime

from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.subscriptions.models import TenantSubscription
from apps.subscriptions.paths import feature_for_path
from apps.subscriptions.tests.utils import (SubscriptionTestCase, make_category, make_tier, make_user, set_value,
                                            subscribe)


class PathTests(SubscriptionTestCase):
    def test_prefix_map(self):
        root = reverse('dashboard:index')
        self.assertEqual(feature_for_path(root + 'offers/'), 'dashboard.offers')
        self.assertEqual(feature_for_path(root + 'ranges/1/'), 'dashboard.offers')
        self.assertEqual(feature_for_path(root + 'banners/'), 'dashboard.banners')
        self.assertIsNone(feature_for_path(root + 'catalogue/'))
        self.assertIsNone(feature_for_path('/offers/'))


class MiddlewareTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'catalogue.max_categories', limit=1)
        self.sub = subscribe(self.tenant, self.tier)
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)
        self.client.force_login(self.staff)

    def test_disabled_feature_gets_upgrade_page(self):
        response = self.client.get(reverse('dashboard:dashboard_banners:banner-list'))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Banners editor', status_code=403)

    def test_enabled_feature_passes(self):
        set_value(self.tier, 'dashboard.banners', enabled=True)
        response = self.client.get(reverse('dashboard:dashboard_banners:banner-list'))
        self.assertEqual(response.status_code, 200)

    def test_ungated_dashboard_page_untouched(self):
        self.assertEqual(self.client.get(reverse('dashboard:index')).status_code, 200)

    def test_limit_reached_in_dashboard_redirects_with_message(self):
        make_category('ACME-TEST existing')
        response = self.client.post(reverse('dashboard:catalogue-category-create'),
                                    {'name': 'ACME-TEST new', '_position': 'first-child', '_ref_node_id': ''},
                                    HTTP_REFERER='http://tenant.fast-test.com' + reverse('dashboard:index'))
        self.assertEqual(response.status_code, 302)
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any('limit of 1 categories' in m for m in messages))

    def test_suspended_store(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(suspended_at=datetime.datetime(2030, 6, 1))
        anonymous = TenantClient(self.tenant)
        self.assertEqual(anonymous.get('/').status_code, 503)
        response = self.client.get(reverse('dashboard:index'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('dashboard:plan:plan'))
```

Notes for the implementer:
- `test_limit_reached_in_dashboard_redirects_with_message`: if Oscar's category form needs other POST fields in this version, read `oscar/apps/dashboard/catalogue/forms.py` (`CategoryForm`) and add them. The assertion is the 302 plus the message.
- `test_suspended_store` needs Task 9's URL. Mark it `@unittest.skip('needs Task 9')` now and remove the skip in Task 9.

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_middleware --noinput`
Expected: ImportError for `apps.subscriptions.paths`.

- [ ] **Step 3: Write the path rules** — `apps/subscriptions/paths.py`

```python
from django.conf import settings
from django.urls import NoReverseMatch, reverse

# Path prefixes under the dashboard root, as mounted in apps/dashboard/apps.py → entitlement key.
# Anything not listed here is not gated by tiers (staff-only rules still apply).
DASHBOARD_PREFIX_FEATURES = {
    'banners/': 'dashboard.banners',
    'menus/': 'dashboard.navigation_menus',
    'partner-configurable-menu/': 'dashboard.navigation_menus',
    'pages/': 'dashboard.pages',
    'offers/': 'dashboard.offers',
    'ranges/': 'dashboard.offers',
    'vouchers/': 'dashboard.vouchers',
    'reviews/': 'dashboard.reviews',
    'reports/': 'dashboard.reports',
    'comms/': 'dashboard.communications',
}


def dashboard_root():
    return reverse('dashboard:index')


def feature_for_path(path):
    root = dashboard_root()
    if not path.startswith(root):
        return None
    rest = path[len(root):]
    for prefix, key in DASHBOARD_PREFIX_FEATURES.items():
        if rest.startswith(prefix):
            return key
    return None


def _safe_reverse(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def is_always_allowed(path):
    """Paths a suspended store can still reach: its plan page, dashboard login/logout, assets, payment callbacks."""
    exact = {_safe_reverse('dashboard:plan:plan'), _safe_reverse('dashboard:login'), _safe_reverse('dashboard:logout')}
    if path in exact:
        return True
    prefixes = [p for p in (settings.STATIC_URL, getattr(settings, 'MEDIA_URL', None), '/ipn/') if p]
    return any(path.startswith(p) for p in prefixes)
```

- [ ] **Step 4: Write the middleware** — `apps/subscriptions/middleware.py`

```python
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import registry, status
from apps.subscriptions.guards import FeatureDisabled, LimitReached
from apps.subscriptions.paths import dashboard_root, feature_for_path, is_always_allowed
from apps.subscriptions.resolver import get_entitlements


def upgrade_response(request, key):
    from apps.subscriptions.models import SubscriptionSettings
    definition = registry.get(key)
    return render(request, 'subscriptions/upgrade.html', {
        'feature_label': definition.label if definition else key,
        'upgrade_url': SubscriptionSettings.load().upgrade_url,
    }, status=403)


class TierMiddleware:
    """Place after AuthenticationMiddleware and MessageMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, 'tenant', None)
        if tenant is None or tenant.schema_name == get_public_schema_name():
            return self.get_response(request)
        entitlements = get_entitlements(tenant)
        request.entitlements = entitlements
        path = request.path_info

        if entitlements.status == status.SUSPENDED and not is_always_allowed(path):
            user = request.user
            if path.startswith(dashboard_root()) and user.is_authenticated and user.is_staff:
                return redirect('dashboard:plan:plan')
            return render(request, 'subscriptions/store_unavailable.html', status=503)

        key = feature_for_path(path)
        if key and not entitlements.has_feature(key):
            return upgrade_response(request, key)
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, FeatureDisabled):
            return upgrade_response(request, exception.key)
        if isinstance(exception, LimitReached) and request.path_info.startswith(dashboard_root()):
            messages.error(request, exception.messages[0])
            referer = request.META.get('HTTP_REFERER', '')
            if url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
                return redirect(referer)
            return redirect('dashboard:index')
        return None
```

- [ ] **Step 5: Write the templates**

`apps/subscriptions/templates/subscriptions/upgrade.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Not in your plan" %} | {{ block.super }}{% endblock %}
{% block dashboard_content %}
  <div class="card card-body">
    <h2><i class="fas fa-lock"></i> {% blocktrans with label=feature_label %}{{ label }} isn't included in your plan{% endblocktrans %}</h2>
    <p>{% trans "Your existing content is safe. Upgrade your plan to use this feature again." %}</p>
    <p>
      <a class="btn btn-secondary" href="{% url 'dashboard:index' %}">{% trans "Back to dashboard" %}</a>
      {% if upgrade_url %}<a class="btn btn-primary" href="{{ upgrade_url }}" rel="noopener">{% trans "Upgrade" %}</a>{% endif %}
    </p>
  </div>
{% endblock %}
```

`apps/subscriptions/templates/subscriptions/store_unavailable.html` (standalone, with no store data):

```django
{% load i18n %}<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{% trans "Store unavailable" %}</title></head>
<body style="font-family: sans-serif; text-align: center; padding: 4rem;">
  <h1>{% trans "This store is currently unavailable." %}</h1>
  <p>{% trans "Please check back later." %}</p>
</body></html>
```

- [ ] **Step 6: Register the middleware** — in `e_store_primzel/settings/middleware.py`, insert it after the messages middleware:

```python
    'django.contrib.messages.middleware.MessageMiddleware',
    'apps.subscriptions.middleware.TierMiddleware',
```

- [ ] **Step 7: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions --noinput`
Expected: all pass (the suspended test is skipped until Task 9).

- [ ] **Step 8: Commit**

```bash
git add apps/subscriptions e_store_primzel/settings/middleware.py
git commit -m "feat(subscriptions): gate dashboard features, suspended stores and limit messages in middleware"
```

---

### Task 8: Platform admin (public schema only)

**Files:**
- Create: `apps/subscriptions/admin.py`, `apps/subscriptions/admin_forms.py`, `apps/subscriptions/templatetags/__init__.py`, `apps/subscriptions/templatetags/subscription_tags.py`, `apps/subscriptions/templates/subscriptions/admin_action.html`, `templates/admin/index.html`, `apps/subscriptions/tests/test_admin.py`

**Interfaces:**
- Consumes: `services.*`, the models.
- Produces:
  - `admin.PublicSchemaOnlyMixin`
  - admin URL names `admin:subscriptions_tenantsubscription_extend_grace`, `admin:subscriptions_tenantsubscription_suspend`, `admin:subscriptions_tenantsubscription_unsuspend` (each takes `object_id`)
  - template tag `{% subscriptions_attention user as rows %}` (Task 9 adds more tags to the same library)

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_admin.py`

The admin runs on the public schema. Tests call the admin classes directly with a request factory on the public schema, and also check that store-schema requests are refused.

```python
import datetime
from unittest import mock

from django.contrib.admin.sites import site
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import connection
from django.test import RequestFactory

from apps.subscriptions.models import SubscriptionEvent, TenantSubscription, Tier
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, subscribe


def fake_user(superuser, has_perm=False):
    # A stand-in user: the public schema may not hold auth tables, and the admin only reads these attributes.
    return mock.Mock(pk=990, is_authenticated=True, is_active=True, is_staff=True, is_superuser=superuser,
                     has_perm=mock.Mock(return_value=has_perm),
                     get_username=mock.Mock(return_value='acme-test-root'))


class AdminTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.sub = subscribe(self.tenant, make_tier())
        self.superuser = fake_user(superuser=True)
        self.model_admin = site._registry[TenantSubscription]
        self.factory = RequestFactory()

    def _request(self, method='get', data=None, user=None):
        request = getattr(self.factory, method)('/admin/', data or {})
        request.user = user or self.superuser
        request._dont_enforce_csrf_checks = True
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def _public(self):
        connection.set_schema_to_public()
        self.addCleanup(connection.set_tenant, self.tenant)

    def test_refused_on_store_schema(self):
        # SubscriptionTestCase leaves the connection on the store schema.
        self.assertFalse(self.model_admin.has_module_permission(self._request()))
        self.assertFalse(self.model_admin.has_view_permission(self._request()))

    def test_allowed_on_public_schema_for_superuser_or_permission_only(self):
        self._public()
        self.assertTrue(self.model_admin.has_change_permission(self._request()))
        self.assertFalse(self.model_admin.has_change_permission(self._request(user=fake_user(False))))
        self.assertTrue(self.model_admin.has_change_permission(self._request(user=fake_user(False, True))))
        self.assertFalse(self.model_admin.has_module_permission(self._request(user=AnonymousUser())))

    def test_extend_grace_view(self):
        self._public()
        until = (TODAY + datetime.timedelta(days=20)).isoformat()
        response = self.model_admin.extend_grace_view(
            self._request('post', {'until': until, 'note': 'ACME-TEST'}), str(self.sub.pk))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TenantSubscription.objects.get(pk=self.sub.pk).grace_until.isoformat(), until)
        event = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual((event.action, event.actor_id), ('grace_extended', 990))

    def test_events_are_read_only_and_fallback_tier_undeletable(self):
        self._public()
        event_admin = site._registry[SubscriptionEvent]
        request = self._request()
        self.assertFalse(event_admin.has_add_permission(request))
        self.assertFalse(event_admin.has_change_permission(request))
        self.assertFalse(event_admin.has_delete_permission(request))
        tier_admin = site._registry[Tier]
        self.assertFalse(tier_admin.has_delete_permission(request, Tier.fallback()))
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_admin --noinput`
Expected: `KeyError: TenantSubscription` (not registered).

- [ ] **Step 3: Write the admin forms** — `apps/subscriptions/admin_forms.py`

```python
from django import forms

from apps.subscriptions.models import TenantEntitlementOverride, TenantSubscription


class SubscriptionForm(forms.ModelForm):
    note = forms.CharField(widget=forms.Textarea(attrs={'rows': 2}), required=False,
                           help_text='Why this change was made (kept in the event history).')

    class Meta:
        model = TenantSubscription
        fields = ['tenant', 'tier', 'current_period_end', 'billing_cycle']


class OverrideForm(forms.ModelForm):
    class Meta:
        model = TenantEntitlementOverride
        fields = ['tenant', 'entitlement', 'enabled', 'unlimited', 'limit', 'expires_at', 'note']


class ExtendGraceForm(forms.Form):
    until = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    note = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}))


class ReasonForm(forms.Form):
    note = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), label='Reason / note')
```

- [ ] **Step 4: Write the admin** — `apps/subscriptions/admin.py`

```python
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db import connection
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django_tenants.utils import get_public_schema_name

from apps.subscriptions import services, status
from apps.subscriptions.admin_forms import ExtendGraceForm, OverrideForm, ReasonForm, SubscriptionForm
from apps.subscriptions.models import (Entitlement, SubscriptionEvent, SubscriptionSettings,
                                       TenantEntitlementOverride, TenantSubscription, Tier, TierEntitlement)

PERMISSION = 'subscriptions.manage_subscriptions'


def can_manage(request):
    user = request.user
    return (connection.schema_name == get_public_schema_name() and user.is_authenticated and user.is_active
            and user.is_staff and (user.is_superuser or user.has_perm(PERMISSION)))


class PublicSchemaOnlyMixin:
    """Deny by default: only on the public schema, only for superusers or holders of the permission."""

    def has_module_permission(self, request):
        return can_manage(request)

    def has_view_permission(self, request, obj=None):
        return can_manage(request)

    def has_add_permission(self, request, *args):
        return can_manage(request)

    def has_change_permission(self, request, obj=None):
        return can_manage(request)

    def has_delete_permission(self, request, obj=None):
        return can_manage(request)


@admin.register(Entitlement)
class EntitlementAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    list_display = ('key', 'kind', 'label', 'group', 'display_order', 'is_active')
    list_filter = ('kind', 'group', 'is_active')
    readonly_fields = ('key', 'kind', 'group', 'is_active')
    fields = ('key', 'kind', 'group', 'is_active', 'label', 'description', 'display_order')

    def has_add_permission(self, request, *args):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class TierEntitlementInline(admin.TabularInline):
    model = TierEntitlement
    fields = ('entitlement', 'enabled', 'unlimited', 'limit')
    readonly_fields = ('entitlement',)
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False  # rows are created for every key automatically

    def has_view_permission(self, request, obj=None):
        return can_manage(request)

    def has_change_permission(self, request, obj=None):
        return can_manage(request)

    def get_queryset(self, request):
        return super().get_queryset(request).filter(entitlement__is_active=True).select_related('entitlement')


@admin.register(Tier)
class TierAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    list_display = ('name', 'slug', 'is_public', 'is_fallback', 'is_trial', 'grace_days', 'display_order')
    prepopulated_fields = {'slug': ('name',)}
    inlines = [TierEntitlementInline]

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.is_fallback or obj.subscriptions.exists()):
            return False
        return can_manage(request)


@admin.register(TenantSubscription)
class TenantSubscriptionAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    form = SubscriptionForm
    list_display = ('tenant', 'tier', 'status_label', 'current_period_end', 'grace_until', 'billing_cycle',
                    'action_links')
    list_filter = ('tier', 'billing_cycle')
    search_fields = ('tenant__name', 'tenant__schema_name')
    readonly_fields = ('grace_until', 'suspended_at', 'suspended_reason')

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Status')
    def status_label(self, obj):
        return status.status_of(obj)

    @admin.display(description='Actions')
    def action_links(self, obj):
        from django.utils.html import format_html
        name = 'admin:subscriptions_tenantsubscription_{}'
        links = [('Extend grace', name.format('extend_grace'))]
        links.append(('Unsuspend', name.format('unsuspend')) if obj.suspended_at else
                     ('Suspend', name.format('suspend')))
        return format_html(' | '.join('<a href="{}">{}</a>'.format(reverse(url, args=[obj.pk]), label)
                                      for label, url in links))

    def save_model(self, request, obj, form, change):
        # Never save directly: go through the service so an event and audit line are written.
        services.assign_tier(form.cleaned_data['tenant'], form.cleaned_data['tier'],
                             form.cleaned_data['current_period_end'], form.cleaned_data['billing_cycle'],
                             request.user, form.cleaned_data.get('note', ''))
        obj.pk = TenantSubscription.objects.get(tenant=form.cleaned_data['tenant']).pk

    def get_urls(self):
        info = 'subscriptions_tenantsubscription_{}'
        return [
            path('<str:object_id>/extend-grace/', self.admin_site.admin_view(self.extend_grace_view),
                 name=info.format('extend_grace')),
            path('<str:object_id>/suspend/', self.admin_site.admin_view(self.suspend_view),
                 name=info.format('suspend')),
            path('<str:object_id>/unsuspend/', self.admin_site.admin_view(self.unsuspend_view),
                 name=info.format('unsuspend')),
        ] + super().get_urls()

    def _action(self, request, object_id, form_class, title, run):
        if not can_manage(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        subscription = get_object_or_404(TenantSubscription.objects.select_related('tenant', 'tier'), pk=object_id)
        form = form_class(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                run(subscription, form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                self.message_user(request, '{}: done.'.format(title), messages.SUCCESS)
                return redirect('admin:subscriptions_tenantsubscription_changelist')
        context = dict(self.admin_site.each_context(request), title='{}: {}'.format(title, subscription.tenant.name),
                       form=form, subscription=subscription, opts=self.model._meta)
        return TemplateResponse(request, 'subscriptions/admin_action.html', context)

    def extend_grace_view(self, request, object_id):
        return self._action(request, object_id, ExtendGraceForm, 'Extend grace',
                            lambda sub, data: services.extend_grace(sub, data['until'], request.user, data['note']))

    def suspend_view(self, request, object_id):
        return self._action(request, object_id, ReasonForm, 'Suspend',
                            lambda sub, data: services.suspend(sub, request.user, data['note']))

    def unsuspend_view(self, request, object_id):
        return self._action(request, object_id, ReasonForm, 'Unsuspend',
                            lambda sub, data: services.unsuspend(sub, request.user, data['note']))


@admin.register(TenantEntitlementOverride)
class OverrideAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    form = OverrideForm
    list_display = ('tenant', 'entitlement', 'enabled', 'unlimited', 'limit', 'expires_at', 'created_by_label')
    list_filter = ('entitlement',)

    def save_model(self, request, obj, form, change):
        data = form.cleaned_data
        saved = services.set_override(data['tenant'], data['entitlement'], request.user, data['note'],
                                      enabled=data['enabled'], limit=data['limit'], unlimited=data['unlimited'],
                                      expires_at=data['expires_at'])
        obj.pk = saved.pk

    def delete_model(self, request, obj):
        services.remove_override(obj, request.user, 'Removed in platform admin')

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self.delete_model(request, obj)


@admin.register(SubscriptionEvent)
class SubscriptionEventAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    list_display = ('created_at', 'tenant_id', 'action', 'actor_label')
    list_filter = ('action',)

    def has_add_permission(self, request, *args):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SubscriptionSettings)
class SubscriptionSettingsAdmin(PublicSchemaOnlyMixin, admin.ModelAdmin):
    def has_add_permission(self, request, *args):
        return can_manage(request) and not SubscriptionSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
```

- [ ] **Step 5: Write the action form template** — `apps/subscriptions/templates/subscriptions/admin_action.html`

```django
{% extends "admin/base_site.html" %}
{% block content %}
  <form method="post">{% csrf_token %}
    {{ form.as_p }}
    <input type="submit" class="default" value="{{ title }}">
    <a href="{% url 'admin:subscriptions_tenantsubscription_changelist' %}">Cancel</a>
  </form>
{% endblock %}
```

- [ ] **Step 6: Write the attention template tag** — `apps/subscriptions/templatetags/subscription_tags.py`

```python
from django import template

register = template.Library()


@register.simple_tag
def subscriptions_attention(request):
    from apps.subscriptions.admin import can_manage
    from apps.subscriptions.services import needs_attention
    if not can_manage(request):
        return []
    return needs_attention()
```

- [ ] **Step 7: Add the Needs attention block** — `templates/admin/index.html`

```django
{% extends "admin/index.html" %}
{% load subscription_tags %}
{% block content %}
  {% subscriptions_attention request as rows %}
  {% if rows %}
    <div class="module" style="margin-bottom: 20px;">
      <h2>Stores that need attention</h2>
      <table style="width: 100%;">
        <thead><tr><th>Store</th><th>Tier</th><th>Status</th><th>Ends</th><th>Grace until</th><th></th></tr></thead>
        <tbody>
        {% for row in rows %}
          <tr>
            <td>{{ row.tenant.name }}</td>
            <td>{{ row.subscription.tier.name|default:"—" }}</td>
            <td>{{ row.status }}</td>
            <td>{{ row.subscription.current_period_end|default:"—" }}</td>
            <td>{{ row.subscription.grace_until|default:"—" }}</td>
            <td>
              {% if row.subscription %}
                <a href="{% url 'admin:subscriptions_tenantsubscription_extend_grace' row.subscription.pk %}">Extend grace</a> |
                <a href="{% url 'admin:subscriptions_tenantsubscription_suspend' row.subscription.pk %}">Suspend</a> |
                <a href="{% url 'admin:subscriptions_tenantsubscription_change' row.subscription.pk %}">Change tier / renew</a>
              {% else %}
                <a href="{% url 'admin:subscriptions_tenantsubscription_add' %}">Add subscription</a>
              {% endif %}
            </td>
          </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>
  {% endif %}
  {{ block.super }}
{% endblock %}
```

- [ ] **Step 8: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions --noinput`
Expected: all pass.

- [ ] **Step 9: Check by hand on the public domain**

Open the public-schema admin locally and log in as a platform superuser. The plan assumes the public schema holds `auth_user`, because platform admins already sign in there today; confirm that first. Then check:
- the Tier change page shows one row per key;
- adding a subscription writes an event;
- the index shows the attention block when a store is in grace;
- on a store domain's `/admin/`, the "Tiers and subscriptions" section does not appear.

- [ ] **Step 10: Commit**

```bash
git add apps/subscriptions templates/admin/index.html
git commit -m "feat(subscriptions): public-schema-only platform admin with grace, suspend and attention list"
```

---

### Task 9: Plan & usage page, nav locks and dashboard banner

**Files:**
- Create: `apps/dashboard/plan/__init__.py` (empty), `apps/dashboard/plan/apps.py`, `apps/dashboard/plan/views.py`, `apps/dashboard/plan/templates/oscar/dashboard/plan/plan.html`, `apps/dashboard/plan/tests/__init__.py` (empty), `apps/dashboard/plan/tests/test_views.py`, `apps/subscriptions/templates/subscriptions/banner.html`
- Modify: `apps/subscriptions/usage.py` (append), `apps/subscriptions/templatetags/subscription_tags.py` (append), `apps/dashboard/apps.py`, `e_store_primzel/settings/install_apps.py` (`PRIMZEL_APPS`), `e_store_primzel/settings/base.py` (nav item), `templates/oscar/dashboard/layout.html`, `apps/subscriptions/tests/test_middleware.py` (remove the skip)

**Interfaces:**
- Consumes: `resolver.get_entitlements`, `usage.usage_for`, `usage.COUNTED_LIMITS`, `SubscriptionSettings.load()`, `paths.feature_for_path`.
- Produces:
  - `usage.limit_rows(tenant, entitlements) -> list[dict(key, label, used, limit, percent, warn)]`
  - `usage.feature_groups(entitlements) -> list[(group, [dict(key, label, enabled)])]`
  - `usage.banner_for(tenant, entitlements) -> dict(level, message) | None`
  - template filters `feature_locked` (url, request) and `has_entitlement` (request, key)
  - template tag `plan_banner`
  - URL `dashboard:plan:plan`

- [ ] **Step 1: Write the failing test** — `apps/dashboard/plan/tests/test_views.py`

```python
import datetime

from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.subscriptions.models import TenantSubscription
from apps.subscriptions.tests.utils import (TODAY, SubscriptionTestCase, make_product, make_tier, make_user,
                                            set_value, subscribe)

DAY = datetime.timedelta(days=1)


class PlanPageTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier('acme-test-growth', name='ACME-TEST Growth')
        set_value(self.tier, 'catalogue.max_products', limit=5)
        set_value(self.tier, 'catalogue.max_categories', unlimited=True)
        self.sub = subscribe(self.tenant, self.tier, period_end=TODAY + 60 * DAY)
        self.client = TenantClient(self.tenant)
        self.client.force_login(make_user('acme-test-staff', staff=True))

    def test_staff_only(self):
        anonymous = TenantClient(self.tenant)
        self.assertNotEqual(anonymous.get(reverse('dashboard:plan:plan')).status_code, 200)
        customer = TenantClient(self.tenant)
        customer.force_login(make_user('acme-test-customer'))
        self.assertNotEqual(customer.get(reverse('dashboard:plan:plan')).status_code, 200)

    def test_shows_tier_usage_and_locks(self):
        for n in range(4):
            make_product('ACME-TEST {}'.format(n))
        response = self.client.get(reverse('dashboard:plan:plan'))
        self.assertContains(response, 'ACME-TEST Growth')
        self.assertContains(response, '4 / 5')
        self.assertContains(response, 'Unlimited')
        self.assertContains(response, 'fa-lock')  # banners editor is locked on this tier
        self.assertContains(response, 'of 5 products')  # 80% banner

    def test_grace_and_expired_banners(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - DAY,
                                                                 grace_until=TODAY + 6 * DAY)
        self.assertContains(self.client.get(reverse('dashboard:index')), 'Features will be reduced on')
        TenantSubscription.objects.filter(pk=self.sub.pk).update(grace_until=TODAY - DAY)
        self.assertContains(self.client.get(reverse('dashboard:index')), 'Your plan has ended')

    def test_nav_shows_lock_for_disabled_feature(self):
        response = self.client.get(reverse('dashboard:index'))
        banners_url = reverse('dashboard:dashboard_banners:banner-list')
        self.assertContains(response, 'data-locked-href="{}"'.format(banners_url))
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.plan --noinput`
Expected: an import or module error for `apps.dashboard.plan`.

- [ ] **Step 3: Append the plan helpers** — to the end of `apps/subscriptions/usage.py`

```python
def limit_rows(tenant, entitlements):
    from apps.subscriptions import registry
    used = usage_for(tenant)
    rows = []
    for key in COUNTED_LIMITS:
        limit_value = entitlements.limit(key)
        count = used.get(key, 0)
        if limit_value is None:
            percent = 0
        elif limit_value == 0:
            percent = 100 if count else 0
        else:
            percent = min(100, count * 100 // limit_value)
        # A limit of 0 with nothing used is "not in your plan", not a warning.
        warn = limit_value is not None and (count > limit_value or (limit_value > 0 and percent >= 80))
        rows.append({'key': key, 'label': registry.get(key).label, 'used': count, 'limit': limit_value,
                     'percent': percent, 'warn': warn})
    return rows


def feature_groups(entitlements):
    from apps.subscriptions import registry
    groups = {}
    for d in registry.all_definitions():
        if d.kind == registry.FEATURE:
            groups.setdefault(d.group, []).append(
                {'key': d.key, 'label': d.label, 'enabled': entitlements.has_feature(d.key)})
    return list(groups.items())


def banner_for(tenant, entitlements):
    from django.utils.formats import date_format
    from django.utils.translation import gettext as _

    from apps.subscriptions import status
    from apps.subscriptions.models import SubscriptionSettings
    state = entitlements.status
    if state == status.EXPIRED:
        return {'level': 'danger',
                'message': _('Your plan has ended. Your store is on the %(tier)s plan.') % {'tier': entitlements.tier_name}}
    if state == status.GRACE:
        return {'level': 'warning', 'message': _('Your plan ended on %(end)s. Features will be reduced on %(grace)s.') % {
            'end': date_format(entitlements.current_period_end), 'grace': date_format(entitlements.grace_until)}}
    if state in (status.ACTIVE, status.TRIAL) and entitlements.current_period_end:
        days_left = (entitlements.current_period_end - status.today()).days
        if days_left <= SubscriptionSettings.load().alert_days_before_end:
            return {'level': 'info', 'message': _('Your plan ends on %(end)s.') % {
                'end': date_format(entitlements.current_period_end)}}
    for row in limit_rows(tenant, entitlements):
        if row['warn']:
            return {'level': 'warning', 'message': _("You've used %(used)s of %(limit)s %(label)s on your plan.") % {
                'used': row['used'], 'limit': row['limit'], 'label': row['label'].lower()}}
    return None
```

- [ ] **Step 4: Append the template tags** — to the end of `apps/subscriptions/templatetags/subscription_tags.py`

```python
@register.filter
def feature_locked(url, request):
    from apps.subscriptions.paths import feature_for_path
    entitlements = getattr(request, 'entitlements', None)
    key = feature_for_path(url) if entitlements is not None and url else None
    return bool(key) and not entitlements.has_feature(key)


@register.filter
def has_entitlement(request, key):
    entitlements = getattr(request, 'entitlements', None)
    return entitlements is None or entitlements.has_feature(key)  # no tier context (public) → unrestricted


@register.inclusion_tag('subscriptions/banner.html', takes_context=True)
def plan_banner(context):
    from apps.subscriptions.usage import banner_for
    request = context.get('request')
    entitlements = getattr(request, 'entitlements', None)
    if entitlements is None or not (request.user.is_authenticated and request.user.is_staff):
        return {'banner': None}
    return {'banner': banner_for(request.tenant, entitlements)}
```

`apps/subscriptions/templates/subscriptions/banner.html`:

```django
{% load i18n %}{% if banner %}
<div class="alert alert-{{ banner.level }} mb-0 rounded-0" role="status">
  {{ banner.message }} <a href="{% url 'dashboard:plan:plan' %}" class="alert-link">{% trans "See your plan" %}</a>
</div>{% endif %}
```

- [ ] **Step 5: Write the plan app** — `apps/dashboard/plan/apps.py`

```python
from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class PlanConfig(OscarDashboardConfig):
    name = 'apps.dashboard.plan'
    label = 'plan'
    verbose_name = _('Plan & usage')
    namespace = 'plan'
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.plan.views import PlanView
        return self.post_process_urls([path('', PlanView.as_view(), name='plan')])
```

`apps/dashboard/plan/views.py`:

```python
from django.views.generic import TemplateView

from apps.dashboard.ajax import StaffRequiredMixin
from apps.subscriptions.models import SubscriptionSettings
from apps.subscriptions.resolver import get_entitlements
from apps.subscriptions.usage import banner_for, feature_groups, limit_rows


class PlanView(StaffRequiredMixin, TemplateView):
    """Read-only. Store staff can never change their tier from here."""
    template_name = 'oscar/dashboard/plan/plan.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = self.request.tenant
        entitlements = get_entitlements(tenant)
        ctx.update(entitlements=entitlements, limit_rows=limit_rows(tenant, entitlements),
                   feature_groups=feature_groups(entitlements), banner=banner_for(tenant, entitlements),
                   upgrade_url=SubscriptionSettings.load().upgrade_url)
        return ctx
```

`apps/dashboard/plan/templates/oscar/dashboard/plan/plan.html`:

```django
{% extends "oscar/dashboard/layout.html" %}
{% load i18n %}
{% block title %}{% trans "Plan & usage" %} | {{ block.super }}{% endblock %}
{% block headertext %}{% trans "Plan & usage" %}{% endblock %}
{% block dashboard_content %}
  <div class="card card-body mb-3">
    <h2>{{ entitlements.tier_name|default:_("No plan") }} <small class="text-muted">({{ entitlements.status }})</small></h2>
    {% if entitlements.current_period_end %}<p>{% trans "Ends on" %} {{ entitlements.current_period_end }}{% if entitlements.status == 'grace' %} · {% trans "grace until" %} {{ entitlements.grace_until }}{% endif %}</p>{% endif %}
    {% if banner %}<div class="alert alert-{{ banner.level }}">{{ banner.message }}</div>{% endif %}
    {% if upgrade_url %}<p><a class="btn btn-primary" href="{{ upgrade_url }}" rel="noopener">{% trans "Upgrade" %}</a></p>{% endif %}
  </div>
  <div class="card card-body mb-3">
    <h3>{% trans "Usage" %}</h3>
    {% for row in limit_rows %}
      <div class="mb-2">
        <strong>{{ row.label }}</strong>:
        {% if row.limit is None %}{{ row.used }} · {% trans "Unlimited" %}{% else %}{{ row.used }} / {{ row.limit }}{% endif %}
        {% if row.limit is not None %}
          <div class="progress"><div class="progress-bar {% if row.warn %}bg-warning{% endif %}" role="progressbar"
               style="width: {{ row.percent }}%" aria-valuenow="{{ row.percent }}" aria-valuemin="0" aria-valuemax="100"></div></div>
        {% endif %}
      </div>
    {% endfor %}
  </div>
  <div class="card card-body">
    <h3>{% trans "Features" %}</h3>
    {% for group, features in feature_groups %}
      <h4 class="h6 mt-2">{{ group }}</h4>
      <ul class="list-unstyled">
        {% for feature in features %}
          <li>{% if feature.enabled %}<i class="fas fa-check text-success"></i>{% else %}<i class="fas fa-lock text-muted"></i>{% endif %} {{ feature.label }}</li>
        {% endfor %}
      </ul>
    {% endfor %}
  </div>
{% endblock %}
```

- [ ] **Step 6: Wire the app in**
  - In `e_store_primzel/settings/install_apps.py` `PRIMZEL_APPS`, add `'apps.dashboard.plan.apps.PlanConfig',` after the settings app.
  - In `apps/dashboard/apps.py` `ready()`, add `self.plan_app = django_apps.get_app_config('plan')`.
  - In `get_urls()`, add `path('plan/', include((self.plan_app.urls[0], 'plan'), namespace='plan')),` after the `settings/` line.
  - In `e_store_primzel/settings/base.py`, under the `Settings` children (next to "Store settings"), add:

```python
            {
                'label': _('Plan & usage'),
                'url_name': 'dashboard:plan:plan',
            },
```

- [ ] **Step 7: Add the nav locks and banner to the dashboard layout** — in `templates/oscar/dashboard/layout.html`

Add `{% load subscription_tags %}` under the existing `{% load %}` lines. Then add this block after `{% endblock navbar %}`. It is Oscar 4's `dashboard_nav` block with a lock mark and the banner:

```django
{% block dashboard_nav %}
    {% dashboard_navigation user as nav_items %}
    <nav class="navbar navbar-expand-lg navbar-dark bg-dark navbar-primary">
        <button class="navbar-toggler float-right" type="button" data-toggle="collapse" data-target="#bottom_nav_bar" aria-controls="bottom_nav_bar" aria-expanded="false" aria-label="Toggle navigation">
            <i class="fas fa-bars"></i>
        </button>
        <div class="collapse navbar-collapse" id="bottom_nav_bar">
            <ul class="navbar-nav">
                {% for item in nav_items %}
                    <li class="nav-item {% if item.has_children %}dropdown{% endif %}">
                        <a class="nav-link {% if item.has_children %}dropdown-toggle{% endif %}"
                           href="{% if item.is_heading %}#{% else %}{{ item.url }}{% endif %}"
                           {% if item.has_children %}id="navbarDropdown" role="button" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false"{% endif %}>
                            {% if item.icon %}<i class="{{ item.icon }}"></i>{% endif %}
                            {{ item.label }}
                            {% if not item.is_heading and item.url|feature_locked:request %}<i class="fas fa-lock" data-locked-href="{{ item.url }}" title="{% trans 'Not in your plan' %}"></i>{% endif %}
                        </a>
                        {% if item.has_children %}
                            <div class="dropdown-menu" aria-labelledby="navbarDropdown">
                                {% for subitem in item.children %}
                                    <a class="dropdown-item" href="{{ subitem.url }}">
                                        {% if subitem.icon %}<i class="{{ subitem.icon }}"></i>{% endif %}
                                        {{ subitem.label }}
                                        {% if subitem.url|feature_locked:request %}<i class="fas fa-lock" data-locked-href="{{ subitem.url }}" title="{% trans 'Not in your plan' %}"></i>{% endif %}
                                    </a>
                                {% endfor %}
                            </div>
                        {% endif %}
                    </li>
                {% endfor %}
            </ul>
        </div>
    </nav>
    {% plan_banner %}
{% endblock %}
```

Locked items keep their links: the middleware serves the upgrade page for them (spec: "links to the upgrade page").

`{% dashboard_navigation %}` comes from Oscar's `dashboard_tags`. If the parent template's `{% load %}` does not carry over, add `{% load dashboard_tags %}` as well.

- [ ] **Step 8: Remove the skip from `test_suspended_store`** in `apps/subscriptions/tests/test_middleware.py`.

- [ ] **Step 9: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions apps.dashboard.plan --noinput`
Expected: all pass.

- [ ] **Step 10: Commit**

```bash
git add apps/subscriptions apps/dashboard e_store_primzel/settings templates/oscar/dashboard/layout.html
git commit -m "feat(dashboard): plan and usage page, locked nav items and plan banner"
```

---

### Task 10: Payment gateway gating at checkout

**Files:**
- Create: `apps/checkout/gateways.py`, `apps/checkout/tests/__init__.py` (empty, if missing), `apps/checkout/tests/test_gateways.py`
- Modify: `apps/dashboard/settings/context_processors.py`, `apps/checkout/views.py`, `apps/checkout/applicator.py`

**Interfaces:**
- Consumes: `resolver.get_entitlements`.
- Produces: `gateways.enabled_gateway_slugs(tenant) -> set[str]`, `gateways.allowed_payment_methods() -> QuerySet[PaymentMethod]`.

- [ ] **Step 1: Write the failing test** — `apps/checkout/tests/test_gateways.py`

```python
from apps.checkout.gateways import allowed_payment_methods, enabled_gateway_slugs
from apps.payment.models import PaymentMethod
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe
from primzel.payment_gateways.models import AvailablePaymentGateway


def make_method(slug):
    gateway, _ = AvailablePaymentGateway.objects.get_or_create(slug=slug, defaults={'name': slug, 'is_active': True})
    return PaymentMethod.objects.create(title='ACME-TEST {}'.format(slug), payment_gateway=gateway,
                                        publishable_key='acme-test', secret_key='acme-test', is_active=True)


class GatewayTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.cod', enabled=True)
        set_value(tier, 'payments.gateway.stripe', enabled=False)
        subscribe(self.tenant, tier)
        self.cod = make_method('cod')
        self.stripe = make_method('stripe')
        self.unknown = make_method('acme-test-gateway')

    def test_only_enabled_registered_gateways(self):
        self.assertIn('cod', enabled_gateway_slugs(self.tenant))
        self.assertEqual(set(allowed_payment_methods()), {self.cod})

    def test_context_processor_lists_only_allowed(self):
        from django.test import RequestFactory

        from apps.dashboard.settings.context_processors import store
        self.assertEqual(set(store(RequestFactory().get('/'))['payment_methods']), {self.cod})
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.checkout --noinput`
Expected: ImportError for `apps.checkout.gateways`.

- [ ] **Step 3: Write the gateway filter** — `apps/checkout/gateways.py`

```python
from django.db import connection

from apps.subscriptions.resolver import get_entitlements

PREFIX = 'payments.gateway.'


def enabled_gateway_slugs(tenant):
    entitlements = get_entitlements(tenant)
    return {key[len(PREFIX):] for key, value in entitlements.values.items() if key.startswith(PREFIX) and value}


def allowed_payment_methods():
    """Active payment methods whose gateway the store's tier allows. Unregistered gateways are never allowed."""
    from apps.payment.models import PaymentMethod
    return PaymentMethod.objects.filter(is_active=True,
                                        payment_gateway__slug__in=enabled_gateway_slugs(connection.tenant))
```

- [ ] **Step 4: Use it everywhere checkout reads a payment method**

`apps/dashboard/settings/context_processors.py`:

```python
from apps.checkout.gateways import allowed_payment_methods
from apps.dashboard.settings.models import Setting


def store(request):
    return {
        'setting': Setting.current(),
        'payment_methods': allowed_payment_methods(),
    }
```

In `apps/checkout/applicator.py` `get_surcharges`, replace the `try` block with:

```python
        from apps.checkout.gateways import allowed_payment_methods

        payment_method = allowed_payment_methods().filter(pk=_as_int(self.get_payment_method())).first()
        if payment_method is None or payment_method.charges <= 0:
            return ()
```

Add this at module level in `applicator.py`:

```python
def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
```

In `apps/checkout/views.py`, make these changes:
- Add imports: `from django.shortcuts import redirect`, `from oscar.apps.payment.exceptions import UnableToTakePayment`, `from apps.checkout.applicator import _as_int` and `from apps.checkout.gateways import allowed_payment_methods`.
- Add a method to `PaymentDetailsView`:

```python
    def get_allowed_payment_method(self, request):
        return allowed_payment_methods().filter(pk=_as_int(self.get_payment_method(request))).first()
```

- `get_context_data`: replace the `payment_method_object = …` line with `payment_method_object = self.get_allowed_payment_method(self.request)`.
- `handle_payment`: replace the first line with:

```python
        payment_method = self.get_allowed_payment_method(self.request)
        if payment_method is None:
            raise UnableToTakePayment(_('This payment method is not available.'))
```

- `handle_payment_details_submission`: replace the body with:

```python
        if self.get_payment_method(request) and self.get_allowed_payment_method(request) is None:
            messages.error(request, _('Please choose an available payment method.'))
            return redirect('checkout:payment-details')
        self.clean_session(request)
        return self.render_preview(request)
```

- `handle_place_order_submission`: replace `payment_method = PaymentMethod.objects.get(pk=self.get_payment_method(request=self.request))` with:

```python
        payment_method = self.get_allowed_payment_method(self.request)
        if payment_method is None:
            return response
```

Leave `primzel/payment_gateways/views.py` (IPN callbacks for orders already placed) unchanged.

- [ ] **Step 5: Add a view test for a posted disabled gateway** — append to `apps/checkout/tests/test_gateways.py`

```python
    def test_posting_disabled_gateway_is_refused(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from apps.checkout.views import PaymentDetailsView
        request = RequestFactory().post('/checkout/payment-details/', {'payment_method': self.stripe.pk})
        request.session = {}
        request._messages = FallbackStorage(request)
        view = PaymentDetailsView()
        view.request = request
        response = view.handle_payment_details_submission(request)
        self.assertEqual(response.status_code, 302)
        from oscar.apps.payment.exceptions import UnableToTakePayment
        with self.assertRaises(UnableToTakePayment):
            view.handle_payment('ACME-TEST-001', None)
```

- [ ] **Step 6: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.checkout --noinput`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add apps/checkout apps/dashboard/settings/context_processors.py
git commit -m "feat(checkout): only offer and accept payment gateways the store's tier allows"
```

---

### Task 11: Importer gating

**Files:**
- Modify: `utils/prestashop/importer.py`, `apps/dashboard/catalogue/management/commands/import_from_prestashop.py`, `apps/dashboard/catalogue/management/commands/import_from_woocommerce.py`, `celery_tasks/wordpress_import_tasks.py`
- Create: `apps/subscriptions/tests/test_importers.py`

**Interfaces:**
- Consumes: `guards.require_feature`, `guards.FeatureDisabled`, `guards.LimitReached`.
- Produces: a new PrestaShop stats key `skipped_limit`.

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_importers.py`

```python
from io import StringIO

from django.core.management import CommandError, call_command
from oscar.core.loading import get_model

from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe
from utils.prestashop.importer import PrestaShopImporter

Product = get_model('catalogue', 'Product')


class FakeSource:
    def __init__(self, n):
        self.n = n

    def product_records(self):
        for i in range(self.n):
            yield {'prestashop_id': i, 'upc': 'ACME-TEST-{:03d}'.format(i), 'title': 'ACME-TEST {}'.format(i),
                   'description': '', 'is_public': True, 'slug': '', 'categories': [], 'price': None,
                   'num_in_stock': 0, 'image_ids': []}


class ImporterTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'catalogue.max_products', limit=2)
        subscribe(self.tenant, self.tier)

    def test_prestashop_command_refused_without_feature(self):
        with self.assertRaisesMessage(CommandError, 'not included in this store'):
            call_command('import_from_prestashop', 'https://shop.example.test', '--ws-key', 'acme-test',
                         stdout=StringIO())

    def test_woocommerce_command_refused_without_feature(self):
        with self.assertRaisesMessage(CommandError, 'not included in this store'):
            call_command('import_from_woocommerce', 'https://shop.example.test', 'acme-test', 'acme-test',
                         stdout=StringIO())

    def test_prestashop_importer_stops_creating_at_limit(self):
        stats = PrestaShopImporter(FakeSource(5), 'ACME-TEST Partner', 'ACME-TEST Class', 'USD',
                                   import_images=False).run()
        self.assertEqual(stats['created'], 2)
        self.assertEqual(stats['skipped_limit'], 3)
        self.assertEqual(stats['failed'], 0)
        self.assertEqual(Product.objects.count(), 2)
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_importers --noinput`
Expected: FAIL. The commands do not refuse, and `skipped_limit` is missing.

- [ ] **Step 3: PrestaShop importer** — in `utils/prestashop/importer.py`:
- Add `from apps.subscriptions.guards import LimitReached` to the imports.
- Add `'skipped_limit': 0` to `self.stats`.
- In `run()`, add this before `except Exception:`:

```python
            except LimitReached:
                if not self.stats['skipped_limit']:
                    logger.warning('prestashop import: plan product limit reached; new products are skipped')
                self.stats['skipped_limit'] += 1
                continue
```

- [ ] **Step 4: PrestaShop command** — in `import_from_prestashop.py`, add `from apps.subscriptions.guards import FeatureDisabled, require_feature`. After the public-schema check in `handle()`, add:

```python
        try:
            require_feature(connection.tenant, 'catalogue.import_prestashop')
        except FeatureDisabled:
            raise CommandError('PrestaShop import is not included in this store\'s plan.')
```

Extend the success message: add `, skipped at plan limit {skipped_limit}` before `products into schema` (`**stats` already supplies the value).

- [ ] **Step 5: WooCommerce** — in `celery_tasks/wordpress_import_tasks.py`:
- Add the imports `from django.db import connection` and `from apps.subscriptions.guards import LimitReached, require_feature`.
- Check that `oscar.apps.catalogue.models.Product` (imported at the top of this file) is the same class as `get_model('catalogue', 'Product')`. If it isn't, the `pre_save` guard won't fire: switch this file's imports to `get_model`.
- As the first line of `import_categories_from_wordpress`, add `require_feature(connection.tenant, 'catalogue.import_woocommerce')`.
- Replace `create_category` with:

```python
    def create_category(breadcrumbs_list):
        for breadcrumb in breadcrumbs_list:
            try:
                create_from_breadcrumbs(breadcrumb)
            except LimitReached:
                logger.warning('woocommerce import: plan category limit reached; new categories are skipped')
                return
```

- Before `for product in products:`, add `skipped_limit = 0`.
- Wrap the product creation line:

```python
            try:
                oscar_product, p_created = Product.objects.get_or_create(upc=upc, product_class=product_class)
            except LimitReached:
                skipped_limit += 1
                continue
```

- Wrap the per-product category loop body (`category_string = create_from_breadcrumbs(...)` and `ProductCategory...`) in `try: ... except LimitReached: pass`.
- After the loop, add `logger.info('woocommerce import finished; skipped at plan limit: %s', skipped_limit)`.

In `import_from_woocommerce.py`:

```python
from django.core.management import BaseCommand, CommandError

from apps.subscriptions.guards import FeatureDisabled
from celery_tasks.wordpress_import_tasks import import_categories_from_wordpress


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument('host', type=str, help='wordpress instance server url')
        parser.add_argument('consumer_key', type=str, help='woocommerce consumer key')
        parser.add_argument('consumer_secret', type=str, help='woocommerce consumer secret')

    def handle(self, *args, **options):
        try:
            import_categories_from_wordpress(**options)
        except FeatureDisabled:
            raise CommandError('WooCommerce import is not included in this store\'s plan.')
```

- [ ] **Step 6: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_importers utils.prestashop --noinput`
Expected: all pass. The existing PrestaShop tests still pass, because the test tenant is on Legacy.

- [ ] **Step 7: Commit**

```bash
git add utils/prestashop/importer.py apps/dashboard/catalogue/management celery_tasks/wordpress_import_tasks.py apps/subscriptions/tests/test_importers.py
git commit -m "feat(catalogue): importers respect the plan's import features and product limit"
```

---

### Task 12: Powered-by credit

**Files:**
- Create: `apps/subscriptions/templates/subscriptions/powered_by.html`, `apps/subscriptions/tests/test_branding.py`
- Modify: `templates/eggs/templates/oscar/egg-base.html` (line 197), `templates/localhost_db/templates/oscar/layout.html` (after line 70)

- [ ] **Step 1: Write the failing test** — `apps/subscriptions/tests/test_branding.py`

```python
from django.template import Context, Template
from django.test import RequestFactory

from apps.subscriptions.resolver import get_entitlements
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe


class BrandingTests(SubscriptionTestCase):
    def render(self):
        request = RequestFactory().get('/')
        request.entitlements = get_entitlements(self.tenant)
        return Template('{% include "subscriptions/powered_by.html" %}').render(Context({'request': request}))

    def test_credit_shown_unless_removed(self):
        tier = make_tier()
        subscribe(self.tenant, tier)
        self.assertIn('Powered by', self.render())
        set_value(tier, 'branding.remove_powered_by', enabled=True)
        self.assertNotIn('Powered by', self.render())
```

- [ ] **Step 2: Run it and check it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_branding --noinput`
Expected: `TemplateDoesNotExist`.

- [ ] **Step 3: Write the partial** — `apps/subscriptions/templates/subscriptions/powered_by.html`

```django
{% load subscription_tags %}{% if not request|has_entitlement:"branding.remove_powered_by" %}Powered by <a class="text-light" href="#" target="_blank" rel="noopener">Primzel</a>{% endif %}
```

`has_entitlement` returns True when there is no tier context. On the public schema the credit is therefore hidden, which is harmless because the public schema has no storefront.

- [ ] **Step 4: Use it in the themes**

In `templates/eggs/templates/oscar/egg-base.html` line 197, replace `© All rights reserved. Powered by <a class="text-light" href="#" target="_blank" rel="noopener">Primzel</a>` with `© All rights reserved. {% include "subscriptions/powered_by.html" %}`.

In `templates/localhost_db/templates/oscar/layout.html`, after `{% include "oscar/partials/footer.html" %}`, add:

```django
    <div class="container text-center small text-muted py-2">{% include "subscriptions/powered_by.html" %}</div>
```

- [ ] **Step 5: Run the tests and check they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.subscriptions.tests.test_branding --noinput`
Expected: OK.

- [ ] **Step 6: Commit**

```bash
git add apps/subscriptions templates/eggs/templates/oscar/egg-base.html templates/localhost_db/templates/oscar/layout.html
git commit -m "feat(storefront): powered-by credit controlled by the store's tier"
```

---

### Task 13: Full verification

- [ ] **Step 1: Migrations are complete**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run`
Expected: `No changes detected`.

- [ ] **Step 2: Migrate a copy of local data**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py migrate_schemas --shared`
Expected: `subscriptions.0001_initial` and `0002_seed` are applied.

Then confirm every existing tenant has a Legacy subscription:

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py shell -c "from multitenancy.models import Tenant; from apps.subscriptions.models import TenantSubscription as S; print(Tenant.objects.exclude(schema_name='public').count(), S.objects.filter(tier__slug='legacy').count())"
```

Expected: the two numbers are equal.

- [ ] **Step 3: Run the whole test suite**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test --noinput`
Expected: no failures that are not also on `master`. Record any failures that already exist on `master` in the PR description.

- [ ] **Step 4: Manual check in the browser (local store domain)**
  1. Log in as store staff. Settings → Plan & usage shows Legacy and "Unlimited".
  2. In public admin, move the store to Free. Within 5 minutes, or at once because the cache was cleared, Banners shows a lock and opens the upgrade page. Creating a 26th product shows the limit message. Checkout only offers cash on delivery.
  3. Set the period end in the past with grace in the future: the dashboard banner says features will be reduced.
  4. Suspend: the storefront shows "store unavailable" with HTTP 503, and the dashboard redirects to Plan & usage. Unsuspend restores both.
  5. Every action above appears in Subscription events, and as `subscription_audit` lines with no notes.

- [ ] **Step 5: Open the PR**

Push `feat/tenant-tiers` and open a PR that references Primzel/ecom-platform#54. List the six deviations from the spec (top of this plan). Ask for a **security review**: the PR changes authorization (AC-3, AC-6), audit (AU-2, AU-9, AU-12) and who can change configuration (CM-5).
