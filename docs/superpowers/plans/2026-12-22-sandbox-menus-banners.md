# Sandbox seeder: menus and banners — implementation plan

Spec: `docs/superpowers/specs/2026-12-22-sandbox-menus-banners-design.md`
Branch: `feat/sandbox-menus-banners` (from `master`)

## Tasks

1. **Scenarios** — `apps/sandbox/scenarios.py`: add `FLAT_PAGES`, `MENUS` (nested `items`, each with `label`,
   `link` = `('category'|'product'|'page'|'url', key)`, optional `image`, `visible`, `new_tab`, `minimal`,
   `purpose`) and `BANNERS` (slides with `heading`, `subheading`, `button_text`, `link`, `color`, `text_color`,
   `image`, `mobile_image`, `visible`, `starts_in_days`, `ends_in_days`, `minimal`, `purpose`).
2. **Shared image helper** — `png_bytes(label, color, size=(600, 600))` in `seeders/catalogue.py` gains a size
   argument (default unchanged).
3. **Link resolver** — `seeders/links.py`: `resolve_link(link, ctx)` returns the `LinkTargetMixin` fields for a
   scenario link, looking targets up among seeded rows only (`ACME-TEST Root` categories, `ACME-TEST-` UPCs,
   `/acme-test/` flat pages). Missing target → `None` (item skipped, manifest status `skipped`).
4. **`MenusSeeder`** — `seeders/menus.py`, `depends_on = ('catalogue', 'site')`:
   - flat pages: `update_or_create(url=...)`, attached to the store's Site rows;
   - menus: `update_or_create(title=...)`; items matched by (menu, parent, name) so re-runs update in place;
     treebeard `add_root` / `add_child`; seeded items not in the scenario are deleted;
   - item image generated only when empty;
   - primary rule from the spec; `menu.touch()` last so the storefront cache key changes;
   - `reset`: seeded menus (cascade items, files on commit) and `/acme-test/` flat pages.
5. **`BannersSeeder`** — `seeders/banners.py`, `depends_on = ('catalogue',)`:
   - banner `update_or_create(title=...)`; slug from the scenario, or `acme-test-<slug>` when another banner owns it;
   - slides keyed by `position` = index in the full scenario list (stable across profiles);
   - images generated only when empty; schedule relative to now;
   - `reset`: seeded banners (cascade slides, files on commit).
6. **Registration** — add both to `SEEDERS` (after `customers`), `SCENARIO_TABLES` in the command (dry run counts),
   Makefile help unchanged (uses `only=`).
7. **Tests** — `apps/sandbox/tests/test_seed_command.py` (`MenuBannerSeedTests`), cases listed in the spec.
8. **Verify** — run `apps.sandbox` tests in the dev container; seed the `acme_test` store; screenshot the
   Departments mega-menu, home slider (desktop and mobile widths), and the dashboard menu and banner editors.

## Run

```bash
make dev.seed schema=acme_test only=menus,banners
```

```bash
docker exec -w /src/backend/ com.oscar.store python3 manage.py test apps.sandbox
```
