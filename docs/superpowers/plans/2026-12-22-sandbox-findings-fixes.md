# Sandbox findings fixes (#67–#72)

**Goal:** fix the six bugs the sandbox seed data (#65) exposed, each in its own commit and tested, without changing behaviour the bugs don't touch.

**Branch:** `fix/sandbox-findings` from `master` (after #66).

## Impact and dependencies

| Issue | Area | Files | Affects | Depends on / blocks |
|---|---|---|---|---|
| #70 Site row for new stores | multitenancy (shared `django_site` table) | `multitenancy/apps.py`, `multitenancy/sites.py` (new), `multitenancy/management/commands/ensure_domain_sites.py` (new), `apps/sandbox/seeders/site.py` | Order placement on every store created after the original seed migration | **Blocks the end-to-end checks of #69 and #68** (an order can't be placed without it). Do first. |
| #67 product options not rendered | eggs catalogue templates | `catalogue/partials/options/option_control.html`, `catalogue/partials/options/option_fields.html` (new) | Detail page and quick view, standalone and parent products | Shares `option_control.html` with #71 (the disabled button label). Do #67 before #71 in the same file. |
| #71 out-of-stock label | eggs catalogue templates | `catalogue/partials/stock_record.html`, `add_to_basket_form_compact.html`, `option_control.html` | Cards, detail, quick view | After #67 (same file). |
| #68 shipping country restrictions | shipping repository | `apps/shipping/repository.py` | Shipping step and the shipping-method POST, for every theme | Independent. The POST path is covered because Oscar validates the submitted code against `get_shipping_methods`. Weight-based methods (#65 Q2) stay out of scope. |
| #69 COD methods identical, first submitted | eggs checkout templates | `checkout/partials/cod.html`, `easypaisa.html`, `stripe.html` | Payment step: which method (and surcharge) is used | Needs #70 to verify by placing an order. The surcharge itself (`apps/checkout/applicator.py`) is already per method and doesn't change. |
| #72 Easypaisa production endpoint | payment gateway client, settings | `primzel/payment_gateways/gateway/easypaisa/client.py`, `e_store_primzel/settings/payment.py`, `.local.env.example`, `apps/sandbox` | Easypaisa checkout in every environment | Independent. The sandbox seeder may activate Easypaisa only once a non-production endpoint is configured. |

Cross-ticket notes:

- #67 and #71 both edit `option_control.html`. They are done in sequence, in separate commits.
- #69 and #72 both touch `easypaisa.html` / Easypaisa. #69 only changes element ids, #72 only the endpoint.
- #70 changes the sandbox `site` seeder to use the new shared helper, so both use one code path.

## Approach per issue

1. **#70:**
   - A `post_save` receiver on `Domain` creates a `Site` for a new domain (`get_or_create`, never updates or deletes).
   - An idempotent `ensure_domain_sites [--dry-run]` command backfills existing domains.
   - No migration and no automatic deletion: Site rows are shared and referenced by flat pages.
2. **#67:** render Oscar's `basket_form` option fields (every `Option` type) in the eggs add-to-cart form for standalone and parent products. Errors re-bound from the session are shown per field.
3. **#71:**
   - Standalone products that can't be bought show "Out of stock" in the price slot.
   - A missing price shows "Unavailable".
   - Disabled buttons say "Out of stock".
4. **#68:** `Repository.get_available_shipping_methods` filters by the address country: methods with no countries, or with that country. No address means no filtering.
5. **#69:** per-method ids (`cod-form-<id>`, `cod-<id>`, Easypaisa and Stripe likewise) and `{{ payment_method.title }}` as the heading. Stripe's publishable key goes through `escapejs`, and its script runs per method.
6. **#72:**
   - New `EASYPAISA_ENDPOINT_URL` setting (environment variable). It defaults to the production URL only when `DEBUG` is off; with `DEBUG` on it must be set.
   - The client refuses to post without it.
   - The sandbox seeder activates Easypaisa only with keys and a non-production endpoint.

## Test plan

- One test module per fix (template rendering with seeded ACME-TEST data, repository filtering, signal and command, client refusal).
- `manage.py test` (full suite) at the end.
- Before and after screenshots of each bug on the local `acme_test` store.

## As implemented

One commit per issue, in dependency order, each test-first:

| Order | Issue | Commit | Tests |
|---|---|---|---|
| 1 | #70 | `fix(multitenancy): create a Site row for every store domain` | `multitenancy.tests.DomainSiteTests` (5) |
| 2 | #67 | `fix(eggs): render product options in the add-to-cart form` | `apps.catalogue.tests.test_product_options` (6) |
| 3 | #71 | `fix(eggs): label unavailable standalone products "Out of stock"` | `apps.catalogue.tests.test_stock_labels` (4) |
| 4 | #68 | `fix(shipping): only offer shipping methods for the address's country` | `apps.shipping.tests` (6) |
| 5 | #69 | `fix(eggs checkout): each payment method posts itself, with its own title` | `apps.checkout.tests.test_payment_partials` (6) |
| 6 | #72 | `fix(easypaisa): configurable endpoint; never post to production from dev` | `apps.checkout.tests.test_easypaisa_endpoint` (9), sandbox seeder (3) |
| 7 | #72 | `fix(checkout): no gateway redirect after a refused payment; show the error` | `test_gateways.GatewayRedirectAfterOrderTests` (2), error display (2) |

Found while implementing, and fixed in the same change because the issue's fix depended on them:

- **#70:** the 0002 seed migration created Site rows with `create`. With the new `Domain` signal, a fresh database would hit a duplicate key, so the migration now uses `update_or_create`. Databases where it has already run are unaffected.
- **#71:** Oscar counts a stock record without a price as available, so an unpriced product had an active Add to Cart button on its card. Cards and the detail form now require a price, as Oscar's own template does.
- **#72:**
  - After a refused payment, the checkout view still called the gateway's redirect step, which gave a 500 because no order existed. The redirect now runs only after an order is placed.
  - The eggs payment step and review page never displayed Oscar's payment `error`. They do now, for every gateway.

## Out of scope (found while fixing)

- `SurchargeApplicator` multiplies the method's charge by `currency_factory` (the Stripe cents factor). A 2.50 fee on a factor-100 method would be charged as 250. Reported in the PR, not changed here.
- Easypaisa postback verification and HMAC field order: reviewed and reported, not changed.
- `settings/base.py` sets `DEBUG` with `eval()` on the `PRIMZEL_DEBUG` environment variable; `env_bool` would be safer.
- `templates/eggs` matches the Python `eggs/` rule in `.gitignore`, so new theme files need `git add -f`.
