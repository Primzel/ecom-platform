#!/usr/bin/env bash
# Add a store to a server set up with setup-production.sh: database schema, domains, theme, optional plan and owner
# account, ALLOWED_HOSTS, and the store's own nginx site file.
#
#   sudo ./deploy/ubuntu/add-store.sh --schema acme_test --name 'ACME-TEST Store' \
#        --domain acme-test.example.test --theme eggs --owner-email owner@example.test
#
# Everything is checked before anything changes. Re-running it for the same store is safe: what exists is kept (the
# theme a store already uses and its plan are never changed), missing parts are added and the nginx file is rewritten.
# The nginx file (/etc/nginx/sites-available/primzel-store-<schema>, or conf.d/ on nginx.org packages) holds only the
# store's server_name; everything else comes from the snippets setup-production.sh writes, so a setup re-run updates
# every store. Removing a store is a manual step: it deletes a schema and all of its data.
set -Eeuo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

SCHEMA=""
NAME=""
PRIMARY_ARG=""
DOMAINS=""                # --extra-domains; the primary domain goes first below
THEME="eggs"
PLAN=""
PAID_UNTIL=""
TRIAL=1
OWNER_EMAIL=""
STORE_CERT=""             # the store's own certificate (custom domain); empty = the server's HTTPS setup
STORE_KEY=""
DRY_RUN=0

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Options:
  --schema NAME          database schema of the store (lowercase letters, digits, _), required
  --name TEXT            store name, required
  --domain HOST          the store's primary domain, required. A subdomain of the main domain needs no DNS or
                         ALLOWED_HOSTS change; a Cloudflare certificate for *.example.com covers one level only
  --extra-domains A,B    more domains for the same store
  --theme NAME           platform theme to pin, newest approved version (default eggs)
  --plan SLUG            subscription plan to assign (Platform admin -> Subscriptions lists them)
  --paid-until YYYY-MM-DD   default: one year from today
  --no-trial             the store is not on trial (default: on trial)
  --owner-email EMAIL    create a store superuser with this email as login; Django asks for the password
  --tls-cert FILE --tls-key FILE
                         the store's own certificate, for a domain the server's certificate does not cover (for
                         example a Cloudflare Origin Certificate made in that domain's zone). It must name every
                         store domain; the key must be readable by root only. Remembered for re-runs
  --dry-run              run every check, then stop before changing anything
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --schema) SCHEMA="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --domain) [[ -z "$PRIMARY_ARG" ]] || { echo "--domain is given twice (use --extra-domains)." >&2; exit 2; }
              PRIMARY_ARG="$2"; shift 2 ;;
    --extra-domains) DOMAINS="$DOMAINS ${2//,/ }"; shift 2 ;;
    --theme) THEME="$2"; shift 2 ;;
    --plan) PLAN="$2"; shift 2 ;;
    --paid-until) PAID_UNTIL="$2"; shift 2 ;;
    --no-trial) TRIAL=0; shift ;;
    --trial) TRIAL=1; shift ;;
    --owner-email) OWNER_EMAIL="$2"; shift 2 ;;
    --tls-cert) STORE_CERT="$2"; shift 2 ;;
    --tls-key) STORE_KEY="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done
trap 'die "failed at line $LINENO: $BASH_COMMAND"' ERR
DOMAINS="$PRIMARY_ARG $DOMAINS"

# ----------------------------------------------------------------------------------------------------------------------
log "Checks (nothing is changed until all of them pass)"
# ----------------------------------------------------------------------------------------------------------------------
[[ $EUID -eq 0 ]] || die "run as root (sudo)."
[[ -x /usr/local/bin/primzel-manage && -f "$APP_ENV" ]] || die "run setup-production.sh first (no $APP_ENV or primzel-manage)."
[[ -f "$NGINX_ENV" ]] || die "$NGINX_ENV is missing: re-run setup-production.sh once (installs from before add-store.sh do not write it)."

