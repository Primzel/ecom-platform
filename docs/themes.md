# Storefront themes

Storefront themes are **signed, versioned packages**, loaded from a **theme store** outside the app image. Each store
is **pinned to an exact version**. You can install a theme, switch a store to it and roll it back without a rebuild or
a restart.

Design: `docs/superpowers/specs/2026-12-24-external-themes-design.md`.

## How it fits together

```
themes/<name>/            source: theme.json, templates/, static/
   │  manage.py theme publish   (CI with the platform key; the dev loop with your dev key)
   ▼
THEME_STORE               <name>/<version>/package.zip + .sig    (immutable)
   │  install (verify) → approve → allow for a store → the store picks it (or a platform admin pins it)
   ▼
THEME_CACHE_DIR           one verified, unpacked copy per version on each instance
   ▼
templates                 theme → platform templates/ → app templates
{% theme_static %}        THEME_ASSET_URL + <name>/<version>/<path>
```

## Writing a theme

`themes/<name>/theme.json`:

```json
{
  "schema": 1,
  "name": "eggs",
  "version": "1.1.0",
  "display_name": "Eggs",
  "author": "Platform Team",
  "tier": "platform",
  "platform": ">=0.1,<1",
  "parent": null,
  "template_tags": ["i18n", "static", "theme_tags", "menu_tags"],
  "preview": null
}
```

- Use `{% load theme_tags %}` and `{% theme_static "path/under/static" %}` for the theme's own files. `{% static %}`
  is for platform and Oscar files only.
- `template_tags` must list every library the templates load. Only libraries in `THEME_ALLOWED_TAG_LIBRARIES` are
  accepted, and `{% debug %}` is never allowed.
- Only these files are accepted: `templates/` (`.html`, `.txt`) and `static/` (css, js, images, fonts, `.less`,
  `.scss`). Python files, symlinks and SVGs containing script are rejected.
- Bump `version` for every release. A published version can never be overwritten.

Check a theme locally: `python3 manage.py theme build themes/<name>`. CI runs the same check
(`.github/workflows/themes-validate.yml`).

## Dev loop

```bash
make dev.themes                         # first time: publish, install and pin every theme in themes/
make dev.theme name=eggs schema=<schema> # then: edit themes/eggs, save, reload the page
```

The first run creates a per-machine dev signing key at `~/.config/primzel/theme-dev-key` (permissions 0600, outside the
repo). It is trusted only while `THEME_TRUST_DEV_KEY` is on, which needs `DEBUG`. Each save publishes
`<version>-dev.<n>`. Signature checks stay on in every environment.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `THEME_STORE` | `file://<repo>/.theme-store` | `file:///path` or `s3://bucket/prefix[?endpoint=http://host:port]` |
| `THEME_CACHE_DIR` | `<repo>/.theme-cache` | Local disk on each instance (EBS, `emptyDir`, a VPS disk) |
| `THEME_ASSET_TARGET` | `cache` | `cache` (dev), `file:///var/www/theme-assets` (nginx) or `s3://bucket/prefix` (CDN) |
| `THEME_ASSET_URL` | `/theme-assets/` | Public URL of the asset target |
| `THEME_SERVE_ASSETS` | `DEBUG` | Django serves `/theme-assets/` from the cache (dev and test only) |
| `THEME_TRUSTED_KEYS` | `{}` | JSON: `{"<key_id>": {"public_key": "<base64>", "tier": "platform"\|"partner"}}` |
| `THEME_TRUST_DEV_KEY` | `DEBUG` | Trust this machine's dev key (dev only) |

S3 credentials come from boto3's normal credential chain (environment, instance role, IRSA). They never go in the URL.

### Deployment examples

| Deployment | `THEME_STORE` | `THEME_ASSET_TARGET` / `THEME_ASSET_URL` |
|---|---|---|
| Single VPS | `file:///srv/themes` | `file:///var/www/theme-assets` / `/theme-assets/` (nginx) |
| EC2 fleet | `file:///mnt/efs/themes` or `s3://…` | `file:///mnt/efs/theme-assets` / `/theme-assets/` |
| Kubernetes | `s3://…` (MinIO, AWS, GCS…) | `s3://…` / `https://<cdn-host>/theme-assets/` |
| Air-gapped install | `file://` on a mounted volume | `file://` / `/theme-assets/` |
| Local and LocalStack | `s3://themes-dev?endpoint=http://com.localstack.s3:4566` | `cache` |

**Before you turn on a CDN or bucket asset target for any government or defence store,** get data-residency
sign-off. The folder target needs none.

Run `python3 manage.py theme warm` before the app server starts (docker-compose does this). It fills the cache with
every pinned version, so first requests don't wait for a download.

## Operations

```bash
python3 manage.py theme keygen --key-id platform-2027 --tier platform --out /secure/platform.pem
python3 manage.py theme publish themes/eggs --key /secure/platform.pem --key-id platform-2027
python3 manage.py theme install eggs 1.1.0
python3 manage.py theme approve eggs 1.1.0
python3 manage.py theme migrate-legacy     # one-off at cutover: pin stores still on Tenant.template_dir_name
```

- **Platform admins** (Django admin on the platform host): install from the store, approve or revoke versions, and
  choose which themes each store may use. A version can't be revoked while any store is pinned to it.
- **Store staff** (Dashboard → Settings → Storefront theme): preview (only they see it), make a version live, or go
  back to the previous version.
- Every change is written to the `primzel.audit` log (`themes_audit action=…`), with names, versions, schema and user
  id only. Commands log `user_id=None`.

## Rollout (release 1)

1. Publish `eggs@1.0.0` and `localhost_db@1.0.0` to each environment's store, signed with the platform key, before
   deploying.
2. Deploy. Run `theme install` and `theme approve` for both. Stores keep rendering through the legacy
   `template_dir_name` fallback.
3. Run `theme migrate-legacy`, which gives every such store an exact pin.
4. Add the nginx `location /theme-assets/` (see `nginx/conf.d/default.conf`) or set up the CDN.

To roll back, redeploy the previous image: it still contains the themes, and `template_dir_name` is unchanged.
