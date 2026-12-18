# Store Settings Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a staff-only *Settings → Store settings* page to the Oscar dashboard. Staff edit the store's single settings record there (name, tagline, logo, logo size, sender email, support phone), with a live preview, a drag-and-drop logo upload and a test email. Spec: GitHub issue Primzel/ecom-platform#52 (approved).

**Architecture:**
- **Model:** the existing `settings` app keeps its one table (`Setting`). A data migration leaves one active row per store, then a schema migration adds `updated_at` (the version token) and a partial unique constraint that allows only one active row.
- **Service layer:** `apps/dashboard/settings/services.py` holds every read and write (validation, version check, logo checks, test email, audit). Thin views sit on top of it and reuse the shared staff-only helpers in `apps/dashboard/ajax.py`.
- **Page:** a server-rendered template plus one jQuery script, in the style of the banner editor. The text fields save together with one Save; the logo saves as soon as it's uploaded.
- **Callers:** the context processor, both email dispatchers and the theme templates read the settings through `Setting.current()` / `get_store_from_email()` and cope with a store that has no settings or no logo.

**Tech Stack:** Django 5.2, django-oscar 4.0, django-tenants 3.x, sorl-thumbnail (through `oscar_thumbnail`), Pillow, Bootstrap 4, jQuery.

## Global Constraints

- No new Python or JS dependencies, and no JS build step.
- Every page and endpoint is **staff only**, checked in three places: `default_permissions = ['is_staff']` and `permissions_map = {}` on `SettingsConfig`; `StaffRequiredMixin` / `JsonApiView` in every view; `_require_staff(user)` in every service function that writes or sends. Partner dashboard access must not grant access.
- The app label stays `settings`. The table (`settings_setting`) and migration history must not change name.
- A store has at most one active `Setting` row, enforced by the database constraint `one_active_setting`.
- Mutations are `POST` with a CSRF token. JSON bodies carry `{"version": "<version or null>", ...}`; the logo upload is multipart with a `version` field. Errors come back as `{"errors": {"<field or __all__>": ["message", ...]}}`: 400 for invalid data, 409 for a stale version, 429 for a repeated test email.
- The version is `Setting.updated_at.isoformat()`. `null` means "no settings saved yet".
- Audit: one log line per change on logger `primzel.audit`: `settings_audit action=<created|updated|logo_uploaded|logo_removed|test_email_sent> fields=<sorted, comma-separated field names or -> user_id=<id> schema=<schema>`. **Never** values, email addresses, phone numbers, URLs or file names, in audit lines or any other log.
- Text is shown as text: DOM `.text()`/`.val()`/`.attr()` in the dashboard, template auto-escaping on the storefront. No `|safe`, no `.html()` with data.
- `logo_size` must be `<width>x<height>`, ASCII digits, each side from 16 to 600 (it's passed to the thumbnail library).
- Logo uploads must be JPEG, PNG or WebP, at most 2 MB, and must open with Pillow. They are saved as `logo/<schema_name>/<uuid4 hex><ext>`. Old files are never deleted from storage.
- The test email goes only to the signed-in user's own address (never one from the request), has fixed content, and is limited to one per user per minute through the default cache. With `LocMemCache` (local development) the limit is per process; that is accepted.
- `USE_TZ = False` in this project: date-times are naive.
- Synthetic test data must be obviously fake (`ACME-TEST …`, `@example.test`, `(555) 010-…`).
- Inactive `Setting` rows are never deleted (deleting them is a separate follow-up that needs confirmation).

## How to run things

Work on branch `feat/store-settings` (already created from `origin/master`, which includes the banner editor and `apps/dashboard/ajax.py`).

The app runs in Docker. Code is mounted into the `com.oscar.store` container at `/src/backend`.

```bash
# tests for this feature
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput
# one module
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_models --noinput
# migrations
docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run
```

Tests use `apps.dashboard.settings.tests.utils.TenantTestCase`, which is the banner tests' `TenantTestCase` (project tenant fields, a temporary media folder and local file storage, so tests never write to S3). Use `django_tenants.test.client.TenantClient(self.tenant)` for HTTP tests. Django's test runner switches email to the in-memory backend, so sent mail is in `django.core.mail.outbox`.

## File structure

| File | Responsibility |
|---|---|
| `apps/dashboard/settings/apps.py` | `SettingsConfig`: correct `name`, explicit `label`, URLs, staff-only permissions |
| `apps/dashboard/settings/models.py` | `Setting` (+ `updated_at`, `version`, `current()`, validators, constraint), `logo_upload_to`, `parse_logo_size`, `validate_logo_size`, `validate_phone` |
| `apps/dashboard/settings/migrations/0008_keep_one_active_setting.py` (new) | Data: one active row per store; reset invalid logo sizes |
| `apps/dashboard/settings/migrations/0009_setting_editor_fields.py` (new) | Schema: managers, `updated_at`, field changes, constraint |
| `apps/dashboard/settings/context_processors.py` | Uses `Setting.current()` |
| `apps/dashboard/settings/forms.py` (new) | `SettingDataForm`, `EDITABLE_FIELDS` (JSON validation only) |
| `apps/dashboard/settings/services.py` (new) | `serialize`, `save_settings`, `set_logo`, `send_test_email`, `get_store_from_email`, `audit`, errors |
| `apps/dashboard/settings/views.py` | Page + save, data, logo and test-email endpoints |
| `apps/dashboard/settings/admin.py` | `SettingAdmin`: no add once a row exists, no delete |
| `apps/dashboard/settings/templates/settings/dashboard/store_settings.html` (new) | The page |
| `apps/dashboard/settings/static/settings/store-settings.js`, `.css` (new) | Form state, logo upload, preview, toasts |
| `apps/dashboard/settings/tests.py` | **Deleted** (replaced by the `tests/` package) |
| `apps/dashboard/settings/tests/` (new) | `utils.py`, `test_models.py`, `test_migration.py`, `test_services.py`, `test_email.py`, `test_views.py`, `test_templates.py` |
| `apps/dashboard/apps.py` | Wire `settings/` into the dashboard URLs |
| `e_store_primzel/settings/install_apps.py` | Install `apps.dashboard.settings.apps.SettingsConfig` |
| `e_store_primzel/settings/base.py` | *Store settings* sidebar entry; *Settings* icon |
| `apps/customer/utils.py`, `apps/communication/utils.py` | Sender from `get_store_from_email()` |
| `templates/oscar/base.html`, `templates/oscar/dashboard/layout.html`, `templates/eggs/templates/oscar/egg-base.html`, `templates/eggs/templates/oscar/partials/brand.html`, `templates/eggs/templates/oscar/partials/nav_accounts.html`, `templates/localhost_db/templates/oscar/{base,layout}.html`, `templates/localhost_db/templates/oscar/dashboard/layout.html`, `templates/localhost_db/templates/oscar/partials/brand.html` | Logo guard, store-name fallback, phone guard |

---

### Task 1: App config, model and migrations

**Files:**
- Modify: `apps/dashboard/settings/apps.py`, `apps/dashboard/settings/models.py`, `apps/dashboard/settings/context_processors.py`, `e_store_primzel/settings/install_apps.py:45`
- Create: `apps/dashboard/settings/migrations/0008_keep_one_active_setting.py`, `apps/dashboard/settings/migrations/0009_setting_editor_fields.py`
- Delete: `apps/dashboard/settings/tests.py`
- Test: `apps/dashboard/settings/tests/__init__.py`, `apps/dashboard/settings/tests/utils.py`, `apps/dashboard/settings/tests/test_models.py`, `apps/dashboard/settings/tests/test_migration.py`

**Interfaces:**
- Consumes: `apps.dashboard.banners.tests.utils.TenantTestCase`, `image_file`, `make_user`.
- Produces:
  - `apps.dashboard.settings.models`: `Setting` (fields `store_name`, `tagline`, `logo`, `logo_size`, `store_from_email`, `store_phone_number`, `is_active`, `updated_at`; managers `objects` (default) and `effective_settings`; property `version -> str`; classmethod `current() -> Setting | None`), constants `DEFAULT_LOGO_SIZE = '100x100'`, `LOGO_SIZE_MIN = 16`, `LOGO_SIZE_MAX = 600`, functions `logo_upload_to(instance, filename) -> str`, `parse_logo_size(value) -> (int, int) | None`, `validate_logo_size(value)`, validator `validate_phone`.
  - `apps.dashboard.settings.apps.SettingsConfig` (label `settings`; URLs come in Task 4).
  - `apps.dashboard.settings.tests.utils`: `TenantTestCase`, `image_file`, `make_user`, `make_setting(store_name='ACME-TEST Store', is_active=True, logo=False, **fields) -> Setting`.

- [ ] **Step 1: Replace the empty `tests.py` with a test package and factories**

```bash
git rm apps/dashboard/settings/tests.py
```

Create `apps/dashboard/settings/tests/__init__.py` (empty).

Create `apps/dashboard/settings/tests/utils.py`:

```python
"""Factories for store settings tests. All data is obviously fake (ACME-TEST, example.test)."""
from apps.dashboard.banners.tests.utils import TenantTestCase, image_file, make_user  # noqa: F401
from apps.dashboard.settings.models import Setting


def make_setting(store_name='ACME-TEST Store', is_active=True, logo=False, **fields):
    setting = Setting(store_name=store_name, is_active=is_active, **fields)
    if logo:
        setting.logo = image_file()
    setting.save()
    return setting
```

- [ ] **Step 2: Write the failing model tests**

Create `apps/dashboard/settings/tests/test_models.py`:

```python
import time

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase

from apps.dashboard.settings.apps import SettingsConfig
from apps.dashboard.settings.models import Setting, logo_upload_to, parse_logo_size, validate_logo_size, validate_phone
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting


class AppConfigTests(SimpleTestCase):
    def test_settings_config_is_loaded_with_the_old_label(self):
        config = django_apps.get_app_config('settings')
        self.assertIsInstance(config, SettingsConfig)
        self.assertEqual(config.name, 'apps.dashboard.settings')
        self.assertEqual(config.label, 'settings')
        self.assertEqual(config.default_permissions, ['is_staff'])
        self.assertEqual(Setting._meta.db_table, 'settings_setting')


class ValidatorTests(SimpleTestCase):
    def test_logo_size_accepts_plain_sizes_within_bounds(self):
        for value in ('16x16', '100x100', '600x600', '60x150'):
            with self.subTest(value=value):
                validate_logo_size(value)
        self.assertEqual(parse_logo_size('60x150'), (60, 150))

    def test_logo_size_rejects_everything_else(self):
        for value in ('', '0x0', '15x100', '100x601', '601x10', 'abc', '100', 'x100', '100x100;x', '100x100\n',
                      ' 100x100', '１００x100', 'height x width'):
            with self.subTest(value=value):
                self.assertIsNone(parse_logo_size(value))
                with self.assertRaises(ValidationError):
                    validate_logo_size(value)

    def test_phone_accepts_digits_and_phone_punctuation(self):
        for value in ('', '+1 (555) 010-0000', '555.010.0000'):
            with self.subTest(value=value):
                validate_phone(value)

    def test_phone_rejects_letters_markup_and_line_breaks(self):
        for value in ('ACME', '<script>', '555\n', '555;1'):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_phone(value)


class LogoPathTests(TenantTestCase):
    def test_logo_path_is_random_and_per_store(self):
        path = logo_upload_to(None, 'ACME-TEST Secret Name.PNG')
        self.assertTrue(path.startswith('logo/{}/'.format(connection.schema_name)))
        self.assertTrue(path.endswith('.png'))
        self.assertNotIn('Secret', path)
        self.assertNotEqual(path, logo_upload_to(None, 'ACME-TEST Secret Name.PNG'))

    def test_unknown_extensions_are_dropped(self):
        self.assertNotIn('.', logo_upload_to(None, 'acme-test.exe').rsplit('/', 1)[1])


class SettingModelTests(TenantTestCase):
    def test_current_returns_the_active_row_or_none(self):
        self.assertIsNone(Setting.current())
        make_setting(store_name='ACME-TEST Old', is_active=False)
        active = make_setting()
        self.assertEqual(Setting.current(), active)
        self.assertEqual(Setting.effective_settings.get(), active)

    def test_only_one_row_can_be_active(self):
        make_setting()
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_setting(store_name='ACME-TEST Second')
        make_setting(store_name='ACME-TEST Inactive', is_active=False)
        self.assertEqual(Setting.objects.count(), 2)

    def test_version_changes_on_save(self):
        setting = make_setting()
        before = setting.version
        time.sleep(0.001)
        setting.save()
        self.assertNotEqual(setting.version, before)

    def test_logo_is_optional(self):
        setting = make_setting()
        setting.full_clean()
        self.assertFalse(setting.logo)
```

- [ ] **Step 3: Write the failing migration tests**

Create `apps/dashboard/settings/tests/test_migration.py`:

```python
import importlib

from django.apps import apps as django_apps

from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

migration = importlib.import_module('apps.dashboard.settings.migrations.0008_keep_one_active_setting')


class KeepOneActiveTests(TenantTestCase):
    """The case with several active rows can't be set up here: the 0009 constraint already forbids it.
    The function handles it with the same queries as the cases below."""

    def run_migration(self):
        migration.keep_one_active(django_apps, None)

    def active_ids(self):
        return list(Setting.objects.filter(is_active=True).values_list('pk', flat=True))

    def test_no_rows_is_fine(self):
        self.run_migration()
        self.assertEqual(Setting.objects.count(), 0)

    def test_newest_row_becomes_active_when_none_is(self):
        make_setting(store_name='ACME-TEST Older', is_active=False)
        newer = make_setting(store_name='ACME-TEST Newer', is_active=False)
        self.run_migration()
        self.assertEqual(self.active_ids(), [newer.pk])
        self.assertEqual(Setting.objects.count(), 2)

    def test_active_row_is_kept_over_a_newer_inactive_one(self):
        active = make_setting()
        make_setting(store_name='ACME-TEST Newer', is_active=False)
        self.run_migration()
        self.assertEqual(self.active_ids(), [active.pk])
        self.assertEqual(Setting.objects.count(), 2)

    def test_invalid_logo_sizes_are_reset(self):
        bad = make_setting()
        good = make_setting(store_name='ACME-TEST Other', is_active=False, logo_size='60x150')
        Setting.objects.filter(pk=bad.pk).update(logo_size='height x width')
        self.run_migration()
        self.assertEqual(Setting.objects.get(pk=bad.pk).logo_size, '100x100')
        self.assertEqual(Setting.objects.get(pk=good.pk).logo_size, '60x150')
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: errors such as `ImportError: cannot import name 'logo_upload_to'` and `ModuleNotFoundError: ... 0008_keep_one_active_setting`.

- [ ] **Step 5: Fix the app config and install it**

Replace `apps/dashboard/settings/apps.py`:

```python
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class SettingsConfig(OscarDashboardConfig):
    name = 'apps.dashboard.settings'
    # The label must stay 'settings': it names the table (settings_setting) and the migration history.
    label = 'settings'
    verbose_name = _('Settings')
    namespace = 'store_settings'
    # Staff only, for every URL.
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        return self.post_process_urls([])
```

In `e_store_primzel/settings/install_apps.py`, change line 45:

```python
    'apps.dashboard.settings.apps.SettingsConfig',
```

- [ ] **Step 6: Write the data migration**

Create `apps/dashboard/settings/migrations/0008_keep_one_active_setting.py`:

```python
"""Each store keeps one active settings row: the newest active one, else the newest row. No rows are deleted.
Also resets logo sizes the thumbnail library can't use. Runs before 0009 adds the one-active-row constraint."""
import re

from django.db import migrations

# A frozen copy of models.parse_logo_size's rule, so later model changes can't change this migration.
LOGO_SIZE = re.compile(r'([0-9]{2,3})x([0-9]{2,3})')
DEFAULT_LOGO_SIZE = '100x100'


def valid_logo_size(value):
    match = LOGO_SIZE.fullmatch(value or '')
    return match is not None and all(16 <= int(side) <= 600 for side in match.groups())


def keep_one_active(apps, schema_editor):
    rows = apps.get_model('settings', 'Setting')._default_manager
    keep = rows.filter(is_active=True).order_by('-id').first() or rows.order_by('-id').first()
    if keep is not None:
        rows.exclude(pk=keep.pk).filter(is_active=True).update(is_active=False)
        rows.filter(pk=keep.pk).update(is_active=True)
    invalid = [pk for pk, size in rows.values_list('pk', 'logo_size') if not valid_logo_size(size)]
    if invalid:
        rows.filter(pk__in=invalid).update(logo_size=DEFAULT_LOGO_SIZE)
        # A count only: no store names or values.
        print('\n  settings: reset {} invalid logo size(s) to {}'.format(len(invalid), DEFAULT_LOGO_SIZE))


class Migration(migrations.Migration):

    dependencies = [
        ('settings', '0007_setting_store_phone_number'),
    ]

    operations = [
        migrations.RunPython(keep_one_active, migrations.RunPython.noop),
    ]
```

- [ ] **Step 7: Update the model**

Replace `apps/dashboard/settings/models.py`:

```python
import os
import re
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import connection, models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

LOGO_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
LOGO_SIZE_MIN, LOGO_SIZE_MAX = 16, 600
DEFAULT_LOGO_SIZE = '100x100'
# ASCII digits only (\d would accept other scripts). Used with fullmatch, so a trailing newline can't get through.
LOGO_SIZE_PATTERN = re.compile(r'([0-9]{2,3})x([0-9]{2,3})')


def get_tenant_specific_upload_folder(instance, filename):
    """Old upload path. Kept only because migrations 0001 and 0004 refer to it."""
    return 'logo/{0}/{1}'.format(connection.tenant.name, filename)


def logo_upload_to(instance, filename):
    """logo/<schema>/<random>.<ext>: per-store folder, no collisions, no original file names."""
    extension = os.path.splitext(filename)[1].lower()
    if extension not in LOGO_EXTENSIONS:
        extension = ''
    return 'logo/{}/{}{}'.format(connection.schema_name, uuid.uuid4().hex, extension)


def parse_logo_size(value):
    """'<width>x<height>' -> (width, height) when both are within bounds, otherwise None."""
    match = LOGO_SIZE_PATTERN.fullmatch(value or '')
    if match is None:
        return None
    width, height = int(match.group(1)), int(match.group(2))
    if not all(LOGO_SIZE_MIN <= side <= LOGO_SIZE_MAX for side in (width, height)):
        return None
    return width, height


def validate_logo_size(value):
    """The value is passed to the thumbnail library as a geometry, so only plain sizes get through."""
    if parse_logo_size(value) is None:
        raise ValidationError(_('Enter a size such as 100x100, each side from 16 to 600 pixels.'), code='invalid')


# \Z, not $: $ would let a trailing newline through. The value goes into tel: links.
validate_phone = RegexValidator(r'^[0-9+() .\-]*\Z', _('Use digits, spaces and + ( ) - . only.'))


class EffectiveSettingManager(models.Manager):
    """The store's settings: the active row. A database constraint allows at most one."""

    def get_queryset(self):
        return super().get_queryset().filter(is_active=True).order_by('-id')

    def get(self):
        return self.get_queryset().first()


class Setting(models.Model):
    store_name = models.CharField(max_length=255, verbose_name=_('Store Name'),
                                  help_text=_('Please add store name not more then 255 characters.'))
    tagline = models.CharField(max_length=255, verbose_name=_('Tagline'),
                               help_text=_('Please add store tagline not more then 255 characters.'), default=None,
                               blank=True, null=True)
    logo = models.ImageField(upload_to=logo_upload_to, verbose_name=_('Store Logo'), blank=True, max_length=255)
    logo_size = models.CharField(max_length=255, verbose_name=_('Logo size (width × height)'),
                                 default=DEFAULT_LOGO_SIZE, validators=[validate_logo_size],
                                 help_text=_('In pixels, for example 100x100.'))
    store_from_email = models.EmailField(
        verbose_name=_('From e-mail address.'), null=True, blank=True,
        help_text=_('Please enter email address from you want to send email messages to your customers.')
    )
    store_phone_number = models.CharField(max_length=50, verbose_name=_('Store support contact number.'), null=True,
                                          blank=True, validators=[validate_phone],
                                          help_text=_("Shown in the storefront's top bar."))
    is_active = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    # `objects` first, so it is the default manager: the admin and migrations see every row.
    objects = models.Manager()
    effective_settings = EffectiveSettingManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['is_active'], condition=Q(is_active=True), name='one_active_setting'),
        ]

    def __str__(self):
        return self.store_name

    @property
    def version(self):
        """Opaque token the settings page sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    @classmethod
    def current(cls):
        """The store's settings, or None when none have been saved yet."""
        return cls.effective_settings.get()
