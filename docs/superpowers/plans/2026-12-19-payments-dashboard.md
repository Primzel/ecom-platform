# Store Payments Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the store dashboard's Payment section into an overview, a read-only payments list and a payment-method configuration page, with gateway secrets encrypted at rest, two separate permissions and audit logging.

**Architecture:** `apps/payment/crypto.py` adds an `EncryptedTextField` (MultiFernet, `enc:v1:` prefix) used by `PaymentMethod.secret_key` and `signing_secret_key`. Three migrations widen the columns, encrypt existing rows and switch the field type. The `dashboard_payment` app is rebuilt in place: `forms.py` (validation and the tier-limited gateway choices), `services.py` (permission re-checks, writes and audit lines), `stats.py` (overview aggregates) and thin views. Everything runs in the current store schema only.

**Tech Stack:** Django 5.2, django-oscar 4.0, django-tenants 3.x, `cryptography` (new direct dependency), Python 3.15 in the `com.oscar.store` container.

**Spec:** `docs/superpowers/specs/2026-12-19-payments-dashboard-design.md`

## Global Constraints

- Synthetic test data is obviously fake: `ACME-TEST-…` names and numbers, `sk_test_FAKE_…` secrets, `@example.test` emails, generated Fernet keys. No real keys anywhere in code, tests, fixtures or docs.
- A secret value never appears in a log line, an exception message, an HTML response or a form's rendered output.
- No raw SQL. All queries go through the ORM and run in the current tenant schema. Nothing reads another store's schema.
- Deny by default: every view checks `is_staff` plus its permission; every service write checks again.
- Permissions: viewing needs `payment.view_payments_dashboard`; configuring needs `payment.change_paymentmethod`.
- Audit logger: `primzel.audit`. Lines carry IDs, slugs and field names only.
- No hard delete of `PaymentMethod`.
- **Migration `0013` rewrites live gateway secrets. Do not run it against any shared or production database without the user's explicit go-ahead.** Running it in local docker and in tests is fine.
- New dependency: `cryptography` (PyCA; widely used and actively maintained). It is the only new direct dependency. `pip` will report any transitive ones (normally `cffi` and `pycparser`); list them in the PR description.

## How to run tests

The app runs in docker. Source is mounted at `/src/backend`.

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment apps.dashboard.dashboard_payment --noinput
```

Run one module:

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment.tests.test_crypto --noinput
```

Full suite (run at the end of every task that touches shared code):

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py test --noinput
```

Tests use `apps.dashboard.configurable_menu.tests.utils.TenantTestCase` (one tenant on the unlimited Legacy tier) or `apps.subscriptions.tests.utils.SubscriptionTestCase` (for tier-specific cases), and `django_tenants.test.client.TenantClient(self.tenant)` for HTTP.

When `manage.py test` runs and `PAYMENT_SECRET_KEYS` is empty, settings generate a throwaway key for that run (Task 1).

## File map

| File | Responsibility |
|---|---|
| `requirements` | add `cryptography` |
| `e_store_primzel/settings/payment.py` | `PAYMENT_SECRET_KEYS` from env; throwaway key only under `manage.py test` |
| `.local.env.example` | document `PAYMENT_SECRET_KEYS` and how to generate a key |
| `apps/payment/crypto.py` | key loading, `encrypt`/`decrypt`/`is_encrypted`, `EncryptedTextField`, system check `payment.E001` |
| `apps/payment/apps.py` | register the system check |
| `apps/payment/models.py` | secret fields → `EncryptedTextField`; `Meta.permissions` |
| `apps/payment/migrations/0012_paymentmethod_secret_text.py` | columns → `TextField` |
| `apps/payment/migrations/0013_encrypt_paymentmethod_secrets.py` | encrypt existing values (reversible) |
| `apps/payment/migrations/0014_paymentmethod_encrypted_secrets.py` | field type → `EncryptedTextField`; new permission |
| `apps/payment/management/commands/rotate_payment_secrets.py` | re-encrypt under the first key; `--dry-run` counts |
| `apps/payment/admin.py` | Django admin shows payment methods read-only, without secrets |
| `apps/payment/tests/` | crypto, migration, command and admin tests |
| `apps/dashboard/dashboard_payment/forms.py` | `PaymentMethodForm`, `PaymentFilterForm`, `parse_period` |
| `apps/dashboard/dashboard_payment/services.py` | `user_can`, `save_payment_method`, `set_active`, `gateway_allowed`, audit |
| `apps/dashboard/dashboard_payment/stats.py` | `totals_by_currency`, `totals_by_method`, `recent_payments` |
| `apps/dashboard/dashboard_payment/views.py` | overview, payments list/detail, payment-method list/create/update/toggle |
| `apps/dashboard/dashboard_payment/apps.py` | URLs (`<int:pk>`) and `permissions_map` |
| `apps/dashboard/dashboard_payment/tests/` | form, service, stats, view, menu and isolation tests |
| `templates/oscar/dashboard/payment/…` | replaced templates (old ones deleted) |
| `e_store_primzel/settings/base.py` | Payment menu: Overview, Payments, Payment methods |

---

### Task 1: Encryption primitives and key settings

**Files:**
- Modify: `requirements`
- Modify: `e_store_primzel/settings/payment.py`
- Modify: `.local.env.example`
- Create: `apps/payment/crypto.py`
- Modify: `apps/payment/apps.py`
- Create: `apps/payment/tests/__init__.py`
- Test: `apps/payment/tests/test_crypto.py`

**Interfaces:**
- Produces: `apps.payment.crypto.PREFIX == 'enc:v1:'`; `get_fernet() -> MultiFernet` (raises `ImproperlyConfigured`); `is_encrypted(value) -> bool`; `encrypt(value: str|None) -> str|None`; `decrypt(value: str|None) -> str|None` (raises `SecretDecryptionError`); `EncryptedTextField(models.TextField)`; `check_payment_secret_keys(app_configs, **kwargs) -> list[checks.Error]`.

- [ ] **Step 1: Add the dependency and install it in the container**

Append to `requirements`:

```
cryptography>=44,<47  # Encryption at rest for payment gateway secrets (MultiFernet).
```

Run:

```bash
docker exec com.oscar.store pip install "cryptography>=44,<47"
```

Expected: `Successfully installed cryptography-…` (plus `cffi`/`pycparser` if not present; note them for the PR). The image also installs from `requirements` on the next build.

- [ ] **Step 2: Add the setting**

Append to `e_store_primzel/settings/payment.py`:

```python
import os
import sys

# Fernet keys for payment gateway secrets, comma-separated. The first key encrypts; all keys decrypt.
# Never commit a key. Keys are case-sensitive, so they are not lower-cased.
PAYMENT_SECRET_KEYS = [key.strip() for key in os.getenv('PAYMENT_SECRET_KEYS', '').split(',') if key.strip()]

if not PAYMENT_SECRET_KEYS and len(sys.argv) > 1 and sys.argv[1] == 'test':
    # Test runs only: a throwaway key that lives for this process. Not a fallback for any other command.
    from cryptography.fernet import Fernet
    PAYMENT_SECRET_KEYS = [Fernet.generate_key().decode('ascii')]
```

- [ ] **Step 3: Document the key for local development**

Append to `.local.env.example`:

```
# Encryption keys for payment gateway secrets (comma-separated Fernet keys; the first one encrypts).
# Required: without it the app refuses to start (system check payment.E001). Generate one with:
#   docker exec com.oscar.store python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Use a different key in every environment. Never commit a key.
PAYMENT_SECRET_KEYS=
```

- [ ] **Step 4: Write the failing tests**

Create `apps/payment/tests/__init__.py` (empty) and `apps/payment/tests/test_crypto.py`:

```python
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from apps.payment import crypto

KEY_A = Fernet.generate_key().decode('ascii')
KEY_B = Fernet.generate_key().decode('ascii')
SECRET = 'sk_test_FAKE_0000abcd'


@override_settings(PAYMENT_SECRET_KEYS=[KEY_A])
class CryptoTests(SimpleTestCase):
    def test_round_trip(self):
        token = crypto.encrypt(SECRET)
        self.assertTrue(token.startswith(crypto.PREFIX))
        self.assertNotIn(SECRET, token)
        self.assertEqual(crypto.decrypt(token), SECRET)

    def test_empty_values_pass_through(self):
        for value in (None, ''):
            with self.subTest(value=value):
                self.assertEqual(crypto.encrypt(value), value)
                self.assertEqual(crypto.decrypt(value), value)

    def test_encryption_is_not_deterministic(self):
        self.assertNotEqual(crypto.encrypt(SECRET), crypto.encrypt(SECRET))

    def test_plain_stored_value_is_refused(self):
        with self.assertRaises(crypto.SecretDecryptionError) as ctx:
            crypto.decrypt(SECRET)
        self.assertNotIn(SECRET, str(ctx.exception))

    def test_wrong_key_is_refused_without_echoing(self):
        token = crypto.encrypt(SECRET)
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_B]):
            with self.assertRaises(crypto.SecretDecryptionError) as ctx:
                crypto.decrypt(token)
        self.assertNotIn(token, str(ctx.exception))

    def test_rotation_old_key_still_decrypts(self):
        old_token = crypto.encrypt(SECRET)
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_B, KEY_A]):
            self.assertEqual(crypto.decrypt(old_token), SECRET)
            new_token = crypto.encrypt(SECRET)
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_B]):
            self.assertEqual(crypto.decrypt(new_token), SECRET)

    def test_is_encrypted(self):
        self.assertTrue(crypto.is_encrypted(crypto.encrypt(SECRET)))
        self.assertFalse(crypto.is_encrypted(SECRET))
        self.assertFalse(crypto.is_encrypted(None))


class KeyConfigTests(SimpleTestCase):
    def test_missing_keys_fail_closed(self):
        with override_settings(PAYMENT_SECRET_KEYS=[]):
            with self.assertRaises(ImproperlyConfigured):
                crypto.encrypt(SECRET)
            with self.assertRaises(ImproperlyConfigured):
                crypto.decrypt(crypto.PREFIX + 'x')

    def test_invalid_key_fails_closed(self):
        with override_settings(PAYMENT_SECRET_KEYS=['not-a-fernet-key']):
            with self.assertRaises(ImproperlyConfigured) as ctx:
                crypto.encrypt(SECRET)
        self.assertNotIn('not-a-fernet-key', str(ctx.exception))

    def test_system_check(self):
        with override_settings(PAYMENT_SECRET_KEYS=[]):
            errors = crypto.check_payment_secret_keys(None)
        self.assertEqual([e.id for e in errors], ['payment.E001'])
        with override_settings(PAYMENT_SECRET_KEYS=[KEY_A]):
            self.assertEqual(crypto.check_payment_secret_keys(None), [])
```

- [ ] **Step 5: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment.tests.test_crypto --noinput`
Expected: FAIL / ERROR with `ImportError: cannot import name 'crypto' from 'apps.payment'`.

- [ ] **Step 6: Implement `apps/payment/crypto.py`**

