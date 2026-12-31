# Primzel E-Commerce Platform

![Migration Checker](https://github.com/Primzel/ecom-platform/actions/workflows/migrations-checker.yml/badge.svg)

Django + django-oscar multi-tenant e-commerce platform deployed on AWS ECS Fargate.

---

## Local Development

### Prerequisites

- Docker & Docker Compose
- Python 3.x + virtualenv

### Setup

```shell
virtualenv -p python3 .env
source .env/bin/activate
pip install -r requirements
```

### Run locally

```shell
docker-compose up
```

Services started: Django (gunicorn), PostgreSQL, Redis, LocalStack S3, Stripe CLI.

### One-command setup

```shell
make dev.setup                                   # build + start stack, wait for DB, run migrate_schemas, install themes
make dev.setup schema=<schema> email=<email>     # also populate countries, collectstatic, create superuser
```

Local settings live in `.local.env` (git-ignored, created from `.local.env.example` on first run):
`LOCAL_STORAGE` (`filesystem` or `s3` via LocalStack), `LOCALSTACK_AUTH_TOKEN`, `S3_CORS_ORIGINS`,
and host port overrides. Both the web and LocalStack containers read this file.

#### LocalStack S3 (`LOCAL_STORAGE=s3`)

- On start, `localstack/ready.d/01-create-buckets.sh` creates the bucket and sets a read-only
  (GET/HEAD) CORS rule so the site can load fonts and other assets from the bucket.
- Allowed origins come from `S3_CORS_ORIGINS` (comma-separated; default
  `http://localhost:8081,http://127.0.0.1:8081`). Add any other tenant hostname you browse locally,
  then recreate LocalStack: `docker compose up -d --force-recreate localstack`.
- `make dev.wait_for_localstack` (and so `dev.collectstatic.all`) fails fast if that init script
  errored, instead of uploading into a missing bucket. Check `docker logs localstack`.
- `dev.collectstatic.all` prints the end of the failing tenant's output when collectstatic fails.

### Useful make commands

```shell
make dev.up / make dev.down                # Start / stop the stack in the background
make dev.up.run                            # Start the stack in the foreground (logs in the terminal)
make dev.collectstatic.all                 # Re-upload static files for all tenants (LOCAL_STORAGE=s3, after LocalStack restarts)
make dev.migrate                          # Run migrate_schemas
make dev.makemigrations                   # Generate migrations
make dev.collectstatic schema=<schema>    # Collect static files
make dev.create_superuser email=<email> schema=<schema>
make dev.web.shell                        # Shell into web container
make dev.postgres.shell                   # psql shell
```

### Sandbox test data

One command fills a store with labelled, obviously fake `ACME-TEST` data for every product, stock,
payment and shipping case, so you can test checkout without building data by hand
([issue #65](https://github.com/Primzel/ecom-platform/issues/65), full scenario list in the
[wiki](https://github.com/Primzel/ecom-platform/wiki/Sandbox-test-data)).

```shell
make dev.seed schema=<schema>                        # everything (profile=full)
make dev.seed schema=<schema> profile=minimal        # one item per case, for quick smoke runs
make dev.seed schema=<schema> only=payments,shipping # a subset (dependencies are added)
make dev.seed schema=<schema> args="--dry-run"       # show what would be seeded
make dev.seed schema=<schema> args="--reset --yes"   # delete seeded rows only, then seed again
```

| Area | What you get |
|---|---|
| Catalogue | Apparel, grocery, digital (no shipping), service (no stock tracking) and a "kitchen sink" class with every attribute type; every product option type; a 3-level category tree incl. empty and hidden categories |
| Products | Happy path, no image, five images, not public, no stock record, long/unicode/RTL text, an XSS title (checks escaping), recommended products; variant parents: cheapest variant sold out, all in stock, all sold out, single variant, a hidden variant, variants found by search |
| Stock | In stock, low stock, out of stock, fully and over-allocated, two partners, no price, 0.00, 0.01 and 99999.99 |
| Payments | COD, COD with fee, Stripe (USD), Stripe JPY (zero-decimal, inactive), PayPal, Easypaisa (inactive unless `EASYPAISA_ENDPOINT_URL` points at the provider sandbox, see #72), an inactive method |
| Shipping | Free, flat, per item, order + item, free over 50.00, domestic-only and international-only |
| Users | `customer@example.test` (two addresses), `customer-noaddr@example.test`, `staff@example.test` (payment dashboard permissions) |
| Announcement bar | Top bar messages (`only=announcements`): a category link, an external link, an XSS text (checks escaping), long unicode/RTL text, and hidden, scheduled and ended messages; placed before the store's own messages, which are never removed |

- **Idempotent.** Everything is matched on its `ACME-TEST` key, so re-running restores the scenario state
  and creates no duplicates. A table of what was seeded and what each item tests is printed at the end.
- **Gateway keys.** Put sandbox keys in `.local.env` (`SEED_STRIPE_TEST_*`, `SEED_PAYPAL_SANDBOX_*`,
  `SEED_EASYPAISA_SANDBOX_*`; see `.local.env.example`). Without them those methods are seeded inactive
  with `_FAKE_` placeholders and only COD shows at checkout. Live-looking keys (`sk_live_`, `pk_live_`, ...)
  are refused. Keys are stored encrypted and never printed.
- **Passwords.** Seeded users get `SEED_USER_PASSWORD`, or a generated password printed once.
- **Plan.** The store is put on the non-public `legacy` tier (every gateway on, no limits) through the
  subscriptions service, so the change is recorded as a subscription event.
- **Site.** A `django.contrib.sites` row is added for the store's own domains if missing; without one a new
  store cannot place orders ("Site matching query does not exist").
- **Reset** deletes only seeded rows (by `ACME-TEST` key and `@example.test` email). Your own products, payment
  methods and orders stay; orders placed by seeded users are kept but lose their user link. Shared gateway rows,
  Site rows and subscription history are never deleted.
- **Safety.** It refuses to run unless `DEBUG` is on or `SANDBOX_SEED_ALLOWED=true`, on the public schema,
  on a schema outside `SANDBOX_SEED_SCHEMAS` (when set), and on a database host outside `SANDBOX_SEED_DB_HOSTS`
  (default: local docker only). Never set `SANDBOX_SEED_ALLOWED` in production.

To seed a fresh store, create it first (for example `acme_test` at `acme-test.localhost`), then run
`make dev.tenant_setup schema=acme_test` and `make dev.seed schema=acme_test`. The seeded banners, announcement
bar and footer are placed for the eggs theme: allow and pin it for the store (**Storefront themes** in the platform admin),
or create the store with `template_dir_name='eggs'` and run `make dev.themes`.

### Storefront themes

Themes live in `themes/<name>/` (`theme.json` plus `templates/` and `static/`) and are not baked into the image:
they are built into signed packages, published to a theme store, and each store is pinned to an exact version.
Full guide: [docs/themes.md](docs/themes.md).

```shell
make dev.themes                          # publish, install and approve every theme in themes/; pin stores that use template_dir_name
make dev.theme name=eggs schema=<schema> # dev loop: save a file in themes/eggs, reload the page (Ctrl-C to stop)
```

- **Platform admins** install, approve, revoke and allow versions in the Django admin on the platform host
  (**Storefront themes**). **Store staff** preview a version (only they see it), make it live, or go back to the
  previous one at **Dashboard > Settings > Storefront theme**.
- A store with no pin falls back to its `template_dir_name`, using the newest approved version of that theme.
  A store with neither renders the default templates.
- `make dev.themes` signs with a per-machine dev key (`~/.config/primzel/theme-dev-key`), trusted only while
  `DEBUG` is on. Signature checks are never turned off.
- After pulling these changes, run `make dev.migrate` and then `make dev.themes`.

### Navigation menus

Staff manage the store's navigation at **Dashboard > Navigation menus** (`/dashboard/menus/`):
a drag-and-drop tree (up to 3 levels, keyboard moves too), items linking to a category, product,
flat page or URL, optional item images (used by themes with a mega-menu) and a live preview.
The menu marked **Primary** is shown in the storefront nav bar.

After pulling these changes, run `make dev.migrate` and re-upload static files
(`make dev.collectstatic.all`) so the editor's scripts are served when `LOCAL_STORAGE=s3`.

### Import products from PrestaShop

Imports categories, products, price, stock and images from a PrestaShop shop into one tenant,
through either API:

- **Admin API (PrestaShop 9, OAuth2)**: create an API client in Advanced Parameters > Admin API
  with the scopes `product_read` and `category_read`, then export its credentials:
  `export PRESTASHOP_CLIENT_ID=<id> PRESTASHOP_CLIENT_SECRET=<secret>`
- **Webservice (legacy)**: create a key in Advanced Parameters > Webservice with GET access to
  `products`, `categories`, `stock_availables` and `images`: `export PRESTASHOP_WS_KEY=<key>`

The Admin API is used when both client variables are set (force one with `args="--api webservice"`).

```shell
make dev.import.prestashop schema=<schema> host=https://shop.example.com args="--dry-run"
make dev.import.prestashop schema=<schema> host=https://shop.example.com
```

- Products are matched on the PrestaShop reference (or `PS-<id>` when empty), so re-runs update
  title, description, visibility, categories, price and stock instead of duplicating.
- Images are downloaded only for products that have none yet; `--skip-images` skips them.
- Prices are PrestaShop's tax-excluded base price, in `--currency` (default `OSCAR_DEFAULT_CURRENCY`).
- Combinations (variants) are not imported; each product becomes one standalone product.
- Other options: `--locale` (Admin API, e.g. `en-US`), `--language` (Webservice language id),
  `--partner`, `--product-class`, `--limit`. See `--help`.
- The command refuses to run in the public schema; it only writes to the `--schema` tenant.
- Categories the shop cannot return (some shops answer HTTP 500 for the hidden Root category)
  are skipped with a warning instead of stopping the import.
- Credentials are read from the environment only and never printed or logged.

| Error | Meaning |
|---|---|
| `HTTP 401` on `/api/...` | Webservice key wrong, disabled, or the server strips the auth header |
| `Admin API token request failed ... invalid_client` | Wrong client ID / secret |
| `HTTP 403: the API client needs the ... scopes` | Add `product_read` and `category_read` to the API client |

---

## Outgoing email (SMTP)

With `EMAIL_BACKEND=apps.mail.backends.TenantMailBackend` the mail server is chosen each time a connection opens, in
this order:

1. **The store's own server:** store dashboard → Store settings → **Email server** ("Use my own mail server"). Only
   store superusers and staff with the `settings.change_mail_server` permission see and change it.
2. **The platform default:** **Platform admin → Mail server** on a `PLATFORM_ADMIN_HOSTS` host (platform superusers
   only), with a default From address.
3. **The environment:** `EMAIL_HOST` etc. (Django's `localhost` default counts as not set).
4. **None:** sending raises `MailNotConfigured` instead of trying `localhost:25`.

Both pages have a **Send test email** button that tests the saved settings and sends to your own address.

Checks on a store's own server, on save and again at every connection: port 25, 465, 587 or 2525; STARTTLS or SSL/TLS
only, with a certificate verified against the host name; every address the host resolves to must be public (no
loopback, private, link-local, CGNAT, multicast or reserved ranges, including IPv4 inside IPv6); the socket connects to
the address that was checked; 10-second timeout. The platform default gets the same port, TLS and timeout rules but
may use a private address (a relay on your own network).

Passwords are write-only (pages show only "password saved") and encrypted under `MAIL_SECRET_KEYS`, comma-separated
Fernet keys separate from `PAYMENT_SECRET_KEYS`; the first key encrypts. To rotate: set `MAIL_SECRET_KEYS=<new>,<old>`,
run `manage.py rotate_mail_secrets`, then set only `<new>` and run `manage.py rotate_mail_secrets --dry-run`; if it
completes, remove `<old>`. System check `mail.W001` (run with `--database default`) warns when the backend is active, a
password is stored and the keys are missing. Audit lines (`mail_audit` on `primzel.audit`) name fields and exception
classes only, never values, hosts or addresses.

The AWS (ECS) deployment is unchanged: its default `EMAIL_BACKEND` stays the console backend.

## Single-server install (Ubuntu)

`deploy/ubuntu/setup-production.sh` installs the platform on one Ubuntu 22.04/24.04 server, using a PostgreSQL that
is already on it. It sets up gunicorn, Celery (worker, themes worker, beat), Redis, ClamAV and systemd units, and adds
one nginx site (an nginx that is already installed is kept, and its other sites are left alone). It makes no AWS calls.

```shell
sudo ./deploy/ubuntu/setup-production.sh --domain shop.example.com --admin-host admin.example.com \
     --letsencrypt-email ops@example.com
```

- Run it from a checkout on the server. Re-running it is how you deploy a new version: each run builds a new release
  under `/opt/primzel/releases/`, migrates, and switches `/opt/primzel/current` to it.
- Secrets are generated once into `/etc/primzel/` (root only) and never regenerated. Back that folder up: without
  `PAYMENT_SECRET_KEYS`, stored gateway secrets cannot be read, and without `MAIL_SECRET_KEYS` (in `app.env`), stored
  mail server passwords cannot be read.
- New installs send email through `apps.mail.backends.TenantMailBackend`: set the mail server in **Platform admin →
  Mail server**, or set `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` /
  `EMAIL_USE_SSL` and `DEFAULT_FROM_EMAIL` in `/etc/primzel/app.env`. An existing `EMAIL_BACKEND` there is kept. See
  [Outgoing email](#outgoing-email-smtp).
- `sudo primzel-manage <command>` runs `manage.py` with the production settings.
- `--help` lists every option (storage, database, firewall, theme publishing).
- ClamAV downloads signatures from public mirrors: government and defence stores need egress sign-off or a private
  mirror first.

### Adding a store

`deploy/ubuntu/add-store.sh` adds a store to a server set up this way: its database schema, domains, theme (the newest
approved version, pinned through the audited theme service), optional plan and owner account, `ALLOWED_HOSTS`, and the
store's own nginx file.

```shell
sudo ./deploy/ubuntu/add-store.sh --schema acme_test --name 'ACME-TEST Store' \
     --domain acme-test.example.com --theme eggs --owner-email owner@example.test
```

- Everything is checked first (names, theme, plan, custom domain limit of the plan, domains already used by another
  store or nginx site, certificate coverage); `--dry-run` stops after the checks.
- The nginx file, `primzel-store-<schema>` in `sites-available/` (or `conf.d/`), holds only the store's host names and
  includes the shared snippets `setup-production.sh` writes to `/etc/nginx/snippets/primzel-*.conf`. It is only ever
  written over if the script wrote it, and a config that fails `nginx -t` is put back.
- Re-running for the same store is safe: missing parts are added, its theme and plan are left as they are.
- `--owner-email` makes a store superuser; Django asks for the password, which never goes on the command line.
- A store on its own domain (not covered by the server's certificate) gets its own with `--tls-cert FILE --tls-key FILE`,
  for example a Cloudflare Origin Certificate made in that domain's zone. It must name every store domain; nginx picks it
  by SNI, and re-runs keep it.
- The Cloudflare tunnel route (or DNS) for the new domain and removing a store stay manual steps.
- Servers installed before this script: re-run `setup-production.sh` once to write the snippets and
  `/etc/primzel/nginx.env`.

---

## AWS Deployment

### Prerequisites

- AWS CLI configured with sufficient IAM permissions (see below)
- Docker with `linux/amd64` build support
- `jq` installed

### Repository / file structure

```
build.sh                                  # Build and push Docker image to ECR
deploy.sh                                 # Deploy CloudFormation stacks
VERSION                                   # Current version (e.g. 0.1.1)
cloudformation/
  infrastructure.yml                      # VPC, RDS (optional), Redis, ALB, ECS cluster, IAM
  task-definitions.yml                    # ECS task definitions (web, celery-worker, celery-beat)
  service.yml                             # ECS services and auto-scaling
  parameters/
    dev/infra.json                         # Dev infrastructure parameters
    dev/task-definitions.json             # Dev task sizing parameters
    dev/service.json                       # Dev service scaling parameters
    stage/infra.json
    stage/task-definitions.json
    stage/service.json
    production/infra.json
    production/task-definitions.json
    production/service.json
```

Stacks are deployed in order: `infra` → `task-definitions` → migrations → `service`. This guarantees migrations run against the new image before any traffic-serving tasks start.

### Storefront themes on AWS

Themes are not in the image, and the task definitions don't set the `THEME_*` variables yet. Before deploying a
release that includes the theme store to an environment, follow **Rollout** in [docs/themes.md](docs/themes.md):
set `THEME_STORE` (an `s3://` bucket for ECS), `THEME_TRUSTED_KEYS` and an asset target, and publish, install and
approve the themes. Until then, stores render the default templates. A CDN or bucket asset target needs
data-residency sign-off for government and defence stores first.

### Environment differences

| | dev | stage | production |
|---|---|---|---|
| RDS | external (via `ExistingDBEndpoint`) | external (via `ExistingDBEndpoint`) | t3.medium, Multi-AZ, provisioned |
| Redis | t3.micro, single node | t3.small, single node | t3.medium, primary + replica |
| NAT Gateway | 1 | 1 | 1 per AZ |
| Fargate capacity | SPOT | SPOT | on-demand |
| Web tasks | 0 min / 1 max | 1 min / 3 max | 2 min / 10 max |
| Gunicorn workers | 2 | 2 | 4 |

### Database configuration

RDS is only provisioned for production by default. For dev and stage, point the deployment at an existing PostgreSQL instance:

**`cloudformation/parameters/dev/infra.json`**
```json
{
  "ExistingDBEndpoint": "my-postgres.example.com",
  "ExistingDBSecretArn": "arn:aws:secretsmanager:us-east-2:ACCOUNT:secret/my-db-secret"
}
```

The secret must have `username` and `password` keys. For dev you can create a Secrets Manager secret manually and paste the ARN here.

To provision RDS for dev or stage (e.g. for a more production-like test), pass `--force-rds`:

```shell
./deploy.sh stage --stack infra --force-rds
```

### build.sh

Builds the Docker image and optionally pushes to ECR. The default tag is `<version>-<git-sha>` derived from the `VERSION` file and current commit.

```shell
./build.sh <env> [--push] [--tag <tag>] [--no-cache]

# Examples
./build.sh dev --push
./build.sh production --push --tag v1.2.0
```

After a successful push the tag is saved to `.last-build-tag` and picked up automatically by `deploy.sh`.

### deploy.sh

Deploys or updates CloudFormation stacks.

```shell
./deploy.sh <env> [options]
```

| Flag | Description |
|---|---|
| `--stack infra` | Deploy VPC / RDS / Redis / ALB / ECS cluster only |
| `--stack app` | Deploy task definitions and services only |
| `--stack all` | Deploy both (default) |
| `--tag <tag>` | Image tag to deploy (defaults to `.last-build-tag` or `<version>-<git-sha>`) |
| `--create-db` | Create the `primzel_store` database on RDS (run once after first infra deploy) |
| `--run-migrations` | Run `manage.py migrate_schemas` as a one-off ECS task before services start |
| `--force-rds` | Provision an RDS instance even for dev/stage |
| `--dry-run` | Print all commands without executing |

### First-time environment setup

```shell
# 1. Build and push the image
./build.sh dev --push

# 2. Deploy infrastructure + app, create the database, and run migrations
./deploy.sh dev --stack all --create-db --run-migrations
```

For dev/stage, set `ExistingDBEndpoint` and `ExistingDBSecretArn` in `cloudformation/parameters/dev/infra.json` before step 2.

For production (RDS is provisioned automatically):

```shell
./build.sh production --push
./deploy.sh production --stack all --create-db --run-migrations
```

### Subsequent deploys

```shell
./build.sh production --push
./deploy.sh production --stack app --run-migrations
```

### Updating infrastructure only (e.g. resize DB)

```shell
./deploy.sh production --stack infra
```

### Before deploying to production

1. Replace `REPLACE_ME` in `cloudformation/parameters/production/infra.json` with a valid ACM certificate ARN.
2. Create the S3 media buckets: `primzel-dev-media`, `primzel-stage-media`, `primzel-production-media`.
3. Create the Django secret key in Secrets Manager as `primzel/<env>/django-secret-key` (50+ random characters,
   e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(50))"`, a different value per environment) and set its
   ARN as `DjangoSecretKeyArn` in `cloudformation/parameters/<env>/task-definitions.json`. With DEBUG off the app
   refuses to start without it. Changing it logs everyone out, invalidates password reset and theme review links, and
   changes the order ids sent to analytics integrations (orders before and after no longer match).

### Required IAM permissions

The deploying user/role needs permissions across: CloudFormation, ECR, EC2, ELB, ECS, IAM, RDS, Secrets Manager, ElastiCache, CloudWatch Logs, and Application Auto Scaling. See the full permission list in the project wiki or ask the platform team.

---

## Versioning

The `VERSION` file at the repo root is the single source of truth for the release version.

```shell
echo "1.2.0" > VERSION
git commit -m "chore: bump version to 1.2.0" VERSION
./build.sh production --push          # tags image as 1.2.0-<sha>
./deploy.sh production --stack app --run-migrations
```

---

## Celery

Background tasks run as separate ECS services (`celery-worker`, `celery-beat`) using the same Docker image as the web service.

- Worker queue: `celery_app`
- Broker / result backend: ElastiCache Redis over TLS (`rediss://`)
- Beat scheduler: default (override with `DatabaseScheduler` if `django-celery-beat` is installed)

---

## Tenant management

```shell
# Create a new tenant (run inside the web container or via ECS exec)
python manage.py create_tenant

# Populate countries for a tenant
python manage.py tenant_command oscar_populate_countries --schema=<schema>

# Import products from WooCommerce
python manage.py tenant_command import_from_woocommerce --schema=<schema> "<host>" "<ck_key>" "<cs_key>"
```

---

## Stripe CLI (local testing)

```shell
docker run --rm -it stripe/stripe-cli listen \
  --load-from-webhooks-api \
  --forward-to 192.168.1.4:8000 \
  --api-key <stripe-api-key>
```
