# Store currency in Settings: design

**Status:** groomed, awaiting review · **Date:** 2026-12-29

## Problem

A store can't choose its currency. We never set `OSCAR_DEFAULT_CURRENCY`, so Oscar falls back to **GBP** for every
store on the platform. That setting is process-wide, not per store.

The currency that actually counts is stored row by row, in each tenant schema:

| Where | Field | Read by |
|---|---|---|
| `partner.StockRecord` | `price_currency` | Oscar pricing strategy: every price a shopper sees |
| `basket.Line` | `price_currency` | `Basket.currency`; Oscar refuses to add a line in a different currency |
| `payment.PaymentMethod` | `price_currency`, `currency_factory` | Checkout fee, Stripe minor-unit conversion |
| `order.Order` | `currency` | A record of past orders. **Never changed.** |

Store owners need to set their store's currency from the dashboard Settings page. Then new products, prices,
baskets and payment methods follow it.

## Decisions (from grooming)

| # | Decision |
|---|---|
| C1 | **Relabel only.** Amounts keep their numbers and only the currency code changes (10.00 USD becomes 10.00 EUR). No exchange-rate conversion. |
| C2 | **Payment methods are updated in the same save.** Their currency is set to the new code, and the currency factor comes from the ISO 4217 minor units (USD 100, JPY 1, KWD 1000). |
| C3 | **Methods whose gateway can't take the new currency are turned off**, and the confirmation step names them before saving. |
| C4 | **Only superusers** can change the currency. Other staff see it read-only. |
| C5 | Approach 1: `Setting.currency` is the source of truth for each store. A single service relabels all the rows in one transaction. |

Rejected approaches:

- **A relabel button with no stored currency.** New products would still default to GBP, and the store's currency
  would only be implied by its rows.
- **Changing `settings.OSCAR_DEFAULT_CURRENCY` per request in middleware.** That changes a process-wide value, which
  isn't thread-safe and could leak one store's currency into another store's requests. It weakens tenant isolation.

## Non-goals

- Converting prices with an exchange rate, or any outside FX service.
- Showing shoppers more than one currency.
- Changing the currency of existing orders, or of frozen baskets (see Data flow).
- A per-store `OSCAR_CURRENCY_FORMAT`. Babel's locale formatting stays as it is.

## Data model (tenant schema, `apps/dashboard/settings`)

- `Setting.currency`: `CharField(max_length=3)`, an ISO 4217 code, validated against Babel's `list_currencies()`.
- Data migration: if every stock record and payment method in the schema uses the same currency, use that one.
  Otherwise use `settings.OSCAR_DEFAULT_CURRENCY`. The migration runs per schema through `migrate_schemas`.
- `Setting.currency` isn't in `EDITABLE_FIELDS`, so ordinary settings saves can't change it. It changes only
  through the currency service.

## Currency helpers (`apps/dashboard/settings/currency.py`)

- `available_currencies()` returns the sorted ISO codes from `babel.numbers.list_currencies()`. Babel is already
  installed as an Oscar dependency, so this adds **no new dependency**.
- `currency_factor(code)` returns `10 ** babel.numbers.get_currency_precision(code)`.
- `store_currency()` returns `Setting.current().currency`, or `settings.OSCAR_DEFAULT_CURRENCY` when the store has
  no settings yet. It reads the current schema's row only.

## Gateway support

- Each gateway package (`primzel/payment_gateways/gateway/<slug>/`) declares `SUPPORTED_CURRENCIES`, either a
  frozenset of codes or `None` for any currency.
  - `easypaisa`: `{'PKR'}`
  - `paypal`: the currencies PayPal documents as supported
  - `stripe`, `cod`: `None`
- `gateway_supports(slug, code)` reads it. An unknown slug returns False, so it fails closed.

## Service: `change_store_currency(new, version, user)`

`apps/dashboard/settings/services.py`

1. `_require_superuser(user)`: active, staff **and** superuser. Anyone else gets `PermissionDenied`.
2. Check that `new` is a code from `available_currencies()`. If not, raise `InvalidData` (400).
3. In `transaction.atomic()`:
   - `_lock_current(version)`. A stale or missing version raises `StaleSettingsError` (409), the same as other
     settings saves.
   - If `new` equals the current currency, do nothing and return.
   - `StockRecord.objects.update(price_currency=new)`
   - `Line.objects.filter(basket__status__in=[OPEN, SAVED]).update(price_currency=new)`
   - For each `PaymentMethod`: set `price_currency=new` and `currency_factory=currency_factor(new)`. If its gateway
     doesn't support `new`, also set `is_active=False`.
   - `setting.currency = new; setting.save()`