```python
"""Encryption at rest for payment gateway secrets.

Values are stored as 'enc:v1:<fernet token>'. Keys come from settings.PAYMENT_SECRET_KEYS (MultiFernet: the first
key encrypts, every key decrypts). There is no plain-text fallback: a missing or bad key raises, and so does a stored
value that is not encrypted. Error messages never include a key, a token or a secret.
"""
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.db import models

PREFIX = 'enc:v1:'


class SecretDecryptionError(Exception):
    """A stored payment secret could not be read. The message never contains the value."""


def get_fernet():
    keys = getattr(settings, 'PAYMENT_SECRET_KEYS', None) or []
    if not keys:
        raise ImproperlyConfigured('PAYMENT_SECRET_KEYS is not set.')
    try:
        return MultiFernet([Fernet(key.encode('ascii') if isinstance(key, str) else key) for key in keys])
    except (ValueError, TypeError, UnicodeEncodeError):
        raise ImproperlyConfigured('PAYMENT_SECRET_KEYS contains an invalid key.') from None


def is_encrypted(value):
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value):
    if value is None or value == '':
        return value
    return PREFIX + get_fernet().encrypt(str(value).encode('utf-8')).decode('ascii')


def decrypt(value):
    if value is None or value == '':
        return value
    if not is_encrypted(value):
        raise SecretDecryptionError('A stored payment secret is not encrypted.')
    fernet = get_fernet()
    try:
        return fernet.decrypt(value[len(PREFIX):].encode('ascii')).decode('utf-8')
    except (InvalidToken, UnicodeError):
        raise SecretDecryptionError('A stored payment secret cannot be decrypted with the configured keys.') from None


class EncryptedTextField(models.TextField):
    """Encrypts on write, decrypts on read. Lookups on it never match (encryption is not deterministic)."""

    def from_db_value(self, value, expression, connection):
        return decrypt(value)

    def get_prep_value(self, value):
        return encrypt(super().get_prep_value(value))


def check_payment_secret_keys(app_configs, **kwargs):
    try:
        get_fernet()
    except ImproperlyConfigured as exc:
        return [checks.Error(str(exc), id='payment.E001',
                             hint='Set PAYMENT_SECRET_KEYS to a comma-separated list of Fernet keys.')]
    return []
```

Replace `apps/payment/apps.py` with:

```python
import oscar.apps.payment.apps as apps
from django.core import checks


class PaymentConfig(apps.PaymentConfig):
    name = 'apps.payment'

    def ready(self):
        super().ready()
        from apps.payment.crypto import check_payment_secret_keys
        checks.register(check_payment_secret_keys, checks.Tags.security)
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment.tests.test_crypto --noinput`
Expected: all 10 tests PASS.

- [ ] **Step 8: Set a local key so the dev server keeps starting**

Generate a key (command in Step 3), put it in your own `.local.env` (git-ignored), then recreate the web container:

```bash
docker compose up -d --force-recreate com.oscar.store
```

Check: `docker exec -w /src/backend com.oscar.store python3 manage.py check` prints `System check identified no issues`.
Do not commit `.local.env`.

- [ ] **Step 9: Commit**

```bash
git add requirements e_store_primzel/settings/payment.py .local.env.example apps/payment/crypto.py apps/payment/apps.py apps/payment/tests/__init__.py apps/payment/tests/test_crypto.py
git commit -m "feat(payment): encryption primitives for gateway secrets (MultiFernet, fail closed)"
```

---

### Task 2: Encrypt `PaymentMethod` secrets (model, migrations, permission)

**Files:**
- Modify: `apps/payment/models.py:8-33`
- Create: `apps/payment/migrations/0012_paymentmethod_secret_text.py`
- Create: `apps/payment/migrations/0013_encrypt_paymentmethod_secrets.py`
- Create: `apps/payment/migrations/0014_paymentmethod_encrypted_secrets.py`
- Test: `apps/payment/tests/test_models.py`
- Test: `apps/payment/tests/test_migrations.py`

**Interfaces:**
- Consumes: `apps.payment.crypto.EncryptedTextField`, `encrypt`, `decrypt`, `is_encrypted`, `get_fernet`, `PREFIX`.
- Produces: `PaymentMethod.secret_key` / `signing_secret_key` read and write plain values and store `enc:v1:` tokens; permission `payment.view_payments_dashboard`; migration functions `encrypt_secrets(apps, schema_editor)` and `decrypt_secrets(apps, schema_editor)` in `0013`.

- [ ] **Step 1: Write the failing model test**

Create `apps/payment/tests/test_models.py`:

```python
from django.contrib.auth.models import Permission
from django.db.models import TextField
from django.db.models.functions import Cast

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment import crypto
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

SECRET = 'sk_test_FAKE_0000abcd'
SIGNING = 'whsec_test_FAKE_0000wxyz'


def raw(pk, field):
    """The stored value, read without the field's decryption."""
    return PaymentMethod.objects.filter(pk=pk).annotate(raw=Cast(field, TextField())).values_list('raw', flat=True)[0]


class EncryptedSecretTests(TenantTestCase):
    def setUp(self):
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='stripe', defaults={'name': 'Stripe', 'is_active': True})
        self.method = PaymentMethod.objects.create(
            title='ACME-TEST Stripe', payment_gateway=gateway, publishable_key='pk_test_FAKE_0000',
            secret_key=SECRET, signing_secret_key=SIGNING)

    def test_values_are_stored_encrypted(self):
        for field, value in (('secret_key', SECRET), ('signing_secret_key', SIGNING)):
            with self.subTest(field=field):
                stored = raw(self.method.pk, field)
                self.assertTrue(stored.startswith(crypto.PREFIX))
                self.assertNotIn(value, stored)

    def test_values_read_back_plain(self):
        method = PaymentMethod.objects.get(pk=self.method.pk)
        self.assertEqual(method.secret_key, SECRET)
        self.assertEqual(method.signing_secret_key, SIGNING)

    def test_publishable_key_stays_plain(self):
        self.assertEqual(raw(self.method.pk, 'publishable_key'), 'pk_test_FAKE_0000')

    def test_empty_signing_secret_stays_null(self):
        self.method.signing_secret_key = None
        self.method.save()
        self.assertIsNone(raw(self.method.pk, 'signing_secret_key'))

    def test_view_permission_exists(self):
        self.assertTrue(Permission.objects.filter(
            content_type__app_label='payment', codename='view_payments_dashboard').exists())
```

- [ ] **Step 2: Run it to verify it fails**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment.tests.test_models --noinput`
Expected: FAIL in `test_values_are_stored_encrypted` (stored value is plain) and `test_view_permission_exists`.

- [ ] **Step 3: Write migration 0012 (columns to text)**

`apps/payment/migrations/0012_paymentmethod_secret_text.py`:

```python
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('payment', '0011_paymentmethod_charges')]

    operations = [
        migrations.AlterField('paymentmethod', 'secret_key', models.TextField(help_text='Secret key')),
        migrations.AlterField('paymentmethod', 'signing_secret_key',
                              models.TextField(blank=True, null=True, help_text='Signing secret key')),
    ]
```

- [ ] **Step 4: Write migration 0013 (encrypt existing values)**

`apps/payment/migrations/0013_encrypt_paymentmethod_secrets.py`:

```python
"""Encrypts existing gateway secrets in this schema. Reversible: the reverse decrypts with the same keys.

Rewrites live secrets. Run against a shared or production database only with explicit approval, after a backup and
`manage.py rotate_payment_secrets --dry-run`. Safe to run twice: values that are already encrypted are skipped.
"""
from django.db import migrations

from apps.payment import crypto

FIELDS = ('secret_key', 'signing_secret_key')


def encrypt_secrets(apps, schema_editor):
    PaymentMethod = apps.get_model('payment', 'PaymentMethod')
    crypto.get_fernet()  # fail before touching any row when keys are missing
    for row in PaymentMethod.objects.only('pk', *FIELDS).order_by('pk'):
        changes = {field: crypto.encrypt(getattr(row, field)) for field in FIELDS
                   if getattr(row, field) and not crypto.is_encrypted(getattr(row, field))}
        if changes:
            PaymentMethod.objects.filter(pk=row.pk).update(**changes)


def decrypt_secrets(apps, schema_editor):
    PaymentMethod = apps.get_model('payment', 'PaymentMethod')
    crypto.get_fernet()
    for row in PaymentMethod.objects.only('pk', *FIELDS).order_by('pk'):
        changes = {field: crypto.decrypt(getattr(row, field)) for field in FIELDS
                   if crypto.is_encrypted(getattr(row, field))}
        if changes:
            PaymentMethod.objects.filter(pk=row.pk).update(**changes)


class Migration(migrations.Migration):
    dependencies = [('payment', '0012_paymentmethod_secret_text')]

    operations = [migrations.RunPython(encrypt_secrets, decrypt_secrets)]
```

- [ ] **Step 5: Update the model**

In `apps/payment/models.py`, add the import and change the two fields and add `Meta`:

```python
from apps.payment.crypto import EncryptedTextField
```

```python
    secret_key = EncryptedTextField(blank=False, null=False, help_text=_('Secret key'))
    signing_secret_key = EncryptedTextField(help_text=_('Signing secret key'), blank=True, null=True)
```

Inside `class PaymentMethod`, after `is_active`:

```python
    class Meta:
        permissions = [('view_payments_dashboard', 'Can view the payments dashboard')]
```

- [ ] **Step 6: Write migration 0014 (field type and permission)**

`apps/payment/migrations/0014_paymentmethod_encrypted_secrets.py`:

```python
from django.db import migrations

import apps.payment.crypto


class Migration(migrations.Migration):
    dependencies = [('payment', '0013_encrypt_paymentmethod_secrets')]

    operations = [
        migrations.AlterModelOptions(
            name='paymentmethod',
            options={'permissions': [('view_payments_dashboard', 'Can view the payments dashboard')]},
        ),
        migrations.AlterField('paymentmethod', 'secret_key',
                              apps.payment.crypto.EncryptedTextField(help_text='Secret key')),
        migrations.AlterField('paymentmethod', 'signing_secret_key',
                              apps.payment.crypto.EncryptedTextField(blank=True, null=True,
                                                                     help_text='Signing secret key')),
    ]
```

Check nothing else is pending: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations payment --check --dry-run`
Expected: `No changes detected in app 'payment'`. If Django wants a different `help_text` form (lazy string), copy its output into 0014 instead of creating a 0015.

- [ ] **Step 7: Write the migration test**

`apps/payment/tests/test_migrations.py`:

```python
import importlib

from django.db import connection
from django.db.migrations.loader import MigrationLoader

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment import crypto
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

MIGRATION = importlib.import_module('apps.payment.migrations.0013_encrypt_paymentmethod_secrets')


class EncryptMigrationTests(TenantTestCase):
    """Runs 0013's functions against the historical model, whose secret fields are plain TextFields."""

    def setUp(self):
        state = MigrationLoader(connection).project_state(('payment', '0013_encrypt_paymentmethod_secrets'))
        self.Historical = state.apps.get_model('payment', 'PaymentMethod')
        self.state_apps = state.apps
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='cod', defaults={'name': 'COD', 'is_active': True})
        self.method = PaymentMethod.objects.create(title='ACME-TEST COD', payment_gateway=gateway,
                                                  publishable_key='ACME-TEST-pub', secret_key='placeholder')
        # Put plain values back, as they are before the migration.
        self.Historical.objects.filter(pk=self.method.pk).update(secret_key='sk_test_FAKE_plain',
                                                                 signing_secret_key=None)

    def stored(self):
        return self.Historical.objects.get(pk=self.method.pk)

    def test_forward_encrypts_and_is_repeatable(self):
        MIGRATION.encrypt_secrets(self.state_apps, None)
        first = self.stored().secret_key
        self.assertTrue(first.startswith(crypto.PREFIX))
        self.assertIsNone(self.stored().signing_secret_key)
        self.assertEqual(PaymentMethod.objects.get(pk=self.method.pk).secret_key, 'sk_test_FAKE_plain')
        MIGRATION.encrypt_secrets(self.state_apps, None)
        self.assertEqual(self.stored().secret_key, first)

    def test_reverse_decrypts(self):
        MIGRATION.encrypt_secrets(self.state_apps, None)
        MIGRATION.decrypt_secrets(self.state_apps, None)
        self.assertEqual(self.stored().secret_key, 'sk_test_FAKE_plain')
```

