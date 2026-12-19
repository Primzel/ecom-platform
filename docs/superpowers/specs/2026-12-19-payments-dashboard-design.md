# Store payments dashboard and payment method configuration: design

**Status:** approved in brainstorming; awaiting review of this written spec. Nothing is implemented yet.
**Date:** 2026-12-19

## Summary

Rebuild the store dashboard's **Payment** section (`apps/dashboard/dashboard_payment`) into a dashboard for each store's own staff. It has three parts:

1. **Overview:** what the store collected, refunded and netted over a period, broken down by payment method, with the latest payments.
2. **Payments:** a read-only, filterable list of the store's payments with a detail page.
3. **Payment methods:** where staff add and edit the store's gateway configurations (keys, currency, COD charges) and switch them on or off, limited to the gateways the store's tier allows.

Gateway secrets are encrypted at rest. Access is controlled by two separate permissions, and every configuration change is written to the audit log.

## Decisions already made

| Question | Decision |
|---|---|
| Who the dashboard is for | **Store staff**, scoped to their own store (tenant schema). The platform admin's management of the shared gateway catalogue is out of scope. |
| Landing page scope | **Overview + read-only payments.** No refunds or other actions that move money in this cycle. |
| Storing gateway secrets | **Encrypted in the database** with `cryptography`'s `MultiFernet`; keys come from the environment. Not AWS Secrets Manager. |
| Access | **Separate permissions:** one to view payments, one to change payment methods. Deny by default. |
| Code structure | **Rebuild `dashboard_payment` in place.** Keep the app label, the `dashboard_payment` URL namespace and the "Payment" menu entry. |
| Tier lock on the dashboard itself | None. Every store needs to configure payments, so there is no `dashboard.payments` entitlement. The gateways offered are limited by the existing `payments.gateway.*` entitlements. |

## What changes from the current app

1. Detail and edit URLs use typed `path()` converters.
2. Gateway secrets are encrypted at rest and write-only in the dashboard.
3. The shared gateway catalogue is no longer managed from store dashboards (platform concern).
4. The dashboard no longer offers card-record screens; no card data is stored or shown.
5. Payment records are read-only in the dashboard.
6. Each page has its own permission, and forms list their fields explicitly.

## Findings that shape the design

- Checkout never creates Oscar `Transaction` rows. `PaymentDetailsView.handle_payment` records one `Source` per order (`amount_allocated`, `amount_debited`). PayPal also records a `PaypalTransaction` (capture reference and status). So the payments list is built on **`Source` joined to `Order`**, not on `Transaction`.
- Gateway clients and the IPN view read `payment_method.secret_key` directly. Transparent decryption in the model field means those callers do not change.
- `apps.checkout.gateways.enabled_gateway_slugs(tenant)` is the single source of truth for which gateways a tier allows. The dashboard uses it too, so the dashboard and checkout agree.
- Orders and IPN callback URLs refer to `PaymentMethod` by ID, so methods are deactivated, never deleted.

## Architecture

```
apps/payment/crypto.py                  # EncryptedTextField, key loading, system check
apps/payment/models.py                  # PaymentMethod: secret fields -> EncryptedTextField; Meta.permissions
apps/payment/management/commands/rotate_payment_secrets.py
apps/payment/migrations/0012_*          # secret columns -> TextField
apps/payment/migrations/0013_*          # encrypt existing values (reversible data migration)
apps/payment/migrations/0014_*          # field type -> EncryptedTextField; new permission
apps/payment/admin.py                   # Django admin: payment methods read-only, secrets excluded
apps/payment/tests/                     # crypto + migration tests
apps/dashboard/dashboard_payment/
    apps.py        # <int:pk> URLs, permissions_map
    views.py       # overview, payments (read-only), payment methods
    forms.py       # PaymentMethodForm (explicit fields), PaymentFilterForm, parse_period
    services.py    # create / update / set_active for payment methods + audit lines
    stats.py       # overview aggregates (pure ORM queries)
    tests/
templates/oscar/dashboard/payment/      # replaced: overview, payments, payment_methods
e_store_primzel/settings/base.py        # Payment menu: Overview, Payments, Payment methods
```

**Removed:** the Bankcard, Source, Source Type, Transaction and Available Payment Gateway CRUD views, forms, URLs, templates and menu entries. The old URLs return 404. Their detail URLs never worked, so nothing that worked is lost.

## Secret encryption