```

- [ ] **Step 8: Write the schema migration**

Create `apps/dashboard/settings/migrations/0009_setting_editor_fields.py`:

```python
import django.core.validators
from django.db import migrations, models

import apps.dashboard.settings.models


class Migration(migrations.Migration):

    dependencies = [
        ('settings', '0008_keep_one_active_setting'),
    ]

    operations = [
        # `objects` is now the default manager.
        migrations.AlterModelManagers(name='setting', managers=[]),
        # Existing rows get the migration time (the schema editor fills auto_now fields).
        migrations.AddField(model_name='setting', name='updated_at', field=models.DateTimeField(auto_now=True)),
        migrations.AlterField(
            model_name='setting', name='logo',
            field=models.ImageField(blank=True, max_length=255,
                                    upload_to=apps.dashboard.settings.models.logo_upload_to,
                                    verbose_name='Store Logo')),
        migrations.AlterField(
            model_name='setting', name='logo_size',
            field=models.CharField(default='100x100', help_text='In pixels, for example 100x100.', max_length=255,
                                   validators=[apps.dashboard.settings.models.validate_logo_size],
                                   verbose_name='Logo size (width × height)')),
        migrations.AlterField(
            model_name='setting', name='store_phone_number',
            field=models.CharField(blank=True, help_text="Shown in the storefront's top bar.", max_length=50,
                                   null=True, validators=[django.core.validators.RegexValidator(
                                       '^[0-9+() .\\-]*\\Z', 'Use digits, spaces and + ( ) - . only.')],
                                   verbose_name='Store support contact number.')),
        migrations.AddConstraint(
            model_name='setting',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('is_active',),
                                               name='one_active_setting')),
    ]
```

- [ ] **Step 9: Use `Setting.current()` in the context processor**

Replace `apps/dashboard/settings/context_processors.py`:

```python
from apps.dashboard.settings.models import Setting
from apps.payment.models import PaymentMethod


def store(request):
    return {
        'setting': Setting.current(),
        'payment_methods': PaymentMethod.objects.filter(is_active=True),
    }