- [ ] **Step 8: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment --noinput`
Expected: all PASS.

- [ ] **Step 9: Migrate local docker and run the checkout tests**

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py migrate_schemas --noinput
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.checkout --noinput
```

Expected: migrations apply in every local schema; checkout tests PASS (gateway clients read decrypted values unchanged). This is local docker only.

- [ ] **Step 10: Commit**

```bash
git add apps/payment/models.py apps/payment/migrations/0012_paymentmethod_secret_text.py apps/payment/migrations/0013_encrypt_paymentmethod_secrets.py apps/payment/migrations/0014_paymentmethod_encrypted_secrets.py apps/payment/tests/test_models.py apps/payment/tests/test_migrations.py
git commit -m "feat(payment): store gateway secrets encrypted; add payments dashboard permission"
```

---

### Task 3: Key rotation command and read-only admin

**Files:**
- Create: `apps/payment/management/__init__.py`, `apps/payment/management/commands/__init__.py`
- Create: `apps/payment/management/commands/rotate_payment_secrets.py`
- Modify: `apps/payment/admin.py`
- Test: `apps/payment/tests/test_rotate_command.py`
- Test: `apps/payment/tests/test_admin.py`

**Interfaces:**
- Consumes: `crypto.decrypt`, `crypto.is_encrypted`, `crypto.get_fernet`, `PaymentMethod`.
- Produces: `rotate_current_schema(dry_run: bool) -> dict` with keys `rows`, `plain`, `rewritten`; command `rotate_payment_secrets [--dry-run]`; `PaymentMethodAdmin`.

- [ ] **Step 1: Write the failing tests**

`apps/payment/tests/test_rotate_command.py`:

```python
from io import StringIO

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db.models import TextField
from django.db.models.functions import Cast
from django.test import override_settings

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment.management.commands.rotate_payment_secrets import rotate_current_schema
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

OLD = Fernet.generate_key().decode('ascii')
NEW = Fernet.generate_key().decode('ascii')


def raw(pk):
    return PaymentMethod.objects.filter(pk=pk).annotate(raw=Cast('secret_key', TextField())).values_list(
        'raw', flat=True)[0]


@override_settings(PAYMENT_SECRET_KEYS=[OLD])
class RotateTests(TenantTestCase):
    def setUp(self):
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='cod', defaults={'name': 'COD', 'is_active': True})
        self.method = PaymentMethod.objects.create(title='ACME-TEST COD', payment_gateway=gateway,
                                                  publishable_key='ACME-TEST-pub', secret_key='sk_test_FAKE_rot')

    def test_dry_run_counts_and_changes_nothing(self):
        before = raw(self.method.pk)
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]):
            result = rotate_current_schema(dry_run=True)
        self.assertEqual(result, {'rows': 1, 'plain': 0, 'rewritten': 0})
        self.assertEqual(raw(self.method.pk), before)

    def test_rotation_moves_to_the_first_key(self):
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]):
            result = rotate_current_schema(dry_run=False)
        self.assertEqual(result['rewritten'], 1)
        with override_settings(PAYMENT_SECRET_KEYS=[NEW]):
            self.assertEqual(PaymentMethod.objects.get(pk=self.method.pk).secret_key, 'sk_test_FAKE_rot')

    def test_command_output_has_counts_only(self):
        out = StringIO()
        with override_settings(PAYMENT_SECRET_KEYS=[NEW, OLD]):
            call_command('rotate_payment_secrets', '--dry-run', stdout=out)
        self.assertIn('rows=1', out.getvalue())
        self.assertNotIn('sk_test_FAKE_rot', out.getvalue())
```

`apps/payment/tests/test_admin.py`:

```python
from django.contrib import admin

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.payment.models import PaymentMethod


class PaymentMethodAdminTests(TenantTestCase):
    def test_admin_is_read_only_and_hides_secrets(self):
        model_admin = admin.site._registry[PaymentMethod]
        self.assertIn('secret_key', model_admin.exclude)
        self.assertIn('signing_secret_key', model_admin.exclude)
        self.assertFalse(model_admin.has_add_permission(None))
        self.assertFalse(model_admin.has_change_permission(None))
        self.assertFalse(model_admin.has_delete_permission(None))
```

- [ ] **Step 2: Run them to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment.tests.test_rotate_command apps.payment.tests.test_admin --noinput`
Expected: ImportError for the command; admin test fails (`exclude` is None).

- [ ] **Step 3: Implement the command**

Create the two empty `__init__.py` files, then `apps/payment/management/commands/rotate_payment_secrets.py`:

```python
"""Re-encrypt payment gateway secrets under the first PAYMENT_SECRET_KEYS key, in every store schema.

--dry-run only counts: rows, values not encrypted yet (plain), and nothing is written. Output never contains values.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import TextField
from django.db.models.functions import Cast
from django_tenants.utils import get_public_schema_name, get_tenant_model, schema_context

from apps.payment import crypto
from apps.payment.models import PaymentMethod

FIELDS = ('secret_key', 'signing_secret_key')


def rotate_current_schema(dry_run):
    crypto.get_fernet()
    rows = (PaymentMethod.objects.order_by('pk')
            .annotate(raw_secret=Cast('secret_key', TextField()), raw_signing=Cast('signing_secret_key', TextField()))
            .values_list('pk', 'raw_secret', 'raw_signing'))
    result = {'rows': 0, 'plain': 0, 'rewritten': 0}
    with transaction.atomic():
        for pk, *values in rows:
            result['rows'] += 1
            changes = {}
            for field, value in zip(FIELDS, values):
                if not value:
                    continue
                if not crypto.is_encrypted(value):
                    result['plain'] += 1
                    changes[field] = value
                else:
                    changes[field] = crypto.decrypt(value)
            if changes and not dry_run:
                # update() runs get_prep_value, so each value is encrypted again under the first key.
                PaymentMethod.objects.filter(pk=pk).update(**changes)
                result['rewritten'] += 1
    return result


class Command(BaseCommand):
    help = 'Re-encrypt payment gateway secrets under the first PAYMENT_SECRET_KEYS key, in every store schema.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Count only; write nothing.')

    def handle(self, *args, dry_run=False, **options):
        tenants = get_tenant_model().objects.exclude(schema_name=get_public_schema_name()).order_by('schema_name')
        for tenant in tenants:
            with schema_context(tenant.schema_name):
                result = rotate_current_schema(dry_run)
            self.stdout.write('schema={} rows={rows} plain={plain} rewritten={rewritten}{}'.format(
                tenant.schema_name, ' (dry run)' if dry_run else '', **result))
```

- [ ] **Step 4: Make the admin read-only**

Replace `apps/payment/admin.py`:

```python
from oscar.apps.payment.admin import *  # noqa

from apps.payment.models import PaymentMethod


@admin.register(PaymentMethod)
class PaymentMethodAdmin(admin.ModelAdmin):
    """Read-only. Payment methods are configured in the store dashboard; secrets are never shown here."""
    list_display = ('title', 'payment_gateway', 'price_currency', 'is_active')
    exclude = ('secret_key', 'signing_secret_key')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.payment --noinput`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add apps/payment/management apps/payment/admin.py apps/payment/tests/test_rotate_command.py apps/payment/tests/test_admin.py
git commit -m "feat(payment): rotate_payment_secrets command; admin shows payment methods read-only without secrets"
```

---

### Task 4: Payment method form

**Files:**
- Replace: `apps/dashboard/dashboard_payment/forms.py`
- Create: `apps/dashboard/dashboard_payment/tests/__init__.py`
- Create: `apps/dashboard/dashboard_payment/tests/utils.py`
- Test: `apps/dashboard/dashboard_payment/tests/test_forms.py`

**Interfaces:**
- Consumes: `apps.checkout.gateways.enabled_gateway_slugs(tenant) -> set[str]`.
- Produces: `allowed_gateways(tenant) -> QuerySet[AvailablePaymentGateway]`; `PaymentMethodForm(data=None, instance=None, *, tenant)` with `.is_new: bool` and `.changed_field_names() -> list[str]`; `SECRET_FIELDS`; test helpers `make_gateway(slug)`, `make_method(slug='cod', **fields)`, `make_payment(number, amount, currency='GBP', refunded=0, method='ACME-TEST COD', placed=None)`, `grant(user, *perms)`, `VIEW_PERM`, `CHANGE_PERM`.

- [ ] **Step 1: Write the test helpers**

`apps/dashboard/dashboard_payment/tests/__init__.py` empty. `apps/dashboard/dashboard_payment/tests/utils.py`:

```python
"""Factories for payment dashboard tests. All data is obviously fake (ACME-TEST, sk_test_FAKE)."""
from decimal import Decimal as D

from django.contrib.auth.models import Permission
from django.utils import timezone
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, make_user  # noqa: F401
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

Order = get_model('order', 'Order')
Source = get_model('payment', 'Source')
SourceType = get_model('payment', 'SourceType')

VIEW_PERM = 'payment.view_payments_dashboard'
CHANGE_PERM = 'payment.change_paymentmethod'


def make_gateway(slug, is_active=True):
    gateway, _ = AvailablePaymentGateway.objects.get_or_create(
        slug=slug, defaults={'name': 'ACME-TEST {}'.format(slug), 'is_active': is_active})
    return gateway


def make_method(slug='cod', **fields):
    fields.setdefault('title', 'ACME-TEST {}'.format(slug))
    fields.setdefault('publishable_key', 'pk_test_FAKE_0000')
    fields.setdefault('secret_key', 'sk_test_FAKE_0000abcd')
    return PaymentMethod.objects.create(payment_gateway=make_gateway(slug), **fields)


def make_payment(number, amount, currency='GBP', refunded=0, method='ACME-TEST COD', placed=None):
    order = Order.objects.create(number=number, currency=currency, total_incl_tax=D(amount),
                                 total_excl_tax=D(amount), date_placed=placed or timezone.now())
    source_type, _ = SourceType.objects.get_or_create(name=method)
    return Source.objects.create(order=order, source_type=source_type, currency=currency,
                                 amount_allocated=D(amount), amount_debited=D(amount), amount_refunded=D(refunded))


def grant(user, *perms):
    for perm in perms:
        app_label, codename = perm.split('.')
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return user
```

- [ ] **Step 2: Write the failing form tests**

`apps/dashboard/dashboard_payment/tests/test_forms.py`:

```python
from apps.dashboard.dashboard_payment.forms import PaymentMethodForm, allowed_gateways
from apps.dashboard.dashboard_payment.tests.utils import make_gateway, make_method
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe

VALID = {'title': 'ACME-TEST Card', 'publishable_key': 'pk_test_FAKE_1111', 'secret_key': 'sk_test_FAKE_1111wxyz',
         'signing_secret_key': '', 'price_currency': 'GBP', 'currency_factory': '100', 'charges': '0'}


class PaymentMethodFormTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.stripe', enabled=True)
        set_value(tier, 'payments.gateway.paypal', enabled=False)
        subscribe(self.tenant, tier)
        self.stripe = make_gateway('stripe')
        self.paypal = make_gateway('paypal')

    def form(self, data, instance=None):
        return PaymentMethodForm(data=data, instance=instance, tenant=self.tenant)

    def test_only_tier_allowed_active_gateways_are_offered(self):
        make_gateway('easypaisa', is_active=False)
        self.assertEqual(list(allowed_gateways(self.tenant)), [self.stripe])
        self.assertEqual(list(self.form(None).fields['payment_gateway'].queryset), [self.stripe])

    def test_create_with_allowed_gateway(self):
        form = self.form(dict(VALID, payment_gateway=self.stripe.pk))
        self.assertTrue(form.is_valid(), form.errors)
        method = form.save()
        self.assertEqual(method.secret_key, 'sk_test_FAKE_1111wxyz')
        self.assertFalse(method.is_active)

    def test_crafted_disallowed_gateway_is_rejected(self):
        form = self.form(dict(VALID, payment_gateway=self.paypal.pk))
        self.assertFalse(form.is_valid())
        self.assertIn('payment_gateway', form.errors)

    def test_secret_required_on_create(self):
        form = self.form(dict(VALID, payment_gateway=self.stripe.pk, secret_key=''))
        self.assertFalse(form.is_valid())
        self.assertIn('secret_key', form.errors)

    def test_validation_rules(self):
        for field, value in (('charges', '-1'), ('currency_factory', '0'), ('price_currency', 'GB'),
                             ('price_currency', 'gbp1')):
            with self.subTest(field=field, value=value):
                form = self.form(dict(VALID, payment_gateway=self.stripe.pk, **{field: value}))
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_currency_is_upper_cased(self):
        form = self.form(dict(VALID, payment_gateway=self.stripe.pk, price_currency='usd'))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['price_currency'], 'USD')

    def test_blank_secret_on_edit_keeps_value(self):
        method = make_method('stripe', signing_secret_key='whsec_test_FAKE_9999')
        # Same values as the instance except the title, so only the title counts as changed.
        form = self.form(dict(VALID, secret_key='', title='ACME-TEST Renamed', publishable_key=method.publishable_key,
                              price_currency=method.price_currency, currency_factory=str(method.currency_factory),
                              charges=str(method.charges)), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        method.refresh_from_db()
        self.assertEqual(method.secret_key, 'sk_test_FAKE_0000abcd')
        self.assertEqual(method.signing_secret_key, 'whsec_test_FAKE_9999')
        self.assertEqual(form.changed_field_names(), ['title'])

    def test_new_secret_on_edit_is_saved_and_reported_by_name(self):
        method = make_method('stripe')
        form = self.form(dict(VALID, title=method.title, secret_key='sk_test_FAKE_2222'), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        method.refresh_from_db()
        self.assertEqual(method.secret_key, 'sk_test_FAKE_2222')
        self.assertIn('secret_key', form.changed_field_names())

    def test_gateway_cannot_be_changed(self):
        method = make_method('stripe')
        form = self.form(dict(VALID, payment_gateway=self.paypal.pk), instance=method)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().payment_gateway, self.stripe)

    def test_secrets_never_rendered(self):
        method = make_method('stripe', signing_secret_key='whsec_test_FAKE_9999')
        html = str(self.form(None, instance=method))
        self.assertNotIn('sk_test_FAKE_0000abcd', html)
        self.assertNotIn('whsec_test_FAKE_9999', html)
        self.assertIn('abcd', html)  # last four characters as a hint
```

- [ ] **Step 3: Run them to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_forms --noinput`
Expected: ImportError for `allowed_gateways`.

- [ ] **Step 4: Replace `apps/dashboard/dashboard_payment/forms.py`**

```python
import re

from django import forms
from django.utils.translation import gettext_lazy as _
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs

PaymentMethod = get_model('payment', 'PaymentMethod')
SourceType = get_model('payment', 'SourceType')
AvailablePaymentGateway = get_model('payment_gateways', 'AvailablePaymentGateway')

SECRET_FIELDS = ('secret_key', 'signing_secret_key')
CURRENCY_CODE = re.compile(r'^[A-Z]{3}$')
# A hint of the last four characters is shown only for values long enough that it gives little away.
HINT_MIN_LENGTH = 12

PERIODS = (7, 30, 90)
DEFAULT_PERIOD = 30


def parse_period(value):
    """Days for the overview period; anything not offered falls back to the default."""
    return int(value) if value in {str(days) for days in PERIODS} else DEFAULT_PERIOD


def allowed_gateways(tenant):
    """Active gateways the store's tier allows. Same rule as checkout."""
    return AvailablePaymentGateway.objects.filter(
        is_active=True, slug__in=enabled_gateway_slugs(tenant)).order_by('name')


