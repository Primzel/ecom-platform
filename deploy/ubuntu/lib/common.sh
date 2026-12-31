# Helpers shared by setup-production.sh and add-store.sh. Sourced, never run on its own.
# shellcheck shell=bash disable=SC2034  # the constants are used by the scripts that source this

APP_USER="primzel"
BASE=/opt/primzel
ETC=/etc/primzel
VAR=/var/lib/primzel
APP_ENV=$ETC/app.env
PAY_ENV=$ETC/payment.env
NGINX_ENV=$ETC/nginx.env          # HTTPS mode and certificate paths, written by setup-production.sh for add-store.sh
SNIPPETS=/etc/nginx/snippets
SNIPPET_APP=$SNIPPETS/primzel-app.conf   # headers and locations, included by every primzel server block
SNIPPET_TLS=$SNIPPETS/primzel-tls.conf   # listen 443 ssl + certificate (--tls-cert installs only)
SETUP_MARKER='# Written by setup-production.sh'
STORE_MARKER='# Written by add-store.sh'

host_re='^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$'
ident_re='^[a-z_][a-z0-9_]{0,62}$'

log()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mWARNING: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

# ----------------------------------------------------------------------------------------------------------------------
# Env files (values are written single-quoted, which both systemd and bash read the same way)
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
# nginx
# ----------------------------------------------------------------------------------------------------------------------
nginx_load() {  # check the running config and read it once into $nginx_dump
  nginx -t -q 2>/dev/null || die "the existing nginx configuration does not pass 'nginx -t'. Fix it first; nothing was changed."
  # Read once: piping 'nginx -T' into 'grep -q' can fail under pipefail (SIGPIPE) and look like "not found".
  nginx_dump=$(nginx -T 2>/dev/null)
}

ours() {  # ours FILE MARKER: a regular file whose first line is MARKER (a file our scripts wrote)
  [[ -f "$1" && ! -L "$1" ]] && head -n1 "$1" | grep -qF "$2"
}

site_paths() {  # site_paths NAME -> sets SITE_FILE and SITE_LINK for this nginx's layout
  # sites-enabled/ if this nginx includes it (Ubuntu's package), else conf.d/ (nginx.org packages).
  if grep -qE '^\s*include\s+/etc/nginx/sites-enabled/' <<<"$nginx_dump"; then
    SITE_FILE="/etc/nginx/sites-available/$1"; SITE_LINK="/etc/nginx/sites-enabled/$1"
  else
    SITE_FILE="/etc/nginx/conf.d/$1.conf"; SITE_LINK=""
  fi
}

site_claimable() {  # site_claimable MARKER: refuse a SITE_FILE or SITE_LINK that someone else owns
  if [[ -e "$SITE_FILE" ]] && ! ours "$SITE_FILE" "$1"; then
    die "$SITE_FILE already exists and was not written by this script. Nothing was changed."
  fi
  if [[ -n "$SITE_LINK" && ( -e "$SITE_LINK" || -L "$SITE_LINK" ) && "$(readlink -f "$SITE_LINK")" != "$SITE_FILE" ]]; then
    die "$SITE_LINK already exists and does not point to $SITE_FILE. Nothing was changed."
  fi
}

other_server_names() {  # every server_name served by files other than SITE_FILE (+ DEFAULT_SERVER if one is set)
  # nginx -T names each file by the path it was included through (sites-enabled/ for a symlinked site), so skip ours by
  # both paths. Directives can share a line ("server { listen 80; server_name a b; }"), and text after # is a comment.
  awk -v ours="$SITE_FILE" -v link="${SITE_LINK:-/nonexistent}" '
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
    END { scan(buf) }' <<<"$nginx_dump"
}