```

- [ ] **Step 10: Check the migrations match the model**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations settings --check --dry-run`
Expected: `No changes detected in app 'settings'`. If it lists operations, run `makemigrations settings --dry-run -v 3`, fold the printed operations into `0009_setting_editor_fields.py` by hand (don't add a `0010`), and run the check again.

- [ ] **Step 11: Apply the migrations and run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py migrate_schemas --noinput`
Expected: `0008_keep_one_active_setting` and `0009_setting_editor_fields` applied for every schema, no errors.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: all tests PASS.

- [ ] **Step 12: Commit**

```bash
git add apps/dashboard/settings e_store_primzel/settings/install_apps.py
git commit -m "feat(settings): one active settings row per store, versioned and validated (#52)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Validation form and services

**Files:**
- Create: `apps/dashboard/settings/forms.py`, `apps/dashboard/settings/services.py`
- Test: `apps/dashboard/settings/tests/test_services.py`

**Interfaces:**
- Consumes: Task 1's `Setting`, `DEFAULT_LOGO_SIZE`, `make_setting`, `image_file`, `make_user`; `apps.dashboard.ajax`'s `ActionError`, `ConflictError`, `InvalidData`, `form_errors`.
- Produces:
  - `apps.dashboard.settings.forms`: `EDITABLE_FIELDS = ['store_name', 'tagline', 'logo_size', 'store_from_email', 'store_phone_number']`, `SettingDataForm`.
  - `apps.dashboard.settings.services`:
    - `serialize(setting: Setting | None) -> dict` with keys `version, store_name, tagline, logo_url, logo_size, store_from_email, store_phone_number`;
    - `save_settings(data: dict, user) -> Setting`;
    - `set_logo(version: str | None, image: UploadedFile | None, user) -> Setting`;
    - `send_test_email(user) -> str` (the address it was sent to);
    - `get_store_from_email(default=None) -> str | None`;
    - `audit(action, user, fields=())`;
    - exceptions `StaleSettingsError(ConflictError)`, `RateLimited(Exception)`;
    - constants `MAX_LOGO_BYTES = 2 * 1024 * 1024`, `TEST_EMAIL_INTERVAL = 60`.

- [ ] **Step 1: Write the failing service tests**

Create `apps/dashboard/settings/tests/test_services.py`:

```python
import time
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings

from apps.dashboard.ajax import ActionError, InvalidData
from apps.dashboard.settings import services
from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, image_file, make_setting, make_user


class ServiceTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def current_version(self):
        return Setting.current().version


class AccessTests(ServiceTestCase):
    def denied_users(self):
        inactive = make_user('acme-test-inactive', staff=True)
        inactive.is_active = False
        inactive.save()
        return [None, AnonymousUser(), make_user('acme-test-customer'), inactive]

    def test_writes_and_sends_are_denied_to_non_staff(self):
        setting = make_setting()
        for user in self.denied_users():
            with self.subTest(user=user):
                with self.assertRaises(PermissionDenied):
                    services.save_settings({'version': setting.version, 'tagline': 'ACME-TEST'}, user)
                with self.assertRaises(PermissionDenied):
                    services.set_logo(setting.version, image_file(), user)
                with self.assertRaises(PermissionDenied):
                    services.send_test_email(user)


class SerializeTests(ServiceTestCase):
    def test_defaults_when_nothing_is_saved(self):
        self.assertEqual(services.serialize(None), {
            'version': None, 'store_name': '', 'tagline': '', 'logo_url': None, 'logo_size': '100x100',
            'store_from_email': '', 'store_phone_number': ''})

    def test_saved_values(self):
        setting = make_setting(tagline='ACME-TEST Tagline', logo=True, store_from_email='shop@example.test')
        data = services.serialize(setting)
        self.assertEqual(data['version'], setting.version)
        self.assertEqual(data['store_name'], 'ACME-TEST Store')
        self.assertEqual(data['tagline'], 'ACME-TEST Tagline')
        self.assertTrue(data['logo_url'])
        self.assertEqual(data['store_from_email'], 'shop@example.test')
        self.assertEqual(data['store_phone_number'], '')


class SaveSettingsTests(ServiceTestCase):
    def test_first_save_creates_the_active_row(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            setting = services.save_settings({'version': None, 'store_name': 'ACME-TEST Store'}, self.user)
        self.assertTrue(setting.is_active)
        self.assertEqual(Setting.current(), setting)
        self.assertEqual(setting.logo_size, '100x100')
        self.assertIn('settings_audit action=created fields=store_name user_id={} schema={}'.format(
            self.user.pk, connection.schema_name), logs.output[0])

    def test_first_save_needs_a_store_name(self):
        with self.assertRaises(InvalidData) as raised:
            services.save_settings({'version': None, 'tagline': 'ACME-TEST'}, self.user)
        self.assertIn('store_name', raised.exception.errors)
        self.assertFalse(Setting.objects.exists())

    def test_creating_when_settings_exist_is_a_conflict(self):
        make_setting()
        with self.assertRaises(services.StaleSettingsError):
            services.save_settings({'version': None, 'store_name': 'ACME-TEST Second'}, self.user)
        self.assertEqual(Setting.objects.count(), 1)

    def test_update_changes_only_the_given_fields_and_bumps_the_version(self):
        setting = make_setting(tagline='ACME-TEST Tagline')
        before = setting.version
        time.sleep(0.001)
        updated = services.save_settings({'version': before, 'store_phone_number': '+1 (555) 010-0000'}, self.user)
        self.assertEqual(updated.store_phone_number, '+1 (555) 010-0000')
        self.assertEqual(updated.tagline, 'ACME-TEST Tagline')
        self.assertNotEqual(updated.version, before)

    def test_stale_or_missing_version_is_a_conflict(self):
        setting = make_setting()
        for version in ('2000-01-01T00:00:00', None, 123):
            with self.subTest(version=version):
                with self.assertRaises(services.StaleSettingsError):
                    services.save_settings({'version': version, 'tagline': 'ACME-TEST'}, self.user)
        setting.refresh_from_db()
        self.assertIsNone(setting.tagline)

    def test_unchanged_save_writes_nothing(self):
        setting = make_setting()
        with self.assertNoLogs('primzel.audit', 'INFO'):
            result = services.save_settings({'version': setting.version, 'store_name': 'ACME-TEST Store'},
                                            self.user)
        self.assertEqual(result.version, setting.version)

    def test_invalid_values_are_rejected_with_field_errors(self):
        setting = make_setting()
        cases = {
            'logo_size': '601x10',
            'store_from_email': 'not-an-address',
            'store_phone_number': '<script>',
            'store_name': 'ACME-TEST\nSubject: injected',
            'tagline': 'ACME-TEST\rline',
        }
        for field, value in cases.items():
            with self.subTest(field=field):
                with self.assertRaises(InvalidData) as raised:
                    services.save_settings({'version': setting.version, field: value}, self.user)
                self.assertIn(field, raised.exception.errors)

    def test_non_text_values_are_rejected(self):
        setting = make_setting()
        with self.assertRaises(InvalidData) as raised:
            services.save_settings({'version': setting.version, 'tagline': {'x': 1}}, self.user)
        self.assertIn('tagline', raised.exception.errors)

    def test_null_means_empty(self):
        setting = make_setting(tagline='ACME-TEST Tagline')
        updated = services.save_settings({'version': setting.version, 'tagline': None}, self.user)
        self.assertFalse(updated.tagline)

    def test_audit_lists_field_names_but_no_values(self):
        setting = make_setting()
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.save_settings({'version': setting.version, 'store_from_email': 'secret@example.test',
                                    'store_phone_number': '555 010 9999'}, self.user)
        line = logs.output[0]
        self.assertIn('action=updated fields=store_from_email,store_phone_number', line)
        self.assertNotIn('secret', line)
        self.assertNotIn('9999', line)


class LogoTests(ServiceTestCase):
    def test_upload_and_remove(self):
        setting = make_setting()
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            updated = services.set_logo(setting.version, image_file('ACME-TEST Secret.png'), self.user)
        self.assertTrue(updated.logo.name.startswith('logo/{}/'.format(connection.schema_name)))
        self.assertNotIn('Secret', updated.logo.name)
        self.assertIn('action=logo_uploaded fields=logo', logs.output[0])
        self.assertNotIn('Secret', logs.output[0])
        removed = services.set_logo(updated.version, None, self.user)
        self.assertFalse(removed.logo)
        self.assertFalse(Setting.current().logo)

    def test_needs_saved_settings_first(self):
        with self.assertRaises(ActionError):
            services.set_logo(None, image_file(), self.user)

    def test_stale_version_is_a_conflict(self):
        make_setting()
        with self.assertRaises(services.StaleSettingsError):
            services.set_logo('2000-01-01T00:00:00', image_file(), self.user)

    def test_rejects_oversize_non_images_svg_and_gif(self):
        setting = make_setting()
        files = [
            SimpleUploadedFile('acme-test.png', b'0' * (services.MAX_LOGO_BYTES + 1), content_type='image/png'),
            SimpleUploadedFile('acme-test.png', b'not an image', content_type='image/png'),
            SimpleUploadedFile('acme-test.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                               content_type='image/svg+xml'),
            image_file('acme-test.gif', fmt='GIF'),
        ]
        for upload in files:
            with self.subTest(name=upload.name):
                with self.assertRaises(InvalidData) as raised:
                    services.set_logo(setting.version, upload, self.user)
                self.assertIn('logo', raised.exception.errors)
        self.assertFalse(Setting.current().logo)


@override_settings(OSCAR_FROM_EMAIL='platform@example.test')
class TestEmailTests(ServiceTestCase):
    def test_sends_to_the_users_own_address_from_the_saved_sender(self):
        make_setting(store_from_email='shop@example.test')
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            sent_to = services.send_test_email(self.user)
        self.assertEqual(sent_to, self.user.email)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertEqual(mail.outbox[0].from_email, 'shop@example.test')
        self.assertIn('action=test_email_sent fields=-', logs.output[0])
        self.assertNotIn('example.test', logs.output[0])

    def test_falls_back_to_the_platform_sender(self):
        make_setting()
        services.send_test_email(self.user)
        self.assertEqual(mail.outbox[0].from_email, 'platform@example.test')

    def test_one_per_minute_per_user(self):
        make_setting()
        services.send_test_email(self.user)
        with self.assertRaises(services.RateLimited):
            services.send_test_email(self.user)
        services.send_test_email(make_user('acme-test-other-staff', staff=True))
        self.assertEqual(len(mail.outbox), 2)

    def test_needs_an_address_and_saved_settings(self):
        with self.assertRaises(ActionError):
            services.send_test_email(self.user)
        make_setting()
        self.user.email = ''
        self.user.save()
        with self.assertRaises(ActionError):
            services.send_test_email(self.user)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_failure_is_reported_without_details(self):
        make_setting()
        with mock.patch('apps.dashboard.settings.services.EmailMessage.send',
                        side_effect=OSError('smtp said no to secret@example.test')):
            with self.assertLogs('apps.dashboard.settings.services', 'WARNING') as logs:
                with self.assertRaises(ActionError):
                    services.send_test_email(self.user)
        self.assertNotIn('secret', logs.output[0])


class StoreFromEmailTests(ServiceTestCase):
    def test_saved_address_or_default(self):
        self.assertEqual(services.get_store_from_email('platform@example.test'), 'platform@example.test')
        setting = make_setting()
        self.assertIsNone(services.get_store_from_email())
        setting.store_from_email = 'shop@example.test'
        setting.save()
        self.assertEqual(services.get_store_from_email('platform@example.test'), 'shop@example.test')
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_services --noinput`
Expected: `ImportError: cannot import name 'services' from 'apps.dashboard.settings'`.

- [ ] **Step 3: Write the form**

Create `apps/dashboard/settings/forms.py`:

```python
"""Validation for the store settings JSON payload. ModelForm also runs the model fields' validators."""
import re

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.dashboard.settings.models import Setting

EDITABLE_FIELDS = ['store_name', 'tagline', 'logo_size', 'store_from_email', 'store_phone_number']
# The store name goes into email subjects and both go into page titles: one line of text only.
CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


class SettingDataForm(forms.ModelForm):
    """Every editable field except the logo, which has its own endpoint, and is_active, which never changes here."""

    class Meta:
        model = Setting
        fields = EDITABLE_FIELDS

    def _one_line(self, name):
        value = self.cleaned_data.get(name)
        if value and CONTROL_CHARS.search(value):
            raise forms.ValidationError(_('Use a single line of text.'))
        return value

    def clean_store_name(self):
        return self._one_line('store_name')

    def clean_tagline(self):
        return self._one_line('tagline')
```

- [ ] **Step 4: Write the services**

Create `apps/dashboard/settings/services.py`:

```python
"""Reads and writes for the store's settings. Views stay thin; every rule lives here.

A store has at most one active Setting row (database constraint). This module only ever edits that row, and the
first save creates it. Every write sends the version the page last saw: a mismatch is a 409, so one staff user
never silently overwrites another's changes.
"""
import logging

from django import forms
from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMessage
from django.db import IntegrityError, connection, transaction
from django.utils.translation import gettext as _, gettext_lazy

from apps.dashboard.ajax import ActionError, ConflictError, InvalidData, form_errors
from apps.dashboard.settings.forms import EDITABLE_FIELDS, SettingDataForm
from apps.dashboard.settings.models import DEFAULT_LOGO_SIZE, Setting

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger('primzel.audit')

MAX_LOGO_BYTES = 2 * 1024 * 1024
LOGO_FORMATS = {'JPEG', 'PNG', 'WEBP'}
TEST_EMAIL_INTERVAL = 60  # seconds, per staff user


class StaleSettingsError(ConflictError):
    message = gettext_lazy('These settings were changed by someone else. Reload to see them; '
                           'your changes have not been saved.')


class RateLimited(Exception):
    """A second test email within TEST_EMAIL_INTERVAL. Returned as 429."""


def audit(action, user, fields=()):
    # Field names and ids only: never values, email addresses, phone numbers or file names.
    audit_logger.info('settings_audit action=%s fields=%s user_id=%s schema=%s', action,
                      ','.join(sorted(fields)) or '-', getattr(user, 'pk', None), connection.schema_name)


def _require_staff(user):
    """Data-layer authorisation, in addition to the views': allow active staff only, deny everything else."""
    if user is None or not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied


def serialize(setting):
    """What the settings page shows. `version` is None until the store's settings are first saved."""
    if setting is None:
        return {'version': None, 'store_name': '', 'tagline': '', 'logo_url': None,
                'logo_size': DEFAULT_LOGO_SIZE, 'store_from_email': '', 'store_phone_number': ''}
    return {
        'version': setting.version,
        'store_name': setting.store_name,
        'tagline': setting.tagline or '',
        'logo_url': setting.logo.url if setting.logo else None,
        'logo_size': setting.logo_size,
        'store_from_email': setting.store_from_email or '',
        'store_phone_number': setting.store_phone_number or '',
    }


def get_store_from_email(default=None):
    """The sender for customer emails: the saved address, or `default` when there is none."""
    setting = Setting.current()
    if setting is not None and setting.store_from_email:
        return setting.store_from_email
    return default


def _lock_current(version):
    setting = Setting.objects.select_for_update().filter(is_active=True).first()
    if setting is None or version is None or version != setting.version:
        raise StaleSettingsError()
    return setting


def _changes(data):
    """The editable fields present in `data`. Values must be text; null means empty."""
    changes, errors = {}, {}
    for name in EDITABLE_FIELDS:
        if name not in data:
            continue
        value = '' if data[name] is None else data[name]
        if not isinstance(value, str):
            errors[name] = [_('Enter text.')]
        changes[name] = value
    if errors:
        raise InvalidData(errors)
    return changes


def save_settings(data, user):
    """Create the store's settings (when data['version'] is None) or update them. Only the fields present in
    `data` change. Returns the saved Setting."""
    _require_staff(user)
    changes = _changes(data)
    version = data.get('version')
    with transaction.atomic():
        if version is None:
            if Setting.objects.filter(is_active=True).exists():
                raise StaleSettingsError()
            setting, action = Setting(is_active=True), 'created'
        else:
            setting, action = _lock_current(version), 'updated'
        current = {name: getattr(setting, name) or '' for name in EDITABLE_FIELDS}
        form = SettingDataForm({**current, **changes}, instance=setting)
        if not form.is_valid():
            raise InvalidData(form_errors(form))
        changed = form.changed_data
        if action == 'updated' and not changed:
            return setting
        try:
            with transaction.atomic():
                setting = form.save()
        except IntegrityError:
            # Another staff user created the store's settings at the same moment.
            raise StaleSettingsError()
    audit(action, user, changed)
    return setting


def _check_logo(image):
    if image.size > MAX_LOGO_BYTES:
        raise InvalidData({'logo': [_('Logos must be 2 MB or smaller.')]})
    try:
        checked = forms.ImageField().clean(image)  # Pillow check; rewinds the file afterwards
    except ValidationError as error:
        raise InvalidData({'logo': error.messages})
    if getattr(getattr(checked, 'image', None), 'format', None) not in LOGO_FORMATS:
        raise InvalidData({'logo': [_('Use a JPEG, PNG or WebP image.')]})


def set_logo(version, image, user):
    """Replace the logo with an upload, or remove it when `image` is None. Old files stay in storage
    (retention); only the reference changes."""
    _require_staff(user)
    if version is None:
        raise ActionError(_('Save the store name before adding a logo.'))
    with transaction.atomic():
        setting = _lock_current(version)
        if image is not None:
            _check_logo(image)
            setting.logo, action = image, 'logo_uploaded'
        else:
            setting.logo, action = None, 'logo_removed'
        setting.save(update_fields=['logo', 'updated_at'])
    audit(action, user, ['logo'])
    return setting


def send_test_email(user):
    """Send one fixed message to the staff user's own address, from the saved sender. At most one a minute per
    user. Returns the address it was sent to."""
    _require_staff(user)
    if not user.email:
        raise ActionError(_('Add an email address to your account first.'))
    setting = Setting.current()
    if setting is None:
        raise ActionError(_('Save your settings before sending a test email.'))
    key = 'store-settings:test-email:{}:{}'.format(connection.schema_name, user.pk)
    if not cache.add(key, True, TEST_EMAIL_INTERVAL):
        raise RateLimited()
    message = EmailMessage(
        subject=_('Test email from %(store)s') % {'store': setting.store_name},
        body=_('This is a test email from your store settings page. If you can read it, customer emails can '
               'be sent from this address.'),
        from_email=setting.store_from_email or getattr(django_settings, 'OSCAR_FROM_EMAIL', None),
        to=[user.email],
    )
    try:
        message.send()
    except Exception as error:  # any mail backend (SMTP, API, ...) can fail in its own way
        # The error type only: mail server messages can contain addresses.
        logger.warning('store settings test email failed: %s', type(error).__name__)
        raise ActionError(_("Couldn't send the test email."))
    audit('test_email_sent', user)
    return user.email
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: all tests PASS.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/settings/forms.py apps/dashboard/settings/services.py apps/dashboard/settings/tests/test_services.py
git commit -m "feat(settings): settings services with version checks, logo upload, test email and audit (#52)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Email dispatchers use the saved sender

**Files:**
- Modify: `apps/customer/utils.py`, `apps/communication/utils.py`
- Test: `apps/dashboard/settings/tests/test_email.py`

**Interfaces:**
- Consumes: `services.get_store_from_email(default=None) -> str | None` (Task 2), `make_setting` (Task 1).
- Produces: nothing new; both `Dispatcher.send_email_messages` signatures are unchanged.

- [ ] **Step 1: Write the failing tests**

Create `apps/dashboard/settings/tests/test_email.py`:

```python
from django.core import mail
from django.test import override_settings

from apps.communication.utils import Dispatcher as CommunicationDispatcher
from apps.customer.utils import Dispatcher as CustomerDispatcher
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

MESSAGES = {'subject': 'ACME-TEST subject', 'body': 'ACME-TEST body', 'html': ''}
RECIPIENT = 'customer@example.test'


@override_settings(OSCAR_FROM_EMAIL='platform@example.test')
class DispatcherTests(TenantTestCase):
    def send_customer(self):
        CustomerDispatcher().send_email_messages(RECIPIENT, MESSAGES)
        return mail.outbox[-1].from_email

    def send_communication(self):
        CommunicationDispatcher().send_email_messages(RECIPIENT, MESSAGES, 'platform@example.test')
        return mail.outbox[-1].from_email

    def test_saved_sender_is_used(self):
        make_setting(store_from_email='shop@example.test')
        self.assertEqual(self.send_customer(), 'shop@example.test')
        self.assertEqual(self.send_communication(), 'shop@example.test')

    def test_default_sender_without_an_address(self):
        make_setting()
        self.assertEqual(self.send_customer(), 'platform@example.test')
        self.assertEqual(self.send_communication(), 'platform@example.test')

    def test_default_sender_without_settings(self):
        # The communication dispatcher used to crash here (AttributeError on None).
        self.assertEqual(self.send_customer(), 'platform@example.test')
        self.assertEqual(self.send_communication(), 'platform@example.test')
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_email --noinput`
Expected: `test_default_sender_without_settings` ERRORS with `AttributeError: 'NoneType' object has no attribute 'store_from_email'`.

- [ ] **Step 3: Use the helper in both dispatchers**

Replace `apps/communication/utils.py`:

```python
from oscar.apps.communication.utils import Dispatcher as BaseDispatcher

from apps.dashboard.settings.services import get_store_from_email


class Dispatcher(BaseDispatcher):
    def send_email_messages(
        self, recipient_email, messages, from_email=None, attachments=None
    ):
        """
        Send email to recipient, HTML attachment optional.
        """
        return super().send_email_messages(
            recipient_email, messages, get_store_from_email(from_email), attachments
        )
```

In `apps/customer/utils.py`, replace the import line `from apps.dashboard.settings.models import Setting` with:

```python
from apps.dashboard.settings.services import get_store_from_email
```

and replace the first lines of `send_email_messages` (from `setting = Setting.effective_settings.get()` through `from_email = setting.store_from_email`) with:

```python
        from_email = get_store_from_email(getattr(settings, 'OSCAR_FROM_EMAIL', None))
```

The rest of the method is unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/customer/utils.py apps/communication/utils.py apps/dashboard/settings/tests/test_email.py
git commit -m "fix(settings): customer emails no longer fail when a store has no settings (#52)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Dashboard page, endpoints, navigation and admin

**Files:**
- Modify: `apps/dashboard/settings/apps.py`, `apps/dashboard/settings/views.py`, `apps/dashboard/settings/admin.py`, `apps/dashboard/apps.py`, `e_store_primzel/settings/base.py:143-152`
- Create: `apps/dashboard/settings/templates/settings/dashboard/store_settings.html`
- Test: `apps/dashboard/settings/tests/test_views.py`

**Interfaces:**
- Consumes: Task 2's `services.serialize`, `save_settings`, `set_logo`, `send_test_email`, `RateLimited`; `apps.dashboard.ajax`'s `JsonApiView`, `StaffRequiredMixin`, `api_response`, `error_response`.
- Produces:
  - URL names under `dashboard:store_settings:`: `store-settings` (GET page, POST save), `store-settings-data` (GET), `store-settings-logo` (POST multipart), `store-settings-test-email` (POST).
  - Template element `#store-settings` with `data-data-url`, `data-save-url`, `data-logo-url`, `data-test-email-url`, and a `{% csrf_token %}`. Elements with `data-role` values `toast`, `stale`, `form`, `dropzone`, `logo`, `logo-empty`, `logo-locked`, `logo-file`, `custom-size`, `test-hint`, `unsaved`, `preview`, `preview-phone-row`, `preview-phone`, `preview-logo`, `preview-name`, `preview-tagline`, `preview-from`; buttons with `data-action` values `reload`, `choose-logo`, `remove-logo`, `test-email`, `discard`, `save`; preset radios `name="size_preset"` with `data-size`; inputs named `store_name`, `tagline`, `store_from_email`, `store_phone_number`, `logo_width`, `logo_height`; error holders `data-error-for="<field>"`; JSON strings in `<script id="store-settings-strings">`. Task 5's script relies on exactly these.

- [ ] **Step 1: Write the failing view tests**

Create `apps/dashboard/settings/tests/test_views.py`:

```python
import json
import time

from django.contrib import admin
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse
from django_tenants.test.client import TenantClient
from oscar.apps.dashboard.menu import get_nodes

from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.utils import TenantTestCase, image_file, make_setting, make_user

NS = 'dashboard:store_settings:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)

    def post_json(self, name, payload, client=None):
        return (client or self.client).post(reverse(NS + name), data=json.dumps(payload),
                                            content_type='application/json')


class AccessTests(ViewTestCase):
    GETS = ['store-settings', 'store-settings-data']
    POSTS = ['store-settings', 'store-settings-logo', 'store-settings-test-email']

    def test_non_staff_and_partner_dashboard_users_are_denied(self):
        make_setting()
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for name in self.GETS:
                with self.subTest(user=user.username, get=name):
                    self.assertEqual(self.client.get(reverse(NS + name)).status_code, 403)
            for name in self.POSTS:
                with self.subTest(user=user.username, post=name):
                    self.assertEqual(self.post_json(name, {}).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_anonymous_users_are_sent_to_login(self):
        for name in self.GETS:
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(NS + name)).status_code, 302)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = self.post_json('store-settings', {'version': None, 'store_name': 'ACME-TEST'}, client=client)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Setting.objects.exists())


class NavigationTests(ViewTestCase):
    def settings_children(self, user):
        for node in get_nodes(user):
            if str(node.label) == 'Settings':
                return [child.url_name for child in node.children]
        return []

    def test_store_settings_is_first_under_settings_for_staff(self):
        self.assertEqual(self.settings_children(self.staff)[:2],
                         [NS + 'store-settings', 'dashboard:dashboard_banners:banner-list'])

    def test_partner_dashboard_users_do_not_see_it(self):
        partner = make_user('acme-test-partner', partner_dashboard=True)
        self.assertNotIn(NS + 'store-settings', self.settings_children(partner))


class PageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_page_wires_urls_and_strings(self):
        response = self.client.get(reverse(NS + 'store-settings'))
        self.assertContains(response, 'id="store-settings"')
        for name in ('store-settings', 'store-settings-data', 'store-settings-logo', 'store-settings-test-email'):
            self.assertContains(response, reverse(NS + name))
        self.assertContains(response, 'id="store-settings-strings"')
        self.assertContains(response, 'data-size="100x100"')
        self.assertContains(response, 'store-settings.js')

    def test_page_renders_for_a_store_without_a_logo(self):
        make_setting()
        self.assertEqual(self.client.get(reverse(NS + 'store-settings')).status_code, 200)

    def test_data_before_and_after_the_first_save(self):
        self.assertIsNone(self.client.get(reverse(NS + 'store-settings-data')).json()['version'])
        make_setting()
        self.assertEqual(self.client.get(reverse(NS + 'store-settings-data')).json()['store_name'],
                         'ACME-TEST Store')


class SaveTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_create_then_update(self):
        response = self.post_json('store-settings', {'version': None, 'store_name': 'ACME-TEST Store'})
        self.assertEqual(response.status_code, 200)
        version = response.json()['version']
        self.assertTrue(version)
        time.sleep(0.001)
        response = self.post_json('store-settings', {'version': version, 'tagline': 'ACME-TEST Tagline'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['tagline'], 'ACME-TEST Tagline')
        self.assertNotEqual(response.json()['version'], version)

    def test_stale_version_is_409(self):
        make_setting()
        response = self.post_json('store-settings', {'version': '2000-01-01T00:00:00', 'tagline': 'ACME-TEST'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('__all__', response.json()['errors'])

    def test_invalid_data_is_400_with_field_errors(self):
        setting = make_setting()
        response = self.post_json('store-settings', {'version': setting.version, 'logo_size': '0x0'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('logo_size', response.json()['errors'])

    def test_invalid_json_is_400(self):
        response = self.client.post(reverse(NS + 'store-settings'), data='not json',
                                    content_type='application/json')
        self.assertEqual(response.status_code, 400)


class LogoTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_upload_and_remove(self):
        setting = make_setting()
        response = self.client.post(reverse(NS + 'store-settings-logo'),
                                    {'version': setting.version, 'file': image_file()})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['logo_url'])
        response = self.client.post(reverse(NS + 'store-settings-logo'),
                                    {'version': response.json()['version'], 'remove': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['logo_url'])

    def test_needs_a_file_or_remove(self):
        setting = make_setting()
        response = self.client.post(reverse(NS + 'store-settings-logo'), {'version': setting.version})
        self.assertEqual(response.status_code, 400)

    def test_before_first_save_is_400(self):
        response = self.client.post(reverse(NS + 'store-settings-logo'), {'file': image_file()})
        self.assertEqual(response.status_code, 400)


class TestEmailTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_sends_once_then_429(self):
        make_setting()
        response = self.post_json('store-settings-test-email', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['sent_to'], self.staff.email)
        response = self.post_json('store-settings-test-email', {})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(mail.outbox), 1)

    def test_recipient_in_the_request_is_ignored(self):
        make_setting()
        self.post_json('store-settings-test-email', {'to': 'someone-else@example.test'})
        self.assertEqual(mail.outbox[0].to, [self.staff.email])


class AdminTests(ViewTestCase):
    def test_no_add_once_a_row_exists_and_no_delete(self):
        model_admin = admin.site._registry[Setting]
        request = RequestFactory().get('/admin/')
        request.user = make_user('acme-test-superuser', staff=True)
        request.user.is_superuser = True
        request.user.save()
        self.assertTrue(model_admin.has_add_permission(request))
        setting = make_setting()
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request, setting))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_views --noinput`
Expected: errors with `NoReverseMatch: 'store_settings' is not a registered namespace`.

- [ ] **Step 3: Add the URLs to `SettingsConfig`**

In `apps/dashboard/settings/apps.py`, add `from django.urls import path` at the top and replace `get_urls`:

```python
    def get_urls(self):
        from apps.dashboard.settings import views
        urls = [
            path('', views.StoreSettingsView.as_view(), name='store-settings'),
            path('data/', views.SettingsDataView.as_view(), name='store-settings-data'),
            path('logo/', views.LogoView.as_view(), name='store-settings-logo'),
            path('test-email/', views.TestEmailView.as_view(), name='store-settings-test-email'),
        ]
        return self.post_process_urls(urls)
```

The URL names start with `store-settings` because Oscar's navigation looks URL names up across every dashboard app, so they must not clash with another app's names.

- [ ] **Step 4: Wire the app into the dashboard**

In `apps/dashboard/apps.py`, at the end of `ready()` add:

```python
        self.store_settings_app = django_apps.get_app_config('settings')
```

and in `get_urls()`, after the `banners/` entry, add:

```python
            path('settings/',
                 include((self.store_settings_app.urls[0], 'store_settings'), namespace='store_settings')),
```

- [ ] **Step 5: Add the sidebar entry**

In `e_store_primzel/settings/base.py`, replace the *Settings* entry (lines 143-152) with:

```python
    {
        'label': _('Settings'),
        'icon': 'fas fa-cog',
        'children': [
            {
                'label': _('Store settings'),
                'url_name': 'dashboard:store_settings:store-settings',
            },
            {
                'label': _('Banners'),
                'url_name': 'dashboard:dashboard_banners:banner-list',
            },
        ]
    }
```

- [ ] **Step 6: Write the views**

Replace `apps/dashboard/settings/views.py`:

```python
"""Store settings dashboard page and its JSON endpoints. Staff only."""
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _, gettext_lazy
from django.views import View

from apps.dashboard.ajax import JsonApiView, StaffRequiredMixin, api_response, error_response
from apps.dashboard.settings import services
from apps.dashboard.settings.models import Setting

TEMPLATE = 'settings/dashboard/store_settings.html'
LOGO_PRESETS = [
    ('small', gettext_lazy('Small'), '60x60'),
    ('medium', gettext_lazy('Medium'), '100x100'),
    ('large', gettext_lazy('Large'), '150x150'),
]


def page_strings():
    return {
        'saved': _('Settings saved'),
        'logoUploaded': _('Logo uploaded'),
        'logoRemoved': _('Logo removed'),
        'confirmRemoveLogo': _('Remove the logo? The storefront will show the store name instead of a logo.'),
        'badType': _('Use a JPEG, PNG or WebP image.'),
        'tooBig': _('Logos must be 2 MB or smaller.'),
        'saveFirst': _('Save the store name before adding a logo.'),
        'testSent': _('Test email sent to %(email)s'),
        'testUnsaved': _('Save your changes before sending a test email.'),
        'fixErrors': _('Please fix the highlighted fields.'),
        'forbidden': _('You are not allowed to change these settings.'),
        'failed': _('Something went wrong. Please try again.'),
        'loadFailed': _("Couldn't load the settings. Reload the page to try again."),
        'leave': _('You have unsaved changes.'),
        'storeNameEmpty': _('Your store name'),
        'fromLine': _('%(name)s <%(email)s>'),
        'fromDefault': _('The platform default address'),
    }


class StoreSettingsView(JsonApiView):
    """GET: the page. POST (JSON): save the settings; creates them when `version` is null."""
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, TEMPLATE, {'presets': LOGO_PRESETS, 'strings': page_strings()})

    def handle(self, request, data):
        return services.serialize(services.save_settings(data, request.user))


class SettingsDataView(StaffRequiredMixin, View):
    http_method_names = ['get']

    def get(self, request):
        return JsonResponse(services.serialize(Setting.current()))


class LogoView(StaffRequiredMixin, View):
    """Multipart: `version`, and `file` to upload or `remove=1` to remove."""
    http_method_names = ['post']

    def post(self, request):
        image = request.FILES.get('file')
        if image is None and request.POST.get('remove') != '1':
            return error_response(_('Choose an image to upload.'), 400)
        version = request.POST.get('version') or None
        return api_response(lambda: services.serialize(services.set_logo(version, image, request.user)))


class TestEmailView(JsonApiView):
    """Sends the test email to the signed-in user's own address. The request body is ignored."""

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except services.RateLimited:
            return error_response(_('Please wait a minute before sending another test email.'), 429)

    def handle(self, request, data):
        return {'sent_to': services.send_test_email(request.user)}
```

- [ ] **Step 7: Restrict the admin**

Replace `apps/dashboard/settings/admin.py`:

```python
from django.contrib import admin

from apps.dashboard.settings.models import Setting


@admin.register(Setting)
class SettingAdmin(admin.ModelAdmin):
    """Kept for support. Staff use Dashboard → Settings → Store settings. One settings record per store, so no
    adding once a row exists and no deleting."""
    list_display = ('store_name', 'is_active', 'updated_at')

    def has_add_permission(self, request):
        return not Setting.objects.exists() and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False
```

- [ ] **Step 8: Write the page template**

Create `apps/dashboard/settings/templates/settings/dashboard/store_settings.html`:

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n static %}