def _secret_input():
    return forms.CharField(required=False, strip=True,
                           widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'}))


class PaymentMethodForm(forms.ModelForm):
    secret_key = _secret_input()
    signing_secret_key = _secret_input()

    class Meta:
        model = PaymentMethod
        fields = ('title', 'payment_gateway', 'publishable_key', 'secret_key', 'signing_secret_key',
                  'price_currency', 'currency_factory', 'charges')

    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_new = self.instance.pk is None
        self.fields['secret_key'].label = _('Secret key')
        self.fields['signing_secret_key'].label = _('Signing secret key')
        gateway = self.fields['payment_gateway']
        if self.is_new:
            gateway.queryset = allowed_gateways(tenant)
            self.fields['secret_key'].required = True
        else:
            gateway.queryset = AvailablePaymentGateway.objects.filter(pk=self.instance.payment_gateway_id)
            gateway.disabled = True
            gateway.help_text = _('The gateway cannot be changed. Add a new payment method instead.')
            for name in SECRET_FIELDS:
                self.fields[name].help_text = self._secret_hint(getattr(self.instance, name))

    @staticmethod
    def _secret_hint(value):
        if not value:
            return _('Not set.')
        if len(value) >= HINT_MIN_LENGTH:
            return _('Set (ends in ••••%(last)s). Leave blank to keep it.') % {'last': value[-4:]}
        return _('Set. Leave blank to keep it.')

    def _clean_secret(self, name):
        value = self.cleaned_data.get(name, '')
        if value:
            return value
        if not self.is_new:
            return getattr(self.instance, name)
        return value if name == 'secret_key' else None

    def clean_secret_key(self):
        return self._clean_secret('secret_key')

    def clean_signing_secret_key(self):
        return self._clean_secret('signing_secret_key')

    def clean_price_currency(self):
        value = (self.cleaned_data.get('price_currency') or '').strip().upper()
        if not CURRENCY_CODE.match(value):
            raise forms.ValidationError(_('Enter a three-letter currency code, for example GBP.'))
        return value

    def clean_currency_factory(self):
        value = self.cleaned_data.get('currency_factory')
        if value is None or value < 1:
            raise forms.ValidationError(_('The currency factor must be 1 or more.'))
        return value

    def clean_charges(self):
        value = self.cleaned_data.get('charges')
        if value is None or value < 0:
            raise forms.ValidationError(_('Charges cannot be negative.'))
        return value

    def changed_field_names(self):
        """Names only, for the audit log. A secret counts as changed when a new value was typed."""
        names = [name for name in self.changed_data if name not in SECRET_FIELDS]
        names += [name for name in SECRET_FIELDS if self.data.get(self.add_prefix(name))]
        return sorted(set(names))
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_forms --noinput`
Expected: all PASS. (The old `views.py` still imports the removed form classes, but tests import `forms` directly. Task 6 replaces `views.py`.)

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/dashboard_payment/forms.py apps/dashboard/dashboard_payment/tests/__init__.py apps/dashboard/dashboard_payment/tests/utils.py apps/dashboard/dashboard_payment/tests/test_forms.py
git commit -m "feat(dashboard_payment): payment method form with tier-limited gateways and write-only secrets"
```

---

### Task 5: Payment method services and audit

**Files:**
- Create: `apps/dashboard/dashboard_payment/services.py`
- Test: `apps/dashboard/dashboard_payment/tests/test_services.py`

**Interfaces:**
- Consumes: `PaymentMethodForm` (`.is_new`, `.changed_field_names()`, `.save()`), `enabled_gateway_slugs`.
- Produces: `VIEW_PERM`, `CHANGE_PERM`; `user_can(user, perm) -> bool`; `gateway_allowed(method) -> bool`; `save_payment_method(user, form) -> PaymentMethod`; `set_active(user, method_id: int, active: bool) -> PaymentMethod`; `GatewayNotAllowed(Exception)`. Raises `PermissionDenied` and `PaymentMethod.DoesNotExist`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/dashboard_payment/tests/test_services.py`:

```python
from django.core.exceptions import PermissionDenied

from apps.dashboard.dashboard_payment import services
from apps.dashboard.dashboard_payment.forms import PaymentMethodForm
from apps.dashboard.dashboard_payment.tests.utils import CHANGE_PERM, VIEW_PERM, grant, make_gateway, make_method, make_user
from apps.payment.models import PaymentMethod
from apps.subscriptions.tests.utils import SubscriptionTestCase, make_tier, set_value, subscribe

FORM = {'title': 'ACME-TEST Card', 'publishable_key': 'pk_test_FAKE_1111', 'secret_key': 'sk_test_FAKE_1111wxyz',
        'signing_secret_key': '', 'price_currency': 'GBP', 'currency_factory': '100', 'charges': '0'}


class ServiceTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        tier = make_tier()
        set_value(tier, 'payments.gateway.stripe', enabled=True)
        set_value(tier, 'payments.gateway.paypal', enabled=False)
        subscribe(self.tenant, tier)
        self.stripe = make_gateway('stripe')
        self.editor = grant(make_user('acme-test-editor', staff=True), CHANGE_PERM)
        self.viewer = grant(make_user('acme-test-viewer', staff=True), VIEW_PERM)

    def form(self, **data):
        return PaymentMethodForm(data=dict(FORM, payment_gateway=self.stripe.pk, **data), tenant=self.tenant)

    def test_user_can(self):
        self.assertTrue(services.user_can(self.editor, CHANGE_PERM))
        self.assertFalse(services.user_can(self.viewer, CHANGE_PERM))
        self.assertTrue(services.user_can(self.viewer, VIEW_PERM))
        not_staff = grant(make_user('acme-test-customer'), VIEW_PERM)
        self.assertFalse(services.user_can(not_staff, VIEW_PERM))
        self.assertFalse(services.user_can(None, VIEW_PERM))

    def test_create_logs_names_never_values(self):
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            method = services.save_payment_method(self.editor, form)
        line = logs.output[0]
        self.assertIn('action=created', line)
        self.assertIn('method_id={}'.format(method.pk), line)
        self.assertIn('gateway=stripe', line)
        self.assertIn('secret_key', line)
        self.assertNotIn('sk_test_FAKE_1111wxyz', '\n'.join(logs.output))

    def test_save_without_permission_is_refused_and_logged(self):
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        with self.assertLogs('primzel.audit', 'WARNING') as logs, self.assertRaises(PermissionDenied):
            services.save_payment_method(self.viewer, form)
        self.assertIn('outcome=denied', logs.output[0])
        self.assertFalse(PaymentMethod.objects.exists())

    def test_activate_allowed_gateway(self):
        method = make_method('stripe')
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.set_active(self.editor, method.pk, True)
        method.refresh_from_db()
        self.assertTrue(method.is_active)
        self.assertIn('action=activated', logs.output[0])

    def test_activate_disallowed_gateway_is_refused(self):
        method = make_method('paypal')
        with self.assertLogs('primzel.audit', 'WARNING'), self.assertRaises(services.GatewayNotAllowed):
            services.set_active(self.editor, method.pk, True)
        method.refresh_from_db()
        self.assertFalse(method.is_active)

    def test_deactivate_is_always_allowed(self):
        method = make_method('paypal', is_active=True)
        services.set_active(self.editor, method.pk, False)
        method.refresh_from_db()
        self.assertFalse(method.is_active)

    def test_set_active_needs_permission(self):
        method = make_method('stripe')
        with self.assertRaises(PermissionDenied):
            services.set_active(self.viewer, method.pk, True)

    def test_unknown_id(self):
        with self.assertRaises(PaymentMethod.DoesNotExist):
            services.set_active(self.editor, 999999, True)

    def test_gateway_allowed(self):
        self.assertTrue(services.gateway_allowed(make_method('stripe')))
        self.assertFalse(services.gateway_allowed(make_method('paypal')))
```

- [ ] **Step 2: Run them to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_services --noinput`
Expected: ImportError for `services`.

- [ ] **Step 3: Implement `apps/dashboard/dashboard_payment/services.py`**

```python
"""Writes for payment methods. Views stay thin; every rule and the audit trail live here.

Every write checks the user's permission again (in addition to the URL and view checks) and logs IDs, the gateway
slug and changed field names to primzel.audit. Secret values are never logged.
"""
import logging

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs

PaymentMethod = get_model('payment', 'PaymentMethod')

audit_logger = logging.getLogger('primzel.audit')

VIEW_PERM = 'payment.view_payments_dashboard'
CHANGE_PERM = 'payment.change_paymentmethod'


class GatewayNotAllowed(Exception):
    """The store's tier does not allow this method's gateway, or the gateway is switched off."""


def user_can(user, perm):
    """Allow active staff with the permission; deny everything else."""
    return bool(user is not None and user.is_authenticated and user.is_active and user.is_staff
                and user.has_perm(perm))


def _denied(action, user, reason, method_id=None):
    audit_logger.warning('payment_method_audit action=%s outcome=denied reason=%s method_id=%s user_id=%s schema=%s',
                         action, reason, method_id if method_id is not None else '-', getattr(user, 'pk', None),
                         connection.schema_name)


def _require(user, action, method_id=None):
    if not user_can(user, CHANGE_PERM):
        _denied(action, user, 'permission', method_id)
        raise PermissionDenied


def _audit(action, user, method, fields):
    audit_logger.info('payment_method_audit action=%s outcome=ok method_id=%s gateway=%s fields=%s user_id=%s '
                      'schema=%s', action, method.pk, method.payment_gateway.slug, ','.join(fields) or '-', user.pk,
                      connection.schema_name)


def gateway_allowed(method):
    gateway = method.payment_gateway
    return gateway.is_active and gateway.slug in enabled_gateway_slugs(connection.tenant)


@transaction.atomic
def save_payment_method(user, form):
    """Create or update from a valid PaymentMethodForm. New methods start inactive."""
    action = 'created' if form.is_new else 'updated'
    _require(user, action, None if form.is_new else form.instance.pk)
    fields = form.changed_field_names()
    method = form.save()
    _audit(action, user, method, fields)
    return method


@transaction.atomic
def set_active(user, method_id, active):
    action = 'activated' if active else 'deactivated'
    _require(user, action, method_id)
    # Lock only this store's row, not the shared gateway row it joins.
    method = (PaymentMethod.objects.select_for_update(of=('self',)).select_related('payment_gateway')
              .get(pk=method_id))
    if active and not gateway_allowed(method):
        _denied(action, user, 'gateway_not_allowed', method.pk)
        raise GatewayNotAllowed
    if method.is_active != active:
        method.is_active = active
        method.save(update_fields=['is_active'])
        _audit(action, user, method, ['is_active'])
    return method
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_services --noinput`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/dashboard_payment/services.py apps/dashboard/dashboard_payment/tests/test_services.py
git commit -m "feat(dashboard_payment): payment method services with permission re-checks and audit lines"
```

---

### Task 6: Payment method pages, URL rebuild and removal of the old CRUD

**Files:**
- Replace: `apps/dashboard/dashboard_payment/apps.py`
- Replace: `apps/dashboard/dashboard_payment/views.py`
- Delete: every file under `templates/oscar/dashboard/payment/` (10 files listed in the file map's "replaced templates")
- Create: `templates/oscar/dashboard/payment/payment_methods/payment_method_list.html`
- Create: `templates/oscar/dashboard/payment/payment_methods/payment_method_form.html`
- Modify: `e_store_primzel/settings/base.py` (Payment menu)
- Test: `apps/dashboard/dashboard_payment/tests/test_payment_method_views.py`

**Interfaces:**
- Consumes: `PaymentMethodForm`, `services.save_payment_method`, `services.set_active`, `services.user_can`, `services.GatewayNotAllowed`, `services.CHANGE_PERM`, `services.VIEW_PERM`, `enabled_gateway_slugs`.
- Produces: URL names `dashboard:dashboard_payment:payment-method-list`, `payment-method-create`, `payment-method-update` (`pk`), `payment-method-toggle` (`pk`); `PaymentsPermissionMixin` (class attribute `permission_required: str`).

- [ ] **Step 1: Write the failing view tests**

`apps/dashboard/dashboard_payment/tests/test_payment_method_views.py`:

```python
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_gateway,
                                                          make_method, make_user)
