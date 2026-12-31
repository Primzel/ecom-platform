#!/usr/bin/env bash
# Production install of the platform on one Ubuntu server (22.04 / 24.04), using the PostgreSQL already on it.
#
# Installs and configures: Python venv + gunicorn, Redis (local, password), Celery (worker, themes worker, beat),
# ClamAV (theme upload scanner), an nginx site, systemd units, and optionally Let's Encrypt and ufw.
# An nginx that is already installed is kept: the script adds one site file and changes nothing else in it.
#
# Run it from a checkout of this repository ON THE SERVER, as root:
#
#   sudo ./deploy/ubuntu/setup-production.sh --domain shop.example.com --admin-host admin.example.com \
#        --letsencrypt-email ops@example.com
#
# Re-running is safe and is also how you deploy a new version (git pull, then run it again): every run builds a new
# release in /opt/primzel/releases/<timestamp>, migrates, and switches /opt/primzel/current to it. Secrets are
# generated once and never regenerated (regenerating PAYMENT_SECRET_KEYS or MAIL_SECRET_KEYS would make stored gateway
# secrets or mail server passwords unreadable).
#
# Files it owns:
#   /etc/primzel/app.env         settings for every process (0600 root; systemd reads it before dropping privileges),
#                                including MAIL_SECRET_KEYS: every process that sends email needs it
#   /etc/primzel/payment.env     PAYMENT_SECRET_KEYS, given to web, celery worker and beat only (never the themes worker)
#   /etc/primzel/keys/           theme signing keys (0600 root)
#   /var/lib/primzel/            media, static, theme store / quarantine / cache / assets, beat schedule
#   /usr/local/bin/primzel-manage   run manage.py with production settings: sudo primzel-manage <command>
set -Eeuo pipefail

# ----------------------------------------------------------------------------------------------------------------------
# Options
# ----------------------------------------------------------------------------------------------------------------------
DOMAIN=""                 # main storefront domain; stores on subdomains of it are allowed too
ADMIN_HOST=""             # host for the platform admin (public schema); empty = no platform admin
EXTRA_HOSTS=""            # comma-separated extra store domains (custom domains)
LE_EMAIL=""               # set to request a Let's Encrypt certificate for DOMAIN (+ ADMIN_HOST)
TLS_CERT=""               # or: your own certificate + key (e.g. a Cloudflare Origin Certificate for Full (strict))
TLS_KEY=""
STORAGE="filesystem"      # filesystem | s3 (s3 keeps settings/aws.py; set AWS_* in /etc/primzel/app.env)
DB_NAME="primzel_store"
DB_USER="primzel_store"
DB_HOST="127.0.0.1"
DB_PORT="5432"
CREATE_DB=1               # create role + database with the local postgres superuser (peer auth)
ENABLE_UFW=0
NGINX_CATCH_ALL=0         # also answer unknown host names with 444 (only if nothing else on this nginx needs default_server)
NGINX_SITE_NAME="primzel-platform"   # file name of the one nginx site this script writes
PUBLISH_THEMES=0
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

APP_USER="primzel"
BASE=/opt/primzel
ETC=/etc/primzel
VAR=/var/lib/primzel
APP_ENV=$ETC/app.env
PAY_ENV=$ETC/payment.env

usage() {
  sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Options:
  --domain HOST               storefront domain (required)
  --admin-host HOST           platform admin host (Django admin on the public schema)
  --extra-hosts A,B           extra store domains to allow (custom store domains)
  --letsencrypt-email EMAIL   get a TLS certificate with certbot (DNS must already point here)
  --tls-cert FILE --tls-key FILE
                              serve HTTPS with your own certificate instead, e.g. a Cloudflare Origin Certificate
                              (Cloudflare SSL/TLS mode Full (strict)). The key must be readable by root only.
  --storage filesystem|s3     media/static storage (default filesystem)
  --db-name NAME --db-user USER --db-host HOST --db-port PORT
  --no-create-db              database and role already exist; put POSTGRES_PASSWORD in /etc/primzel/app.env first
  --enable-ufw                allow OpenSSH + HTTP/HTTPS and enable ufw (check your SSH port first)
  --nginx-catch-all           add a default_server that drops unknown host names (only if this nginx serves nothing else)
  --nginx-site-name NAME      file name for the nginx site (default primzel-platform). The script only ever overwrites
                              a file it wrote itself; it stops if a file of that name belongs to someone else
  --publish-themes            create a platform theme key (once) and publish/install/approve every theme in themes/
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --admin-host) ADMIN_HOST="$2"; shift 2 ;;
    --extra-hosts) EXTRA_HOSTS="$2"; shift 2 ;;
    --letsencrypt-email) LE_EMAIL="$2"; shift 2 ;;
    --tls-cert) TLS_CERT="$2"; shift 2 ;;
    --tls-key) TLS_KEY="$2"; shift 2 ;;
    --storage) STORAGE="$2"; shift 2 ;;
    --db-name) DB_NAME="$2"; shift 2 ;;
    --db-user) DB_USER="$2"; shift 2 ;;
    --db-host) DB_HOST="$2"; shift 2 ;;
    --db-port) DB_PORT="$2"; shift 2 ;;
    --no-create-db) CREATE_DB=0; shift ;;
    --enable-ufw) ENABLE_UFW=1; shift ;;
    --nginx-catch-all) NGINX_CATCH_ALL=1; shift ;;
    --nginx-site-name) NGINX_SITE_NAME="$2"; shift 2 ;;
    --publish-themes) PUBLISH_THEMES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

