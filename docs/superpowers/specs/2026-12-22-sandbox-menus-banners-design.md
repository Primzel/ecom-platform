# Sandbox seeder: navigation menus and banners — design

Date: 2026-12-22
Builds on: `seed_sandbox` (#66)

## Problem

`manage.py tenant_command seed_sandbox` fills a store with ACME-TEST products, stock, payments, shipping and
customers, but not with navigation menus or banners. A freshly seeded sandbox store therefore has an empty
"Departments" mega-menu and no home-page slider, so the menu editor (#48/#49), the banner editor (#50/#51) and
their storefront rendering cannot be tested without building that data by hand.

## Goal

Two new seeders, `menus` and `banners`, that create obviously fake, labelled data covering every rendering case
of the storefront menu (`{% menu_tree %}`) and banner (`{% render_banner %}`), using the same conventions as the
existing seeders:

- declarative scenarios in `apps/sandbox/scenarios.py`; adding a case is a new row, not new code;
- idempotent: a second run changes no row counts and regenerates no files;
- `--profile minimal` seeds a small subset (one working menu, one live slide);
- `--reset --yes` deletes only ACME-TEST rows (and their files, after commit);
- everything listed in the manifest with the case it exercises.

## Non-goals

- No changes to the menu or banner models, services, editors or theme templates.
- No storefront fixes; cases that show a bug are recorded, not fixed here.

## Ownership and safety rules

| Rule | Why |
|---|---|
| Seeded rows are identified by an `ACME-TEST` title prefix (menus, banners) or `/acme-test/` URL (flat pages). | Reset must never touch a store's own data. |
| The seeded main menu becomes primary only if the store has no primary menu, or its primary menu is a seeded one. Otherwise it is seeded but not primary, and the manifest says `not primary`. | Seeding must not take over a store's real navigation. |
| The seeded home slider takes slug `main-banner` (the eggs theme's placement) only if no other banner owns that slug. Otherwise it gets `acme-test-main-banner` and the manifest says `slug taken`. | Same: never replace a store's own banner. |
| Rows are written with the ORM, like the other seeders, inside the command's per-seeder transaction; the menu/banner audit log (`primzel.audit`) is not written. | Seeding is test-data setup, not a staff edit; the command itself is limited to DEBUG/sandbox by `guards`. |
| Link targets are only seeded ACME-TEST categories, products, flat pages and `https://example.test/` URLs. | No real data. |
| Images are generated PNGs (Pillow), uploaded once; re-runs keep the stored file. | Idempotence; no storage growth on re-runs. |

`reset` never deletes `Site` rows or the plan (unchanged). Deleting a seeded menu cascades to its items; deleting
a seeded banner cascades to its slides; image files are removed with `transaction.on_commit`, so a cancelled reset
keeps them.

## Dependencies

- `menus` depends on `catalogue` (link targets) and `site` (the flat page is attached to the store's Site rows).
- `banners` depends on `catalogue`.

## Scenarios

### Menus

`ACME-TEST Main menu` (primary, see rules above), at most 3 levels (`MAX_DEPTH`):

| Item | Links to | Exercises | Minimal |
|---|---|---|---|
| Clothing (image) | category Clothing | Top-level column with mega-menu image | yes |
| └ Hoodies | category Hoodies | Second level | yes |
| &nbsp;&nbsp;└ ACME-TEST Hoodie | product ACME-TEST-HOODIE | Third level, product link | yes |
| └ T-Shirts | category T-Shirts | Sibling ordering | |
| Grocery (image) | category Grocery | Second column with image | yes |
| └ Eggs | category Eggs | Category link | yes |
| └ Standard product | product ACME-TEST-STD-001 | Product link | yes |
| Help | URL `/` | Column without image | |
| └ About | flat page `/acme-test/about/` | Flat page link | |
| └ External (new tab) | URL `https://example.test/` | `target="_blank" rel="noopener"` | |
| Hidden item → child | URL `/` | Hidden item and its whole subtree are skipped | |
| Broken: hidden category | category Hidden category | Non-public target: item skipped, editor shows broken | |
| Broken: private product | product ACME-TEST-STD-PRIVATE | Non-public product: item skipped | |
| XSS label | URL `/` | Label is escaped | |
| Long unicode label (150 chars) | URL `/` | Wrapping, RTL, emoji | |

`ACME-TEST Secondary menu` (never primary, one item): only the primary menu reaches the storefront.

### Banners

`ACME-TEST Home slider` (slug `main-banner`, shown on the eggs catalogue page):

| Slide | Exercises | Minimal |
|---|---|---|
| Live, button → category Eggs, desktop + mobile image | Happy path, `<picture>` mobile source | yes |
| Live, button → product ACME-TEST-HOODIE, dark background / white text | Colours, product link | |
| Live, heading only, no button | No-button layout | |
| Live, button → `https://example.test/` | External URL | |
| Live window (started yesterday, ends in 30 days) | Schedule within window is live | |
| Hidden | Not shown | |
| Scheduled (starts in 30 days) | Not shown yet | |
| Ended (ended yesterday) | Not shown any more | |
| No image | Not shown; editor status "no image" | |
| Button → private product | Broken link: slide shows without a working link | |
| XSS heading and subheading | Output encoding | |

Schedule dates are relative to the run time, so every run restores the intended state.

`ACME-TEST Unplaced banner` (slug `acme-test-unplaced`, one live slide): the dashboard shows no placement badge
and the theme never renders it.

## Testing

Tests in `apps/sandbox/tests/test_seed_command.py`:

- full seed creates both menus, the tree shape, every slide, the flat page; storefront helpers
  (`build_nav_tree`, `live_slides`) return exactly the visible items/live slides;
- minimal profile is a subset and every minimal row points at a minimal target;
- second run changes no counts and regenerates no image files;
- an existing non-seeded primary menu / `main-banner` banner is left alone (manifest says so);
- reset deletes only seeded menus, banners and flat pages; non-seeded ones survive.

## Finding while building this

A menu item label of 255 characters or fewer can still fail to save: the slug is generated by transliterating the
label, and non-Latin text expands (100 CJK characters → a 500-character slug), so the insert fails with
`value too long for type character varying(255)`. Staff hit this in the menu editor too. The seeded long label is
therefore 150 characters; the fix (truncate the generated slug) is a separate change.

## Compliance notes

No change to authN/authZ, crypto, audit logging or tenant isolation: all writes go through the tenant's schema
connection the command already runs on (django-tenants `tenant_command`), and the command's guards
(DEBUG / `SANDBOX_SEED_ALLOWED`, non-public schema, allowed DB hosts) are unchanged. Data is synthetic
(ACME-TEST, `example.test`). Relevant control families for reviewers: CM-6 (configuration of test environments),
SI-10 (XSS cases exercise output encoding).