from apps.payment.models import PaymentMethod

NS = 'dashboard:dashboard_payment:'
FORM = {'title': 'ACME-TEST Card', 'publishable_key': 'pk_test_FAKE_1111', 'secret_key': 'sk_test_FAKE_1111wxyz',
        'signing_secret_key': '', 'price_currency': 'GBP', 'currency_factory': '100', 'charges': '0'}


class PaymentMethodViewTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.method = make_method('cod', signing_secret_key='whsec_test_FAKE_9999')
        self.editor = grant(make_user('acme-test-editor', staff=True), CHANGE_PERM)

    def urls(self):
        pk = self.method.pk
        return ([reverse(NS + 'payment-method-list'), reverse(NS + 'payment-method-create'),
                 reverse(NS + 'payment-method-update', args=(pk,))],
                [reverse(NS + 'payment-method-toggle', args=(pk,))])

    def test_denied_without_change_permission(self):
        gets, posts = self.urls()
        users = (make_user('acme-test-staff', staff=True),
                 grant(make_user('acme-test-viewer', staff=True), VIEW_PERM),
                 grant(make_user('acme-test-customer'), CHANGE_PERM))
        for user in users:
            self.client.force_login(user)
            for url in gets:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            for url in posts:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.post(url, {'active': '1'}).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        for url in self.urls()[0]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_list_never_shows_secrets(self):
        self.client.force_login(self.editor)
        response = self.client.get(reverse(NS + 'payment-method-list'))
        self.assertContains(response, 'ACME-TEST cod')
        self.assertNotContains(response, 'sk_test_FAKE_0000abcd')
        self.assertNotContains(response, 'whsec_test_FAKE_9999')

    def test_edit_page_never_shows_secrets(self):
        self.client.force_login(self.editor)
        response = self.client.get(reverse(NS + 'payment-method-update', args=(self.method.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'sk_test_FAKE_0000abcd')
        self.assertNotContains(response, 'whsec_test_FAKE_9999')

    def test_create(self):
        self.client.force_login(self.editor)
        gateway = make_gateway('stripe')
        response = self.client.post(reverse(NS + 'payment-method-create'), dict(FORM, payment_gateway=gateway.pk))
        self.assertRedirects(response, reverse(NS + 'payment-method-list'), fetch_redirect_response=False)
        method = PaymentMethod.objects.get(title='ACME-TEST Card')
        self.assertEqual(method.secret_key, 'sk_test_FAKE_1111wxyz')
        self.assertFalse(method.is_active)

    def test_invalid_form_does_not_echo_secret(self):
        self.client.force_login(self.editor)
        gateway = make_gateway('stripe')
        response = self.client.post(reverse(NS + 'payment-method-create'),
                                    dict(FORM, payment_gateway=gateway.pk, charges='-1'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'sk_test_FAKE_1111wxyz')

    def test_toggle(self):
        self.client.force_login(self.editor)
        url = reverse(NS + 'payment-method-toggle', args=(self.method.pk,))
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url, {'active': '1'})
        self.method.refresh_from_db()
        self.assertTrue(self.method.is_active)
        self.client.post(url, {'active': '0'})
        self.method.refresh_from_db()
        self.assertFalse(self.method.is_active)

    def test_toggle_unknown_id_is_404(self):
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(reverse(NS + 'payment-method-toggle', args=(999999,)),
                                          {'active': '1'}).status_code, 404)

    def test_toggle_needs_csrf(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.editor)
        url = reverse(NS + 'payment-method-toggle', args=(self.method.pk,))
        self.assertEqual(client.post(url, {'active': '1'}).status_code, 403)

    def test_old_crud_urls_are_gone(self):
        self.client.force_login(make_user('acme-test-super', staff=True))
        for path in ('bankcards/', 'sources/', 'source-types/', 'transactions/', 'payment-gateways/'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get('/dashboard/payment/' + path).status_code, 404)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_payment_method_views --noinput`
Expected: ERROR at import (old `views.py` imports removed form classes) or `NoReverseMatch: 'payment-method-list'`.

- [ ] **Step 3: Replace `apps/dashboard/dashboard_payment/apps.py`**

```python
from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig

VIEW = ['is_staff', 'payment.view_payments_dashboard']
CHANGE = ['is_staff', 'payment.change_paymentmethod']


class PaymentDashboardConfig(OscarDashboardConfig):
    label = 'dashboard_payment'
    name = 'apps.dashboard.dashboard_payment'
    verbose_name = _('Payment dashboard')
    namespace = 'dashboard_payment'

    # Any URL not in the map needs the view permission. The views and services check again.
    default_permissions = VIEW
    permissions_map = {
        'payment-method-list': CHANGE,
        'payment-method-create': CHANGE,
        'payment-method-update': CHANGE,
        'payment-method-toggle': CHANGE,
    }

    def get_urls(self):
        from apps.dashboard.dashboard_payment import views
        urls = [
            path('payment-methods/', views.PaymentMethodListView.as_view(), name='payment-method-list'),
            path('payment-methods/create/', views.PaymentMethodCreateView.as_view(), name='payment-method-create'),
            path('payment-methods/<int:pk>/edit/', views.PaymentMethodUpdateView.as_view(),
                 name='payment-method-update'),
            path('payment-methods/<int:pk>/toggle-active/', views.PaymentMethodToggleView.as_view(),
                 name='payment-method-toggle'),
        ]
        return self.post_process_urls(urls)
```

- [ ] **Step 4: Replace `apps/dashboard/dashboard_payment/views.py`**

```python
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _
from django.views import View, generic
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs
from apps.dashboard.dashboard_payment import services
from apps.dashboard.dashboard_payment.forms import PaymentMethodForm

PaymentMethod = get_model('payment', 'PaymentMethod')


class PaymentsPermissionMixin(PermissionRequiredMixin):
    """Active staff with the given permission; everyone else is denied (anonymous users go to login)."""
    permission_required = services.VIEW_PERM

    def has_permission(self):
        return services.user_can(self.request.user, self.permission_required)


class PaymentMethodListView(PaymentsPermissionMixin, generic.ListView):
    permission_required = services.CHANGE_PERM
    template_name = 'oscar/dashboard/payment/payment_methods/payment_method_list.html'
    context_object_name = 'payment_methods'

    def get_queryset(self):
        # Secrets are deferred: the list never needs (or decrypts) them.
        return (PaymentMethod.objects.defer('secret_key', 'signing_secret_key')
                .select_related('payment_gateway').order_by('title', 'pk'))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['allowed_slugs'] = enabled_gateway_slugs(connection.tenant)
        return ctx


class _PaymentMethodFormMixin(PaymentsPermissionMixin):
    permission_required = services.CHANGE_PERM
    template_name = 'oscar/dashboard/payment/payment_methods/payment_method_form.html'
    form_class = PaymentMethodForm
    success_url = reverse_lazy('dashboard:dashboard_payment:payment-method-list')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['tenant'] = connection.tenant
        return kwargs

    def form_valid(self, form):
        self.object = services.save_payment_method(self.request.user, form)
        messages.success(self.request, _("Payment method '%s' was saved.") % self.object.title)
        return redirect(self.get_success_url())


class PaymentMethodCreateView(_PaymentMethodFormMixin, generic.CreateView):
    extra_context = {'title': _('Add a payment method')}


class PaymentMethodUpdateView(_PaymentMethodFormMixin, generic.UpdateView):
    extra_context = {'title': _('Edit payment method')}

    def get_queryset(self):
        return PaymentMethod.objects.select_related('payment_gateway')


class PaymentMethodToggleView(PaymentsPermissionMixin, View):
    permission_required = services.CHANGE_PERM
    http_method_names = ['post']

    def post(self, request, pk):
        active = request.POST.get('active') == '1'
        try:
            method = services.set_active(request.user, pk, active)
        except PaymentMethod.DoesNotExist:
            raise Http404
        except services.GatewayNotAllowed:
            messages.error(request, _("This payment method's gateway is not included in your plan."))
        else:
            if active:
                messages.success(request, _("Payment method '%s' is now active.") % method.title)
            else:
                messages.success(request, _("Payment method '%s' is now inactive.") % method.title)
        return redirect(reverse('dashboard:dashboard_payment:payment-method-list'))
```

- [ ] **Step 5: Delete the old templates and write the new ones**

```bash
git rm -r templates/oscar/dashboard/payment
```

`templates/oscar/dashboard/payment/payment_methods/payment_method_list.html`:

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n %}

{% block title %}{% trans "Payment methods" %} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Payment methods" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block header %}
    <div class="page-header d-flex justify-content-between align-items-center">
        <h1>{% trans "Payment methods" %}</h1>
        <a href="{% url 'dashboard:dashboard_payment:payment-method-create' %}" class="btn btn-primary">
            <i class="fas fa-plus"></i> {% trans "Add payment method" %}
        </a>
    </div>
{% endblock %}

{% block dashboard_content %}
    {% if payment_methods %}
        <table class="table table-striped table-bordered">
            <thead>
                <tr>
                    <th>{% trans "Title" %}</th>
                    <th>{% trans "Gateway" %}</th>
                    <th>{% trans "Currency" %}</th>
                    <th>{% trans "Active" %}</th>
                    <th>{% trans "In your plan" %}</th>
                    <th></th>
                </tr>
            </thead>
            <tbody>
            {% for method in payment_methods %}
                <tr>
                    <td>{{ method.title }}</td>
                    <td>{{ method.payment_gateway.name }}</td>
                    <td>{{ method.price_currency }}</td>
                    <td>{% if method.is_active %}{% trans "Yes" %}{% else %}{% trans "No" %}{% endif %}</td>
                    <td>
                        {% if method.payment_gateway.is_active and method.payment_gateway.slug in allowed_slugs %}
                            {% trans "Yes" %}
                        {% else %}
                            <span class="badge badge-warning">{% trans "Not in your plan" %}</span>
                        {% endif %}
                    </td>
                    <td class="text-nowrap">
                        <a class="btn btn-sm btn-secondary"
                           href="{% url 'dashboard:dashboard_payment:payment-method-update' method.pk %}">{% trans "Edit" %}</a>
                        <form method="post" class="d-inline"
                              action="{% url 'dashboard:dashboard_payment:payment-method-toggle' method.pk %}">
                            {% csrf_token %}
                            {% if method.is_active %}
                                <input type="hidden" name="active" value="0">
                                <button type="submit" class="btn btn-sm btn-outline-danger">{% trans "Deactivate" %}</button>
                            {% else %}
                                <input type="hidden" name="active" value="1">
                                <button type="submit" class="btn btn-sm btn-outline-success">{% trans "Activate" %}</button>
                            {% endif %}
                        </form>
                    </td>
                </tr>
            {% endfor %}
            </tbody>
        </table>
    {% else %}
        <p>{% trans "No payment methods yet." %}</p>
    {% endif %}
{% endblock %}
```

`templates/oscar/dashboard/payment/payment_methods/payment_method_form.html`:

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n form_tags %}