4. Write an audit entry `settings_audit action=currency_changed` with the counts, the method ids that were turned
   off, `user_id` and `schema`. It records no prices.
5. Return a summary: `{stockrecords, basket_lines, payment_methods_updated, payment_methods_deactivated: [ids]}`.

`preview_currency_change(new, user)` makes the same checks but only reads. It returns the counts and the titles of
the methods that would be turned off, for the confirmation step.

Every query runs on the current tenant connection (django-tenants schema). The service never takes a schema
argument and never reads another schema.

### Data flow notes

- **Frozen baskets** (checkout in progress) are left alone. A payment already under way finishes in the old
  currency, and the order records that currency.
- **New stock records and payment methods** default to `store_currency()`. The `price_currency` default changes on
  the model field, so every way of creating rows follows it: dashboard forms, the importer and the seeders.
  - `PaymentMethod` is already ours.
  - `StockRecord` is forked in `apps/partner/models.py`: `class StockRecord(AbstractStockRecord)` is defined before
    Oscar's star import, which is the documented Oscar fork pattern.
  - Django applies defaults in Python, so the migration only changes the default and doesn't alter the database
    schema.
  - The sandbox seeders and the PrestaShop importer use `store_currency()` instead of
    `settings.OSCAR_DEFAULT_CURRENCY`.
- **Payment method form:** the currency field becomes read-only and shows the store currency. A method can't be
  saved in a different currency, because a basket only ever has one currency.

## UI (Settings page)

- A "Store currency" block with the current code.
- Superusers get a searchable select and a "Change currency…" button. It calls the preview endpoint and opens a
  confirmation dialog listing:
  - N prices will be relabelled (numbers unchanged)
  - N open baskets updated
  - N payment methods updated
  - methods that will be turned off, by title
  - "Existing orders keep their currency."
- Confirming calls the change endpoint with `version`. A 409 shows the existing "changed by someone else" message.
- Other staff see the code read-only, with "Only store administrators can change the currency."

### Endpoints

- `GET  settings/currency/preview?code=EUR` (`StaffRequiredMixin` plus a superuser check in the view)
- `POST settings/currency` with `{code, version}` (a `JsonApiView` plus a superuser check in the view)

The authorisation check is in both the view and the service, so access is denied by default.

## Errors

| Case | Response |
|---|---|
| Not staff | Redirect or 403 (existing mixin behaviour) |
| Staff but not superuser | 403 |
| Unknown or invalid code | 400 with a field error |
| Stale version | 409 |
| Any DB error | The whole transaction rolls back. Nothing is partly relabelled. |

## Security and compliance

- **AC-3 / AC-6:** superuser-only, checked in both the view and the service.
- **AU-2 / AU-12:** an audit entry for every change, recording counts and ids, never prices or keys.
- **Tenant isolation:** everything runs in the current schema. A test with two stores proves a change in store A
  leaves store B untouched.
- No new region, CDN or outside service. No new dependency.
- Payment method secrets aren't touched. The update writes only `price_currency`, `currency_factory` and
  `is_active`, using `update_fields`.

## Testing

- Helpers: the factors for USD 100, JPY 1 and KWD 1000; an unknown code is rejected.
- Service:
  - relabels stock records and the lines of open and saved baskets
  - leaves frozen baskets and orders alone
  - does nothing when the code is unchanged
  - turns off unsupported gateways (an Easypaisa method when the new code isn't PKR)
  - returns the right summary
- Concurrency: a stale version gives 409 and changes nothing.
- Authorisation: staff who aren't superusers get 403 at the view **and** `PermissionDenied` at the service.
- Isolation: two tenant schemas; changing A doesn't change B.
- Audit: the log line has its fields and no amounts.
- Migration: the backfill picks a single currency if there is one, and falls back to the default otherwise.
- Defaults: a new stock record or payment method created without a currency takes the store currency.

All fixtures are fake: `ACME-TEST-…`, `example.test`.