log()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mWARNING: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }
trap 'die "failed at line $LINENO: $BASH_COMMAND"' ERR

# ----------------------------------------------------------------------------------------------------------------------
# Checks
# ----------------------------------------------------------------------------------------------------------------------
[[ $EUID -eq 0 ]] || die "run as root (sudo)."
. /etc/os-release
[[ "${ID:-}" == "ubuntu" ]] || die "this script is for Ubuntu (found ${ID:-unknown})."
[[ -f "$SRC_DIR/manage.py" && -f "$SRC_DIR/requirements" ]] || die "$SRC_DIR is not a checkout of the repository."
[[ -n "$DOMAIN" ]] || { usage; die "--domain is required."; }

host_re='^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$'
ident_re='^[a-z_][a-z0-9_]{0,62}$'
for h in "$DOMAIN" $ADMIN_HOST ${EXTRA_HOSTS//,/ }; do
  [[ "$h" =~ $host_re ]] || die "not a valid host name: $h"
done
[[ "$DB_NAME" =~ $ident_re ]] || die "--db-name must match $ident_re"
[[ "$DB_USER" =~ $ident_re ]] || die "--db-user must match $ident_re"
[[ "$DB_PORT" =~ ^[0-9]{1,5}$ ]] || die "--db-port must be a number"
[[ "$STORAGE" == filesystem || "$STORAGE" == s3 ]] || die "--storage must be filesystem or s3"
if [[ -n "$TLS_CERT$TLS_KEY" ]]; then
  [[ -n "$TLS_CERT" && -n "$TLS_KEY" ]] || die "--tls-cert and --tls-key go together."
  [[ -z "$LE_EMAIL" ]] || die "use either --tls-cert/--tls-key or --letsencrypt-email, not both."
  [[ -f "$TLS_CERT" && -f "$TLS_KEY" ]] || die "--tls-cert / --tls-key: file not found."
  TLS_CERT=$(readlink -f "$TLS_CERT"); TLS_KEY=$(readlink -f "$TLS_KEY")
  (( ( 8#$(stat -c %a "$TLS_KEY") & 8#077 ) == 0 )) && [[ "$(stat -c %u "$TLS_KEY")" == 0 ]] \
    || die "$TLS_KEY must be owned by root and not readable by others: sudo chown root:root $TLS_KEY && sudo chmod 600 $TLS_KEY"
  [[ "$(openssl x509 -in "$TLS_CERT" -noout -pubkey 2>/dev/null)" == "$(openssl pkey -in "$TLS_KEY" -pubout 2>/dev/null)" ]] \
    || die "--tls-cert and --tls-key do not belong together (or are not PEM files)."
  openssl x509 -in "$TLS_CERT" -noout -checkend 0 >/dev/null || die "$TLS_CERT has expired."
fi
[[ "$NGINX_SITE_NAME" =~ ^[a-z0-9][a-z0-9_-]{0,63}$ ]] || die "--nginx-site-name must match ^[a-z0-9][a-z0-9_-]{0,63}$"

mem_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
(( mem_mb >= 3500 )) || warn "only ${mem_mb} MB RAM: ClamAV alone needs about 1.5 GB. 4 GB or more is recommended."

# ----------------------------------------------------------------------------------------------------------------------
# Small helpers for the env files (values are written single-quoted, which both systemd and bash read the same way)
# ----------------------------------------------------------------------------------------------------------------------
env_get() {  # env_get FILE KEY -> value or empty
  [[ -f "$1" ]] || return 0
  sed -n "s/^$2='\(.*\)'\$/\1/p" "$1" | tail -n1
}
env_set() {  # env_set FILE KEY VALUE (replace or append)
  local file="$1" key="$2" value="$3" tmp
  [[ "$value" != *"'"* && "$value" != *$'\n'* ]] || die "value for $key contains a quote or newline."
  touch "$file"; chmod 600 "$file"
  tmp=$(mktemp "$file.XXXX")
  grep -v "^$key=" "$file" > "$tmp" || true
  printf "%s='%s'\n" "$key" "$value" >> "$tmp"
  chmod 600 "$tmp"; mv "$tmp" "$file"
}
env_default() {  # set only if not already present, so manual edits survive re-runs
  [[ -n "$(env_get "$1" "$2")" ]] || env_set "$1" "$2" "$3"
}
random_token() { python3 -c 'import secrets; print(secrets.token_urlsafe(48))'; }

# ----------------------------------------------------------------------------------------------------------------------
log "Installing system packages"
# ----------------------------------------------------------------------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
pkgs=(python3 python3-venv python3-dev build-essential pkg-config
      libpq-dev libjpeg-dev zlib1g-dev libffi-dev libssl-dev
      postgresql-client redis-server clamav-daemon clamav-freshclam
      rsync curl ca-certificates util-linux)
# Keep an nginx that is already there (Ubuntu's, nginx.org's or a source build): installing Ubuntu's package next to a
# source build would give two nginx binaries.
if command -v nginx >/dev/null; then
  echo "nginx already installed ($(nginx -v 2>&1)); keeping it."
else
  pkgs+=(nginx)
fi
apt-get install -y -q "${pkgs[@]}"

# ----------------------------------------------------------------------------------------------------------------------
log "Creating user and directories"
# ----------------------------------------------------------------------------------------------------------------------
id -u "$APP_USER" &>/dev/null || useradd --system --home-dir "$VAR" --shell /usr/sbin/nologin "$APP_USER"
usermod -aG clamav "$APP_USER"   # clamd's local socket
install -d -m 755 -o root -g root "$BASE" "$BASE/releases"
install -d -m 700 -o root -g root "$ETC" "$ETC/keys"
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$VAR" "$VAR/themes" \
  "$VAR/themes/store" "$VAR/themes/quarantine" "$VAR/themes/cache" "$VAR/beat"
# nginx (www-data) serves these read-only
install -d -m 755 -o "$APP_USER" -g "$APP_USER" "$VAR/static" "$VAR/theme-assets" "$VAR/media"
chmod 755 "$VAR"

# ----------------------------------------------------------------------------------------------------------------------
log "Redis (local only, password protected)"
# ----------------------------------------------------------------------------------------------------------------------
REDIS_PASS=$(env_get "$APP_ENV" REDIS_PASSWORD)
[[ -n "$REDIS_PASS" ]] || REDIS_PASS=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
env_set "$APP_ENV" REDIS_PASSWORD "$REDIS_PASS"
install -m 640 -o root -g redis /dev/null /etc/redis/primzel.conf
cat > /etc/redis/primzel.conf <<EOF
# Written by setup-production.sh
bind 127.0.0.1 -::1
protected-mode yes
requirepass $REDIS_PASS
EOF
grep -qx 'include /etc/redis/primzel.conf' /etc/redis/redis.conf || echo 'include /etc/redis/primzel.conf' >> /etc/redis/redis.conf
systemctl enable redis-server >/dev/null
systemctl restart redis-server

# ----------------------------------------------------------------------------------------------------------------------
log "ClamAV (scanner for store theme uploads)"
# ----------------------------------------------------------------------------------------------------------------------
# Limits from clamav/clamd.conf. clamd listens on its local socket only (no TCP).
set_clamd() {
  local key="$1" value="$2" conf=/etc/clamav/clamd.conf
  if grep -qE "^$key\b" "$conf"; then sed -i -E "s|^$key\b.*|$key $value|" "$conf"; else echo "$key $value" >> "$conf"; fi
}
sed -i -E 's/^(TCPSocket|TCPAddr)\b/# &/' /etc/clamav/clamd.conf
set_clamd LocalSocket /var/run/clamav/clamd.ctl
set_clamd LocalSocketGroup clamav
set_clamd LocalSocketMode 660
set_clamd StreamMaxLength 32M
set_clamd MaxFileSize 32M
set_clamd MaxScanSize 160M
set_clamd MaxScanTime 25000
set_clamd MaxRecursion 16
set_clamd MaxFiles 10000
set_clamd ConcurrentDatabaseReload no
set_clamd AlertExceedsMax yes
set_clamd AlertEncrypted yes
set_clamd AlertBrokenExecutables yes
systemctl enable --now clamav-freshclam >/dev/null
echo "Waiting for the first signature download (can take a few minutes)..."
for _ in $(seq 1 60); do
  ls /var/lib/clamav/main.c[vl]d &>/dev/null && ls /var/lib/clamav/daily.c[vl]d &>/dev/null && break
  sleep 10
done
ls /var/lib/clamav/main.c[vl]d &>/dev/null || warn "no signatures yet; clamd starts once freshclam finishes. Theme uploads fail (never pass) until then."
systemctl enable clamav-daemon >/dev/null
systemctl restart clamav-daemon || warn "clamav-daemon did not start yet (see: journalctl -u clamav-daemon)."

# ----------------------------------------------------------------------------------------------------------------------
log "PostgreSQL database"
# ----------------------------------------------------------------------------------------------------------------------
DB_PASS=$(env_get "$APP_ENV" POSTGRES_PASSWORD)
if (( CREATE_DB )); then
  command -v psql >/dev/null || die "psql not found."
  pg() { runuser -u postgres -- psql -X -v ON_ERROR_STOP=1 -v dbuser="$DB_USER" -v dbname="$DB_NAME" "$@"; }
  role_exists=$(echo "SELECT 1 FROM pg_roles WHERE rolname = :'dbuser'" | pg -tA)
  if [[ -z "$DB_PASS" ]]; then
    [[ "$role_exists" != 1 ]] || die "role $DB_USER already exists but its password is not in $APP_ENV. Add POSTGRES_PASSWORD='...' there and re-run (the script will not reset an existing password)."
    DB_PASS=$(random_token)
  fi
  if [[ "$role_exists" != 1 ]]; then
    # The password goes through stdin (not argv, so not in the process list). It is our own generated token
    # ([A-Za-z0-9_-] only); format(%L) quotes it anyway.
    printf '%s\n' "\\set dbpass '$DB_PASS'" "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'dbuser', :'dbpass') \\gexec" | pg -q
  fi
  pg -q <<'SQL'
SELECT format('CREATE DATABASE %I OWNER %I ENCODING ''UTF8'' TEMPLATE template0', :'dbname', :'dbuser')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'dbname') \gexec
\c :dbname
SELECT format('ALTER SCHEMA public OWNER TO %I', :'dbuser') \gexec
SQL
else
  [[ -n "$DB_PASS" ]] || die "--no-create-db: put POSTGRES_PASSWORD='...' in $APP_ENV first."
fi
PGPASSWORD="$DB_PASS" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -tAXc 'SELECT 1' >/dev/null \
  || die "cannot connect to $DB_NAME as $DB_USER on $DB_HOST:$DB_PORT (check pg_hba.conf allows scram-sha-256 from $DB_HOST)."

# ----------------------------------------------------------------------------------------------------------------------
log "Building release"
# ----------------------------------------------------------------------------------------------------------------------
RELEASE="$BASE/releases/$(date -u +%Y%m%d%H%M%S)"
rsync -a --delete \
  --exclude '.git/' --exclude '.idea/' --exclude '.claude/' --exclude '.superpowers/' \
  --exclude '.env/' --exclude 'venv/' --exclude '__pycache__/' --exclude '*.pyc' \
  --exclude '.local.env' --exclude '.env.sh' --exclude 'stripe_cli.env' --exclude 'cmd.txt' \
  --exclude '.theme-keys/' --exclude '.theme-store/' --exclude '.theme-cache/' --exclude '.theme-quarantine/' \
  --exclude 'staticfiles/' --exclude 'e_store_primzel/settings/env/local.py' \
  "$SRC_DIR/" "$RELEASE/"
chown -R root:root "$RELEASE"
chmod -R go-w,o+rX "$RELEASE"

python3 -m venv "$RELEASE/.venv"
"$RELEASE/.venv/bin/pip" install -q --upgrade pip wheel
"$RELEASE/.venv/bin/pip" install -q -r "$RELEASE/requirements"
# The cgi module was removed in Python 3.13; the Dockerfile installs this shim for the same reason.
"$RELEASE/.venv/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 13))' && "$RELEASE/.venv/bin/pip" install -q legacy-cgi

# Production settings: settings/__init__.py includes env/local.py last, so these win. Everything secret comes from the
# environment (settings/base.py also refuses to start without DJANGO_SECRET_KEY when DEBUG is off).
cat > "$RELEASE/e_store_primzel/settings/env/local.py" <<'PY'
# Production overrides, written by deploy/ubuntu/setup-production.sh on every release. Edit /etc/primzel/app.env, not this.
import os

from django.core.exceptions import ImproperlyConfigured

from e_store_primzel.settings.env_utils import env_bool, env_list

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', '')
if len(SECRET_KEY) < 50:
    raise ImproperlyConfigured('DJANGO_SECRET_KEY is missing or too short.')

DEBUG = TEMPLATE_DEBUG = False

ALLOWED_HOSTS = env_list('ALLOWED_HOSTS')
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured('ALLOWED_HOSTS is empty.')

# Outgoing mail. With EMAIL_BACKEND=apps.mail.backends.TenantMailBackend (the default for new installs) a store's own
# server or the platform default from Platform admin -> Mail server comes first; these are the fallback. Without any of
# them, sending fails with MailNotConfigured instead of trying localhost:25.
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'localhost')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_SSL = env_bool('EMAIL_USE_SSL', False)
EMAIL_USE_TLS = env_bool('EMAIL_USE_TLS', not EMAIL_USE_SSL)  # the two are exclusive
EMAIL_TIMEOUT = int(os.environ.get('EMAIL_TIMEOUT', '10'))
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'webmaster@localhost')
SERVER_EMAIL = os.environ.get('SERVER_EMAIL', DEFAULT_FROM_EMAIL)

# nginx terminates TLS and sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SESSION_COOKIE_SECURE = env_bool('SESSION_COOKIE_SECURE', True)
CSRF_COOKIE_SECURE = env_bool('CSRF_COOKIE_SECURE', True)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'

if os.environ.get('LOCAL_STORAGE', 'filesystem') == 'filesystem':
    # One folder per schema: /var/lib/primzel/static/<schema>/ and /var/lib/primzel/media/<schema>/, served by nginx at
    # /static/<schema>/ and /media/<schema>/.
    STATIC_ROOT = os.environ.get('STATIC_ROOT', '/var/lib/primzel/static')
    MEDIA_ROOT = os.environ.get('MEDIA_ROOT', '/var/lib/primzel/media')
    MEDIA_URL = '/media/'
    MULTITENANT_RELATIVE_STATIC_ROOT = '%s'
    MULTITENANT_RELATIVE_MEDIA_ROOT = '%s'
    REWRITE_STATIC_URLS = True
    STORAGES = {
        'default': {'BACKEND': 'django_tenants.files.storage.TenantFileSystemStorage'},
        # Content-hashed names, so nginx can cache /static/ for a year (see the nginx site below).
        'staticfiles': {'BACKEND': 'backends.storage_backends.TenantManifestStaticFilesStorage'},
    }
PY

# ----------------------------------------------------------------------------------------------------------------------
log "Settings and secrets ($APP_ENV, $PAY_ENV)"
# ----------------------------------------------------------------------------------------------------------------------
hosts="$DOMAIN,.$DOMAIN"
[[ -n "$ADMIN_HOST" ]] && hosts="$hosts,$ADMIN_HOST"
[[ -n "$EXTRA_HOSTS" ]] && hosts="$hosts,$EXTRA_HOSTS"

env_default "$APP_ENV" DJANGO_SECRET_KEY "$(random_token)"
env_set     "$APP_ENV" DJANGO_SETTINGS_MODULE e_store_primzel.settings
env_set     "$APP_ENV" PRIMZEL_DEBUG False
env_set     "$APP_ENV" HOME "$VAR"
env_default "$APP_ENV" ALLOWED_HOSTS "$hosts"
env_default "$APP_ENV" PLATFORM_ADMIN_HOSTS "$ADMIN_HOST"
env_set     "$APP_ENV" POSTGRES_DB_NAME "$DB_NAME"
env_set     "$APP_ENV" POSTGRES_USER "$DB_USER"
env_set     "$APP_ENV" POSTGRES_PASSWORD "$DB_PASS"
env_set     "$APP_ENV" POSTGRES_HOST "$DB_HOST"
env_set     "$APP_ENV" POSTGRES_PORT "$DB_PORT"
env_set     "$APP_ENV" CELERY_BROKER_URL "redis://:$REDIS_PASS@127.0.0.1:6379/0"
env_set     "$APP_ENV" CELERY_RESULT_BACKEND "redis://:$REDIS_PASS@127.0.0.1:6379/1"
env_default "$APP_ENV" LOCAL_STORAGE "$STORAGE"
env_default "$APP_ENV" THEME_STORE "file://$VAR/themes/store"
env_default "$APP_ENV" THEME_QUARANTINE "file://$VAR/themes/quarantine"
env_default "$APP_ENV" THEME_CACHE_DIR "$VAR/themes/cache"
env_default "$APP_ENV" THEME_ASSET_TARGET "file://$VAR/theme-assets"
env_default "$APP_ENV" THEME_ASSET_URL "/theme-assets/"
env_default "$APP_ENV" THEME_SERVE_ASSETS false
env_default "$APP_ENV" THEME_TRUSTED_KEYS '{}'
env_set     "$APP_ENV" THEME_CLAMD_ADDRESS "unix:///var/run/clamav/clamd.ctl"
env_default "$APP_ENV" LOGSTASH_HOST "127.0.0.1"
# New installs only: an existing EMAIL_BACKEND in app.env is kept.
env_default "$APP_ENV" EMAIL_BACKEND "apps.mail.backends.TenantMailBackend"
env_default "$APP_ENV" GUNICORN_WORKERS "$(( $(nproc) * 2 + 1 > 9 ? 9 : $(nproc) * 2 + 1 ))"

if [[ -z "$(env_get "$PAY_ENV" PAYMENT_SECRET_KEYS)" ]]; then
  env_set "$PAY_ENV" PAYMENT_SECRET_KEYS \
    "$("$RELEASE/.venv/bin/python" -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  echo "Generated PAYMENT_SECRET_KEYS. Back up $PAY_ENV somewhere safe: without it, stored gateway secrets cannot be read."
fi
# In app.env, not payment.env: web and every Celery worker (the themes worker too) send email; payment keys stay out of
# the themes worker.
if [[ -z "$(env_get "$APP_ENV" MAIL_SECRET_KEYS)" ]]; then
  env_set "$APP_ENV" MAIL_SECRET_KEYS \
    "$("$RELEASE/.venv/bin/python" -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  echo "Generated MAIL_SECRET_KEYS. Back up $APP_ENV somewhere safe: without it, stored mail server passwords cannot be read."
fi
chmod 600 "$APP_ENV" "$PAY_ENV"

# ----------------------------------------------------------------------------------------------------------------------
# manage.py wrapper: loads the env files as root, then drops to the app user
# ----------------------------------------------------------------------------------------------------------------------
cat > /usr/local/bin/primzel-manage <<EOF
#!/usr/bin/env bash
# sudo primzel-manage <manage.py command>   (written by setup-production.sh)
set -euo pipefail
[[ \$EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }
DIR="\${PRIMZEL_RELEASE:-$BASE/current}"
set -a; . $APP_ENV; . $PAY_ENV; set +a
cd "\$DIR"
exec setpriv --reuid=$APP_USER --regid=$APP_USER --init-groups "\$DIR/.venv/bin/python" manage.py "\$@"
EOF
chmod 755 /usr/local/bin/primzel-manage
manage_release() { PRIMZEL_RELEASE="$RELEASE" /usr/local/bin/primzel-manage "$@"; }

# ----------------------------------------------------------------------------------------------------------------------
log "Checks and migrations (on the new release, before it goes live)"
# ----------------------------------------------------------------------------------------------------------------------
manage_release check --fail-level ERROR
manage_release migrate_schemas --noinput
manage_release check --database default --tag database --fail-level ERROR
manage_release check --deploy --fail-level ERROR || warn "manage.py check --deploy reported problems (see above)."

if [[ -n "$ADMIN_HOST" ]]; then
  # The platform admin answers only on a domain of the public tenant. Host comes from the environment, not the code.
  PRIMZEL_ADMIN_HOST="$ADMIN_HOST" manage_release shell -v 0 -c '
import os
from django_tenants.utils import get_public_schema_name
from multitenancy.models import Domain, Tenant
host = os.environ["PRIMZEL_ADMIN_HOST"]
public = Tenant.objects.get(schema_name=get_public_schema_name())
_, created = Domain.objects.get_or_create(domain=host, defaults={"tenant": public, "is_primary": False})
print(("Added" if created else "Already present:") + " platform admin domain " + host)
'
fi

if [[ "$STORAGE" == filesystem ]]; then
  log "Collecting static files (one process per schema)"
  schemas=$(manage_release shell -v 0 -c 'from multitenancy.models import Tenant; print("\n".join(Tenant.objects.values_list("schema_name", flat=True)))')
  for s in $schemas; do
    [[ "$s" =~ $ident_re ]] || { warn "skipping unexpected schema name: $s"; continue; }
    manage_release collectstatic_schemas --noinput --schema="$s" >/dev/null || die "collectstatic failed for schema $s"
  done
fi

# ----------------------------------------------------------------------------------------------------------------------
if (( PUBLISH_THEMES )); then
  log "Platform themes"
  KEY_ID=$(env_get "$APP_ENV" THEME_PLATFORM_KEY_ID)
  if [[ ! -f "$ETC/keys/platform.pem" ]]; then
    KEY_ID="platform-$(hostname -s | tr -cd 'A-Za-z0-9-')-$(date -u +%Y)"
    tmp=$(mktemp -d); chown "$APP_USER" "$tmp"; chmod 700 "$tmp"
    out=$(manage_release theme keygen --key-id "$KEY_ID" --tier platform --out "$tmp/platform.pem")
    install -m 600 -o root -g root "$tmp/platform.pem" "$ETC/keys/platform.pem"; rm -rf "$tmp"
    trusted=$(printf '%s\n' "$out" | tail -n1)
    merged=$(CURRENT="$(env_get "$APP_ENV" THEME_TRUSTED_KEYS)" NEW="$trusted" python3 -c \
      'import json,os; d=json.loads(os.environ["CURRENT"] or "{}"); d.update(json.loads(os.environ["NEW"])); print(json.dumps(d, separators=(",", ":")))')
    env_set "$APP_ENV" THEME_TRUSTED_KEYS "$merged"
    env_set "$APP_ENV" THEME_PLATFORM_KEY_ID "$KEY_ID"
    echo "Platform theme key: $ETC/keys/platform.pem (id $KEY_ID). Back it up offline."
  fi
  tmp=$(mktemp -d); chown "$APP_USER" "$tmp"; chmod 700 "$tmp"
  install -m 600 -o "$APP_USER" "$ETC/keys/platform.pem" "$tmp/platform.pem"
  for dir in "$RELEASE"/themes/*/; do
    name=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$dir/theme.json")
    version=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$dir/theme.json")
    echo "-- $name $version"
    manage_release theme publish "$dir" --key "$tmp/platform.pem" --key-id "$KEY_ID" || warn "publish $name failed (already published?)"
    manage_release theme install "$name" "$version" || warn "install $name failed"
    manage_release theme approve "$name" "$version" || warn "approve $name failed"
  done
  rm -rf "$tmp"
  manage_release theme migrate-legacy
fi

# ----------------------------------------------------------------------------------------------------------------------
log "systemd services"
# ----------------------------------------------------------------------------------------------------------------------
HARDEN="NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
ReadWritePaths=$VAR
# 0022: nginx (www-data) serves uploaded media and theme assets. Private dirs under $VAR are 0750.
UMask=0022"

unit() {  # unit NAME DESCRIPTION ENVFILES EXEC [EXTRA]
  cat > "/etc/systemd/system/$1.service" <<EOF
# Written by setup-production.sh
[Unit]
Description=$2
After=network-online.target redis-server.service postgresql.service
Wants=network-online.target

[Service]
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$BASE/current
$3
ExecStart=$4
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=60
$HARDEN
${5:-}

[Install]
WantedBy=multi-user.target
EOF
}

ENV_ALL="EnvironmentFile=$APP_ENV
EnvironmentFile=$PAY_ENV"
ENV_THEMES="EnvironmentFile=$APP_ENV"   # no PAYMENT_SECRET_KEYS: none of its tasks touch payment data

unit primzel-web "Storefront web (gunicorn)" "$ENV_ALL" \
  "$BASE/current/.venv/bin/gunicorn --workers=\${GUNICORN_WORKERS} --bind=127.0.0.1:8000 --timeout=120 --access-logfile=- --error-logfile=- e_store_primzel.wsgi:application" \
  "ExecStartPre=-$BASE/current/.venv/bin/python manage.py theme warm"
unit primzel-celery "Celery worker (queue celery_app)" "$ENV_ALL" \
  "$BASE/current/.venv/bin/celery -A e_store_primzel.settings worker -Q celery_app --loglevel=info -n app@%%h"
unit primzel-celery-beat "Celery beat" "$ENV_ALL" \
  "$BASE/current/.venv/bin/celery -A e_store_primzel.settings beat --loglevel=info --schedule=$VAR/beat/celerybeat-schedule"
THEMES_EXTRA="SupplementaryGroups=clamav"
if [[ -f "$ETC/keys/store-signing.pem" ]]; then
  # Only this unit gets the store signing key, as a systemd credential (not readable by the other services).
  THEMES_EXTRA="$THEMES_EXTRA
LoadCredential=store-signing.pem:$ETC/keys/store-signing.pem
Environment=THEME_STORE_SIGNING_KEY_FILE=%d/store-signing.pem"
fi
unit primzel-celery-themes "Celery worker (queue themes_uploads)" "$ENV_THEMES" \
  "$BASE/current/.venv/bin/celery -A e_store_primzel.settings worker -Q themes_uploads --concurrency=2 --prefetch-multiplier=1 --loglevel=info -n themes@%%h" \
  "$THEMES_EXTRA"

# Go live: switch the symlink, then restart.
ln -sfn "$RELEASE" "$BASE/current.new" && mv -T "$BASE/current.new" "$BASE/current"
systemctl daemon-reload
for s in primzel-web primzel-celery primzel-celery-beat primzel-celery-themes; do
  systemctl enable "$s" >/dev/null
  systemctl restart "$s"
done

# ----------------------------------------------------------------------------------------------------------------------
log "nginx"
# ----------------------------------------------------------------------------------------------------------------------
server_names="$DOMAIN *.$DOMAIN $ADMIN_HOST ${EXTRA_HOSTS//,/ }"
server_names=$(echo $server_names)   # squeeze spaces

# Where site files go: sites-enabled/ if this nginx includes it (Ubuntu's package), else conf.d/ (nginx.org packages).
nginx -t -q 2>/dev/null || die "the existing nginx configuration does not pass 'nginx -t'. Fix it first; nothing was changed."
# Read once: piping 'nginx -T' into 'grep -q' can fail under pipefail (SIGPIPE) and look like "not found".
nginx_dump=$(nginx -T 2>/dev/null)
SITE_MARKER='# Written by setup-production.sh'
ours() { [[ -f "$1" && ! -L "$1" ]] && head -n1 "$1" | grep -qF "$SITE_MARKER"; }   # a file this script wrote
site_paths() {  # site_paths NAME -> sets SITE_FILE and SITE_LINK for this nginx's layout
  if grep -qE '^\s*include\s+/etc/nginx/sites-enabled/' <<<"$nginx_dump"; then
    SITE_FILE="/etc/nginx/sites-available/$1"; SITE_LINK="/etc/nginx/sites-enabled/$1"
  else
    SITE_FILE="/etc/nginx/conf.d/$1.conf"; SITE_LINK=""
  fi
}
# Installs made before --nginx-site-name used the name "primzel": keep updating that file, but only if this script
# wrote it. A "primzel" site that someone else wrote is left alone (and checked for conflicts like any other site).
site_paths primzel
if ! ours "$SITE_FILE"; then
  site_paths "$NGINX_SITE_NAME"
fi
# Never overwrite a file, or replace a link, that this script did not write.
if [[ -e "$SITE_FILE" ]] && ! ours "$SITE_FILE"; then
  die "$SITE_FILE already exists and was not written by this script. Choose another name with --nginx-site-name. Nothing was changed."
fi
if [[ -n "$SITE_LINK" && ( -e "$SITE_LINK" || -L "$SITE_LINK" ) && "$(readlink -f "$SITE_LINK")" != "$SITE_FILE" ]]; then
  die "$SITE_LINK already exists and does not point to $SITE_FILE. Choose another name with --nginx-site-name. Nothing was changed."
fi

# Refuse to take over a host name another site on this nginx already serves.
# nginx -T names each file by the path it was included through (sites-enabled/ for a symlinked site), so skip ours by
# both paths. Directives can share a line ("server { listen 80; server_name a b; }"), and text after # is a comment.
others=$(awk -v ours="$SITE_FILE" -v link="${SITE_LINK:-/nonexistent}" '
  function scan(text,   names, parts, n, i) {   # every name of every server_name in one file
    while (match(text, /server_name[ \t]+[^;]*;/)) {
      names = substr(text, RSTART + 11, RLENGTH - 12); n = split(names, parts, /[ \t]+/)
      for (i = 1; i <= n; i++) if (parts[i] != "") print parts[i]
      text = substr(text, RSTART + RLENGTH)
    }
    if (text_all ~ /listen[^;]*default_server/) print "DEFAULT_SERVER"
  }
  /^# configuration file / { scan(buf); text_all = ""; buf = ""; file = $4; sub(/:$/, "", file); next }
  file == ours || file == link { next }
  { line = $0; sub(/#.*/, "", line); buf = buf " " line; text_all = buf }
  END { scan(buf) }' <<<"$nginx_dump")
