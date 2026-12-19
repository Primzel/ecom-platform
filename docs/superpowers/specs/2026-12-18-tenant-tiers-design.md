# Tenant tiers (subscription packages): design

**Status:** awaiting approval. Nothing is implemented yet.
**Date:** 2026-12-18

## Summary

Every store (tenant) is placed on a **tier**. A tier decides which features the store can use (dashboard modules, importers, payment gateways, branding and support flags) and how much it can use (number of products, categories, staff users, custom domains). Platform admins create and edit tiers and their values in the Django admin on the public schema, **with no deploy needed**. They can also give one store an exception (an *override*) with an optional expiry date.

When a store's subscription ends, the store moves to a **fallback tier** after a grace period, and platform admins see it on an alert list. From there they can suspend the store or extend its grace period. Store staff see their plan, usage and locked features on a **Plan & usage** page in the dashboard.

Billing is **out of scope** in this cycle. Subscription dates are set by hand by platform admins. The model leaves room for monthly or annual billing from the marketing site later.

## Decisions already made

| Question | Decision |
|---|---|
| What tiers control | Feature on/off, numeric usage limits (products, categories and others), branding and support flags. |
| Configurable how | Platform admins create and edit tiers, values and overrides in an admin UI. No deploy for new tiers or new values. |
| Where feature keys come from | **Declared in code** (a registry), synced to the database, values set in admin. Admins cannot invent keys that no code enforces. Adding a new *kind* of feature needs a deploy; that is accepted. |
| Over a limit, or a feature lost | **Soft block.** Nothing is deleted or unpublished. Staff can still view, edit and delete, but cannot create new items while at or over a limit. A disabled dashboard feature shows locked in the menu and its pages show an "upgrade" page. |
| Storefront side of a disabled feature | Payment gateways: **hidden** from checkout and refused at payment. Banners and navigation menus: **keep showing** what was set up; only the editor is locked. |
| Per-store exceptions | **Overrides** per store and per key, each with an optional expiry date and a required note. |
| Subscription ends | Store moves to the **fallback tier** after a grace period. Platform admins see it on an alert list and can **suspend** it or **extend grace** for that store (note required). |
| What store staff see | A read-only **Plan & usage** page, lock icons on locked menu items, an upgrade page with a link to the marketing site, and warning banners at 80% of a limit, during grace and after fallback. |
| Billing | Out of scope. `billing_cycle` (monthly or annual) is stored for information only. |

## Concepts

- **Entitlement:** one thing a tier controls, named by a stable key such as `dashboard.banners` or `catalogue.max_products`. There are two kinds:
  - **feature:** on or off.
  - **limit:** a whole number ≥ 0, or *unlimited*.
- **Tier:** a named set of entitlement values, for example *Starter*, *Growth*, *Enterprise*. A tier can be public (to be listed on the marketing site later) or private.
- **Subscription:** links one tenant to one tier, with dates and a status.
- **Override:** a per-tenant value for one entitlement that replaces the tier's value until it expires.
- **Effective value:** what the code actually enforces for a store right now.

## Entitlement catalogue (first version)

Every key is declared in code with its kind, a label, a group (for admin and marketing display) and a **default**. The default applies when a tier has no value for that key, for example right after a new key is added in a deploy. Defaults are the most restrictive value (feature off, limit 0) unless the table says otherwise. The `Legacy` tier (see Migration) gets everything on and unlimited.

| Key | Kind | Enforced at |
|---|---|---|
| `dashboard.banners` | feature | Dashboard banners editor |
| `dashboard.navigation_menus` | feature | Dashboard navigation menu editor |
| `dashboard.pages` | feature | Dashboard flat pages |
| `dashboard.offers` | feature | Dashboard offers and ranges |
| `dashboard.vouchers` | feature | Dashboard vouchers |
| `dashboard.reviews` | feature | Dashboard reviews |
| `dashboard.reports` | feature | Dashboard reports |
| `dashboard.communications` | feature | Dashboard email templates |
| `catalogue.import_prestashop` | feature | PrestaShop importer (command and any dashboard entry point) |
| `catalogue.import_woocommerce` | feature | WooCommerce importer (command, Celery task and any dashboard entry point) |
| `payments.gateway.cod` | feature | Checkout payment methods; default **on** |
| `payments.gateway.stripe` | feature | Checkout payment methods |
| `payments.gateway.paypal` | feature | Checkout payment methods |
| `payments.gateway.easypaisa` | feature | Checkout payment methods |
| `branding.remove_powered_by` | feature | Storefront footer credit |
| `support.priority` | feature | Shown on the Plan page; read by the support team |
| `catalogue.max_products` | limit | Creating a product (parent or standalone; child variants are not counted) |
| `catalogue.max_categories` | limit | Creating a category |
| `staff.max_users` | limit | Creating a staff user, or making a user staff (active `is_staff` users are counted) |
| `domains.max_custom` | limit | Adding a `Domain` to a tenant in platform admin (the primary domain is not counted) |