- `EncryptedTextField(models.TextField)`:
  - `get_prep_value`: encrypts with the first key in `MultiFernet`; stored as `enc:v1:<fernet token>`. `None` and empty strings are stored as they are.
  - `from_db_value`: decrypts values with the `enc:v1:` prefix. A stored value without the prefix is a configuration error: it raises `SecretDecryptionError`, so code never silently uses plain text (fails closed).
  - `to_python`: decrypts `enc:v1:` values, and accepts plain text, because forms and `loaddata` need it. Only `from_db_value` fails closed on an unprefixed value.
- Keys: `PAYMENT_SECRET_KEYS`, a comma-separated list of Fernet keys read from the environment (the platform secret store). The first key encrypts; all keys can decrypt.
- Fails closed: if the setting is missing or invalid, reading or writing a secret raises `ImproperlyConfigured`. A Django system check (`payment.E001`) reports it at startup. There is never a plain-text fallback.
- Rotation: add the new key first in the list, run `manage.py rotate_payment_secrets` (all store schemas; supports `--dry-run`), then retire the old key safely (see Migration, "Safe key retirement"). The command locks the rows it rewrites, writes one `primzel.audit` line per schema (counts only), reports a failing schema by name and exception class only, and exits non-zero if any schema failed.
- Serialization (`dumpdata`) never writes cleartext: `value_to_string` writes a fresh token under the current first key (not the stored ciphertext), so a dump loads only where that key is configured; `loaddata` then round-trips it. Encrypt/decrypt use `sensitive_variables`, and the create and update views use `sensitive_post_parameters`, so secrets stay out of error reports.
- Test settings generate a throwaway key at import time. No key is committed.
- Only `secret_key` and `signing_secret_key` are encrypted. `publishable_key` is public by design and stays a plain `CharField`.

## Migration

1. `0012`: change `secret_key` and `signing_secret_key` to `TextField`. Fernet ciphertext can be longer than 1024 characters.
2. `0013`: data migration, run in each store schema by django-tenants. It encrypts every value without the `enc:v1:` prefix. The reverse migration decrypts. It refuses to run, with a clear error, when `PAYMENT_SECRET_KEYS` is not set. Running it twice is safe (values that already have the prefix are skipped).
3. `0014`: switch both fields to `EncryptedTextField` (no column change) and add the `view_payments_dashboard` permission.

**This migration rewrites live gateway secrets in every store schema.** It is not run against any shared or production environment without explicit approval for that environment.

### Rollout: a short payments maintenance window

Old code cannot read encrypted values and new code cannot read plain ones, so the migration and the code roll happen together, in one deploy, inside a short payments maintenance window, after a database backup and with explicit approval for each environment. The deploy configuration must provide `PAYMENT_SECRET_KEYS` first; the deploy refuses to continue without it. Rollback migrates `payment` back to `0011` with the keys still present, before the previous release rolls. The step-by-step runbook is kept in internal ops documentation.

**Release note:** after 0014, non-superuser staff need `view_payments_dashboard` and/or `change_paymentmethod` granted to see the Payment section. No group gets them automatically.

**Key retirement:** run `rotate_payment_secrets` with the new key first and the old key second, then `rotate_payment_secrets --dry-run` with only the new key. If it completes, the old key can be removed.

## Pages

### Menu

`Payment` → **Overview** · **Payments** · **Payment methods**. Each link is hidden when the user lacks its permission.

### Overview: `/dashboard/payment/`

- Period picker: last 7, 30 or 90 days (default 30), on `order.date_placed` in the store's time zone. Parsed by `parse_period`. An invalid value falls back to 30.
- Totals per currency, never converted between currencies: collected (sum of `amount_debited`), refunded (sum of `amount_refunded`), net, and number of paid orders (orders with a payment whose `amount_debited > 0`; cash-on-delivery orders not yet collected do not count).
- A table broken down by payment method: method title (taken from the source type name), number of orders, collected, refunded.
- The 10 most recent payments, each linking to its payment detail page and the Oscar order detail page.
- All aggregates live in `stats.py`, run in the current schema only, and never read `public` or another store's schema.

### Payments: `/dashboard/payment/payments/` and `/payments/<int:pk>/`

- List: 25 per page, read-only. Columns: order number, date placed, method, currency, amount debited, amount refunded.
- Filters (`PaymentFilterForm`, ORM only, no raw SQL): date from and to, payment method, exact order number.
- Detail: the list fields plus the source `reference` and `label`, any Oscar `Transaction` rows for the source, and the PayPal capture ID and status when a `PaypalTransaction` matches the order number.
- No card data is stored or shown.