for name in $server_names; do
  grep -qxF -- "$name" <<<"$others" && die "nginx already has a site for '$name'. Remove it from that site, or leave it out of --domain/--admin-host/--extra-hosts. Nothing was changed."
done
if (( NGINX_CATCH_ALL )) && grep -qx DEFAULT_SERVER <<<"$others"; then
  die "--nginx-catch-all: another site on this nginx is already the default_server. Run without the flag. Nothing was changed."
fi

catch_all=""
if (( NGINX_CATCH_ALL )); then
  catch_all='# Unknown host names get no answer.
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    return 444;
}
'
fi

# Keep the previous file, so a config that fails 'nginx -t' can be put back.
# Backups live in their own folder, which no nginx include reads.
backup=""
if [[ -f "$SITE_FILE" ]]; then
  install -d -m 700 /etc/nginx/primzel-backups
  backup="/etc/nginx/primzel-backups/$(basename "$SITE_FILE").$(date -u +%Y%m%d%H%M%S)"
  cp -p "$SITE_FILE" "$backup"
fi

if [[ -n "$TLS_CERT" ]]; then
  # HTTPS with the given certificate. Port 80 only redirects, so nothing is ever served over plain HTTP. Django sees
  # X-Forwarded-Proto https, so secure cookies and CSRF origin checks work (also behind Cloudflare in Full (strict)).
  http_redirect="server {
    listen 80;
    listen [::]:80;
    server_name $server_names;
    server_tokens off;
    return 301 https://\$host\$request_uri;
}
"
  listen_block="listen 443 ssl;
    listen [::]:443 ssl;
    ssl_certificate $TLS_CERT;
    ssl_certificate_key $TLS_KEY;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:primzel_ssl:10m;
    ssl_session_timeout 1d;"