Not in this version: storage quotas, orders per month (blocking orders would hurt the store's customers), theme gating. Each can be added later as a new key.

## Architecture

### New shared app: `apps/subscriptions`

It is added to `SHARED_APPS` only, so its tables live in the **public schema**. It holds:

| File | Responsibility |
|---|---|
| `registry.py` | `register(key, kind, label, group, default)` and the catalogue above. The only place keys are declared. |
| `models.py` | The tables below. |
| `resolver.py` | `get_entitlements(tenant)`: effective values for a tenant, cached. `has_feature(tenant, key)`, `get_limit(tenant, key)`. |
| `guards.py` | `require_feature(key)`, `check_can_create(key, current_count)` raising `FeatureDisabled` / `LimitReached`. |
| `status.py` | Works out a subscription's status from its dates (see Lifecycle). |
| `admin.py` | Platform admin for tiers, subscriptions, overrides, events and the alert list. |
| `signals.py` | Cache invalidation; `pre_save` limit guards on product, category and user. |
| `middleware.py` | Blocks gated dashboard URL namespaces and suspended stores. |
| `management/commands/sync_entitlements.py` | Syncs the registry to the `Entitlement` table; also runs from a `post_migrate` handler. |

The store-side page lives in a new tenant app, `apps/dashboard/plan`.

### Data model (public schema)

| Table | Fields | Notes |
|---|---|---|
| `Entitlement` | `key` (unique), `kind`, `label`, `description`, `group`, `display_order`, `default_value`, `is_active` | Rows are created and updated only by the registry sync. Admins can edit `label`, `description`, `display_order`. Keys removed from code become `is_active=False` and are not deleted. |
| `Tier` | `name`, `slug` (unique), `description`, `is_public`, `is_fallback`, `is_trial`, `grace_days` (default 7), `display_order`, `created_at`, `updated_at` | At most one `is_fallback=True` tier, enforced by a partial unique constraint. The fallback tier cannot be deleted. Deleting any tier in use is blocked (`PROTECT`). |
| `TierEntitlement` | `tier` FK, `entitlement` FK, `enabled` (feature), `limit` (nullable int; `NULL` = unlimited) | Unique on (`tier`, `entitlement`). Admin shows one row per active key, pre-filled. |
| `TenantSubscription` | `tenant` one-to-one, `tier` FK, `current_period_end` (date), `grace_until` (date, nullable), `billing_cycle` (`monthly`/`annual`, informational), `suspended_at` (nullable), `suspended_reason`, `updated_at` | One per tenant. |
| `TenantEntitlementOverride` | `tenant` FK, `entitlement` FK, `enabled`, `limit`, `expires_at` (nullable), `note` (required), `created_by` FK, `created_at` | Unique on (`tenant`, `entitlement`). An expired override is ignored and kept for history. |
| `SubscriptionEvent` | `tenant` FK, `action`, `details` (JSON: key names, old and new tier slug, dates; **no personal data**), `actor` FK, `note`, `created_at` | **Append-only.** `save()` refuses updates; admin has no change or delete permission. |
| `SubscriptionSettings` | single row: `upgrade_url`, `alert_days_before_end` (default 7) | Platform-wide values that admins can edit without a deploy. |

`Tenant.paid_until` and `Tenant.on_trial` stay in place, read-only in admin, marked deprecated. They are not removed in this cycle.

### Resolving effective values

For a tenant and key:

1. If the subscription is **expired** (see Lifecycle), use the fallback tier's value, then go to step 3.
2. Otherwise, if there is an override that has not expired, use it. If not, use the subscription tier's value.
3. If the tier has no value for the key, use the registry default.

Overrides do **not** apply while a store is expired. An admin who wants to keep something on for an expired store extends grace instead.

The public schema tenant is never gated. A tenant with **no subscription** gets the fallback tier's values (authorization defaults to deny) and appears on the admin alert list. An unknown key passed to `has_feature` / `get_limit` raises in tests and debug, and is treated as off or 0 in production.

**Caching:** the resolved values for a tenant are cached under `entitlements:v1:<schema_name>` for 5 minutes. The cache is cleared on save or delete of that tenant's subscription and overrides, and of any `Tier`, `TierEntitlement` or `Entitlement`. A tier change clears every tenant on that tier. The cache key always comes from the tenant the request was routed to (`connection.tenant`), never from request input.

## Subscription lifecycle

Status is **worked out from dates on every read**. No scheduled job is needed for correctness. `today` is the server's local date (the project runs with `USE_TZ = False`).

| Status | Rule | Effective tier |
|---|---|---|
| `suspended` | `suspended_at` is set | none: storefront and dashboard locked (below) |
| `trial` | tier `is_trial` and `today <= current_period_end` | the subscription tier |
| `active` | `today <= current_period_end` | the subscription tier |
| `grace` | `current_period_end < today <= grace_until` | the subscription tier |
| `expired` | after `grace_until` | the fallback tier |

`grace_until` defaults to `current_period_end + tier.grace_days` when the subscription is saved without one. An admin can set it directly through **Extend grace**.

**Suspended store:**
- The storefront returns a plain "store unavailable" page with HTTP status 503 and no store data.
- The dashboard only allows the Plan & usage page and logout.
- Suspension never deletes or changes store data. **Unsuspend** clears `suspended_at`.

### Platform admin alert list

A **Needs attention** block at the top of the admin index, also available as a filter on the subscription list, shows stores that:
- end within `alert_days_before_end` days,
- are in `grace`,
- are `expired` (on the fallback tier) and not suspended,
- have no subscription.

Each row shows the tenant name, tier, status, end date and grace date, and offers these actions:

| Action | Input | Result |
|---|---|---|
| Extend grace | new date (must be later than today) and a required note | sets `grace_until`, writes event `grace_extended` |
| Suspend | required reason | sets `suspended_at`, `suspended_reason`, writes event `suspended` |
| Unsuspend | required note | clears `suspended_at`, writes event `unsuspended` |
| Change tier / renew | tier, new period end, billing cycle | writes event `tier_changed` or `renewed` |

Bulk actions on the subscription list call the same functions and ask for the same input in a confirmation step.

## Enforcement

Every check goes through `resolver.py`. A feature that is off or a limit that is reached raises `FeatureDisabled` or `LimitReached`; the callers below turn that into the right response.

1. **Dashboard URLs:** `middleware.py` holds a code-defined map from URL namespace to key, for example `dashboard:dashboard_banners` → `dashboard.banners` and `dashboard:offers` → `dashboard.offers`. A request to a gated namespace whose feature is off gets the **upgrade page** with HTTP status 403. This covers Oscar's own dashboard apps without changing their code. The map is an allow-list check: a namespace not in the map is not gated by tiers, and staff-only rules still apply as today.
2. **Dashboard menu:** a context processor marks each `OSCAR_DASHBOARD_NAVIGATION` item whose URL is gated and off. The template shows it with a lock icon, and it links to the upgrade page.
3. **Limits:** a `pre_save` handler on `Product` (non-child), `Category` and `User` (when it becomes or is created as active staff) calls `check_can_create`. Only *creates* are checked; editing and deleting are always allowed. The check runs for every path that saves these models: dashboard forms, the PrestaShop and WooCommerce importers, admin and shell.
   - Dashboard forms catch `LimitReached` and show "You've reached your plan's limit of N products. Upgrade to add more." with the upgrade link.
   - Importers stop at the limit, finish cleanly and report how many items were imported and how many were skipped because of the limit.
   - Under concurrent creates the count can go over the limit by a few items. This is accepted; no lock is taken.
4. **Importers:** the import commands and the WooCommerce Celery task check `catalogue.import_*` before starting and refuse with a clear message.
5. **Payment gateways:** the checkout payment-method list leaves out gateways whose feature is off, and the payment step refuses a disabled gateway on the server side, even if it is posted directly.
6. **Custom domains:** the platform admin `Domain` form refuses a new non-primary domain over `domains.max_custom`.
7. **Branding:** the storefront base templates show the "Powered by" footer credit unless `branding.remove_powered_by` is on. Themes that lack the credit get it added.

Banners and navigation menus already set up keep showing on the storefront when their feature is off (only the editor is locked).

## Store dashboard: Plan & usage

New page under *Settings → Plan & usage* (`apps/dashboard/plan`), staff only, read-only:

- tier name, status, period end date, grace date if in grace;
- usage bars for every limit: current count, limit or "Unlimited", and a warning style at 80% or more;
- the list of features, on or locked, grouped as in the registry;
- an **Upgrade** button linking to `SubscriptionSettings.upgrade_url`, if set.

Dashboard-wide banner shown on every dashboard page:

| When | Message (wording to be finalised in the plan) |
|---|---|
| Any limit at 80% or more | "You've used 87 of 100 products on your plan." |
| Ends within `alert_days_before_end` | "Your plan ends on <date>." |
| `grace` | "Your plan ended on <date>. Features will be reduced on <grace date>." |
| `expired` | "Your plan has ended. Your store is on the <fallback> plan." |

Usage counts are computed when the page or banner renders, with a 60-second cache per tenant.

## Migration of existing stores

No existing store may lose anything because of this change. The migrations:

1. create the tables and sync the registry;
2. create two tiers:
   - **Legacy**: private, every feature on, every limit unlimited;
   - **Free**: `is_fallback=True`, with conservative values that admins review before go-live (proposed: COD on, other gateways off, 25 products, 10 categories, 2 staff users, 0 custom domains, other features off);
3. create a `TenantSubscription` for every non-public tenant on **Legacy**, with `current_period_end = paid_until`. Tenants whose `paid_until` is already in the past get a `current_period_end` 30 days after the migration instead, so no store falls back on deploy day. `grace_until` is `current_period_end` + 7 days in both cases. Each is written as a `migrated` event.

The migrations add rows only; they never delete or change existing data, and they can be reversed by dropping the new tables.

## Authorization

- Platform admin pages for tiers, subscriptions, overrides and events require a superuser or the `subscriptions.manage_subscriptions` permission. All admin actions use POST with CSRF.
- Store staff can only **read** their own store's plan and usage. There is no store-side endpoint that changes a tier, an override or a date.
- All lookups for store requests use `connection.tenant`; no view takes a tenant ID from the request.

## Audit and logging

- Every change to a subscription, override or tier value writes a `SubscriptionEvent` (append-only) and one log line on `primzel.audit`:
  `subscription_audit action=<action> keys=<sorted key names or -> tenant=<schema_name> actor_id=<id>`
- `LimitReached` and `FeatureDisabled` blocks are logged at info level with `key`, `schema` and `user_id` only.
- Logs never contain notes, reasons, email addresses or other personal data.

## Testing

Tests use obviously fake data (`ACME-TEST-001` tenants, `@example.test` addresses) and the project's `TenantTestCase`.

- **Resolver:** tier value, override precedence, expired override ignored, fallback when expired, overrides ignored when expired, registry default, missing subscription, unknown key, cache invalidation on each model change.
- **Status:** each status from dates, using fixed dates; `grace_until` default.
- **Guards:** product, category and staff-user creation blocked at the limit and allowed under it; edits and deletes are never blocked; child variants are not counted.
- **Middleware:** gated namespace blocked with 403 and the upgrade page; ungated namespace untouched; public schema never gated; suspended store gets 503 on the storefront and only the plan page in the dashboard.
- **Checkout:** a disabled gateway is hidden and refused when posted directly.
- **Importers:** stop at the limit and report skipped items; refuse to start when the feature is off.
- **Admin:** each action writes one event and one audit line, requires a note, and events cannot be edited or deleted.
- **Migration:** existing tenants end up on Legacy with nothing lost; tenants with a past `paid_until` are not expired on deploy day.

## Compliance notes

This changes authorization for store features and adds audit records. It should get a security review before merging. Affected control families: **AC-3** (access enforcement), **AC-6** (least privilege), **AU-2 / AU-12** (audit events), **AU-9** (protection of audit records: events are append-only), **CM-5** (who can change tier configuration).

## Out of scope

- Billing, payments, invoices and Stripe subscriptions.
- A public API or page that lists tiers for the marketing site (the `is_public` and `display_order` fields prepare for it).
- Self-service upgrades or downgrades by store staff.
- Storage quotas, order limits, theme gating.
- Removing `Tenant.paid_until` and `Tenant.on_trial`.
- Scheduled jobs or emails for expiry reminders.