{% block title %}{% trans "Store settings" %} | {{ block.super }}{% endblock %}

{% block extrastyles %}
    {{ block.super }}
    <link rel="stylesheet" href="{% static 'settings/store-settings.css' %}">
{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Store settings" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Store settings" %}{% endblock %}

{% block dashboard_content %}
<div id="store-settings" class="store-settings"
     data-data-url="{% url 'dashboard:store_settings:store-settings-data' %}"
     data-save-url="{% url 'dashboard:store_settings:store-settings' %}"
     data-logo-url="{% url 'dashboard:store_settings:store-settings-logo' %}"
     data-test-email-url="{% url 'dashboard:store_settings:store-settings-test-email' %}">
    {% csrf_token %}

    <div class="alert settings-toast" data-role="toast" role="status" aria-live="polite"></div>
    <div class="alert alert-warning d-flex align-items-center" data-role="stale" role="alert" hidden>
        <span class="mr-auto">{% trans "These settings were changed by someone else. Reload to see them; your changes have not been saved." %}</span>
        <button type="button" class="btn btn-sm btn-warning ml-3" data-action="reload">{% trans "Reload" %}</button>
    </div>

    <div class="row">
        <div class="col-lg-7 mb-3">
            <form data-role="form" novalidate>
                <div class="card mb-3">
                    <div class="card-header">{% trans "Store identity" %}</div>
                    <div class="card-body">
                        <div class="form-group">
                            <label for="store-name">{% trans "Store name" %} <span class="text-danger" aria-hidden="true">*</span></label>
                            <input type="text" id="store-name" name="store_name" class="form-control" maxlength="255" required>
                            <div class="invalid-feedback d-block" data-error-for="store_name"></div>
                        </div>
                        <div class="form-group mb-0">
                            <label for="store-tagline">{% trans "Tagline" %} <small class="text-muted">{% trans "(optional)" %}</small></label>
                            <input type="text" id="store-tagline" name="tagline" class="form-control" maxlength="255">
                            <div class="invalid-feedback d-block" data-error-for="tagline"></div>
                        </div>
                    </div>
                </div>

                <div class="card mb-3">
                    <div class="card-header">{% trans "Logo" %}</div>
                    <div class="card-body">
                        <div class="settings-dropzone" data-role="dropzone">
                            <img class="settings-logo" data-role="logo" alt="{% trans 'Current logo' %}" hidden>
                            <p class="mb-2" data-role="logo-empty">{% trans "Drop an image here or choose a file." %}</p>
                            <p class="small text-muted mb-2" data-role="logo-locked" hidden>{% trans "Save the store name before adding a logo." %}</p>
                            <input type="file" class="d-none" accept="image/jpeg,image/png,image/webp" data-role="logo-file" aria-label="{% trans 'Logo file' %}">
                            <button type="button" class="btn btn-sm btn-outline-primary" data-action="choose-logo">{% trans "Choose a file" %}</button>
                            <button type="button" class="btn btn-sm btn-outline-danger" data-action="remove-logo" hidden>{% trans "Remove" %}</button>
                        </div>
                        <p class="small text-muted mt-2 mb-0">{% trans "JPEG, PNG or WebP, up to 2 MB." %}</p>
                        <div class="invalid-feedback d-block" data-error-for="logo"></div>
                        <fieldset class="mt-3 mb-0">
                            <legend class="col-form-label pt-0">{% trans "Size" %}</legend>
                            {% for value, label, size in presets %}
                                <div class="custom-control custom-radio custom-control-inline">
                                    <input type="radio" id="size-{{ value }}" name="size_preset" value="{{ value }}" data-size="{{ size }}" class="custom-control-input">
                                    <label class="custom-control-label" for="size-{{ value }}">{{ label }} <small class="text-muted">{{ size }}</small></label>
                                </div>
                            {% endfor %}
                            <div class="custom-control custom-radio custom-control-inline">
                                <input type="radio" id="size-custom" name="size_preset" value="custom" class="custom-control-input">
                                <label class="custom-control-label" for="size-custom">{% trans "Custom" %}</label>
                            </div>
                            <div class="form-row mt-2" data-role="custom-size" hidden>
                                <div class="col-auto">
                                    <label class="sr-only" for="logo-width">{% trans "Width" %}</label>
                                    <div class="input-group input-group-sm">
                                        <input type="number" id="logo-width" name="logo_width" class="form-control" min="16" max="600" step="1">
                                        <div class="input-group-append"><span class="input-group-text">{% trans "px wide" %}</span></div>
                                    </div>
                                </div>
                                <div class="col-auto">
                                    <label class="sr-only" for="logo-height">{% trans "Height" %}</label>
                                    <div class="input-group input-group-sm">
                                        <input type="number" id="logo-height" name="logo_height" class="form-control" min="16" max="600" step="1">
                                        <div class="input-group-append"><span class="input-group-text">{% trans "px high" %}</span></div>
                                    </div>
                                </div>
                            </div>
                            <div class="invalid-feedback d-block" data-error-for="logo_size"></div>
                        </fieldset>
                    </div>
                </div>

                <div class="card mb-3">
                    <div class="card-header">{% trans "Customer contact" %}</div>
                    <div class="card-body">
                        <div class="form-group mb-0">
                            <label for="store-phone">{% trans "Support phone" %} <small class="text-muted">{% trans "(optional)" %}</small></label>
                            <input type="tel" id="store-phone" name="store_phone_number" class="form-control" maxlength="50">
                            <small class="form-text text-muted">{% trans "Shown in the storefront's top bar." %}</small>
                            <div class="invalid-feedback d-block" data-error-for="store_phone_number"></div>
                        </div>
                    </div>
                </div>

                <div class="card mb-3">
                    <div class="card-header">{% trans "Email" %}</div>
                    <div class="card-body">
                        <div class="form-group">
                            <label for="store-from-email">{% trans "Sender address" %} <small class="text-muted">{% trans "(optional)" %}</small></label>
                            <input type="email" id="store-from-email" name="store_from_email" class="form-control" maxlength="254">
                            <small class="form-text text-muted">{% trans "Customer emails are sent from this address. Your email provider must allow sending from it, or emails may be rejected or marked as spam. Leave empty to use the platform default." %}</small>
                            <div class="invalid-feedback d-block" data-error-for="store_from_email"></div>
                        </div>
                        <button type="button" class="btn btn-sm btn-outline-secondary" data-action="test-email">{% trans "Send me a test email" %}</button>
                        <small class="text-muted ml-2" data-role="test-hint"></small>
                    </div>
                </div>
                <div class="invalid-feedback d-block mb-3" data-error-for="__all__"></div>
            </form>
        </div>

        <div class="col-lg-5 mb-3">
            <div class="card settings-preview-card">
                <div class="card-header d-flex align-items-center">
                    <span class="mr-auto">{% trans "Preview" %}</span>
                    <div class="btn-group btn-group-sm" role="group" aria-label="{% trans 'Preview size' %}">
                        <button type="button" class="btn btn-outline-secondary active" data-preview-mode="desktop" aria-pressed="true">{% trans "Desktop" %}</button>
                        <button type="button" class="btn btn-outline-secondary" data-preview-mode="mobile" aria-pressed="false">{% trans "Mobile" %}</button>
                    </div>
                </div>
                <div class="card-body">
                    <div class="settings-preview" data-role="preview" aria-label="{% trans 'Storefront header preview' %}">
                        <div class="settings-preview-topbar" data-role="preview-phone-row" hidden>
                            <span class="settings-preview-muted mr-1">{% trans "Support" %}</span><span data-role="preview-phone"></span>
                        </div>
                        <div class="settings-preview-header">
                            <img data-role="preview-logo" alt="" hidden>
                            <div>
                                <div class="settings-preview-name" data-role="preview-name"></div>
                                <div class="small text-muted" data-role="preview-tagline" hidden></div>
                            </div>
                        </div>
                    </div>
                    <p class="small mb-1 mt-3">{% trans "Customer emails come from:" %}</p>
                    <p class="small text-muted mb-0" data-role="preview-from"></p>
                </div>
            </div>
        </div>
    </div>

    <div class="settings-bar" data-role="unsaved" hidden>
        <span class="mr-auto">{% trans "Unsaved changes" %}</span>
        <button type="button" class="btn btn-link" data-action="discard">{% trans "Discard" %}</button>
        <button type="button" class="btn btn-primary" data-action="save">{% trans "Save" %}</button>
    </div>