else
  http_redirect=""
  listen_block="listen 80;
    listen [::]:80;"
fi

cat > "$SITE_FILE" <<EOF
# Written by setup-production.sh on every run: edit the script's options, not this file. HTTPS comes from
# --tls-cert/--tls-key, or is re-applied by certbot after each run.
upstream primzel_web { server 127.0.0.1:8000; keepalive 16; }

# Collected static file names carry a 12-hex-digit content hash (TenantManifestStaticFilesStorage), so a changed file
# gets a new URL: cache those for a year. Anything without a hash (the unhashed originals collectstatic also keeps)
# is checked with nginx before reuse, and gets a cheap 304 when it did not change.
map \$uri \$primzel_static_cache_control {
    "~\.[0-9a-f]{12}\.[A-Za-z0-9]+\$"  "public, max-age=31536000, immutable";
    default                             "no-cache";
}

$catch_all
$http_redirect
server {
    $listen_block
    server_name $server_names;

    server_tokens off;
    client_max_body_size 10m;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "same-origin" always;

    location / {
        proxy_pass http://primzel_web;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_redirect off;
        proxy_read_timeout 120s;
    }
    # Store theme uploads: 25 MiB scanner limit + 1 MiB multipart overhead + margin (see nginx/conf.d/default.conf).
    location /dashboard/theme/my/ {
        client_max_body_size 27m;
        proxy_pass http://primzel_web;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_redirect off;
    }
    location /theme-assets/ {
        alias $VAR/theme-assets/;
        autoindex off;
        add_header Cache-Control "public, max-age=31536000, immutable" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Content-Security-Policy "sandbox; default-src 'none'" always;
        add_header X-Frame-Options "DENY" always;
    }
    # Hashed names: a year in browsers and a CDN in front (Cloudflare); unhashed names: revalidate (see the map above).
    location /static/ {
        alias $VAR/static/;
        autoindex off;
        add_header Cache-Control \$primzel_static_cache_control always;
        add_header X-Content-Type-Options "nosniff" always;
    }
    location /media/ {
        alias $VAR/media/;
        autoindex off;
        expires 7d;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Content-Security-Policy "sandbox; default-src 'none'; img-src 'self'" always;
    }
}
EOF
[[ -n "$SITE_LINK" ]] && ln -sfn "$SITE_FILE" "$SITE_LINK"
if ! nginx -t; then
  if [[ -n "$backup" ]]; then cp -p "$backup" "$SITE_FILE"; else rm -f "$SITE_FILE" ${SITE_LINK:+"$SITE_LINK"}; fi
  die "the new nginx site failed 'nginx -t'; the previous state was put back and nginx was not reloaded."