{% block title %}{{ title }} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item"><a href="{% url 'dashboard:dashboard_payment:payment-method-list' %}">{% trans "Payment methods" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{{ title }}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{{ title }}{% endblock %}

{% block dashboard_content %}
    <form method="post" autocomplete="off" class="card card-body">
        {% csrf_token %}
        {% include 'oscar/dashboard/partials/form_fields.html' with form=form %}
        <div class="form-actions">
            <button type="submit" class="btn btn-primary">{% trans "Save" %}</button>
            <a href="{% url 'dashboard:dashboard_payment:payment-method-list' %}" class="btn btn-secondary">{% trans "Cancel" %}</a>
        </div>
    </form>
{% endblock %}
```

Check that `oscar/dashboard/partials/form_fields.html` and the `form_tags` library exist in Oscar 4:

```bash
docker exec com.oscar.store ls /usr/local/lib/python3.15/site-packages/oscar/templates/oscar/dashboard/partials/form_fields.html /usr/local/lib/python3.15/site-packages/oscar/templatetags/form_tags.py
```

If either is missing, render with `{{ form.as_div }}` instead and drop `form_tags` from `{% load %}`.

- [ ] **Step 6: Update the Payment menu**

In `e_store_primzel/settings/base.py`, replace the whole `'Payment'` entry (its `children` list of six items) with:

```python
    {
        'label': _('Payment'),
        'icon': 'fas fa-credit-card',
        'children': [
            {
                'label': _('Payment methods'),
                'url_name': 'dashboard:dashboard_payment:payment-method-list',
            },
        ]
    },
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment --noinput`
Expected: all PASS.

- [ ] **Step 8: Run the whole suite (URL and menu changes are global)**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test --noinput`
Expected: all PASS. If something still reverses an old `dashboard_payment` URL name, find it with `grep -rn "dashboard_payment:" --include=*.py --include=*.html .` and point it at the new names.

- [ ] **Step 9: Commit**

```bash
git add apps/dashboard/dashboard_payment/apps.py apps/dashboard/dashboard_payment/views.py templates/oscar/dashboard/payment e_store_primzel/settings/base.py apps/dashboard/dashboard_payment/tests/test_payment_method_views.py
git commit -m "feat(dashboard_payment): payment method pages; remove bankcard, source, transaction and gateway CRUD"
```

---

### Task 7: Overview stats

**Files:**
- Create: `apps/dashboard/dashboard_payment/stats.py`
- Test: `apps/dashboard/dashboard_payment/tests/test_stats.py`

**Interfaces:**
- Consumes: Oscar `Source` (`order`, `source_type`, `currency`, `amount_debited`, `amount_refunded`), `Order.date_placed`.
- Produces: `period_start(days: int, now=None) -> datetime`; `totals_by_currency(start) -> list[dict]` with keys `currency`, `orders`, `collected`, `refunded`, `net`; `totals_by_method(start) -> list[dict]` with keys `method`, `currency`, `orders`, `collected`, `refunded`; `recent_payments(limit=10) -> QuerySet[Source]`; `payments_queryset() -> QuerySet[Source]`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/dashboard_payment/tests/test_stats.py`:

```python
import datetime
from decimal import Decimal as D

from django.utils import timezone

from apps.dashboard.dashboard_payment import stats
from apps.dashboard.dashboard_payment.tests.utils import TenantTestCase, make_payment

NOW = timezone.now()


class StatsTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        make_payment('ACME-TEST-001', '10.00', placed=NOW - datetime.timedelta(days=1))
        make_payment('ACME-TEST-002', '20.00', refunded='5.00', method='ACME-TEST Stripe',
                     placed=NOW - datetime.timedelta(days=2))
        make_payment('ACME-TEST-003', '7.00', currency='USD', placed=NOW - datetime.timedelta(days=3))
        make_payment('ACME-TEST-004', '99.00', placed=NOW - datetime.timedelta(days=40))

    def test_period_start(self):
        self.assertEqual(stats.period_start(7, now=NOW), NOW - datetime.timedelta(days=7))

    def test_totals_are_per_currency_and_respect_the_period(self):
        rows = stats.totals_by_currency(stats.period_start(30, now=NOW))
        self.assertEqual(rows, [
            {'currency': 'GBP', 'orders': 2, 'collected': D('30.00'), 'refunded': D('5.00'), 'net': D('25.00')},
            {'currency': 'USD', 'orders': 1, 'collected': D('7.00'), 'refunded': D('0.00'), 'net': D('7.00')},
        ])

    def test_longer_period_includes_older_orders(self):
        gbp = stats.totals_by_currency(stats.period_start(90, now=NOW))[0]
        self.assertEqual(gbp['collected'], D('129.00'))

    def test_totals_by_method(self):
        rows = stats.totals_by_method(stats.period_start(30, now=NOW))
        self.assertEqual([(r['method'], r['currency'], r['orders'], r['collected']) for r in rows], [
            ('ACME-TEST COD', 'GBP', 1, D('10.00')),
            ('ACME-TEST COD', 'USD', 1, D('7.00')),
            ('ACME-TEST Stripe', 'GBP', 1, D('20.00')),
        ])

    def test_recent_payments_newest_first(self):
        numbers = [s.order.number for s in stats.recent_payments(limit=2)]
        self.assertEqual(numbers, ['ACME-TEST-001', 'ACME-TEST-002'])

    def test_empty_store(self):
        from apps.dashboard.dashboard_payment.tests.utils import Source
        Source.objects.all().delete()
        self.assertEqual(stats.totals_by_currency(stats.period_start(30, now=NOW)), [])
```

- [ ] **Step 2: Run them to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_stats --noinput`
Expected: ImportError for `stats`.

- [ ] **Step 3: Implement `apps/dashboard/dashboard_payment/stats.py`**

```python
"""Read-only aggregates for the payments overview. ORM only; every query runs in the current store schema."""
import datetime
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone
from oscar.core.loading import get_model

Source = get_model('payment', 'Source')

ZERO = Decimal('0.00')


def period_start(days, now=None):
    return (now or timezone.now()) - datetime.timedelta(days=days)


def payments_queryset():
    return Source.objects.select_related('order', 'source_type').order_by('-order__date_placed', '-pk')


def _in_period(start):
    return Source.objects.filter(order__date_placed__gte=start)


def totals_by_currency(start):
    rows = (_in_period(start).values('currency')
            .annotate(orders=Count('order', distinct=True), collected=Sum('amount_debited'),
                      refunded=Sum('amount_refunded'))
            .order_by('currency'))
    result = []
    for row in rows:
        collected, refunded = row['collected'] or ZERO, row['refunded'] or ZERO
        result.append({'currency': row['currency'], 'orders': row['orders'], 'collected': collected,
                       'refunded': refunded, 'net': collected - refunded})
    return result


def totals_by_method(start):
    rows = (_in_period(start).values('source_type__name', 'currency')
            .annotate(orders=Count('order', distinct=True), collected=Sum('amount_debited'),
                      refunded=Sum('amount_refunded'))
            .order_by('source_type__name', 'currency'))
    return [{'method': row['source_type__name'], 'currency': row['currency'], 'orders': row['orders'],
             'collected': row['collected'] or ZERO, 'refunded': row['refunded'] or ZERO} for row in rows]


def recent_payments(limit=10):
    return payments_queryset()[:limit]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_stats --noinput`