</div>
{{ strings|json_script:"store-settings-strings" }}
{% endblock %}

{% block extrascripts %}
    {{ block.super }}
    <script src="{% static 'settings/store-settings.js' %}"></script>
{% endblock %}
```

- [ ] **Step 9: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: all tests PASS. (The page links `store-settings.js`/`.css`, which come in Task 5; Django's test runner doesn't fetch static files, so that doesn't fail here.)

- [ ] **Step 10: Commit**

```bash
git add apps/dashboard/settings apps/dashboard/apps.py e_store_primzel/settings/base.py
git commit -m "feat(settings): staff-only store settings page and endpoints under Settings in the dashboard (#52)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Page script and styles

**Files:**
- Create: `apps/dashboard/settings/static/settings/store-settings.js`, `apps/dashboard/settings/static/settings/store-settings.css`

**Interfaces:**
- Consumes: the template contract listed in Task 4's *Produces*, and the endpoint shapes from Task 4 (`serialize()` body for data/save/logo, `{sent_to}` for the test email, `{errors: {...}}` on failure).
- Produces: no new server interfaces.

There is no JS test runner in this project; this task is checked in the browser (Step 3).

- [ ] **Step 1: Write the styles**

Create `apps/dashboard/settings/static/settings/store-settings.css`:

```css
/* Store settings page. Bootstrap's .d-flex would otherwise beat the hidden attribute. */
.store-settings [hidden] { display: none !important; }
.store-settings .settings-toast { display: none; position: fixed; right: 1.5rem; bottom: 5rem; z-index: 2050; min-width: 14rem; }
.store-settings .settings-dropzone { border: 2px dashed #ced4da; border-radius: .25rem; padding: 1rem; text-align: center; transition: border-color .15s, background-color .15s; }
.store-settings .settings-dropzone.is-dragover { border-color: #007bff; background: #f1f8ff; }
.store-settings .settings-dropzone.is-locked { opacity: .6; }
.store-settings .settings-logo { display: block; max-width: 100%; max-height: 150px; margin: 0 auto .75rem; }
.store-settings .settings-preview { border: 1px solid #dee2e6; border-radius: .25rem; overflow: hidden; width: 100%; margin: 0 auto; transition: width .2s; }
.store-settings .settings-preview.is-mobile { width: 390px; max-width: 100%; }
.store-settings .settings-preview-topbar { background: #373f50; color: #fff; font-size: .8rem; padding: .35rem .75rem; }
.store-settings .settings-preview-muted { opacity: .6; }
.store-settings .settings-preview-header { display: flex; align-items: center; padding: .75rem; }
.store-settings .settings-preview-header img { object-fit: cover; flex-shrink: 0; max-width: 60%; margin-right: .75rem; }
.store-settings .settings-preview-name { font-weight: 600; word-break: break-word; }
.store-settings .settings-bar { position: sticky; bottom: 0; z-index: 1020; display: flex; align-items: center; margin: 0 -15px; padding: .5rem 1rem; background: #fff3cd; border-top: 1px solid #ffeeba; }
```

- [ ] **Step 2: Write the script**

Create `apps/dashboard/settings/static/settings/store-settings.js`:

```javascript
/* Store settings page: one form saved with one Save, an instant logo upload and a live preview.
   Uses jQuery, which the Oscar dashboard layout already loads. Requests run one at a time, and each reads the
   version the previous one returned. User content is only ever inserted with .text(), .val() or .attr(). */
(function ($) {
  'use strict';

  var FIELDS = ['store_name', 'tagline', 'store_from_email', 'store_phone_number'];
  var IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
  var MAX_LOGO_BYTES = 2 * 1024 * 1024;
  var SIZE = /^([0-9]{2,3})x([0-9]{2,3})$/;

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  /* "100x60" -> {width: 100, height: 60}, or null outside 16-600 (the server's rule). */
  function parseSize(value) {
    var match = SIZE.exec(value || '');
    if (!match) { return null; }
    var width = +match[1], height = +match[2];
    var inRange = function (side) { return side >= 16 && side <= 600; };
    return inRange(width) && inRange(height) ? {width: width, height: height} : null;
  }

  function StoreSettings(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {data: data.dataUrl, save: data.saveUrl, logo: data.logoUrl, testEmail: data.testEmailUrl};
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$form = this.$root.find('[data-role=form]');
    this.$toast = this.find('toast');
    this.saved = null;      // the last values the server returned
    this.leaving = false;
    this.chain = Promise.resolve();
    this.bind();
    this.load();
  }

  StoreSettings.prototype.find = function (role) { return this.$root.find('[data-role=' + role + ']'); };
  StoreSettings.prototype.field = function (name) { return this.$form.find('[name=' + name + ']'); };
  StoreSettings.prototype.button = function (action) { return this.$root.find('[data-action=' + action + ']'); };

  /* ---------- server ---------- */

  /* Runs task() (returning a jQuery promise) after every earlier task has finished, so requests never overlap
     and each one reads the latest version. A failing task does not stop the queue. */
  StoreSettings.prototype.enqueue = function (task) {
    var run = function () {
      return new Promise(function (resolve) {
        try {
          task().always(resolve);
        } catch (error) {
          resolve();
        }
      });
    };
    this.chain = this.chain.then(run, run);
  };

  StoreSettings.prototype.load = function () {
    var self = this;
    this.enqueue(function () {
      return $.getJSON(self.urls.data)
        .done(function (data) { self.saved = data; self.fill(data); })
        .fail(function () { self.toast(self.strings.loadFailed, 'danger'); });
    });
  };

  StoreSettings.prototype.send = function (url, payload, multipart) {
    var options = {url: url, method: 'POST', dataType: 'json', headers: {'X-CSRFToken': this.csrf}};
    if (multipart) {
      options.data = payload;
      options.processData = false;
      options.contentType = false;
    } else {
      options.data = JSON.stringify(payload);
      options.contentType = 'application/json';
    }
    return $.ajax(options);
  };

  /* ---------- form state ---------- */

  StoreSettings.prototype.fill = function (data) {
    var self = this;
    FIELDS.forEach(function (name) { self.field(name).val(data[name]); });
    this.setSize(data.logo_size);
    this.clearErrors();
    this.update();
  };

  StoreSettings.prototype.setSize = function (value) {
    var $presets = this.$form.find('[name=size_preset]');
    var $match = $presets.filter(function () { return $(this).data('size') === value; });
    var size = parseSize(value) || {width: '', height: ''};
    ($match.length ? $match : $presets.filter('[value=custom]')).prop('checked', true);
    this.field('logo_width').val(size.width);
    this.field('logo_height').val(size.height);
  };

  StoreSettings.prototype.sizeValue = function () {
    var $checked = this.$form.find('[name=size_preset]:checked');
    if ($checked.val() !== 'custom') { return String($checked.data('size')); }
    return this.field('logo_width').val() + 'x' + this.field('logo_height').val();
  };

  StoreSettings.prototype.values = function () {
    var self = this;
    var values = {logo_size: this.sizeValue()};
    FIELDS.forEach(function (name) { values[name] = self.field(name).val(); });
    return values;
  };

  /* The fields that differ from the last saved values. */
  StoreSettings.prototype.changes = function () {
    var saved = this.saved, values = this.values(), changes = {};
    if (!saved) { return changes; }
    Object.keys(values).forEach(function (name) {
      if (values[name] !== saved[name]) { changes[name] = values[name]; }
    });
    return changes;
  };

  StoreSettings.prototype.isDirty = function () { return Object.keys(this.changes()).length > 0; };

  /* Shows or hides everything that depends on the form: the unsaved bar, the custom size boxes, the logo box,
     the test email button and the preview. */
  StoreSettings.prototype.update = function () {
    var saved = this.saved || {};
    var dirty = this.isDirty();
    var hasSettings = !!saved.version;
    var $logo = this.find('logo');
    this.find('unsaved').prop('hidden', !dirty);
    this.find('custom-size').prop('hidden', this.$form.find('[name=size_preset]:checked').val() !== 'custom');
    if (saved.logo_url) { $logo.attr('src', saved.logo_url).prop('hidden', false); }
    else { $logo.removeAttr('src').prop('hidden', true); }
    this.find('logo-empty').prop('hidden', !!saved.logo_url || !hasSettings);
    this.find('logo-locked').prop('hidden', hasSettings);
    this.find('dropzone').toggleClass('is-locked', !hasSettings);
    this.button('choose-logo').prop('disabled', !hasSettings);
    this.button('remove-logo').prop('hidden', !saved.logo_url);
    this.button('test-email').prop('disabled', dirty || !hasSettings);
    this.find('test-hint').text(dirty ? this.strings.testUnsaved : '');
    this.renderPreview();
  };

  StoreSettings.prototype.renderPreview = function () {
    var values = this.values(), saved = this.saved || {};
    var name = values.store_name.trim() || this.strings.storeNameEmpty;
    var email = values.store_from_email.trim();
    var size = parseSize(values.logo_size);
    var $logo = this.find('preview-logo');
    this.find('preview-name').text(name);
    this.find('preview-tagline').text(values.tagline).prop('hidden', !values.tagline.trim());
    this.find('preview-phone').text(values.store_phone_number);
    this.find('preview-phone-row').prop('hidden', !values.store_phone_number.trim());
    if (saved.logo_url) {
      $logo.attr({src: saved.logo_url, alt: name}).prop('hidden', false);
      if (size) { $logo.css({width: size.width + 'px', height: size.height + 'px'}); }
    } else {
      $logo.removeAttr('src').prop('hidden', true);
    }
    this.find('preview-from').text(email ? format(this.strings.fromLine, {name: name, email: email})
                                         : this.strings.fromDefault);
  };

  /* ---------- actions ---------- */

  StoreSettings.prototype.save = function () {
    var self = this;
    var changes = this.changes();
    if (!Object.keys(changes).length) { return; }
    this.clearErrors();
    this.button('save').prop('disabled', true);
    this.enqueue(function () {
      return self.send(self.urls.save, $.extend({version: self.saved.version}, changes))
        .done(function (data) {
          self.saved = data;
          self.afterSave(changes);
          self.toast(self.strings.saved, 'success');
        })
        .fail(function (xhr) { self.handleError(xhr); })
        .always(function () { self.button('save').prop('disabled', false); });
    });
  };

  /* Puts the server's cleaned values (for example without surrounding spaces) into the fields that still hold
     what was sent, so anything typed while the save was running is kept. */
  StoreSettings.prototype.afterSave = function (sent) {
    var self = this;
    FIELDS.forEach(function (name) {
      if (name in sent && self.field(name).val() === sent[name]) { self.field(name).val(self.saved[name]); }
    });
    if ('logo_size' in sent && this.sizeValue() === sent.logo_size) { this.setSize(this.saved.logo_size); }
    this.update();
  };

  StoreSettings.prototype.discard = function () {
    if (this.saved) { this.fill(this.saved); }
  };

  StoreSettings.prototype.uploadLogo = function (file) {
    if (!file) { return; }
    if (!this.saved || !this.saved.version) { this.toast(this.strings.saveFirst, 'warning'); return; }
    if (IMAGE_TYPES.indexOf(file.type) === -1) { this.toast(this.strings.badType, 'danger'); return; }
    if (file.size > MAX_LOGO_BYTES) { this.toast(this.strings.tooBig, 'danger'); return; }
    var form = new FormData();
    form.append('file', file);
    this.sendLogo(form, this.strings.logoUploaded);
  };

  StoreSettings.prototype.removeLogo = function () {
    if (!window.confirm(this.strings.confirmRemoveLogo)) { return; }
    var form = new FormData();
    form.append('remove', '1');
    this.sendLogo(form, this.strings.logoRemoved);
  };

  /* The logo saves at once. Only the version and the logo change, so unsaved typing in the form is kept. */
  StoreSettings.prototype.sendLogo = function (form, message) {
    var self = this;
    this.clearErrors();
    this.enqueue(function () {
      form.append('version', self.saved.version);
      return self.send(self.urls.logo, form, true)
        .done(function (data) {
          self.saved.version = data.version;
          self.saved.logo_url = data.logo_url;
          self.update();
          self.toast(message, 'success');
        })
        .fail(function (xhr) { self.handleError(xhr); });
    });
  };

  StoreSettings.prototype.sendTestEmail = function () {
    var self = this;
    if (this.isDirty()) { this.toast(this.strings.testUnsaved, 'warning'); return; }
    this.button('test-email').prop('disabled', true);
    this.enqueue(function () {
      return self.send(self.urls.testEmail, {})
        .done(function (data) { self.toast(format(self.strings.testSent, {email: data.sent_to}), 'success'); })
        .fail(function (xhr) { self.handleError(xhr); })
        .always(function () { self.update(); });
    });
  };

  /* ---------- feedback ---------- */

  StoreSettings.prototype.handleError = function (xhr) {
    var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
    if (xhr.status === 409) { this.find('stale').prop('hidden', false); return; }
    if (xhr.status === 403) { this.toast(this.strings.forbidden, 'danger'); return; }
    if (xhr.status === 400 && this.showErrors(errors)) { this.toast(this.strings.fixErrors, 'danger'); return; }
    this.toast((errors.__all__ || [])[0] || this.strings.failed, 'danger');
  };

  /* Puts field errors next to their fields. Returns false when none of them belongs to a field. */
  StoreSettings.prototype.showErrors = function (errors) {
    var self = this, shown = false;
    Object.keys(errors).forEach(function (field) {
      var $target = self.$root.find('[data-error-for="' + field + '"]');
      if (field !== '__all__' && $target.length) {
        $target.text(errors[field].join(' '));
        self.field(field).addClass('is-invalid');
        shown = true;
      }
    });
    return shown;
  };

  StoreSettings.prototype.clearErrors = function () {
    this.$root.find('[data-error-for]').text('');
    this.$form.find('.is-invalid').removeClass('is-invalid');
  };

  StoreSettings.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert settings-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  /* ---------- events ---------- */

  StoreSettings.prototype.bind = function () {
    var self = this;
    var $dropzone = this.find('dropzone');
    var $file = this.find('logo-file');

    this.$form.on('input change', 'input:not([type=file])', function () {
      $(this).removeClass('is-invalid');
      self.update();
    });
    this.$form.on('submit', function (event) { event.preventDefault(); self.save(); });
    this.$root.on('click', '[data-action=save]', function () { self.save(); });
    this.$root.on('click', '[data-action=discard]', function () { self.discard(); });
    this.$root.on('click', '[data-action=reload]', function () { self.leaving = true; window.location.reload(); });
    this.$root.on('click', '[data-action=choose-logo]', function () { $file.trigger('click'); });
    this.$root.on('click', '[data-action=remove-logo]', function () { self.removeLogo(); });
    this.$root.on('click', '[data-action=test-email]', function () { self.sendTestEmail(); });
    $file.on('change', function () {
      self.uploadLogo(this.files[0]);
      this.value = '';
    });
    $dropzone.on('dragenter dragover', function (event) {
      event.preventDefault();
      $dropzone.addClass('is-dragover');
    }).on('dragleave drop', function () {
      $dropzone.removeClass('is-dragover');
    }).on('drop', function (event) {
      event.preventDefault();
      var files = event.originalEvent.dataTransfer && event.originalEvent.dataTransfer.files;
      self.uploadLogo(files && files[0]);
    });
    this.$root.on('click', '[data-preview-mode]', function () {
      var mobile = $(this).data('previewMode') === 'mobile';
      self.find('preview').toggleClass('is-mobile', mobile);
      self.$root.find('[data-preview-mode]').each(function () {
        var active = ($(this).data('previewMode') === 'mobile') === mobile;
        $(this).toggleClass('active', active).attr('aria-pressed', String(active));
      });
    });
    $(window).on('beforeunload', function (event) {
      if (self.leaving || !self.isDirty()) { return undefined; }
      event.preventDefault();
      event.originalEvent.returnValue = self.strings.leave;
      return self.strings.leave;
    });
  };

  $(function () {
    var element = document.getElementById('store-settings');
    if (!element) { return; }
    var strings = JSON.parse(document.getElementById('store-settings-strings').textContent);
    new StoreSettings(element, strings);  // eslint-disable-line no-new
  });
}(jQuery));
```