fi
systemctl enable nginx >/dev/null 2>&1 || true
systemctl reload nginx

if [[ -z "$TLS_CERT" ]] && [[ -n "$LE_EMAIL" || -d "/etc/letsencrypt/live/$DOMAIN" ]]; then
  log "Let's Encrypt certificate"
  command -v certbot >/dev/null && dpkg -s python3-certbot-nginx &>/dev/null || apt-get install -y -q certbot python3-certbot-nginx
  cert_args=(--cert-name "$DOMAIN" -d "$DOMAIN")
  [[ -n "$ADMIN_HOST" ]] && cert_args+=(-d "$ADMIN_HOST")
  [[ -n "$LE_EMAIL" ]] && cert_args+=(-m "$LE_EMAIL")
  # --keep-until-expiring: on re-runs this only re-installs the existing certificate into the rewritten site file.
  certbot --nginx --non-interactive --agree-tos --redirect --keep-until-expiring "${cert_args[@]}" \
    || warn "certbot failed. Check DNS for ${cert_args[*]}, then re-run. Logins need HTTPS (secure cookies)."
fi

if (( ENABLE_UFW )); then
  log "Firewall"
  apt-get install -y -q ufw
  ufw allow OpenSSH
  ufw allow 'Nginx Full'
  ufw --force enable
