---
name: new-theme
description: Create a new storefront theme for this platform (themes/<name>: theme.json, templates, static), validate it, preview it on a local store, and get it ready to publish. Use whenever someone wants a new theme, skin, look or storefront design, wants to copy or fork an existing theme such as Eggs or Classic into a new one, or asks how themes are structured, even if they don't say "theme". Not for editing an existing theme's pages (just edit it and bump its version) or for store-uploaded themes, which stores upload through the dashboard.
---

# Creating a storefront theme

Themes here are **signed, versioned packages**, not folders the app reads at runtime. A theme only reaches a store
after it is built, signed, published to the theme store, installed, approved, allowed for that store and made live.
`docs/themes.md` is the full reference; read its "Writing a theme" section if anything below is unclear.

## 1. Agree on the basics

Settle these with the user before creating files (ask only for what they haven't said):

- **Name**: 2-50 lowercase letters, digits, `-` or `_`, starting with a letter. It's permanent: packages, asset URLs
  and store pins all use it. Never `s<number>-…` (reserved for store uploads).
- **Display name** shown to store staff.
- **Starting point**:
  - *Minimal*: stock Oscar pages plus the theme's own stylesheet. Best when the user will design from scratch.
  - *Copy of an existing theme* (`themes/eggs` = Cartzilla / Bootstrap 4, `themes/localhost_db` = Classic): best when
    the new look is a variation. A copy keeps every page that theme already styles.
- **Tier**: `platform` (ours, the default) or `partner`. Store-tier themes are uploaded by stores, not made here.

## 2. Scaffold

From the repository root, on a branch cut from a freshly fetched `master`:

```bash
python3 .claude/skills/new-theme/scripts/scaffold.py <name> --display-name "<Display name>"            # minimal
python3 .claude/skills/new-theme/scripts/scaffold.py <name> --display-name "<Display name>" --from eggs  # copy
```

It refuses to overwrite and starts at version `1.0.0`. The minimal theme's `templates/oscar/layout.html` extends
Oscar's layout of the same name, adds `static/css/theme.css`, and includes the preview banner.

## 3. Build out the design

Keep these rules in mind; `theme build` enforces most of them, but knowing why saves round trips:

- **Template lookup** is theme → platform `templates/` → app and Oscar templates. A template with the same path as
  Oscar's replaces it; `{% extends "oscar/<same path>" %}` extends the next one down, so override blocks rather than
  copying whole files where you can.
- **Keep `{% include "themes/preview_banner.html" %}`** at the top of the `layout` block of the theme's base layout.
  Store staff preview a theme before making it live, and the banner is how they know only they can see it.
- **`template_tags`** must list every library any template `{% load %}`s, and only libraries in
  `THEME_ALLOWED_TAG_LIBRARIES` (`e_store_primzel/settings/themes.py`) are allowed. `{% debug %}` is never allowed.
- **Assets**: `{% theme_static "path/under/static" %}` for the theme's own files (served from a versioned URL),
  `{% static %}` only for platform and Oscar files. Allowed files: `templates/` (`.html`, `.txt`) and `static/`
  (css, js, images, fonts, `.less`, `.scss`). No Python, no symlinks; SVGs must not contain script. Don't load
  scripts or fonts from third-party CDNs: government and defence stores need data-residency sign-off for those.
- **Pages you don't override fall back to stock Oscar**, which uses Bootstrap 4 markup, Font Awesome icons and
  Oscar's own JS widgets. If the theme uses a different framework or icon set (as Eggs does), those pages render
  broken. Walk the main pages (home, category, product, basket, checkout, account, sign in, search, 404) and override
  what looks wrong.
- **Data in templates**: only fake values (`ACME-TEST …`). Never hard-code store names, prices or contact details.

## 4. Validate and preview

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py theme build themes/<name>
rm -f <name>-*.zip   # build writes the package to the repo root; don't commit it
```

Then preview on a local sandbox store. This publishes `<version>-dev.<n>` with the machine's dev key (local only),
installs, approves and **pins that store to the new theme**:

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py theme dev <name> --schema=<schema> --once
```

If stock Oscar pages show up completely unstyled locally, that store's static files were never collected into the
local S3 emulator (themes like Eggs don't use them, so it can go unnoticed). Collect them for that store:
`... manage.py collectstatic_schemas --noinput --schema=<schema>`.

Drop `--once` to republish on every save. Look at the pages in the browser, at desktop and phone widths. When done,
**pin the store back** to the theme it had, for example
`... theme dev eggs --schema=<schema> --once`, and tell the user you did.

## 5. Tests

The test runner publishes every folder in `themes/` automatically, so a broken theme breaks the suite. Run the theme
tests in their own database (two runs sharing one destroy each other):

```bash
docker exec -e POSTGRES_DB_NAME=<unique_name> -w /src/backend com.oscar.store \
  python3 manage.py test apps.themes --noinput
```

Add rendering tests for any page the theme changes meaningfully; `apps/checkout/tests/test_eggs_order_totals.py`
shows the pattern (render a template with a small context and assert on the HTML).

## 6. Hand-off and release

Commit the theme folder (not the zip), open the PR with screenshots of the main pages (fake data only), and tell the
user what happens after merge, because deploying the code alone changes nothing for stores:

1. Publish, install and approve on each environment (`setup-production.sh --publish-themes` does all three for every
   theme in `themes/`), or by hand:
   `theme publish themes/<name> --key <platform key> --key-id <key id>`, `theme install <name> 1.0.0`,
   `theme approve <name> 1.0.0`.
2. A platform admin allows the theme for the stores that may use it (Django admin, platform host).
3. Store staff preview it and make it live under Dashboard → Settings → Storefront theme.

Every later change to the theme needs a **new `version`** in `theme.json`: a published version can never be
overwritten, and republishing the same number is refused.
