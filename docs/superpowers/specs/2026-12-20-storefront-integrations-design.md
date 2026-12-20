# Storefront integrations and custom scripts: design

**Status:** approved; implementation plan in `docs/superpowers/plans/2026-12-20-storefront-integrations.md`.
**Date:** 2026-12-20
**Branch:** `feat/storefront-integrations` (from `master`)

## Summary

Store staff can add analytics and marketing tools to their storefront from the dashboard, without a deploy. There are two kinds:

- **Catalog integrations:** known tools (Google Analytics 4, Google Tag Manager, Meta Pixel, TikTok Pixel, Hotjar, Microsoft Clarity). Staff enter only an ID; the platform renders the tag from its own templates.
- **Custom scripts:** HTML/JS that staff paste or link (`src`). This is a separate, tier-gated feature behind its own permission, never runs on checkout, account or payment pages, and is limited by a Content-Security-Policy.

Tags respect shopper cookie consent (built-in banner, Google Consent Mode v2). Catalog integrations receive standard e-commerce events (`view_item`, `add_to_cart`, `begin_checkout`, `purchase`) with no customer personal data.

## Decisions already made

| Question | Decision |
|---|---|
| How much freedom for custom code | Catalog by ID, plus vetted raw custom scripts: separate permission, audit, page zones, CSP. |
| Catalog for v1 | GA4, GTM, Meta Pixel, TikTok Pixel, Hotjar, Microsoft Clarity. |
| Consent | Built-in consent banner with `analytics` and `marketing` categories; tags load only after consent. Consent Mode v2 for GA4/GTM. |
| Events | Standard e-commerce events through a shared `dataLayer`; per-provider adapters. No PII. |
| Permissions | Two permissions: `manage_integrations` (catalog and consent) and `manage_custom_scripts` (custom scripts). Neither implies the other. |
| Containment approach | Render in page with a per-request nonce CSP and page zones (approach A). Sandboxed iframe and admin approval were rejected: the first breaks most real snippets, the second adds an operations queue. |
| Tier gating | Two entitlement keys. When a store loses a key, its tags **stop rendering** (unlike banners, which keep showing). |

## Architecture

### New tenant app: `apps/dashboard/integrations`

It is added to `TENANT_APPS`, so its tables live in each store's schema. It follows the banners and settings pattern: views call services; services are the only write path.

| File | Responsibility |
|---|---|
| `catalog.py` | Registry of providers declared in code. Each provider declares: `key`, `label`, ID field(s) with a full-match regex, `consent_category`, CSP `script_sources` / `connect_sources` / `frame_sources`, and one `template` (an include rendered in the page head). Staff cannot add providers. |
| `models.py` | Tables below. |
| `services.py` | Writes: permission re-check, version lock, validation, audit line. Reads for rendering: `active_tags(tenant, zone)`, which returns nothing for the public schema or an unknown zone and fails closed (returns nothing, logs a warning) when `tenant` is not the tenant of the current connection schema. |
| `forms.py`, `views.py`, `apps.py` | Dashboard pages. URLs are declared in `IntegrationsConfig.get_urls`; `get_url_decorator` wraps each permission check so denials are audited. |
| `validators.py`, `constants.py` | Validation rules and limits. |
| `events.py` | Builds e-commerce events from the request, session and context. |
| `report.py` | The `/csp-report/` endpoint. |
| `signals.py` | Receivers (for example the add-to-cart queue). |
| `zones.py` | `zone_for(request)` returns `general`, `checkout`, `payment` or `dashboard` from URL-name allow-lists and path prefixes. |
| `csp.py`, `middleware.py` | Per-request nonce on `request.csp_nonce`; builds and sets the CSP header. |
| `templatetags/integrations_tags.py` | `{% integrations_head %}` (Consent Mode defaults, catalog tags, head scripts) and `{% integrations_body %}` (body scripts, config and events as `json_script`, the consent banner, the loader script). |
| `static/integrations/integrations.js` | First-party loader: consent banner, reads the consent cookie, activates gated scripts, updates Consent Mode, pushes e-commerce events. |
| `templates/integrations/providers/*.html` | One template per provider. |