fi

# ----------------------------------------------------------------------------------------------------------------------
log "Health check"
# ----------------------------------------------------------------------------------------------------------------------
sleep 3
for s in primzel-web primzel-celery primzel-celery-beat primzel-celery-themes redis-server nginx clamav-daemon; do
  printf '%-24s %s\n' "$s" "$(systemctl is-active "$s" || true)"
done
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $DOMAIN" http://127.0.0.1:8000/ || true)
echo "gunicorn answered HTTP $code for Host: $DOMAIN"

cat <<EOF

Done. Release: $RELEASE

Next steps:
  1. Create a platform superuser:   sudo primzel-manage create_tenant_superuser --schema=public
  2. Create a store:                sudo primzel-manage create_tenant
     then add its domain to ALLOWED_HOSTS in $APP_ENV (subdomains of $DOMAIN are already allowed)
     and run:                       sudo primzel-manage tenant_command oscar_populate_countries --schema=<schema>
  3. Set the mail server in Platform admin -> Mail server (https://${ADMIN_HOST:-<admin host>}/admin/), or set
     EMAIL_HOST, EMAIL_PORT, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD and DEFAULT_FROM_EMAIL in $APP_ENV; also LOGSTASH_HOST.
     After editing $APP_ENV: sudo systemctl restart 'primzel-*'
  4. Back up $ETC (payment keys, mail keys, theme keys) somewhere safe and offline.

Deploy a new version:  git pull && sudo $SRC_DIR/deploy/ubuntu/setup-production.sh --domain $DOMAIN ${ADMIN_HOST:+--admin-host $ADMIN_HOST}
Roll back:             sudo ln -sfn <older release dir> $BASE/current && sudo systemctl restart 'primzel-*'
                       (migrations are not reversed; this release's migrations only add, per docs/themes.md)
Logs:                  journalctl -u primzel-web -f    (also primzel-celery, primzel-celery-themes, primzel-celery-beat)
Old releases in $BASE/releases are kept; remove them yourself when no longer needed.
EOF