### Payment methods: `/dashboard/payment/payment-methods/`, `create/`, `<int:pk>/edit/`, `<int:pk>/toggle-active/`

- List: title, gateway, currency, active, and "allowed by your plan" (yes/no). Secrets are never shown.
- `PaymentMethodForm` with explicit fields: `title`, `payment_gateway` (create only), `publishable_key`, `secret_key`, `signing_secret_key`, `price_currency`, `currency_factory`, `charges`.
  - Secret inputs are `PasswordInput(render_value=False)`. On edit, the help text shows "Set (ends in ••••abcd), leave blank to keep". A blank value keeps the stored secret. On create, `secret_key` is required.
  - `payment_gateway` choices: active gateways whose slug is in `enabled_gateway_slugs(connection.tenant)`. The server rejects anything else, even if the request is crafted to include it.
  - The gateway cannot be changed after creation (the field is disabled on edit and ignored if it is posted).
  - Validation: `charges >= 0`, `currency_factory >= 1`, and `price_currency` must be a three-letter uppercase ISO 4217 code.
- `toggle-active`: POST only, protected by CSRF. Activating a method whose gateway the tier does not allow is refused with a message.
- No delete.

## Permissions (deny by default)

| Pages | Needs |
|---|---|
| Overview, Payments | `is_staff` and `payment.view_payments_dashboard` |
| Payment methods (all) | `is_staff` and `payment.change_paymentmethod` |

- `view_payments_dashboard` is declared in `PaymentMethod.Meta.permissions`. No group gets it automatically; store owners or superusers grant it.
- Enforced in three places: Oscar `permissions_map` (URL layer and menu), `PermissionRequiredMixin` on each view, and the services, which check again before any write.
- Superusers pass by Django's normal rules.
- Affected controls: AC-3, AC-6; SOC 2 CC6.1.

## Audit

Logged to `primzel.audit` from `services.py`, following the banners and settings apps:

- `payment_method.created`, `payment_method.updated`, `payment_method.activated` and `payment_method.deactivated`, each with the schema, user ID, method ID, gateway slug and the names of the changed fields.
- A changed secret appears only by field name (`fields=secret_key,...`), never its value, in any log line or error message.
- Refusals (missing permission, gateway not allowed by the tier) are logged at warning level.
- Payment detail views are logged (`payment_view`: schema, user ID, source ID; no amounts, references or order numbers). The overview and list are not logged. 404 and 403 responses are not logged as views.
- No change to log retention or log sinks.

## Error handling

- Missing or invalid encryption key: `ImproperlyConfigured` and a system check error. The payment method edit page shows "Payment configuration is unavailable. Contact support." (no values), writes a warning to `primzel.audit` (schema, user ID, method ID, error class) and redirects to the list, which never decrypts secrets and still renders. A stored value that cannot be decrypted is handled the same way. Secret form fields are marked with `sensitive_post_parameters`.
- A tier that no longer allows a method's gateway: the method still shows in the list as "not allowed by your plan" and cannot be activated. Checkout already hides it.
- An object ID that does not exist in the current schema: 404.

## Testing

All fixtures are clearly fake (`ACME-TEST-001`, `sk_test_FAKE_0000`, generated Fernet keys).

- **Crypto:** round trip; the raw database value starts with `enc:v1:` and never contains the plain text; rotation with two keys; a missing or invalid key fails closed; the system check reports a missing key.
- **Migration:** forward encrypts plain values, skips values already encrypted, and reverse decrypts.
- **Permissions:** every URL returns 403 (or redirects to login when anonymous) for staff without the permission it needs; the menu hides links the user cannot open; a write through the service without permission is refused.
- **Stats:** totals stay separate per currency; period boundaries are correct; refunds are subtracted for net.
- **Payment methods:** a gateway the tier does not allow is rejected; a blank secret keeps the stored value; the gateway cannot be changed; secrets never appear in the rendered HTML or in captured log output; toggle needs POST.
- **Store isolation:** payments and methods from store A never appear in store B's overview, list or detail pages (a detail ID from another schema returns 404).

## Out of scope (possible follow-ups)

- Refunds and other money-moving actions from the dashboard.
- Platform-admin management of the shared `AvailablePaymentGateway` catalogue.
- Exports (CSV) of payments.

## Also in scope (found while planning)

- The tenant Django admin registered `PaymentMethod` with a default form, which would show secrets. It becomes read-only with both secret fields excluded; configuration happens only in the store dashboard.