Expected: all PASS. If `refunded` for USD comes back as `Decimal('0')` instead of `Decimal('0.00')`, the comparison still passes (`Decimal` equality ignores exponent).

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/dashboard_payment/stats.py apps/dashboard/dashboard_payment/tests/test_stats.py
git commit -m "feat(dashboard_payment): overview aggregates per currency and per method"
```

---

### Task 8: Overview and payments pages

**Files:**
- Modify: `apps/dashboard/dashboard_payment/forms.py` (add `PaymentFilterForm`)
- Modify: `apps/dashboard/dashboard_payment/views.py` (add three views)
- Modify: `apps/dashboard/dashboard_payment/apps.py` (add three URLs)
- Create: `templates/oscar/dashboard/payment/overview.html`
- Create: `templates/oscar/dashboard/payment/payments/payment_rows.html`
- Create: `templates/oscar/dashboard/payment/payments/payment_list.html`
- Create: `templates/oscar/dashboard/payment/payments/payment_detail.html`
- Modify: `e_store_primzel/settings/base.py` (menu: Overview, Payments)
- Test: `apps/dashboard/dashboard_payment/tests/test_payment_views.py`

**Interfaces:**
- Consumes: `stats.*`, `parse_period`, `PERIODS`, `PaymentsPermissionMixin`, `services.VIEW_PERM`, `PaypalTransaction` (`apps.payment.models`, fields `reference`, `status`, `number`).
- Produces: URL names `dashboard:dashboard_payment:overview`, `payment-list`, `payment-detail` (`pk`); `PaymentFilterForm(data).filter(queryset) -> QuerySet`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/dashboard_payment/tests/test_payment_views.py`:

```python
import datetime

from django.urls import reverse
from django.utils import timezone
from django_tenants.test.client import TenantClient
from oscar.apps.dashboard.menu import get_nodes

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_payment,
                                                          make_user)
from apps.payment.models import PaypalTransaction

NS = 'dashboard:dashboard_payment:'


def labels(user):
    found = []
    for node in get_nodes(user):
        found.append(str(node.label))
        found.extend(str(child.label) for child in node.children)
    return found


class PaymentPageTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.viewer = grant(make_user('acme-test-viewer', staff=True), VIEW_PERM)
        self.source = make_payment('ACME-TEST-001', '10.00')
        make_payment('ACME-TEST-002', '20.00', method='ACME-TEST Stripe',
                     placed=timezone.now() - datetime.timedelta(days=60))

    def urls(self):
        return [reverse(NS + 'overview'), reverse(NS + 'payment-list'),
                reverse(NS + 'payment-detail', args=(self.source.pk,))]

    def test_denied_without_view_permission(self):
        users = (make_user('acme-test-staff', staff=True),
                 grant(make_user('acme-test-editor', staff=True), CHANGE_PERM),
                 grant(make_user('acme-test-customer'), VIEW_PERM))
        for user in users:
            self.client.force_login(user)
            for url in self.urls():
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        for url in self.urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_overview(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse(NS + 'overview'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['period'], 30)
        self.assertEqual([row['currency'] for row in response.context['totals']], ['GBP'])
        self.assertContains(response, 'ACME-TEST-001')
        self.assertEqual(self.client.get(reverse(NS + 'overview'), {'period': '90'}).context['period'], 90)
        self.assertEqual(self.client.get(reverse(NS + 'overview'), {'period': 'x'}).context['period'], 30)

    def test_list_and_filters(self):
        self.client.force_login(self.viewer)
        url = reverse(NS + 'payment-list')
        self.assertEqual(len(self.client.get(url).context['payments']), 2)
        response = self.client.get(url, {'order_number': 'ACME-TEST-002'})
        self.assertEqual([s.order.number for s in response.context['payments']], ['ACME-TEST-002'])
        since = (timezone.now() - datetime.timedelta(days=7)).date().isoformat()
        response = self.client.get(url, {'date_from': since})
        self.assertEqual([s.order.number for s in response.context['payments']], ['ACME-TEST-001'])
        response = self.client.get(url, {'date_from': 'not-a-date'})
        self.assertEqual(len(response.context['payments']), 0)

    def test_detail_shows_paypal_capture(self):
        PaypalTransaction.objects.create(reference='ACME-TEST-CAPTURE-1', status='COMPLETED', number='ACME-TEST-001')
        self.client.force_login(self.viewer)
        response = self.client.get(reverse(NS + 'payment-detail', args=(self.source.pk,)))
        self.assertContains(response, 'ACME-TEST-CAPTURE-1')
        self.assertContains(response, reverse('dashboard:order-detail', kwargs={'number': 'ACME-TEST-001'}))

    def test_detail_unknown_id_is_404(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(999999,))).status_code, 404)

    def test_menu_shows_only_permitted_links(self):
        # Oscar drops a heading whose children are all hidden. If the last assertion fails, check
        # oscar/apps/dashboard/menu.py in the container before changing the menu config.
        self.assertIn('Payments', labels(self.viewer))
        self.assertNotIn('Payment methods', labels(self.viewer))
        editor = grant(make_user('acme-test-editor', staff=True), CHANGE_PERM)
        self.assertIn('Payment methods', labels(editor))
        self.assertNotIn('Overview', labels(editor))
        self.assertNotIn('Payment', labels(make_user('acme-test-staff', staff=True)))
```

- [ ] **Step 2: Run them to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_payment_views --noinput`
Expected: `NoReverseMatch: 'overview'`.

- [ ] **Step 3: Add `PaymentFilterForm` to `forms.py`**

Append to `apps/dashboard/dashboard_payment/forms.py`:

```python
class PaymentFilterForm(forms.Form):
    date_from = forms.DateField(label=_('From'), required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(label=_('To'), required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    method = forms.ModelChoiceField(label=_('Payment method'), required=False,
                                    queryset=SourceType.objects.order_by('name'))
    order_number = forms.CharField(label=_('Order number'), required=False, max_length=128)

    def filter(self, queryset):
        """Invalid filters show their errors and match nothing, rather than silently showing everything."""
        if not self.is_valid():
            return queryset.none()
        data = self.cleaned_data
        if data['date_from']:
            queryset = queryset.filter(order__date_placed__date__gte=data['date_from'])
        if data['date_to']:
            queryset = queryset.filter(order__date_placed__date__lte=data['date_to'])
        if data['method']:
            queryset = queryset.filter(source_type=data['method'])
        if data['order_number']:
            queryset = queryset.filter(order__number=data['order_number'].strip())
        return queryset
```

- [ ] **Step 4: Add the views**

In `apps/dashboard/dashboard_payment/views.py`, extend the imports:

```python
from apps.dashboard.dashboard_payment import services, stats
from apps.dashboard.dashboard_payment.forms import PERIODS, PaymentFilterForm, PaymentMethodForm, parse_period
from apps.payment.models import PaypalTransaction
```

(replacing the existing `services` and `forms` import lines), and add:

```python
class PaymentsOverviewView(PaymentsPermissionMixin, generic.TemplateView):
    template_name = 'oscar/dashboard/payment/overview.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        period = parse_period(self.request.GET.get('period'))
        start = stats.period_start(period)
        ctx.update(period=period, periods=PERIODS, totals=stats.totals_by_currency(start),
                   by_method=stats.totals_by_method(start), recent=stats.recent_payments())
        return ctx


class PaymentListView(PaymentsPermissionMixin, generic.ListView):
    template_name = 'oscar/dashboard/payment/payments/payment_list.html'
    context_object_name = 'payments'
    paginate_by = 25

    def get_queryset(self):
        self.filter_form = PaymentFilterForm(self.request.GET or None)
        queryset = stats.payments_queryset()
        return self.filter_form.filter(queryset) if self.request.GET else queryset

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['filter_form'] = self.filter_form
        query = self.request.GET.copy()
        query.pop('page', None)
        ctx['query_string'] = query.urlencode()
        return ctx


class PaymentDetailView(PaymentsPermissionMixin, generic.DetailView):
    template_name = 'oscar/dashboard/payment/payments/payment_detail.html'
    context_object_name = 'payment'

    def get_queryset(self):
        return stats.payments_queryset()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['transactions'] = self.object.transactions.order_by('date_created')
        ctx['paypal'] = PaypalTransaction.objects.filter(number=self.object.order.number).first()
        return ctx
```

Note: `PaymentFilterForm(None).filter()` would return nothing because an unbound form is not valid, which is why `get_queryset` only filters when there are query parameters. A request with only `?page=2` is bound but every field is optional, so it is valid and filters nothing.

- [ ] **Step 5: Add the URLs**

In `apps/dashboard/dashboard_payment/apps.py`, add to `permissions_map`:

```python
        'overview': VIEW,
        'payment-list': VIEW,
        'payment-detail': VIEW,
```

and at the top of the `urls` list in `get_urls`:

```python
            path('', views.PaymentsOverviewView.as_view(), name='overview'),
            path('payments/', views.PaymentListView.as_view(), name='payment-list'),
            path('payments/<int:pk>/', views.PaymentDetailView.as_view(), name='payment-detail'),
```

- [ ] **Step 6: Write the templates**

`templates/oscar/dashboard/payment/overview.html`:

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n currency_filters %}

{% block title %}{% trans "Payments overview" %} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Payments overview" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Payments overview" %}{% endblock %}

{% block dashboard_content %}
    <form method="get" class="form-inline mb-3">
        <label class="mr-2" for="id_period">{% trans "Period" %}</label>
        <select id="id_period" name="period" class="form-control mr-2" onchange="this.form.submit()">
            {% for days in periods %}
                <option value="{{ days }}" {% if days == period %}selected{% endif %}>
                    {% blocktrans %}Last {{ days }} days{% endblocktrans %}
                </option>
            {% endfor %}
        </select>
        <noscript><button type="submit" class="btn btn-secondary">{% trans "Show" %}</button></noscript>
    </form>

    {% if totals %}
        <div class="row">
            {% for row in totals %}
                <div class="col-md-6 col-lg-3 mb-3">
                    <div class="card"><div class="card-body">
                        <h2 class="h6 text-muted">{{ row.currency }}</h2>
                        <dl class="mb-0">
                            <dt>{% trans "Collected" %}</dt><dd>{{ row.collected|currency:row.currency }}</dd>
                            <dt>{% trans "Refunded" %}</dt><dd>{{ row.refunded|currency:row.currency }}</dd>
                            <dt>{% trans "Net" %}</dt><dd>{{ row.net|currency:row.currency }}</dd>
                            <dt>{% trans "Paid orders" %}</dt><dd>{{ row.orders }}</dd>
                        </dl>
                    </div></div>
                </div>
            {% endfor %}
        </div>

        <h2 class="h5">{% trans "By payment method" %}</h2>
        <table class="table table-striped table-bordered">
            <thead><tr>
                <th>{% trans "Payment method" %}</th><th>{% trans "Currency" %}</th><th>{% trans "Orders" %}</th>
                <th>{% trans "Collected" %}</th><th>{% trans "Refunded" %}</th>
            </tr></thead>
            <tbody>
            {% for row in by_method %}
                <tr>
                    <td>{{ row.method }}</td><td>{{ row.currency }}</td><td>{{ row.orders }}</td>
                    <td>{{ row.collected|currency:row.currency }}</td><td>{{ row.refunded|currency:row.currency }}</td>
                </tr>
            {% endfor %}
            </tbody>
        </table>
    {% else %}
        <p>{% trans "No payments in this period." %}</p>
    {% endif %}

    <h2 class="h5">{% trans "Latest payments" %}</h2>
    {% include 'oscar/dashboard/payment/payments/payment_rows.html' with payments=recent %}
    <a href="{% url 'dashboard:dashboard_payment:payment-list' %}">{% trans "All payments" %}</a>
{% endblock %}
```

`templates/oscar/dashboard/payment/payments/payment_rows.html` (the table shared by the overview and the list):

```django
{% load i18n currency_filters %}
{% if payments %}
    <table class="table table-striped table-bordered">
        <thead><tr>
            <th>{% trans "Order" %}</th><th>{% trans "Placed" %}</th><th>{% trans "Payment method" %}</th>
            <th>{% trans "Debited" %}</th><th>{% trans "Refunded" %}</th><th></th>
        </tr></thead>
        <tbody>
        {% for payment in payments %}
            <tr>
                <td><a href="{% url 'dashboard:order-detail' number=payment.order.number %}">{{ payment.order.number }}</a></td>
                <td>{{ payment.order.date_placed }}</td>
                <td>{{ payment.source_type.name }}</td>
                <td>{{ payment.amount_debited|currency:payment.currency }}</td>
                <td>{{ payment.amount_refunded|currency:payment.currency }}</td>
                <td><a href="{% url 'dashboard:dashboard_payment:payment-detail' payment.pk %}">{% trans "View" %}</a></td>
            </tr>
        {% endfor %}
        </tbody>
    </table>
{% else %}
    <p>{% trans "No payments found." %}</p>
{% endif %}
```

`templates/oscar/dashboard/payment/payments/payment_list.html`:

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n %}

{% block title %}{% trans "Payments" %} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Payments" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Payments" %}{% endblock %}