The template tags are added to each theme's base template (`templates/oscar/base.html`, `templates/eggs/templates/oscar/egg-base.html`, `templates/localhost_db/templates/oscar/layout.html`) in the `extrahead` and end-of-body positions.

### Data model (tenant schema)

| Table | Fields | Notes |
|---|---|---|
| `Integration` | `provider` (catalog key, unique), `config` (JSON; validated IDs only), `enabled`, `version`, `updated_at`, `updated_by` FK | One row per provider. `config` keys must be exactly the provider's declared fields. |
| `CustomScript` | `name`, `placement` (`head` / `body_end`), `kind` (`inline` / `src`), `code` (text, inline only), `src_url` (src only), `allowed_hosts` (JSON list), `consent_category` (`necessary` / `analytics` / `marketing`), `enabled`, `display_order`, `version`, `updated_at`, `updated_by` FK | At most 20 per store. |
| `ConsentSettings` | single row: `banner_enabled` (default true), `banner_text`, `privacy_url`, `consent_version` (int), `version`, `updated_at`, `updated_by` FK | Bumping `consent_version` re-asks every shopper. |
| `IntegrationEvent` | `action`, `object_type`, `object_id`, `actor_user_id` (plain integer, so the record survives user deletion), `created_at`, `details` (JSON: changed field names, provider key, SHA-256 of code; **never the code itself**) | **Append-only.** `save()` refuses updates; no delete in services or admin. |
| `IntegrationsState` | single row (pk=1): `generation` (big integer) | Raised by every services write; invalidates every worker's cache (see Rendering). |