[[ -n "$SCHEMA" && -n "$NAME" && -n "${DOMAINS// /}" ]] || { usage; die "--schema, --name and --domain are required."; }
[[ "$SCHEMA" =~ $ident_re ]] || die "--schema must match $ident_re"
[[ "$SCHEMA" != public && "$SCHEMA" != pg_* && "$SCHEMA" != information_schema ]] || die "--schema $SCHEMA is reserved."
(( ${#NAME} <= 100 )) && [[ "$NAME" != *$'\n'* ]] || die "--name must be one line of at most 100 characters."
read -ra domain_list <<<"${DOMAINS,,}"   # lowercase, split on spaces (no globbing)
DOMAINS="${domain_list[*]}"
declare -A seen=()
for h in $DOMAINS; do
  [[ "$h" =~ $host_re && "$h" == *.* ]] || die "not a valid host name: $h"
  [[ -z "${seen[$h]:-}" ]] || die "$h is given twice."
  seen[$h]=1
done
PRIMARY=${DOMAINS%% *}
[[ "$THEME" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$ ]] || die "--theme is not a valid theme name."
[[ -z "$PLAN" || "$PLAN" =~ ^[-A-Za-z0-9_]{1,100}$ ]] || die "--plan is not a valid plan slug."
if [[ -n "$PAID_UNTIL" ]]; then
  [[ "$PAID_UNTIL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && date -d "$PAID_UNTIL" >/dev/null 2>&1 \
    || die "--paid-until must be a date (YYYY-MM-DD)."
else
  PAID_UNTIL=$(date -u -d '+1 year' +%F)
fi
if [[ -n "$OWNER_EMAIL" ]]; then
  [[ "$OWNER_EMAIL" =~ ^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}$ ]] || die "--owner-email is not a valid email address."
  OWNER_EMAIL=${OWNER_EMAIL,,}
  (( DRY_RUN )) || [[ -t 0 ]] || die "--owner-email asks for the password at a prompt: run in a terminal (or create the owner later with: sudo primzel-manage create_tenant_superuser --schema=$SCHEMA)."
fi

TLS_MODE=$(env_get "$NGINX_ENV" NGINX_TLS_MODE)
TLS_CERT=$(env_get "$NGINX_ENV" NGINX_TLS_CERT)
MAIN_DOMAIN=$(env_get "$NGINX_ENV" PRIMZEL_DOMAIN)
[[ "$TLS_MODE" =~ ^(http|cert|letsencrypt)$ ]] || die "$NGINX_ENV: unknown NGINX_TLS_MODE '$TLS_MODE'. Re-run setup-production.sh."
[[ -f "$SNIPPET_APP" ]] || die "$SNIPPET_APP is missing: re-run setup-production.sh once."
[[ "$TLS_MODE" != cert || -f "$SNIPPET_TLS" ]] || die "$SNIPPET_TLS is missing: re-run setup-production.sh once."

nginx_load
grep -qE '^\s*upstream\s+primzel_web\b' <<<"$nginx_dump" \
  || die "nginx has no 'upstream primzel_web' (the main site from setup-production.sh). Re-run setup-production.sh."
site_paths "primzel-store-$SCHEMA"
site_claimable "$STORE_MARKER"
others=$(other_server_names)
for h in $DOMAINS; do
  grep -qxF -- "$h" <<<"$others" && die "nginx already has a site for '$h' (another store or another site on this server). Nothing was changed."
done

# The store's own certificate: given now, or remembered in the header of the store file a previous run wrote.
if [[ -z "$STORE_CERT$STORE_KEY" && -f "$SITE_FILE" ]]; then
  STORE_CERT=$(sed -n '2,4s/^# tls-cert: //p' "$SITE_FILE")
  STORE_KEY=$(sed -n '2,4s/^# tls-key: //p' "$SITE_FILE")
  [[ -z "$STORE_CERT" ]] || echo "Keeping the store's own certificate from $SITE_FILE: $STORE_CERT"
fi
if [[ -n "$STORE_CERT$STORE_KEY" ]]; then
  [[ -n "$STORE_CERT" && -n "$STORE_KEY" ]] || die "--tls-cert and --tls-key go together."
  tls_resolve "$STORE_CERT" "$STORE_KEY"; STORE_CERT=$TLS_PAIR_CERT; STORE_KEY=$TLS_PAIR_KEY
  check_tls_pair "$STORE_CERT" "$STORE_KEY"
  for h in $DOMAINS; do
    cert_covers "$STORE_CERT" "$h" || die "$STORE_CERT does not name $h. Make the certificate for every store domain (a wildcard covers one level). Nothing was changed."
  done
elif [[ "$TLS_MODE" == cert ]]; then
  for h in $DOMAINS; do
    cert_covers "$TLS_CERT" "$h" || warn "the server's certificate $TLS_CERT does not cover $h: browsers (or Cloudflare in Full (strict)) will reject it. Give the store its own with --tls-cert/--tls-key."
  done
fi

manage() { /usr/local/bin/primzel-manage "$@"; }
export STORE_SCHEMA="$SCHEMA" STORE_NAME="$NAME" STORE_DOMAINS="$DOMAINS" STORE_THEME="$THEME" STORE_PLAN="$PLAN" \
       STORE_PAID_UNTIL="$PAID_UNTIL" STORE_TRIAL="$TRIAL" STORE_OWNER_EMAIL="$OWNER_EMAIL"

# Every value reaches Python through the environment above, never inside the code.
PY_CHECK='
import os, sys
from django_tenants.utils import get_public_schema_name
from apps.subscriptions import registry, resolver
from apps.subscriptions.models import TenantSubscription, Tier, TierEntitlement
from apps.themes.resolver import newest_approved
from multitenancy.models import Domain, Tenant
schema = os.environ["STORE_SCHEMA"]
errors = []
if schema == get_public_schema_name():
    errors.append("the public schema is the platform, not a store.")
tenant = Tenant.objects.filter(schema_name=schema).first()
for host in os.environ["STORE_DOMAINS"].split():
    found = Domain.objects.select_related("tenant").filter(domain__iexact=host).first()
    if found is not None and found.tenant.schema_name != schema:
        errors.append(f"{host} is already a domain of schema {found.tenant.schema_name}.")
version = newest_approved(os.environ["STORE_THEME"])
if version is None:
    errors.append("theme " + os.environ["STORE_THEME"] + " has no approved platform version. Publish the themes first: setup-production.sh --publish-themes")
plan = os.environ["STORE_PLAN"]
tier = Tier.objects.filter(slug=plan).first() if plan else None
if plan and tier is None:
    errors.append(f"plan {plan} does not exist. Plans: " + (", ".join(Tier.objects.values_list("slug", flat=True)) or "none"))
# Domains other than the primary count against the custom domain limit of the plan, which the Domain guard enforces. Work
# out the limit the store will have, so a refusal comes here, before anything changes.
KEY = "domains.max_custom"
def tier_limit(t):
    row = t and TierEntitlement.objects.filter(tier=t, entitlement__key=KEY, entitlement__is_active=True).select_related("entitlement").first()
    return row.value() if row else registry.get(KEY).default
sub = tenant and TenantSubscription.objects.select_related("tier").filter(tenant=tenant).first()
if sub is None and tier is not None:
    limit, label = tier_limit(tier), "plan " + tier.slug
elif tenant is not None:
    limit, label = resolver.get_limit(tenant, KEY), "the current plan of the store"
else:
    fallback = Tier.fallback()
    limit, label = tier_limit(fallback), ("plan " + fallback.slug if fallback else "the default plan")
hosts = os.environ["STORE_DOMAINS"].split()
existing = set(Domain.objects.filter(tenant=tenant).values_list("domain", flat=True)) if tenant else set()
has_primary = tenant is not None and Domain.objects.filter(tenant=tenant, is_primary=True).exists()
custom = Domain.objects.filter(tenant=tenant, is_primary=False).count() if tenant else 0
custom += sum(1 for i, h in enumerate(hosts) if h not in existing and (has_primary or i > 0))
if limit is not None and custom > limit:
    errors.append(f"{label} allows {limit} custom domain(s) besides the primary one; this would make {custom}. Give a --plan with more custom domains, or leave out --extra-domains.")
for error in errors:
    print("ERROR " + error)
print("STORE " + ("exists " + tenant.name if tenant else "new"))
if version is not None:
    print(f"THEME {version.theme.name} {version.version}")
sys.exit(1 if errors else 0)
'

PY_CREATE='
import datetime, os
from apps.subscriptions import services as subscriptions
from apps.subscriptions.guards import LimitReached
from apps.subscriptions.models import TenantSubscription, Tier
from multitenancy.models import Domain, Tenant
schema, hosts = os.environ["STORE_SCHEMA"], os.environ["STORE_DOMAINS"].split()
tenant = Tenant.objects.filter(schema_name=schema).first()
if tenant is None:
    tenant = Tenant(schema_name=schema, name=os.environ["STORE_NAME"], template_dir_name=os.environ["STORE_THEME"],
                    paid_until=datetime.date.fromisoformat(os.environ["STORE_PAID_UNTIL"]),
                    on_trial=os.environ["STORE_TRIAL"] == "1")
    tenant.save()  # creates the schema and runs its migrations
    print("Created store " + schema)
else:
    print("Store " + schema + " already exists; its name and billing fields are kept.")
plan = os.environ["STORE_PLAN"]
if plan:
    sub = TenantSubscription.objects.select_related("tier").filter(tenant=tenant).first()
    if sub is None:
        subscriptions.assign_tier(tenant, Tier.objects.get(slug=plan),
                                  datetime.date.fromisoformat(os.environ["STORE_PAID_UNTIL"]),
                                  TenantSubscription.MONTHLY, None, note="add-store.sh")
        print("Plan: assigned " + plan)
    elif sub.tier.slug == plan:
        print("Plan: already on " + plan)
    else:
        print("Plan: already on " + sub.tier.slug + "; left as it is (change plans in Platform admin -> Subscriptions).")
has_primary = Domain.objects.filter(tenant=tenant, is_primary=True).exists()
for host in hosts:
    try:
        domain, created = Domain.objects.get_or_create(
            domain=host, defaults={"tenant": tenant, "is_primary": not has_primary and host == hosts[0]})
    except LimitReached as error:
        raise SystemExit(f"{host}: {error.messages[0]} Assign a plan with more custom domains, then re-run.")
    if domain.tenant_id != tenant.pk:
        raise SystemExit(host + " belongs to another store.")
    has_primary = has_primary or domain.is_primary
    print(("Added domain " if created else "Domain already present: ") + host)
'

PY_THEME='
import os
from apps.themes import services as themes
from apps.themes.resolver import newest_approved
from multitenancy.models import Tenant
tenant = Tenant.objects.get(schema_name=os.environ["STORE_SCHEMA"])
pin = themes.current_pin(tenant)
if pin is None:
    version = newest_approved(os.environ["STORE_THEME"])
    themes.admin_pin(tenant, version, user=themes.system_actor())
    print(f"Theme: pinned {version.theme.name} {version.version}")
else:
    print(f"Theme: already uses {pin.version.theme.name} {pin.version.version}; left as it is.")
'

PY_OWNER_EXISTS='
import os
from django.contrib.auth import get_user_model
User = get_user_model()
email = os.environ["STORE_OWNER_EMAIL"]
print("yes" if User.objects.filter(**{User.USERNAME_FIELD: email}).exists() or User.objects.filter(email__iexact=email).exists() else "no")
'

check_out=$(manage shell -v 0 -c "$PY_CHECK" 2>&1) || {
  sed -n 's/^ERROR /  - /p' <<<"$check_out" >&2
  grep -q '^ERROR ' <<<"$check_out" || printf '%s\n' "$check_out" >&2
  die "the store cannot be added (see above). Nothing was changed."
}
store_state=$(sed -n 's/^STORE //p' <<<"$check_out")
theme_version=$(sed -n 's/^THEME //p' <<<"$check_out")
echo "Store $SCHEMA: ${store_state}"
echo "Domains: $DOMAINS (primary $PRIMARY)"
echo "Theme: $theme_version (pinned only if the store has no theme yet)"
[[ -z "$PLAN" ]] || echo "Plan: $PLAN (assigned only if the store has no plan yet)"
if [[ -n "$STORE_CERT" ]]; then
  echo "nginx: $SITE_FILE (HTTPS with the store's own certificate $STORE_CERT)"
else
  echo "nginx: $SITE_FILE (HTTPS mode: $TLS_MODE)"
fi

if (( DRY_RUN )); then
  echo
  echo "Dry run: every check passed. Nothing was changed."
  exit 0
fi

# ----------------------------------------------------------------------------------------------------------------------
log "Store, plan and domains"
# ----------------------------------------------------------------------------------------------------------------------
[[ "$store_state" == new ]] && echo "Creating the schema and running its migrations (can take a few minutes)..."
manage shell -v 0 -c "$PY_CREATE"

log "Store data"
manage tenant_command oscar_populate_countries --initial-only --schema="$SCHEMA"
if [[ "$(env_get "$APP_ENV" LOCAL_STORAGE)" != s3 ]]; then
  manage collectstatic_schemas --noinput --schema="$SCHEMA" >/dev/null || die "collectstatic failed for schema $SCHEMA"
fi
manage shell -v 0 -c "$PY_THEME"

if [[ -n "$OWNER_EMAIL" ]]; then
  log "Owner account"
  if [[ "$(manage tenant_command shell --schema="$SCHEMA" -v 0 -c "$PY_OWNER_EXISTS" | tail -n1)" == yes ]]; then
    echo "A user with login or email $OWNER_EMAIL already exists in this store; not creating another."
  else
    echo "Choose a password for $OWNER_EMAIL (typed at Django's prompt, not shown):"
    manage create_tenant_superuser --schema="$SCHEMA" --username="$OWNER_EMAIL" --email="$OWNER_EMAIL"
  fi
fi

# ----------------------------------------------------------------------------------------------------------------------
log "ALLOWED_HOSTS"
# ----------------------------------------------------------------------------------------------------------------------
allowed() {  # allowed HOST: does ALLOWED_HOSTS already accept HOST (exact, ".parent" or "*")
  local e entries
  IFS=',' read -ra entries <<<"$(env_get "$APP_ENV" ALLOWED_HOSTS)"
  for e in "${entries[@]}"; do
    e=$(echo "${e,,}")
    [[ "$e" == '*' || "$e" == "$1" ]] && return 0
    [[ "$e" == .* && ( "$1" == *"$e" || "$1" == "${e#.}" ) ]] && return 0
  done
  return 1
}
added=""
for h in $DOMAINS; do
  allowed "$h" && continue
  current=$(env_get "$APP_ENV" ALLOWED_HOSTS)
  env_set "$APP_ENV" ALLOWED_HOSTS "${current:+$current,}$h"
  added="$added $h"
done
if [[ -n "$added" ]]; then
  echo "Added$added; restarting the web service to read it."
  systemctl restart primzel-web
else
  echo "Already allowed (subdomains of ${MAIN_DOMAIN:-the main domain} need no change)."
fi

# ----------------------------------------------------------------------------------------------------------------------
log "nginx ($SITE_FILE)"
# ----------------------------------------------------------------------------------------------------------------------
tls_header=""
if [[ -n "$STORE_CERT" ]]; then
  # Its own certificate, whatever the server's mode. nginx picks it by SNI (Cloudflare's Origin Server Name).
  tls_header="# tls-cert: $STORE_CERT
# tls-key: $STORE_KEY
"
  http_redirect="$(tls_redirect_server "$DOMAINS")
"
  listen_block="$(tls_directives "$STORE_CERT" "$STORE_KEY" | sed '2,$s/^/    /')"
elif [[ "$TLS_MODE" == cert ]]; then
  http_redirect="$(tls_redirect_server "$DOMAINS")
"
  listen_block="include $SNIPPET_TLS;"
else
  http_redirect=""
  listen_block="listen 80;
    listen [::]:80;"
fi
nginx_stage "$SITE_FILE"
[[ -n "$SITE_LINK" ]] && nginx_stage "$SITE_LINK"
cat > "$SITE_FILE" <<EOF
$STORE_MARKER for store $SCHEMA: re-run add-store.sh to change it, do not edit this file.
${tls_header}# Everything but the host names and its own certificate comes from $SNIPPETS/primzel-*.conf (setup-production.sh).
$http_redirect
server {
    $listen_block
    server_name $DOMAINS;

    include $SNIPPET_APP;
}
EOF
[[ -n "$SITE_LINK" ]] && ln -sfn "$SITE_FILE" "$SITE_LINK"
nginx_apply "the store's nginx site"
echo "Wrote $SITE_FILE and reloaded nginx."

if [[ "$TLS_MODE" == letsencrypt && -z "$STORE_CERT" ]]; then
  log "Let's Encrypt certificate"
  cert_args=(--cert-name "primzel-store-$SCHEMA")
  for h in $DOMAINS; do cert_args+=(-d "$h"); done
  # --keep-until-expiring: on re-runs this only re-installs the existing certificate into the rewritten site file.
  certbot --nginx --non-interactive --agree-tos --redirect --keep-until-expiring "${cert_args[@]}" \
    || warn "certbot failed. Check that DNS for $DOMAINS points here, then re-run. Logins need HTTPS (secure cookies)."
fi

# ----------------------------------------------------------------------------------------------------------------------
log "Health check"
# ----------------------------------------------------------------------------------------------------------------------
sleep 2
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $PRIMARY" http://127.0.0.1:8000/ || true)
echo "gunicorn answered HTTP $code for Host: $PRIMARY"
if [[ "$TLS_MODE" == http && -z "$STORE_CERT" ]]; then
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $PRIMARY" http://127.0.0.1/ || true)
else
  code=$(curl -sk -o /dev/null -w '%{http_code}' --resolve "$PRIMARY:443:127.0.0.1" "https://$PRIMARY/" || true)
fi
echo "nginx answered HTTP $code for $PRIMARY"

cat <<EOF

Done: store $SCHEMA at $DOMAINS.

Still to do outside this server:
  - DNS / Cloudflare: route each domain to this server. With a Cloudflare tunnel, add a Public Hostname per domain
    pointing at the same service as the main site (for example HTTPS://localhost:443 with Origin Server Name set).
    Cloudflare's free certificate for *.${MAIN_DOMAIN:-example.com} covers one level only (shop.${MAIN_DOMAIN:-example.com}, not a.shop.${MAIN_DOMAIN:-example.com}).
  - Store owner: sign in at https://$PRIMARY/dashboard/
EOF