# Changing several nginx files as one step: nginx_stage each file before writing it, then nginx_apply. If 'nginx -t'
# fails, every staged file is put back as it was (or removed if it did not exist) and nginx is not reloaded.
# Backups live in their own folder, which no nginx include reads.
NGINX_STAGED=()
NGINX_BACKUP_DIR=""
nginx_stage() {  # nginx_stage FILE
  local f="$1" b=""
  if [[ -e "$f" || -L "$f" ]]; then
    if [[ -z "$NGINX_BACKUP_DIR" ]]; then
      NGINX_BACKUP_DIR="/etc/nginx/primzel-backups/$(date -u +%Y%m%d%H%M%S)-$$"
      install -d -m 700 /etc/nginx/primzel-backups "$NGINX_BACKUP_DIR"
    fi
    b="$NGINX_BACKUP_DIR/$(tr '/' '_' <<<"${f#/etc/nginx/}")"
    cp -P -p "$f" "$b"
  fi
  NGINX_STAGED+=("$f|$b")
}
nginx_apply() {  # nginx_apply WHAT: test, then reload or roll back
  local e f b
  if ! nginx -t; then
    for e in "${NGINX_STAGED[@]}"; do
      f=${e%%|*}; b=${e#*|}
      rm -f "$f"
      [[ -z "$b" ]] || cp -P -p "$b" "$f"
    done
    NGINX_STAGED=()
    die "$1 failed 'nginx -t'; the previous state was put back and nginx was not reloaded."
  fi
  NGINX_STAGED=()
  systemctl enable nginx >/dev/null 2>&1 || true
  systemctl reload nginx
}

tls_redirect_server() {  # tls_redirect_server NAMES: port 80 only redirects to HTTPS
  cat <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name $1;
    server_tokens off;
    return 301 https://\$host\$request_uri;
}
EOF
}

cert_covers() {  # cert_covers CERT HOST: is HOST one of the certificate's DNS names (a wildcard covers one level)
  local san base host="${2,,}"
  for san in $(openssl x509 -in "$1" -noout -ext subjectAltName 2>/dev/null | tr ',' '\n' | sed -n 's/^ *DNS://p'); do
    san=${san,,}
    [[ "$san" == "$host" ]] && return 0
    if [[ "$san" == '*.'* ]]; then
      base=${san#\*.}
      [[ "$host" == *".$base" && "${host%".$base"}" != *.* ]] && return 0
    fi
  done
  return 1
}

tls_resolve() {  # tls_resolve CERT KEY -> TLS_PAIR_CERT and TLS_PAIR_KEY as absolute paths, or die
  [[ -f "$1" && -f "$2" ]] || die "--tls-cert / --tls-key: file not found."
  TLS_PAIR_CERT=$(readlink -f "$1"); TLS_PAIR_KEY=$(readlink -f "$2")
  # The paths go into nginx config: allow only characters that cannot end or open a directive.
  local p
  for p in "$TLS_PAIR_CERT" "$TLS_PAIR_KEY"; do
    [[ "$p" =~ ^/[A-Za-z0-9._/@+-]+$ ]] || die "$p: use a path with only letters, digits and . _ / @ + -"
  done
}

check_tls_pair() {  # check_tls_pair CERT KEY (absolute paths): key private to root, PEM files that belong together, valid
  local cert="$1" key="$2" cert_pub key_pub
  (( ( 8#$(stat -c %a "$key") & 8#077 ) == 0 )) && [[ "$(stat -c %u "$key")" == 0 ]] \
    || die "$key must be owned by root and not readable by others: sudo chown root:root $key && sudo chmod 600 $key"
  cert_pub=$(openssl x509 -in "$cert" -noout -pubkey 2>/dev/null) && [[ -n "$cert_pub" ]] \
    || die "$cert is not a PEM certificate (it should start with -----BEGIN CERTIFICATE-----)."
  key_pub=$(openssl pkey -in "$key" -pubout 2>/dev/null) && [[ -n "$key_pub" ]] \
    || die "$key is not a PEM private key (it should start with -----BEGIN PRIVATE KEY-----)."
  [[ "$cert_pub" == "$key_pub" ]] || die "$cert and $key do not belong together."
  openssl x509 -in "$cert" -noout -checkend 0 >/dev/null || die "$cert has expired."
}

tls_directives() {  # tls_directives CERT KEY: listen 443 ssl with this certificate, one directive per line
  printf '%s\n' 'listen 443 ssl;' 'listen [::]:443 ssl;' "ssl_certificate $1;" "ssl_certificate_key $2;" \
    'ssl_protocols TLSv1.2 TLSv1.3;' 'ssl_session_cache shared:primzel_ssl:10m;' 'ssl_session_timeout 1d;'
}
