# Configurable storefront footer (eggs theme): design

**Status:** implemented; plan in `docs/superpowers/plans/2026-12-23-eggs-configurable-footer.md`.

**Changes made during implementation:**
- The sandbox footer seeder also skips a store that has its own footer menu but has not saved footer settings yet, so it never overlays a real footer.
- The copyright line uses an if/elif on the store name instead of `blocktrans … |default:shop_name`, which raised `VariableDoesNotExist` when there is no store context.
- The dashboard page loads `settings/footer-settings.css` so the hidden conflict banner stays hidden (Bootstrap's `.d-flex` otherwise wins).
- The sandbox does not seed store contact details (phone and sender email live in Store settings), so the seeded footer shows no contact block.
**Date:** 2026-12-23
**Branch:** `eggs-configurable-footer` (from `master`)

## Summary

The eggs theme footer (`templates/eggs/templates/oscar/egg-base.html`) is still the Cartzilla demo: fixed promise boxes, fixed legal links, social buttons that go to `#`, a payment-cards picture, and a newsletter form that posts shopper emails to the demo's Mailchimp account. Only the logo/store name, the signed-in account links and the "Powered by" credit are dynamic.

This design lets store staff configure the footer from the dashboard, using what the platform already has where possible:

- **Links** come from the navigation menu editor (a menu marked as the *footer* menu).
- **Everything else** (promise boxes, social links, contact details, payment icons, copyright) comes from a new `FooterSettings` row beside the store settings.
- **Tracking and third-party scripts never live in a theme.** They load only through the integrations app, which applies shopper consent and CSP.

A block with nothing configured is not rendered. No demo content remains in the theme.

## Already done on this branch

The hardcoded Google Tag Manager `<noscript>` iframe (demo container ID, over `http`, ignoring consent) was removed from `egg-base.html`. The theme render test (`apps/dashboard/integrations/tests/test_rendering.py`, `test_each_theme_chain_renders_head_and_body_once`) now fails for any theme that outputs a GTM container or GTM `noscript` iframe when no GTM integration is configured.

The demo newsletter form (which posted shopper emails to the Cartzilla demo's Mailchimp account) was also removed; the same test fails if any theme outputs a `list-manage.com` form.

## Current state (audit)

| Footer part | Today | Target |
|---|---|---|
| Logo / store name | Dynamic (`setting.logo`, `setting.store_name`) | Keep |
| Account links (signed-in) | Dynamic visibility, fixed Oscar URLs | Keep; staff can hide the block |
| "Powered by" credit | Dynamic (`branding.remove_powered_by` entitlement) | Keep; copyright text can never hide it |
| Newsletter form | Posted emails to the demo's Mailchimp | **Removed** (done); later only via an integration (see Newsletter) |
| 4 promise boxes | Hardcoded demo claims ("free delivery over 10000", "7 days") | `FooterSettings.features` |
| Legal/page links | Hardcoded `/contact-us/`, `/privacy-policy/`, `/tos/`, `/refund-policy/` | Footer menu |
| Social buttons | All `href="#"` | `FooterSettings.social_links`; only set ones render |
| Payment picture | Static `cards-alt.png` (Visa/MC/PayPal) | Icons of the store's active payment methods |
| Copyright | "© All rights reserved." | `© {year} {store_name}` or staff text |
| Contact details | Not shown | `Setting.store_phone_number` / `store_from_email`, toggle |
| GTM noscript | Hardcoded demo container | **Removed** (done) |
| `layout.html` include of `oscar/partials/footer.html` | Renders Oscar's empty `<footer>`, so eggs pages have two footers | Removed; `egg-base.html` includes the eggs footer partial once |

## Approaches considered

**A. Footer menu + `FooterSettings` row (recommended).** Links reuse the menu editor, which already validates link targets (category, product, page, URL), caches per schema, and is seeded by the sandbox. The rest is one small settings row. Two well-bounded units, each following an existing pattern.

**B. One JSON field on `Setting`.** Fewest tables, but links would need their own validation and editor, duplicating the menu editor, and the store settings payload and page grow a nested structure.

**C. Generic "theme regions" / block CMS.** Staff compose any block anywhere. Flexible, but far larger than the need (YAGNI), and every block type would need its own validation and rendering rules.

## Design

### 1. Footer menu (configurable_menu app)

- Add `is_footer = BooleanField(default=False)` to `PartnerConfigurableMenu`, with a partial unique constraint (`configurable_menu_single_footer`), mirroring `is_primary`. A menu can be primary or footer, not both (model `clean` + constraint check in the service).
- `make_footer()` mirrors `make_primary()` (atomic: unset others first).
- Rendering rule, max depth 2 for footer use:
  - top-level items **with children** → a column: heading + child links;
  - top-level items **without children** → the bottom link row (Contact, Privacy, Terms…).
  The menu editor shows this rule as a hint when the menu is the footer menu, and warns when it is deeper than 2 (deeper levels are not rendered).
- New template tag `{% footer_menu_tree as footer_menu %}` returning `{'columns': [...], 'links': [...]}`, built with the existing `build_nav_tree`, cached under `menus:<schema>:footer:<version>` (same timeout as the primary menu).
- Menu editor: a "Use as footer menu" action next to "Make primary". Gated by the existing `dashboard.navigation_menus` entitlement and menu permissions; no new permission.
- Migration: additive field + constraint only. Reversible.

### 2. `FooterSettings` (settings app)

A new model in `apps/dashboard/settings`: a single row per store (`pk = 1`, enforced by a check constraint, the same pattern as the integrations `ConsentSettings`), so the existing staff check, version lock and audit helpers are reused.

| Field | Type / limits | Rendering |
|---|---|---|
| `show_account_links` | bool, default `True` | Account block for signed-in shoppers |
| `features` | JSON list, max 4 items: `{icon, title ≤ 60, text ≤ 120}` | Promise boxes; hidden when empty |
| `social_links` | JSON object, keys from a code registry (`facebook`, `instagram`, `x`, `youtube`, `pinterest`, `linkedin`; no TikTok, the theme has no icon for it); values `https://` URLs ≤ 500 | One button per set key, in registry order |
| `show_contact` | bool, default `False` | Phone (`tel:`) and email (`mailto:`) from `Setting` |
| `show_payment_methods` | bool, default `True` | Names of `allowed_payment_methods()` as labels |
| `copyright_text` | char ≤ 200, blank | Blank → `© {year} {store_name}. All rights reserved.` |
| `updated_at` | auto | `version` token for the version lock |

Validation (`validators.py`, in the service, the only write path):

- `features[].icon` must be in an allow-list in code (Cartzilla `czi-*` names the theme ships: rocket, delivery, truck, currency-exchange, support, card, security-check, gift, store, discount). Never a free class string.
- Social URLs: `https` scheme, a host, no credentials, no control characters. No host-matching per network (short links such as `fb.me` are common).
- Text fields: length limits, stripped, plain text only. Templates autoescape; no `|safe` anywhere in the footer.
- Unknown keys in either JSON field are rejected, not dropped.

Payment methods: v1 shows each active method's name as a small label (no icons, so no per-gateway icon registry). The static Visa/Mastercard picture is removed.

### 3. Dashboard

A separate **Storefront footer** page in the settings app (`/dashboard/settings/footer/`, listed under Settings right after Store settings), in the same JSON API view style as `StoreSettingsView`. It is its own page because the footer row has its own version token, and the store settings script stays unchanged. It holds: features editor (add/remove/reorder, up to 4), social link fields, toggles, copyright text, and a link to the menu editor for links. Saves send the `version` and get a conflict message if someone else saved first.

Authorisation: active staff only, checked in the view and again in the service (`_require_staff`), deny by default. No new entitlement: basic footer content is available on every tier. The "Powered by" credit stays controlled only by `branding.remove_powered_by`.

Audit: `settings_audit action=footer_saved fields=<names> user_id=… schema=…`. Field names only, never values (URLs and texts are store content but may hold personal handles).

### 4. Storefront rendering

- New partial `templates/eggs/templates/oscar/partials/footer.html`, included from `egg-base.html` where the inline footer is today. The dead include in `eggs/.../layout.html` is removed.
- Context comes from the `store` context processor (adds `footer`: a plain dict of the footer settings, defaults when none are saved) plus `{% footer_menu_tree %}`. The dict is cached under `store-footer:<schema>` and the cache entry is deleted when a save commits, so pages make no footer query while it is cached.
- Every block renders only when it has content. With nothing configured, the footer shows the logo/store name, the account block (signed-in), the default copyright and "Powered by".
- Social links: `target="_blank" rel="noopener noreferrer"`. No embedded social widgets, pixels or iframes.
- Public schema: the context processor already returns nothing there; the partial must render without `setting`/`footer`.

### 5. Tracking, scripts and third parties (the GTM rule)

- **Rule:** themes contain no tracking, tag-manager, analytics or marketing scripts, iframes or pixels. These load only through `{% integrations_head %}` / `{% integrations_body %}`, which apply consent categories, Consent Mode v2 and the per-request CSP nonce.
- The GTM provider in the integrations catalog stays script-only. A `<noscript>` iframe is deliberately not added: it cannot be consent-gated.
- The footer adds no third-party hosts, so the storefront CSP does not change.
- The render test covering all three theme chains enforces this (see "Already done").

### 6. Newsletter

The demo form sends shopper emails to a third party the store does not control. It has been removed (done on this branch) and the footer has no newsletter block in v1.

A later, separate design can add newsletter signup as an integrations catalog provider (for example Mailchimp or Klaviyo) under the `marketing` consent category, with an explicit opt-in checkbox and the store's own list ID, so shopper emails only go to the store's own account, and only after consent.

### 7. Sandbox seeding

Extend `seed_sandbox` (menus and settings seeders): an `ACME-TEST Footer` menu with two columns and a legal row pointing at ACME-TEST flat pages, three ACME-TEST promise boxes, and social links on `https://example.test/acme-test/...`. Idempotent; `--reset` removes only ACME-TEST rows.

## Error handling

- Invalid save → field errors returned as JSON; nothing written.
- Stale `version` → conflict error; the page asks to reload.
- A saved footer menu deeper than 2 → deeper items are skipped when rendering, with a warning in the editor (not a save error, so existing menus keep working).
- Broken JSON content (manual DB edits) → the footer skips that block and logs a warning with the schema name only. The page never fails because of footer data.

## Testing

- Model/service: validation (icon allow-list, https-only social URLs, length limits, unknown keys, max 4 features), staff-only writes, version conflict, audit line with field names only.
- Menu: single footer constraint, `make_footer` atomicity, primary-vs-footer exclusion, footer tree split into columns and links, cache key includes schema and version.
- Rendering: empty footer shows no demo text (no `10000`, `list-manage.com`, `href="#"` social buttons, `cards-alt.png`); each block appears only when configured; text is escaped; public schema renders; GTM/no-tracking assertion (existing, extended to the new partial).
- Tenant isolation: two stores with different footers render only their own (schema-scoped rows and cache keys).
- Sandbox seeder: idempotent and reset-safe.

## Compliance notes

- AC-3 / AC-6: staff-only, deny-by-default checks at view and service layers.
- AU-2 / AU-12: audit line per save, field names only.
- SI-10: allow-listed icons, validated URLs, length limits, autoescaped output.
- GDPR/CCPA: removal of the demo newsletter form and the hardcoded GTM tag stops shopper data and tracking going to third parties without consent.

## Out of scope

- The `default` and `localhost_db` themes (they keep Oscar's footer; they can read the same data later).
- Translating store-entered footer text.
- Newsletter signup (separate design, see above).
- Layout choices (column count, colours): the eggs layout stays as is.

## Decisions

| Question | Decision |
|---|---|
| One footer menu or two | One menu: items with children become columns, items without children go in the bottom row. |
| Where the footer settings live | Their own dashboard page, "Storefront footer", under Settings. |
| Payment methods | Names as labels in v1; no icon registry. |
| Removing the footer menu | "Remove from footer" on the menu list, so a store can have no footer links. |