**Reversing the migrations drops the audit table.** Migrating `integrations` back to `zero` deletes `IntegrationEvent` and its rows, which breaks audit protection and retention (AU-9, AU-11). Archive the table (for example a `pg_dump` of each store schema's `integrations_integrationevent` to the retained audit store) before any reverse migration, and get that approved like any other audit-record deletion.

Permissions are declared on `Integration.Meta.permissions`: `manage_integrations`, `manage_custom_scripts`.

### Entitlement keys (added to `apps/subscriptions/registry.py`)

| Key | Kind | Default | Enforced at |
|---|---|---|---|
| `integrations.catalog` | feature | off | Integrations and consent pages; storefront rendering of catalog tags |
| `integrations.custom_scripts` | feature | off | Custom scripts pages; storefront rendering of custom scripts |

The `Legacy` tier gets both on. A disabled dashboard page shows the existing upgrade page. On the storefront, a disabled key means its tags are not rendered and its hosts are not in the CSP.

## Storefront

### Catalog

- GTM waits for **marketing** consent, because it can load advertising tags.
- **GTM is staff-controlled code.** Whoever controls the GTM container can run any JavaScript on the store, so GTM is treated like a custom script (`custom_code=True` in `catalog.py`): saving it needs `manage_custom_scripts` (as well as `manage_integrations`, which the page needs) and the `integrations.custom_scripts` entitlement, checked in the view and again in services, with every denial audited. It renders only when both entitlements are on, only in the `general` zone, and its CSP sources are added only there. On the Integrations page its card says it needs the custom scripts permission, and its form is hidden from staff who lack the permission or entitlement.
- `noscript` fallbacks are not rendered.
- In enforce mode, tags that GTM itself loads need their hosts in the CSP; that is a follow-up.

### Zones

| Zone | Pages | Catalog tags | Custom scripts |
|---|---|---|---|
| `general` | Catalogue, search, basket, CMS pages, home | all | yes |
| `checkout` | Checkout index, shipping address, shipping method, thank-you and saved-address pages; customer account, login and any other page not listed | GA4 only | **no** |
| `payment` | Payment method, payment details, order preview, `/ipn/` gateway callbacks, and the sensitive pages below | **no** | **no** |
| `dashboard` | Dashboard and admin pages | nothing renders | nothing renders; no CSP header |

Each provider declares the zones it may render in (`zones` in `catalog.py`); `active_tags` and the CSP builder both filter on it, so the header lists exactly the providers that rendered:

| Provider | Zones | Why |
|---|---|---|
| GA4 | `general`, `checkout` | Needed on checkout pages for `begin_checkout` and the `purchase` event on thank-you. |
| GTM | `general` | Staff-controlled code (see Catalog). |
| Hotjar, Microsoft Clarity | `general` | Session replay records form input. |
| Meta Pixel, TikTok Pixel | `general` | Automatic advanced matching reads emails and phone numbers from forms. |

So sign-in, account, address and thank-you pages send no shopper form data to these vendors.

Zones are assigned by an allow-list of URL names. A URL name not in the list is treated as `checkout` (restrictive default), with these exceptions:

- **Sensitive pages render no integration code** (they are in the `payment` zone): password reset and confirm, change password, anonymous order status, alert confirm and cancel by key, register, profile delete, order detail and order line (the URL carries the order number), and every wishlist page whose URL carries the wishlist key (`wishlists:detail` and the `customer:wishlists-*` pages). A guard test walks the storefront URL resolver and fails if any route with a `key`, `token`, `hash`, `order_number`, `uidb64` or similar parameter is outside the `payment` zone.
- Any `checkout:*` page that is not explicitly listed is treated as a payment page.
- An unknown zone gets the payment CSP. A template cannot claim the `dashboard` zone; a claim is treated as `payment`.
- CMS pages (flatpages) are served by the fallback middleware after URL resolution fails, so only the template knows the page is a flatpage. The template tag records that on the request and the CSP middleware uses the same flag, so the header matches the rendered tags. The flag only applies to a path that did not resolve and is not a payment or dashboard path, so a template cannot loosen those zones.

Payment pages carry no integration code: no catalog tags and no custom scripts. They are not free of third-party code, though. The theme's existing CDN scripts (jQuery from `ajax.googleapis.com`; underscore and less.js from `cdnjs.cloudflare.com`) still load there and must be listed, with their business justification, in the PCI DSS 4.0 req. 6.4.3 payment-page script inventory.

### Rendering

1. `active_tags(tenant, zone)` loads enabled rows for the current tenant (`connection.tenant`), filters by entitlement and zone, and re-validates each row, including placement, consent category and privacy URL. A row that fails validation (or whose provider is no longer in the catalog) is skipped and logged with its ID only; the page never fails.
2. Catalog tags render from provider templates; the only store-controlled value is the validated ID, passed through Django auto-escaping and `json_script` where it goes into JS.
3. Custom scripts render as `<script nonce="…">` (inline, code as stored) or `<script nonce="…" src="…">`.
4. Tags whose consent category is not `necessary` and not yet consented render as `type="text/plain" data-consent="<category>"`; `integrations.js` swaps them in after consent.
5. Results are cached per tenant under `integrations:v1:<schema_name>` for 5 minutes. The cache is per process (LocMem, several gunicorn workers), so each entry stores the store's **generation**: a counter in the singleton `IntegrationsState` row (pk=1) that every services write raises by one (`F('generation') + 1`) inside its own transaction. Every read costs one primary-key query for the generation, and a cached entry is used only while its generation is still current, so a write handled by one worker makes every worker's copy stale at once. A rolled-back write leaves the generation unchanged. The writing worker also drops its own entry immediately and again on commit; that frees the entry early but is not needed for correctness. The key comes only from the connection's schema name.

### Content-Security-Policy

- Middleware sets a 128-bit nonce per request (Python `secrets`).
- Directives: `script-src 'self' 'nonce-…' <hosts>`, `connect-src`, `frame-src`, `object-src 'none'`, `base-uri 'self'` and `report-uri`. The hosts come from enabled providers and from custom scripts' `allowed_hosts` (in the `general` zone only). There is **no `img-src`**, because store media and CDN hosts vary. Payment pages allow `'self'`, the nonce, `INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES` and `INTEGRATIONS_CSP_PAYMENT_SOURCES`, and nothing from integrations.
- Rollout: setting `INTEGRATIONS_CSP_MODE` = `report-only` (default) or `enforce`. Enforce is turned on after existing theme inline scripts get nonces.
- Report endpoint `/csp-report/` (collects violation reports; it is **not** change detection for PCI DSS 11.6.1 until open question I6 is resolved, because the theme's own scripts generate reports on every page):
  - Logs only the URL name and the blocked `scheme://host`; never query strings, cookies or bodies.
  - Rate-limited per client (salted HMAC of the client address) and per tenant (`INTEGRATIONS_CSP_REPORT_TENANT_LIMIT`, default 200 per minute).
  - Drops empty reports; rejects malformed or oversized bodies.

### Consent

- The consent banner (rendered by `{% integrations_body %}`) shows when `banner_enabled` and the shopper has no valid consent cookie. Choices: Accept all, Reject all, Customise (`analytics`, `marketing`).
- Cookie `store_consent`: JSON `{v: consent_version, a: bool, m: bool}`, `SameSite=Lax`, `Secure` on HTTPS, 180 days, first-party.
- A "Cookie settings" button lets a shopper change their choice. Changing an earlier choice reloads the page.
- GA4/GTM get Consent Mode v2 defaults (`ad_storage`, `analytics_storage`, `ad_user_data`, `ad_personalization` all `denied`), then `gtag('consent','update', …)` after a choice.
- Until a store saves its own banner text, the default text is translated per request (the cache holds an empty value, never a translated string).
- If `banner_enabled` is false, the store states it handles consent elsewhere; tags load as `necessary`. The dashboard shows a warning when it is turned off.

### E-commerce events

| Event | Source | Fields |
|---|---|---|
| `view_item` | Product detail context | item id (UPC or product id), name, category, price, currency |
| `add_to_cart` | Oscar `basket_addition` signal → one-time session queue → next page | item fields + quantity |
| `begin_checkout` | Shipping-address page, once per basket; baskets that need no shipping skip it | items, value, currency |
| `purchase` | Thank-you page, once per order, and only when `session['checkout_order_id']` matches the order | `transaction_id`, value, tax, shipping, currency, items |

- `transaction_id` is an opaque per-store keyed hash (`salted_hmac`), never the order number, so third parties learn neither order volume nor internal IDs.
- Failures while building an event never break a page.
- No email, name, address, phone, customer ID or IP in any payload. A test enforces an allow-list of keys.
- `{% integrations_body %}` emits the events as a `json_script` block, and the nonced `integrations.js` pushes them to `dataLayer`. Each enabled provider's adapter maps events (GA4 `gtag('event')`, Meta `fbq('track')`, TikTok `ttq.track`); GTM reads `dataLayer` directly; Hotjar and Clarity get page views only.

## Dashboard

Form help text is plain text. Every denial for an authenticated user is audited (permission, entitlement, URL-layer and middleware-layer denials); anonymous users are redirected to sign in. Audit goes through the URL-decorator wrapper and the `subscriptions.signals.feature_blocked` signal.

Under **Settings → Integrations** (new menu entries, locked by entitlement as in the tiers feature):

1. **Integrations** (`manage_integrations`): a card per provider with enable switch, ID field(s) with format help, consent category, and the zones it loads on.
2. **Custom scripts** (`manage_custom_scripts`): list (name, placement, kind, enabled, updated by/at) and editor with a risk warning, placement, inline code or src URL, allowed hosts, consent category. Save asks for confirmation.
3. **Cookie consent** (`manage_integrations`): banner switch, text, privacy URL, "Ask shoppers again".
4. **Activity** (either permission and either entitlement; the view checks the entitlements, because the tier middleware can gate a path on one key only): read-only list of `IntegrationEvent`. Denial rows show the permission or feature that was missing.

Views check permissions (allow-list; default deny) and services check again with the acting user.

## Validation (services)

| Input | Rule |
|---|---|
| Catalog IDs | Full match of the provider's regex, e.g. GA4 `G-[A-Z0-9]{4,12}`, GTM `GTM-[A-Z0-9]{4,10}`, Meta `[0-9]{10,20}`. No other config keys accepted. |
| `src_url` | `https` only; no userinfo, no port other than 443, no IP-literal host; host must be covered by `allowed_hosts`. Max 2048 chars. ASCII only, limited to RFC 3986 characters, no apostrophe. |
| `allowed_hosts` | 0–10 for inline scripts, 1–10 for `src` scripts. Each is a lowercase ASCII hostname; internationalised domains are entered as `xn--` punycode. Optional single leading `*.` with at least two labels after it (no `*.com`). A host is rejected as an IP literal when its last label is numeric or hex (WHATWG). |
| Inline `code` | 1–20 KB; JavaScript only: must not contain `<script`, `</script` or `<!--` (case-insensitive). Stored as entered. |
| `name` | 1–100 chars, plain text. |
| `banner_text` | 1–500 chars, plain text (escaped on output). |
| `privacy_url` | `https`, or a path starting with `/`. |
| Count | Max 20 custom scripts per store, enforced under a per-tenant advisory lock. |

## Errors

| Case | Result |
|---|---|
| Version mismatch on save | Conflict message: "Changed by someone else. Reload to see their version." |
| Missing permission | 403 for an authenticated user, audited as `denied` (permission, entitlement, URL-layer and middleware-layer denials alike); anonymous users are redirected to sign in. |
| Entitlement off | Upgrade page in the dashboard; nothing rendered on the storefront. |
| Validation failure | Field errors on the form; nothing saved. |
| Invalid row at render time | Row skipped; warning logged with row ID and tenant schema, no content. |

## Compliance notes

Affected control families: AC-3, AC-6 (two permissions, checked at view and service layer), AU-2, AU-12 (append-only `IntegrationEvent`), SI-10 (validation at the service boundary), SC-18 (mobile code limited by zones and CSP), PCI DSS 4.0 6.4.3 (no integration code on payment pages; the theme's CDN scripts go in the inventory) and 11.6.1 (needs I6 first), GDPR/CCPA (consent before analytics and marketing tags; no PII in events). Changes to authZ and audit logging here should get a security review before merge.

Third-party tags send shopper browsing data to the providers the store chose. For stores in government or defense verticals, platform admins can keep both entitlements off in those tiers.

## Testing

- Services: each validation rule, both permission layers, version conflict, audit line written for every write and denial, `IntegrationEvent` refuses update.
- Rendering: zone × kind matrix; nonce on every rendered tag; consent gating (`text/plain` until consent); entitlement off renders nothing; invalid rows skipped.
- CSP: header contents per zone and mode; payment zone has no third-party hosts.
- Events: payload key allow-list (no PII); `purchase` fires once per order and only for the session that placed it; `transaction_id` is never the order number.
- Tenant isolation: store A's rows never appear in store B's `active_tags` result, cache entry or dashboard pages, in both directions.
- End to end: real requests through the full middleware stack (general, checkout-zone, payment-zone and flatpage pages) check that the CSP header allows every integration host the page rendered and that payment pages carry none; the real thank-you page sends one `purchase` event only to the session that placed the order.
- Cross-worker cache: two `LocMemCache` instances stand in for two workers; a write through one makes the other's next read fresh.
- Test data is synthetic only (`ACME-TEST-001`, `G-TEST0001`, `GTM-TEST01`).

## Out of scope (v1)

- Server-side tracking (GA4 Measurement Protocol, Meta Conversions API).
- Platform-admin approval of custom scripts.
- Subresource Integrity on `src` scripts (vendor scripts change without notice).
- Third-party consent platforms (CMPs) as catalog entries; a store can add one as a custom script.

## Open questions

- Whether to trust `X-Forwarded-For` behind nginx for the per-client CSP report rate limit (today it is effectively per proxy), and the cache is LocMem, so rate buckets are per process.
- The entitlement cache in `apps/subscriptions/signals.py` is cleared inside the transaction rather than on commit, so turning a feature off can fail open for up to 300 s, and a rolled-back change can stay cached. This is pre-existing and will be a separate follow-up.
- The pre-existing `HeadersLoggingMiddleware` logs request headers, including `HTTP_COOKIE`, when `DEBUG` is on.
- The CSP has no `default-src`, `img-src` or `form-action`.
- **I6, required before enforce mode:** `INTEGRATIONS_CSP_BASE_SCRIPT_SOURCES` lists only `ajax.googleapis.com`, not `cdnjs.cloudflare.com` (underscore, less.js), and the themes' inline scripts carry no nonce. Until both are fixed, every storefront page produces violation reports, enforce mode would break the themes, and the report endpoint cannot serve as change detection (PCI DSS 11.6.1).
- A bad `INTEGRATIONS_CSP_MODE` fails the `integrations.E001` system check, which `manage.py check`, `migrate` and `runserver` run; gunicorn does not run system checks, so the deploy pipeline must run `manage.py check` (the per-request `ImproperlyConfigured` stays as a backstop).
