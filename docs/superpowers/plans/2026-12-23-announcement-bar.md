# Configurable announcement bar (eggs top bar) — implementation record

Spec and plan: [issue #79](https://github.com/Primzel/ecom-platform/issues/79)
Branch: `feat/announcement-bar` (from `master`)

## What was built

- **App `apps.dashboard.announcements`** (label `announcements`, tenant app).
  - `AnnouncementBar`: one row per store, always `pk=1` (check constraint `announcement_bar_single_row`):
    `show_messages`, `autoplay`, `interval_seconds` (3–15), `style` (`dark` / `light` / `brand`), `needs_review`.
  - `AnnouncementMessage(LinkTargetMixin)`: `text` (≤120, one line), optional link (category, product, page or URL,
    validated by `validate_menu_url`), `is_visible`, `starts_at` / `ends_at`, `position`. At most 10 per store.
  - Migration `0002_copy_theme_messages` gives every store (and every new store) the three messages the theme used
    to hardcode, flagged `needs_review`; the dashboard asks staff to check them. Rollback deletes only an
    unreviewed bar.
- **Dashboard**: Settings → Announcement bar (`/dashboard/announcement-bar/`). One page, one Save: settings card,
  ordered message list (drag or arrows, inline text, visibility switch, link and schedule panel), live preview
  (desktop / mobile, rotates like the storefront). The JSON save replaces settings and the whole ordered list in
  one transaction under the version check (409 on a stale version). Store settings links to it.
- **Storefront**: `{% get_announcement_bar %}` in `templates/eggs/templates/oscar/partials/nav_accounts.html`
  replaces the hardcoded carousel. 0 live messages: no markup; 1: plain text; 2+: the theme's tiny-slider with
  `autoplay` / `autoplayTimeout` from the settings (options built with `json.dumps`). Shown on phones too (one line,
  ellipsis, no arrows). `announcements/topbar.js` turns rotation off under `prefers-reduced-motion`. Styles in
  `templates/eggs/static/oscar/css/announcement-bar.css` (brand style: white on the theme accent).
- **Sandbox**: `AnnouncementsSeeder` (`only=announcements`) seeds seven ACME-TEST messages before the store's own
  (category link, external link, XSS text, long unicode text, hidden, scheduled, ended). It never removes the
  store's messages to make room; reset deletes only `ACME-TEST` messages.

## Decisions made while building

- **Cache across workers.** The cache is per process (LocMemCache per gunicorn worker), so deleting the key after a
  save only cleared the worker that saved. The storefront copy is labelled with the bar's `updated_at` instead:
  each page reads it (one primary-key query) and rebuilds the copy when it changed. Every write bumps it (the
  editor's save and the seeder both save the bar). The copy also expires after 5 minutes, so a link target made
  private elsewhere stops being linked.
- **Arrows.** The theme draws carousel arrows 2.2rem outside the carousel; the carousel is capped at 32rem and
  centred so they stay next to the text, and hidden on phones.
- **Not gated** by subscription tier (decision 2 in #79).

## Security notes

Staff only at the view and service layers; messages are plain text, autoescaped; URLs go through
`validate_menu_url` and again through `get_link_url` at render; audit lines (`announcement_bar_audit`) carry field
names, user id and schema only, never text or URLs. Tables are per schema; the cache key includes the schema.
Control families: AC-3, AU-2 / AU-12, SI-10.

## Tests

`apps/dashboard/announcements/tests` (models, services, views, storefront template, migration) and
`apps/sandbox/tests/test_seed_announcements.py`.