{% block dashboard_content %}
    <form method="get" class="card card-body mb-3">
        <div class="form-row">
            {% for field in filter_form %}
                <div class="col-md-3">
                    {{ field.label_tag }} {{ field }}
                    {% for error in field.errors %}<div class="text-danger small">{{ error }}</div>{% endfor %}
                </div>
            {% endfor %}
        </div>
        <div class="mt-2">
            <button type="submit" class="btn btn-primary">{% trans "Filter" %}</button>
            <a href="{% url 'dashboard:dashboard_payment:payment-list' %}" class="btn btn-secondary">{% trans "Reset" %}</a>
        </div>
    </form>

    {% include 'oscar/dashboard/payment/payments/payment_rows.html' with payments=payments %}

    {% if is_paginated %}
        <nav aria-label="{% trans 'Pages' %}"><ul class="pagination">
            {% if page_obj.has_previous %}
                <li class="page-item"><a class="page-link" href="?{{ query_string }}{% if query_string %}&amp;{% endif %}page={{ page_obj.previous_page_number }}">{% trans "Previous" %}</a></li>
            {% endif %}
            <li class="page-item disabled"><span class="page-link">{{ page_obj.number }} / {{ paginator.num_pages }}</span></li>
            {% if page_obj.has_next %}
                <li class="page-item"><a class="page-link" href="?{{ query_string }}{% if query_string %}&amp;{% endif %}page={{ page_obj.next_page_number }}">{% trans "Next" %}</a></li>
            {% endif %}
        </ul></nav>
    {% endif %}
{% endblock %}
```

`templates/oscar/dashboard/payment/payments/payment_detail.html`:

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n currency_filters %}

{% block title %}{% trans "Payment" %} {{ payment.order.number }} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item"><a href="{% url 'dashboard:dashboard_payment:payment-list' %}">{% trans "Payments" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{{ payment.order.number }}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Payment for order" %} {{ payment.order.number }}{% endblock %}

{% block dashboard_content %}
    <dl class="row">
        <dt class="col-sm-3">{% trans "Order" %}</dt>
        <dd class="col-sm-9"><a href="{% url 'dashboard:order-detail' number=payment.order.number %}">{{ payment.order.number }}</a></dd>
        <dt class="col-sm-3">{% trans "Placed" %}</dt><dd class="col-sm-9">{{ payment.order.date_placed }}</dd>
        <dt class="col-sm-3">{% trans "Payment method" %}</dt><dd class="col-sm-9">{{ payment.source_type.name }}</dd>
        <dt class="col-sm-3">{% trans "Allocated" %}</dt><dd class="col-sm-9">{{ payment.amount_allocated|currency:payment.currency }}</dd>
        <dt class="col-sm-3">{% trans "Debited" %}</dt><dd class="col-sm-9">{{ payment.amount_debited|currency:payment.currency }}</dd>
        <dt class="col-sm-3">{% trans "Refunded" %}</dt><dd class="col-sm-9">{{ payment.amount_refunded|currency:payment.currency }}</dd>
        <dt class="col-sm-3">{% trans "Reference" %}</dt><dd class="col-sm-9">{{ payment.reference|default:"-" }}</dd>
        <dt class="col-sm-3">{% trans "Label" %}</dt><dd class="col-sm-9">{{ payment.label|default:"-" }}</dd>
        {% if paypal %}
            <dt class="col-sm-3">{% trans "PayPal capture" %}</dt>
            <dd class="col-sm-9">{{ paypal.reference }} ({{ paypal.status }})</dd>
        {% endif %}
    </dl>

    {% if transactions %}
        <h2 class="h5">{% trans "Transactions" %}</h2>
        <table class="table table-striped table-bordered">
            <thead><tr><th>{% trans "Date" %}</th><th>{% trans "Type" %}</th><th>{% trans "Amount" %}</th><th>{% trans "Status" %}</th><th>{% trans "Reference" %}</th></tr></thead>
            <tbody>
            {% for txn in transactions %}
                <tr><td>{{ txn.date_created }}</td><td>{{ txn.txn_type }}</td><td>{{ txn.amount|currency:payment.currency }}</td><td>{{ txn.status }}</td><td>{{ txn.reference }}</td></tr>
            {% endfor %}
            </tbody>
        </table>
    {% endif %}
{% endblock %}
```

- [ ] **Step 7: Add Overview and Payments to the menu**

In `e_store_primzel/settings/base.py`, make the Payment entry's `children`:

```python
        'children': [
            {
                'label': _('Overview'),
                'url_name': 'dashboard:dashboard_payment:overview',
            },
            {
                'label': _('Payments'),
                'url_name': 'dashboard:dashboard_payment:payment-list',
            },
            {
                'label': _('Payment methods'),
                'url_name': 'dashboard:dashboard_payment:payment-method-list',
            },
        ]
```

- [ ] **Step 8: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment --noinput`
Expected: all PASS.

- [ ] **Step 9: Commit**

```bash
git add apps/dashboard/dashboard_payment/forms.py apps/dashboard/dashboard_payment/views.py apps/dashboard/dashboard_payment/apps.py templates/oscar/dashboard/payment/overview.html templates/oscar/dashboard/payment/payments e_store_primzel/settings/base.py apps/dashboard/dashboard_payment/tests/test_payment_views.py
git commit -m "feat(dashboard_payment): payments overview, read-only payments list and detail"
```

---

### Task 9: Cross-store isolation test, full suite and manual check

**Files:**
- Test: `apps/dashboard/dashboard_payment/tests/test_isolation.py`

**Interfaces:**
- Consumes: everything above; `make_payment`, `make_method`, `grant`, `VIEW_PERM`, `CHANGE_PERM`.

- [ ] **Step 1: Write the isolation test**

`apps/dashboard/dashboard_payment/tests/test_isolation.py`:

```python
import datetime

from django.db import connection
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_method,
                                                          make_payment, make_user)

NS = 'dashboard:dashboard_payment:'
OTHER_SCHEMA = 'acme_test_other'


class CrossStoreIsolationTests(TenantTestCase):
    """A second store's payments and methods never show in this store's dashboard."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        connection.set_schema_to_public()
        cls.other = type(cls.tenant)(schema_name=OTHER_SCHEMA, name='ACME-TEST other',
                                     paid_until=datetime.date(2099, 1, 1), on_trial=False)
        cls.other.save(verbosity=0)
        connection.set_tenant(cls.tenant)

    @classmethod
    def tearDownClass(cls):
        connection.set_schema_to_public()
        cls.other.delete(force_drop=True)
        connection.set_tenant(cls.tenant)
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        with schema_context(OTHER_SCHEMA):
            self.other_source = make_payment('ACME-TEST-OTHER-001', '50.00')
            self.other_method = make_method('cod', title='ACME-TEST Other COD')
        connection.set_tenant(self.tenant)
        self.client = TenantClient(self.tenant)
        self.client.force_login(grant(make_user('acme-test-both', staff=True), VIEW_PERM, CHANGE_PERM))

    def test_lists_and_overview_show_only_this_store(self):
        for name in ('overview', 'payment-list', 'payment-method-list'):
            with self.subTest(name=name):
                response = self.client.get(reverse(NS + name))
                self.assertNotContains(response, 'ACME-TEST-OTHER-001')
                self.assertNotContains(response, 'ACME-TEST Other COD')

    def test_other_store_ids_are_404(self):
        self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(self.other_source.pk,))).status_code,
                         404)
        self.assertEqual(self.client.get(reverse(NS + 'payment-method-update',
                                                 args=(self.other_method.pk,))).status_code, 404)
```

`make_method` reuses the shared `cod` gateway row from the public schema; that is expected (the catalogue is shared, the method is not). If saving the second tenant fails on a required field, copy the missing field values from `TenantTestCase.setup_tenant` in `apps/dashboard/configurable_menu/tests/utils.py`.

- [ ] **Step 2: Run it**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.dashboard_payment.tests.test_isolation --noinput`
Expected: PASS. Creating the second schema runs every tenant migration, so this test takes noticeably longer.
If `test_other_store_ids_are_404` fails because this store happens to own a row with the same ID, the test data is at fault, not the isolation: this store has no sources or methods in that test, so any row returned would be a leak. Investigate before changing the test.

- [ ] **Step 3: Run the full suite**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test --noinput`
Expected: all PASS.

- [ ] **Step 4: Check the leftover references**

```bash
grep -rn "BankCardForm\|SourceTypeForm\|AvailablePaymentGatewayForm\|bankcards-list\|payment_methods-list\|payment_gateways-list\|transactions-list" --include=*.py --include=*.html . | grep -v "\.claude/worktrees"
```

Expected: no output.

- [ ] **Step 5: Manual check in the app**

With the local stack running and a tenant set up, use the `run` skill or the built-in browser on the tenant's local host (for example `http://<tenant>.localhost:8081/dashboard/payment/`):
1. As a staff user with neither permission: the Payment menu is hidden; `/dashboard/payment/` returns 403.
2. Grant `Can view the payments dashboard` in the tenant admin: Overview and Payments appear; the period picker changes totals; filters work; a payment detail links to its order.
3. Grant `Can change payment method`: Payment methods appears; add a method with fake `sk_test_FAKE_…` keys; the list and edit page never show the secret; edit with a blank secret keeps it; activate and deactivate work; a gateway the plan excludes cannot be activated.
4. Place a test COD order on the storefront; it appears on the overview and in Payments.

Use only fake test keys. Do not paste real gateway keys into a local store.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/dashboard_payment/tests/test_isolation.py
git commit -m "test(dashboard_payment): payments and methods never cross store schemas"
```

---

## Before merging (for the reviewer, not a task)

- Security review is recommended: this changes how payment credentials are stored and who can change them.
- Rollout for any shared environment follows the spec's "Rollout" section and the internal runbook: one deploy with migrations inside a short payments maintenance window, approved per environment.
- Release note: after 0014, non-superuser staff need `view_payments_dashboard` and/or `change_paymentmethod` granted to see the Payment section.
- List the new transitive dependencies `pip` installed with `cryptography` in the PR description.
