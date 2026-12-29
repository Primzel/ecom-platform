# Dashboard-managed SMTP: implementation plan

Issue: [#98](https://github.com/Primzel/ecom-platform/issues/98). Spec: [2026-12-29-dashboard-smtp-design.md](../specs/2026-12-29-dashboard-smtp-design.md).

> For agentic workers: implement task by task (superpowers:subagent-driven-development or superpowers:executing-plans). Write the test first in each task (TDD). Commit after each task. Branch from the latest `master`.

**Goal:** dashboard-managed SMTP with a platform default and optional per-store servers, strict outbound checks, and encrypted write-only passwords.

**Architecture:** a shared `apps.mail` app (abstract fields, the platform model, crypto, guards, resolver, backend, audit, admin), a tenant-side `StoreMailSettings` in `apps.dashboard.settings` with its service, view and JS, and one `EMAIL_BACKEND` that resolves the configuration per connection.

**Tech stack:** Django 5.2, django-oscar 4.0, django-tenants, `cryptography` (already a dependency). **No new dependencies.**

## Global constraints

- Test data is obviously fake: `ACME-TEST`, `@example.test`, `smtp.example.test`, and documentation IP ranges (`192.0.2.0/24`, `198.51.100.0/24`, `2001:db8::/32`) for "public" addresses, mocked through `getaddrinfo`.
- Never log or return a password, host name, email address or SMTP reply. Log exception class names only.
- Authorization denies by default, checked in the view **and** the service layer.
- Every query runs in the current schema; platform rows are only written from the public schema.
- Allowed ports: `frozenset({25, 465, 587, 2525})`. Connect timeout: `10` seconds.
- Run tests with `python manage.py test <label>` (inside the dev web container: `docker exec -w /src/backend/ <web container> python3 manage.py test <label>`).

## File map

| File | Responsibility |
|---|---|
| `apps/mail/__init__.py`, `apps/mail/apps.py` | App config; registers the system check |
| `apps/mail/crypto.py` | `MAIL_SECRET_KEYS` MultiFernet, `encrypt`/`decrypt`, `EncryptedTextField` |
| `apps/mail/guards.py` | Port, TLS, host syntax and public-address checks |
| `apps/mail/models.py` | `MailServerFields` (abstract), `PlatformMailSettings` |
| `apps/mail/resolver.py` | `MailConfig`, `resolve_config()` |
| `apps/mail/backends.py` | `PinnedSMTP`, `PinnedSMTP_SSL`, `TenantMailBackend` |
| `apps/mail/audit.py` | `audit(action, scope, user, fields=(), result='ok')` |
| `apps/mail/admin.py`, `apps/mail/templates/admin/mail/...` | Platform admin page and test button |
| `apps/mail/management/commands/rotate_mail_secrets.py` | Key rotation |
| `apps/mail/tests/...` | Tests for the above |
| `apps/dashboard/settings/models.py` | `StoreMailSettings` and permission `change_mail_server` |
| `apps/dashboard/settings/mail_services.py` | `serialize_mail`, `save_mail_settings`, `can_manage_mail` |
| `apps/dashboard/settings/views.py`, `urls` | `MailSettingsView` (GET data, POST save) |
| `apps/dashboard/settings/static/settings/store-settings.js`, template | Email server section |
| `e_store_primzel/settings/mail.py`, `settings/__init__.py`, `install_apps.py` | Key setting; `apps.mail` in `SHARED_APPS` |
| `deploy/ubuntu/setup-production.sh`, `README.md`, `.local.env.example` | Key generation, env `EMAIL_*`, docs |

### Task 1: `apps.mail` app, key setting and crypto

**Files:** create `apps/mail/{__init__,apps,crypto}.py`, `e_store_primzel/settings/mail.py`, `apps/mail/tests/test_crypto.py`. Modify `e_store_primzel/settings/__init__.py` (include `mail.py`), `install_apps.py` (add `'apps.mail'` to `SHARED_APPS` only).

**Produces:** `crypto.encrypt(str) -> str`, `crypto.decrypt(str) -> str`, `crypto.EncryptedTextField`, `crypto.MailKeysNotConfigured(ImproperlyConfigured)`, `crypto.MailSecretDecryptionError(Exception)`, `crypto.PREFIX = 'enc:v1:'`.

- [ ] Write the failing tests:
  - `test_round_trip_uses_prefix`: `encrypt('ACME-TEST-pass')` starts with `enc:v1:` and `decrypt` returns the input.
  - `test_missing_keys_raise`: with `override_settings(MAIL_SECRET_KEYS=[])`, `encrypt` raises `MailKeysNotConfigured`.
  - `test_wrong_key_error_has_no_value`: a value encrypted under key A, decrypted with `[B]`, raises `MailSecretDecryptionError`, and `'ACME-TEST-pass'` isn't in `str(exc)`.
  - `test_plain_value_refused`: `decrypt('plain')` raises.
  - `test_first_key_encrypts_any_decrypts`: with `[B, A]`, a token made with `[A]` decrypts.
- [ ] Run `python manage.py test apps.mail.tests.test_crypto`. Expected: import error or failures.
- [ ] Implement `settings/mail.py`:
  ```python
  import os, sys
  # Fernet keys for SMTP passwords, comma-separated. The first key encrypts; all keys decrypt. Never commit a key.
  MAIL_SECRET_KEYS = [k.strip() for k in os.getenv('MAIL_SECRET_KEYS', '').split(',') if k.strip()]
  if not MAIL_SECRET_KEYS and len(sys.argv) > 1 and sys.argv[1] == 'test':
      from cryptography.fernet import Fernet
      MAIL_SECRET_KEYS = [Fernet.generate_key().decode('ascii')]
  ```
- [ ] Implement `apps/mail/crypto.py`, mirroring `apps/payment/crypto.py` (same structure, `@sensitive_variables`, no plain-text fallback, `value_to_string` re-encrypts) but reading `settings.MAIL_SECRET_KEYS` and raising the mail error classes. Leave `apps/payment/crypto.py` untouched.
- [ ] Run the tests. Expected: PASS.
- [ ] Commit: `feat(mail): add apps.mail with MAIL_SECRET_KEYS encryption`.

### Task 2: outbound checks (`guards.py`)

**Files:** create `apps/mail/guards.py`, `apps/mail/tests/test_guards.py`.

**Produces:** `ALLOWED_PORTS`, `CONNECT_TIMEOUT = 10`, `class MailHostRefused(Exception)` with a `.reason` code (`port|tls|syntax|unresolvable|private`), `check_static(host: str, port: int, security: str) -> None`, `resolve_addresses(host: str, port: int, *, public_only: bool) -> list[str]` (vetted addresses in `getaddrinfo` order).

- [ ] Write the failing tests, with `getaddrinfo` patched (`mock.patch('apps.mail.guards.socket.getaddrinfo')`):
  - Ports `24`, `80`, `6379` and `5432` are refused with `reason == 'port'`; `25`, `465`, `587` and `2525` pass.
  - `security` of `''` or `'none'` is refused with `reason == 'tls'`.
  - Host syntax: `''`, `'-bad.example.test'`, `'a' * 254`, `'smtp.example.test:25'` and `'http://x'` are refused with `reason == 'syntax'`.
  - With `public_only=True`, each of `127.0.0.1`, `::1`, `10.0.0.5`, `172.16.0.1`, `192.168.1.10`, `169.254.169.254`, `100.64.0.1`, `0.0.0.0`, `224.0.0.1` and `::ffff:127.0.0.1` is refused with `reason == 'private'`.
  - Mixed results `['198.51.100.7', '10.0.0.5']` are refused (every address must be public).
  - `socket.gaierror` gives `reason == 'unresolvable'`.
  - With `public_only=False`, `10.0.0.5` is returned.
  - The exception text never contains the host string.

  Use `ipaddress.ip_address('198.51.100.7')` patched so it counts as global: documentation ranges aren't `is_global`, so wrap the check in a `_is_public(ip)` helper and patch that in the "passes" tests. Assert the real `_is_public` returns False for every private address listed above.
- [ ] Run them. Expected: FAIL.
- [ ] Implement:
  ```python
  import ipaddress, re, socket
  ALLOWED_PORTS = frozenset({25, 465, 587, 2525})
  CONNECT_TIMEOUT = 10
  TLS_MODES = frozenset({'starttls', 'ssl'})
  _LABEL = re.compile(r'^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$')

  class MailHostRefused(Exception):
      def __init__(self, reason):
          super().__init__('mail server refused: ' + reason)
          self.reason = reason

  def _valid_host(host):
      if not host or len(host) > 253:
          return False
      try:
          ipaddress.ip_address(host)
          return True
      except ValueError:
          return all(_LABEL.match(label) for label in host.rstrip('.').split('.'))

  def check_static(host, port, security):
      if port not in ALLOWED_PORTS:
          raise MailHostRefused('port')
      if security not in TLS_MODES:
          raise MailHostRefused('tls')
      if not _valid_host(host):
          raise MailHostRefused('syntax')

  def _is_public(ip):
      if ip.version == 6 and ip.ipv4_mapped:
          ip = ip.ipv4_mapped
      return ip.is_global and not ip.is_multicast

  def resolve_addresses(host, port, *, public_only):
      try:
          infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
      except (socket.gaierror, UnicodeError):
          raise MailHostRefused('unresolvable') from None
      addresses = list(dict.fromkeys(info[4][0] for info in infos))
      if not addresses:
          raise MailHostRefused('unresolvable')
      if public_only and not all(_is_public(ipaddress.ip_address(a.split('%')[0])) for a in addresses):
          raise MailHostRefused('private')
      return addresses
  ```
- [ ] Run them. Expected: PASS.
- [ ] Commit: `feat(mail): outbound SMTP host, port and TLS checks`.

### Task 3: models and migrations

**Files:** create `apps/mail/models.py`, `apps/mail/migrations/0001_initial.py` (`makemigrations mail`), `apps/mail/tests/test_models.py`. Modify `apps/dashboard/settings/models.py` and add a migration with `makemigrations settings`.

**Produces:**
- `MailServerFields` (abstract): `enabled`, `host`, `port`, `security`, `username`, `password`, `version`, `updated_at`, plus a `password_set` property.
- `PlatformMailSettings.current() -> PlatformMailSettings | None` (row `pk=1`, read from the public schema).
- `StoreMailSettings.current()`.
- Permission `settings.change_mail_server`.

- [ ] Write the failing tests:
  - Both models allow only `pk=1` (a `CheckConstraint`, as in `FooterSettings`).
  - The password is stored encrypted: a raw `SELECT password` starts with `enc:v1:`.
  - `password_set` is False for `''`.
  - `StoreMailSettings` rows in store A aren't visible in store B (two `TenantTestCase` schemas).
  - `PlatformMailSettings.current()` works from a store schema (the public schema is on the search path) and returns None when there's no row.
  - The permission `change_mail_server` exists.
- [ ] Implement the abstract model:
  ```python
  class MailServerFields(models.Model):
      SECURITY_CHOICES = [('starttls', 'STARTTLS'), ('ssl', 'SSL/TLS')]
      enabled = models.BooleanField(default=False)
      host = models.CharField(max_length=253, blank=True)
      port = models.PositiveIntegerField(default=587)
      security = models.CharField(max_length=10, choices=SECURITY_CHOICES, default='starttls')
      username = models.CharField(max_length=254, blank=True)
      password = EncryptedTextField(blank=True, default='')
      version = models.PositiveIntegerField(default=1)
      updated_at = models.DateTimeField(auto_now=True)
      class Meta:
          abstract = True
      @property
      def password_set(self):
          return bool(self.password)
  ```
  `PlatformMailSettings(MailServerFields)` adds `default_from_email = models.EmailField(blank=True)` and the `pk=1` constraint. `StoreMailSettings(MailServerFields)` gets `Meta.permissions = [('change_mail_server', 'Can change the store mail server')]` and the `pk=1` constraint.
- [ ] Generate the migrations, run the tests, and check `python manage.py makemigrations --check --dry-run` is clean.
- [ ] Commit: `feat(mail): platform and store mail settings models`.

### Task 4: resolver

**Files:** create `apps/mail/resolver.py`, `apps/mail/tests/test_resolver.py`.

**Consumes:** the Task 3 models. **Produces:**
```python
@dataclass(frozen=True)
class MailConfig:
    scope: str            # 'store' | 'platform' | 'environment'
    host: str
    port: int
    security: str         # 'starttls' | 'ssl' | 'none' (environment only)
    username: str
    password: str = field(repr=False)
    from_email: str       # '' = leave the message's From as it is
    public_only: bool     # True for 'store'

class MailNotConfigured(Exception): ...

def resolve_config() -> MailConfig  # raises MailNotConfigured
```
- [ ] Write the failing tests:
  - An enabled store row wins over the platform row.
  - A disabled store row falls through to the platform row.
  - A disabled or missing platform row falls through to `settings.EMAIL_HOST` when it's set and isn't `'localhost'` (`override_settings`).
  - Nothing configured raises `MailNotConfigured`.
  - On the public schema, store rows are never consulted.
  - `repr(config)` doesn't contain the password.
- [ ] Implement: read `StoreMailSettings.current()` (skip it when `connection.schema_name == get_public_schema_name()`), then `PlatformMailSettings.current()`, then the environment (`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_SSL` → `ssl`, `EMAIL_USE_TLS` → `starttls`, otherwise `none`). Treat Django's default `EMAIL_HOST == 'localhost'` as "not configured".
- [ ] Run the tests (PASS), then commit: `feat(mail): resolve the mail server per store, platform, environment`.

### Task 5: the pinned SMTP backend

**Files:** create `apps/mail/backends.py`, `apps/mail/tests/test_backends.py`.

**Consumes:** `resolve_config`, `check_static`, `resolve_addresses`, `CONNECT_TIMEOUT`. **Produces:** `TenantMailBackend` (subclass of `django.core.mail.backends.smtp.EmailBackend`).

- [ ] Write the failing tests (patch `socket.create_connection`, `getaddrinfo` and `_is_public`; no real network):
  - `send_messages` with a store config connects to the **vetted address** `('198.51.100.7', 587)`, not to the host name.
  - For `starttls`, `starttls()` is called with a context that has `check_hostname=True`, and `server_hostname` equals `'smtp.example.test'`.
  - For `ssl`, `wrap_socket` gets `server_hostname='smtp.example.test'`.
  - A private resolution raises `MailHostRefused` before any socket is created.
  - `MailNotConfigured` propagates, or returns 0 when `fail_silently=True`.
  - A store config with `security='none'` is refused.
  - The platform config allows `10.0.0.5`.
  - The environment config uses Django's normal behaviour.
  - When `config.from_email` is set and `message.from_email == settings.DEFAULT_FROM_EMAIL`, From is replaced.
  - A refusal writes an audit line with `action=refused result=<reason>` and no host.
- [ ] Implement:
  ```python
  class _Pinned:
      def __init__(self, host, port, *, address, **kwargs):
          self._pinned_address = address
          super().__init__(host, port, **kwargs)
      def _get_socket(self, host, port, timeout):
          return socket.create_connection((self._pinned_address, port), timeout, self.source_address)

  class PinnedSMTP(_Pinned, smtplib.SMTP):
      pass  # starttls() uses self._host (the configured name) for SNI and the certificate check

  class PinnedSMTP_SSL(_Pinned, smtplib.SMTP_SSL):
      def _get_socket(self, host, port, timeout):
          sock = socket.create_connection((self._pinned_address, port), timeout, self.source_address)
          return self.context.wrap_socket(sock, server_hostname=self._host)

  class TenantMailBackend(EmailBackend):
      def open(self):
          if self.connection:
              return False
          config = resolve_config()
          if config.scope == 'environment':
              return super().open()
          check_static(config.host, config.port, config.security)
          address = resolve_addresses(config.host, config.port, public_only=config.public_only)[0]
          self.host, self.port = config.host, config.port
          self.username, self.password = config.username, config.password
          self.use_ssl, self.use_tls = config.security == 'ssl', config.security == 'starttls'
          self.timeout = CONNECT_TIMEOUT
          self._config, self._address = config, address
          return super().open()

      @property
      def connection_class(self):
          address = getattr(self, '_address', None)
          if address is None:
              return super().connection_class
          cls = PinnedSMTP_SSL if self.use_ssl else PinnedSMTP
          return functools.partial(cls, address=address)
  ```
  Wrap `open()` so that `MailNotConfigured` and `MailHostRefused` honour `fail_silently` and write the audit line. Override `_send` to apply `config.from_email`. Leave `ssl_context` as Django's default, which verifies certificates.
- [ ] Run the tests (PASS), then commit: `feat(mail): TenantMailBackend with checked, pinned SMTP connections`.

### Task 6: audit, store service and permission

**Files:** create `apps/mail/audit.py`, `apps/dashboard/settings/mail_services.py`, `apps/dashboard/settings/tests/test_mail_services.py`.

**Produces:**
- `audit(action, scope, user, fields=(), result='ok')`
- `can_manage_mail(user) -> bool`
- `serialize_mail(row) -> dict`: keys `version`, `enabled`, `host`, `port`, `security`, `username`, `password_set`. **No password.**
- `save_mail_settings(data: dict, user) -> StoreMailSettings`: raises `PermissionDenied`, `InvalidData` or `StaleSettingsError`.

- [ ] Write the failing tests:
  - These users are refused by `save_mail_settings` and `serialize` access: anonymous, inactive, customer, and plain staff.
  - Staff with the permission, and superusers, are allowed.
  - A blank password keeps the stored one; `clear_password` removes it.
  - Enabling with a `port` of 6379, `security='none'`, a private-resolving host or an invalid host returns `InvalidData` with a field-specific, translated message that doesn't echo the host.
  - A version mismatch raises `StaleSettingsError`.
  - The audit line lists changed field **names** (with `password` named but never valued), and doesn't include `ACME-TEST-pass` or `smtp.example.test`.
  - Disabling needs no host checks.
- [ ] Implement, reusing `apps.dashboard.ajax.InvalidData` and the store settings' `StaleSettingsError` and version pattern (`services._lock_current` style, `select_for_update`). Run the save-time checks through `check_static` and `resolve_addresses(public_only=True)`.
- [ ] Run the tests (PASS), then commit: `feat(settings): store mail server service with permission and audit`.

### Task 7: store dashboard view and UI

**Files:** modify `apps/dashboard/settings/views.py`, the settings URLs, `templates/settings/dashboard/...`, `static/settings/store-settings.js`, `store-settings.css`. Test in `apps/dashboard/settings/tests/test_mail_views.py`.

**Consumes:** the Task 6 services.

- [ ] Write the failing tests:
  - `GET` returns `serialize_mail`, and the JSON has no `password` key.
  - `POST` saves through the service.
  - Plain staff get 403 on both.
  - CSRF is enforced: use the client with `enforce_csrf_checks=True`.
  - The rendered settings page HTML doesn't contain the stored password.
  - The existing `send_test_email` tests still pass, now through `TenantMailBackend` (`override_settings(EMAIL_BACKEND=...)` with a patched connection).
- [ ] Implement `MailSettingsView(JsonApiView)` with a `get` handler, and a `can_manage_mail` check in `dispatch` on top of `StaffRequiredMixin`. In the JS, add an "Email server" panel shown only when the API says `can_manage: true`. The password input is `type=password` with `autocomplete=new-password`, shows "Password saved" when `password_set` is true, and has a "Remove saved password" checkbox. Labels go through the page's translation strings (`page_strings`).
- [ ] Run the tests (PASS), then commit: `feat(settings): Email server section in store settings`.

### Task 8: platform admin page

**Files:** create `apps/mail/admin.py`, `apps/mail/templates/admin/mail/platformmailsettings/change_form.html`, `apps/mail/tests/test_admin.py`.

- [ ] Write the failing tests:
  - A platform superuser on a host in `PLATFORM_ADMIN_HOSTS` sees the page.
  - Staff who aren't superusers, store superusers on store hosts, and requests on hosts outside the list are all refused (403 or hidden from the admin index).
  - The password widget never renders a value.
  - A blank password keeps it; clearing removes it.
  - "Send test email" sends to the signed-in admin's address, rate-limited to one a minute per user (reuse the cache-key pattern from `send_test_email`), and writes an audit line.
  - Adding is allowed only when no row exists, and delete is denied.
- [ ] Implement a `ModelAdmin` with access from `apps.themes.admin.can_manage` (move it to a shared helper if importing it would create a cycle). Use a `ModelForm` with `forms.CharField(widget=forms.PasswordInput(render_value=False), required=False)` and a `clear_password` BooleanField, validated with `check_static` and `resolve_addresses(public_only=False)`. The test-email view is admin-wrapped (`self.admin_site.admin_view`) and POST-only.
- [ ] Run the tests (PASS), then commit: `feat(mail): platform mail server admin page`.

### Task 9: key rotation command and system check

**Files:** create `apps/mail/management/commands/rotate_mail_secrets.py`, `apps/mail/checks.py`, `apps/mail/tests/test_rotate.py`, `apps/mail/tests/test_checks.py`.

- [ ] Write the failing tests:
  - With keys `[B, A]`, rotation re-encrypts the platform and store rows so they decrypt with `[B]` alone.
  - `--dry-run` writes nothing and reports counts.
  - A schema that fails makes the command exit non-zero, and the output has no values.
  - `mail.W001` is raised when the backend is active, the keys are missing and a stored password exists, and isn't raised otherwise.
- [ ] Implement, following `apps/payment/management/commands/rotate_payment_secrets.py` (the public schema plus each store schema through `schema_context`, `select_for_update`, the same retirement instructions in the docstring).
- [ ] Run the tests (PASS), then commit: `feat(mail): rotate_mail_secrets and key check`.

### Task 10: setup script, production settings and docs

**Files:** modify `deploy/ubuntu/setup-production.sh`, `README.md` (single-server section and production checklist), `.local.env.example`.

- [ ] In the script:
  - Generate `MAIL_SECRET_KEYS` once into `$APP_ENV`, the same way the script generates `PAYMENT_SECRET_KEYS` (`if [[ -z "$(env_get "$APP_ENV" MAIL_SECRET_KEYS)" ]]; then env_set … "$("$RELEASE/.venv/bin/python" -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"`), and print a back-up reminder. It goes in `app.env`, not `payment.env`, because every unit that sends email (web, the Celery workers including the themes worker) needs it, and payment keys must stay out of the themes worker.
  - Change the `EMAIL_BACKEND` default to `apps.mail.backends.TenantMailBackend`. It stays `env_default`, so existing servers keep their value.
  - Add to the generated `env/local.py`:
    ```python
    EMAIL_HOST = os.environ.get('EMAIL_HOST', 'localhost')
    EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
    EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
    EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
    EMAIL_USE_TLS = env_bool('EMAIL_USE_TLS', True)
    EMAIL_USE_SSL = env_bool('EMAIL_USE_SSL', False)
    DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'webmaster@localhost')
    SERVER_EMAIL = os.environ.get('SERVER_EMAIL', DEFAULT_FROM_EMAIL)
    ```
  - Replace post-install note 3 with: set the mail server in **Platform admin → Mail server**, or set `EMAIL_*` in `app.env`.
- [ ] Verify with `bash -n`. Then, in an `ubuntu:24.04` container, run the settings section and check that `MAIL_SECRET_KEYS` is created once and kept on re-runs, an existing `EMAIL_BACKEND` isn't overwritten, and `manage.py check --deploy` passes with the generated `local.py`.
- [ ] Update the README: how to set SMTP (platform admin, store settings, or env), the strict checks, and `rotate_mail_secrets`.
- [ ] Commit: `feat(deploy): mail key and EMAIL_* settings for single-server installs`.

### Task 11: full verification and review

- [ ] `python manage.py test` (the full suite, as CI runs it with `POSTGRES_HOST=localhost`), and `makemigrations --check --dry-run`.
- [ ] `grep` the diff for real-looking hosts, keys or addresses. Only `example.test` and documentation IP ranges are allowed.
- [ ] Manual check in the dev stack:
  - save a store server pointing at `127.0.0.1` and see it refused
  - set the platform default to a local SMTP sink
  - send the test email from both pages
  - check the `mail_audit` lines contain no values
- [ ] Open the PR linking this issue, with the security notes (controls above) and a request for security review.

## Self-review (done)

- **Spec coverage:** routing → Tasks 4–5; data → 3; strict checks → 2 and 5; permissions → 6–8; screens → 7–8; audit → 5–6 and 8; configuration → 1, 9 and 10; tests → each task, plus 11.
- **Names used across tasks:** `resolve_config`, `MailConfig`, `MailNotConfigured`, `check_static`, `resolve_addresses`, `MailHostRefused.reason`, `serialize_mail`, `save_mail_settings`, `can_manage_mail`.