- [ ] **Step 3: Check it in the browser**

Collect static files if the container serves them from `STATIC_ROOT`:

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py collectstatic --noinput`

Sign in to the local dashboard as a local staff test user, open *Settings → Store settings*, and check each item. Note any failure and fix it before committing:
- The page loads with the saved values; the browser console shows no errors.
- With no settings saved: the logo box says to save the store name first; the test email button is disabled. Saving a store name creates the settings and unlocks both.
- Typing in any field updates the preview at once and shows the *Unsaved changes* bar; **Discard** restores the saved values; **Save** shows "Settings saved" and hides the bar.
- An invalid value (custom size `601`×`10`, phone `ACME`, sender `not-an-address`) shows an error under its field after Save, and nothing is saved.
- Logo by drag-and-drop and by **Choose a file**; a `.gif` or a file over 2 MB is refused before upload; **Remove** asks first; the preview and logo box follow.
- Small / Medium / Large / Custom change the preview logo size; an existing non-preset size opens Custom with its numbers.
- **Desktop / Mobile** changes the preview width.
- Leaving the page with unsaved changes asks for confirmation.
- Two tabs: save in one, then save in the other. The second shows the "changed by someone else" bar, keeps its typing, and **Reload** reloads.
- **Send me a test email** shows "Test email sent to …"; the message appears in the container log (console email backend); a second click within a minute shows the wait message.

- [ ] **Step 4: Commit**

```bash
git add apps/dashboard/settings/static
git commit -m "feat(settings): store settings page script: one-click save, logo drop zone and live preview (#52)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Theme templates without a logo

**Files:**
- Modify: `templates/oscar/base.html:7`, `templates/oscar/dashboard/layout.html:7-13`, `templates/eggs/templates/oscar/egg-base.html:29` and `:172-180`, `templates/eggs/templates/oscar/partials/brand.html:4-21`, `templates/eggs/templates/oscar/partials/nav_accounts.html:7` and `:13`, `templates/localhost_db/templates/oscar/base.html:5`, `templates/localhost_db/templates/oscar/layout.html:6`, `templates/localhost_db/templates/oscar/dashboard/layout.html:18-25`, `templates/localhost_db/templates/oscar/partials/brand.html:4-11`
- Test: `apps/dashboard/settings/tests/test_templates.py`

**Interfaces:**
- Consumes: the `setting` template variable from the context processor (Task 1), `make_setting` (Task 1).
- Produces: nothing new.

- [ ] **Step 1: Write the failing template tests**

Create `apps/dashboard/settings/tests/test_templates.py`:

```python
"""Theme templates that show the store's settings must cope with no settings, no logo and no phone."""
from django.template import Context, Template

from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

EGGS_BRAND = 'templates/eggs/templates/oscar/partials/brand.html'
EGGS_TOPBAR = 'templates/eggs/templates/oscar/partials/nav_accounts.html'
LOCALHOST_BRAND = 'templates/localhost_db/templates/oscar/partials/brand.html'


def render(path, setting):
    with open(path) as source:
        return Template(source.read()).render(Context({'setting': setting, 'homepage_url': '/'}))


class BrandTests(TenantTestCase):
    def test_without_a_logo_the_store_name_is_shown_as_escaped_text(self):
        setting = make_setting(store_name='ACME-TEST <b>Store</b>')
        for path in (EGGS_BRAND, LOCALHOST_BRAND):
            with self.subTest(path=path):
                html = render(path, setting)
                self.assertIn('ACME-TEST &lt;b&gt;Store&lt;/b&gt;', html)
                self.assertNotIn('<b>Store</b>', html)
                self.assertNotIn('<img', html)

    def test_with_a_logo_an_image_is_shown(self):
        # Eggs only: the localhost_db partial passes image.url (a string) to the thumbnail tag, which doesn't
        # resolve against the tests' temporary storage. Its logo branch is unchanged apart from the guard.
        html = render(EGGS_BRAND, make_setting(logo=True))
        self.assertIn('<img', html)
        self.assertIn('alt="ACME-TEST Store"', html)

    def test_without_settings_nothing_breaks(self):
        for path in (EGGS_BRAND, LOCALHOST_BRAND):
            with self.subTest(path=path):
                self.assertNotIn('<img', render(path, None))


class TopbarTests(TenantTestCase):
    def test_phone_is_shown_only_when_set(self):
        self.assertNotIn('tel:', render(EGGS_TOPBAR, make_setting()))
        self.assertNotIn('tel:', render(EGGS_TOPBAR, None))

    def test_phone_link(self):
        html = render(EGGS_TOPBAR, make_setting(store_phone_number='+1 (555) 010-0000'))
        self.assertIn('href="tel:+1 (555) 010-0000"', html)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_templates --noinput`
Expected: `test_without_a_logo_the_store_name_is_shown_as_escaped_text` and `test_phone_is_shown_only_when_set` FAIL (no store name text; an empty `tel:` link is rendered).

- [ ] **Step 3: Guard the favicon blocks**

In each of these files, change the favicon block's opening `{% if setting %}` to `{% if setting.logo %}` and change nothing else in the block:
- `templates/oscar/base.html` (line 7)
- `templates/eggs/templates/oscar/egg-base.html` (line 29)
- `templates/localhost_db/templates/oscar/base.html` (line 5)
- `templates/localhost_db/templates/oscar/layout.html` (line 6)

- [ ] **Step 4: Add the text fallback to the brand partials**

In `templates/eggs/templates/oscar/partials/brand.html`, replace lines 4-21 (both logo blocks) with:

```django
{% if setting.logo %}
{% with image=setting.logo %}
{% oscar_thumbnail image setting.logo_size crop='center' quality=99 as thumb %}
<a href="{{ homepage_url }}" class="navbar-brand d-none d-sm-block mr-3 flex-shrink-0" style="min-width: 7rem;">
    <img src="{{ thumb.url }}" alt="{{ setting.store_name }}">
</a>
{% oscar_thumbnail image setting.logo_size crop='center' quality=99 as thumb %}
<a href="{{ homepage_url }}" class="navbar-brand d-sm-none mr-2" style="min-width: 4.625rem;">
    <img src="{{ thumb.url }}" alt="{{ setting.store_name }}" width="74"/>
</a>
{% endwith %}
{% elif setting %}
<a href="{{ homepage_url }}" class="navbar-brand mr-3 flex-shrink-0">{{ setting.store_name }}</a>
{% endif %}
```

In `templates/localhost_db/templates/oscar/partials/brand.html`, replace lines 4-11 with:

```django
    {% if setting.logo %}
        {% with image=setting.logo %}
        {% oscar_thumbnail image.url setting.logo_size crop='center' quality=99 as thumb %}
            <a href="{{ homepage_url }}">
                <img src="{{ thumb.url }}" alt="{{ setting.store_name }}">
            </a>
        {% endwith %}
    {% elif setting %}
        <a href="{{ homepage_url }}">{{ setting.store_name }}</a>
    {% endif %}
```

- [ ] **Step 5: Add the fallback to the footer and dashboard navbars**

In `templates/eggs/templates/oscar/egg-base.html`, in the footer block (lines 172-180), change `{% if setting %}` to `{% if setting.logo %}` and, before its `{% endif %}`, add:

```django
                        {% elif setting %}
                        <a href="{{ homepage_url }}" class="d-inline-block align-middle mt-n1 mr-3 h5 text-light">{{ setting.store_name }}</a>
```

In `templates/oscar/dashboard/layout.html`, replace lines 7-13 with:

```django
        {% if setting.logo %}
            {% with image=setting.logo %}
                {% oscar_thumbnail image '40x40' crop='center' quality=99 as thumb %}
                <a href="{{ homepage_url }}" class="navbar-brand"
                   style="min-width: 7rem;background: url({{ thumb.url }}) no-repeat scroll 0 0 transparent;">{{ shop_name }}</a>
            {% endwith %}
        {% else %}
            <a href="{{ homepage_url }}" class="navbar-brand">{{ shop_name }}</a>
        {% endif %}
```

In `templates/localhost_db/templates/oscar/dashboard/layout.html`, replace lines 18-25 with:

```django
            {% if setting.logo %}
            {% with image=setting.logo %}
            {% oscar_thumbnail image.url setting.logo_size crop='center' quality=99 as thumb %}
            <a href="{{ homepage_url }}">
                <img src="{{ thumb.url }}" alt="{{ setting.store_name }}">
            </a>
            {% endwith %}
            {% elif setting %}
            <a href="{{ homepage_url }}">{{ setting.store_name }}</a>
            {% endif %}
```

- [ ] **Step 6: Show the support phone only when it's set**

In `templates/eggs/templates/oscar/partials/nav_accounts.html`, wrap line 7 (the dropdown item) in `{% if setting.store_phone_number %}` … `{% endif %}`, and wrap line 13 (the `topbar-text` support `div`) the same way. For example, line 13 becomes:

```django
        {% if setting.store_phone_number %}<div class="topbar-text text-nowrap d-none d-md-inline-block"><i class="czi-support"></i><span class="text-muted mr-1">Support</span><a class="topbar-link" href="tel:{{ setting.store_phone_number }}">{{ setting.store_phone_number }}</a></div>{% endif %}
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: all tests PASS.

- [ ] **Step 8: Commit**

```bash
git add templates apps/dashboard/settings/tests/test_templates.py
git commit -m "fix(settings): themes show the store name when there is no logo, and the phone only when set (#52)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Final verification

**Files:** none changed unless a check fails.

- [ ] **Step 1: Run every affected test suite**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings apps.dashboard.banners apps.dashboard.configurable_menu apps.dashboard.tests --noinput`
Expected: all tests PASS.

- [ ] **Step 2: Check migrations are complete**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run`
Expected: `No changes detected`.

- [ ] **Step 3: Check the storefront and dashboard by hand**

On the local store with the eggs theme:
- With a logo: the header, footer and favicon show it at the chosen size; the dashboard navbar shows it.
- After **Remove**: the header and footer show the store name as text; pages load without errors.
- The top bar shows the support phone only when one is saved.

- [ ] **Step 4: Check the spec's acceptance criteria**

Go through each acceptance criterion in issue #52 and confirm which task covers it and that its check passed. Write any gap down and fix it before opening the PR.

- [ ] **Step 5: Write the PR's manual QA checklist**

Copy Task 5 Step 3 and Task 7 Step 3 into the PR description as the manual QA checklist, ticking what was checked.
