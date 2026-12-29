# Store currency in Settings: implementation plan

**Spec:** `docs/superpowers/specs/2026-12-29-store-currency-setting-design.md` · **Branch:** cut a feature branch from
`master`.

Each task uses TDD: write the failing test, implement, run the tests (`make test` / the tenant test runner in the
web container), then commit. All fixtures are obviously fake (`ACME-TEST-…`, `example.test`).

## Task 1: Currency helpers

- [ ] Tests `apps/dashboard/settings/tests/test_currency.py`:
  - `currency_factor` gives USD 100, JPY 1 and KWD 1000
  - `available_currencies()` contains USD and not `XYZ`
  - `store_currency()` falls back to `settings.OSCAR_DEFAULT_CURRENCY` when there is no `Setting`, and otherwise
    returns `Setting.currency`
- [ ] Add `apps/dashboard/settings/currency.py` with `available_currencies`, `currency_factor`, `store_currency`
  and `validate_currency`. Uses Babel (already installed; no new dependency).

## Task 2: `Setting.currency` and the backfill migration

- [ ] Tests (`test_migration.py`):
  - the backfill picks the one currency used everywhere
  - with mixed currencies, it falls back to the default
  - with no rows, it uses the default
- [ ] Add `Setting.currency = CharField(max_length=3, validators=[validate_currency])`.
- [ ] Migration `0011_setting_currency`: add the field, then a `RunPython` backfill (reversible: the reverse is a
  no-op) that reads `partner.StockRecord` and `payment.PaymentMethod` in the current schema.
- [ ] Keep `currency` **out of** `EDITABLE_FIELDS`. Add a test that `save_settings({'currency': ...})` ignores it.

## Task 3: Store-currency defaults on the models

- [ ] Tests: `StockRecord()` and `PaymentMethod()` created without a currency take `store_currency()`.
- [ ] Fork the model: `apps/partner/models.py` defines `class StockRecord(AbstractStockRecord)` with
  `price_currency` defaulting to `store_currency`, before `from oscar.apps.partner.models import *`.
- [ ] `apps/payment/models.py`: set the `PaymentMethod.price_currency` default to `store_currency`.
- [ ] `makemigrations partner payment`. These only change defaults and don't alter the database schema. Check
  them with `sqlmigrate`.
- [ ] `apps/sandbox/seeders/{stock,payments}.py` and `import_from_prestashop`: replace
  `settings.OSCAR_DEFAULT_CURRENCY` with `store_currency()`.

## Task 4: Gateway currency support

- [ ] Tests:
  - `gateway_supports('easypaisa', 'PKR')` is True and `gateway_supports('easypaisa', 'USD')` is False
  - `stripe` and `cod` accept any currency
  - an unknown slug returns False
- [ ] Add `SUPPORTED_CURRENCIES` to each `primzel/payment_gateways/gateway/<slug>/__init__.py`. Add
  `gateway_supports()` in `primzel/payment_gateways/currencies.py`.

## Task 5: Service — preview and change

- [ ] Tests `test_currency_service.py`:
  - relabels stock records and the lines of open and saved baskets; frozen baskets and orders are unchanged
  - payment methods get the new code and factor
  - an Easypaisa method is turned off for EUR
  - the same code does nothing and writes no audit entry
  - a stale version raises `StaleSettingsError` and nothing changes
  - staff who aren't superusers get `PermissionDenied`
  - the audit line has `action=currency_changed`, the counts and the ids, and no amounts
  - the preview returns the same counts and changes nothing
- [ ] Implement in `apps/dashboard/settings/services.py`: `_require_superuser`, `preview_currency_change`,
  `change_store_currency`. Use one `transaction.atomic()` and `_lock_current(version)`. Write payment methods with
  `save(update_fields=[...])`.

## Task 6: Tenant isolation test

- [ ] `test_currency_isolation.py`: two tenant schemas, A and B, both on USD. Change A to EUR. B's `Setting`, stock
  records, basket lines and payment methods are still USD. Follow the pattern in `test_footer_isolation.py`.

## Task 7: Endpoints

- [ ] Tests `test_views.py`:
  - preview GET and change POST work for a superuser
  - they return 403 for staff who aren't superusers, and redirect or deny for users who aren't staff
  - an invalid code gives 400 and a stale version gives 409
  - `SettingsDataView` includes `currency` and `can_change_currency`
- [ ] Add `CurrencyPreviewView` (GET, `StaffRequiredMixin` plus a superuser check) and `CurrencyChangeView`
  (`JsonApiView` plus a superuser check).
- [ ] Add the routes `currency/preview/` and `currency/` in `apps/dashboard/settings/apps.py`.
- [ ] Add `currency` and `can_change_currency` to `serialize()` and the data view.

## Task 8: Settings page UI

- [ ] `store_settings.html` and `store-settings.js`: a "Store currency" block. Superusers get a select (from
  `available_currencies`), "Change currency…", a preview dialog showing the counts and the methods that will be
  turned off, and a confirm button. Other staff get the read-only code and an explanation.
- [ ] Add the strings to `page_strings()` (i18n).
- [ ] Template test: the select is rendered for superusers only.
- [ ] Check it by hand in the browser with a sandbox store: switch USD to JPY and see the prices and Stripe factor
  change, and the Easypaisa method turned off.

## Task 9: Payment method form

- [ ] Tests:
  - the form shows the store currency read-only
  - a posted different currency is ignored or rejected
  - the factor defaults to `currency_factor(store_currency())`
- [ ] `apps/dashboard/dashboard_payment/forms.py`: make `price_currency` disabled with an initial of
  `store_currency()`, and set the factor's initial from the helper.

## Task 10: Wrap-up

- [ ] Run the full test suite.
- [ ] Security review of the authorisation and audit changes (AC-3/AC-6, AU-2/AU-12).
- [ ] Open a PR that references the issue.
