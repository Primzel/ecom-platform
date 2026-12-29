# Dashboard-managed SMTP: design

Issue: [#98](https://github.com/Primzel/ecom-platform/issues/98)

Store owners and the platform operator need to set the outgoing mail server (SMTP) from the dashboard instead of the server's environment. Today the settings only read `EMAIL_BACKEND` from the environment. When no mail server is reachable, sending falls back to `localhost:25`, and the order confirmation email fails with `ConnectionRefusedError`.

Issue #98 holds this design and the implementation plan; the PR links there.

Related but separate: a failed order email currently fails checkout after the order is saved. That's tracked on its own, and this feature doesn't fix it.

## Decisions

| Question | Decision |
|---|---|
| Who sets SMTP | **The platform admin sets a default, and each store can optionally use its own server.** Stores without their own server use the platform default. |
| Checks on store-entered hosts | **Strict:** mail ports only; the host must resolve only to public addresses, checked at every connection; TLS required. |
| Password encryption | **A new, separate key, `MAIL_SECRET_KEYS`** (Fernet / MultiFernet, rotatable), independent of `PAYMENT_SECRET_KEYS`. |

## Routing: one mail backend

A new backend, `apps.mail.backends.TenantMailBackend` (set as `EMAIL_BACKEND`), resolves the mail server **each time it opens a connection**. Every existing send path uses it with no call-site changes:
- Oscar order and communication emails (`apps/communication/utils.py`)
- `apps/customer/utils.py`
- password reset
- the store settings **Send test email** button (`apps/dashboard/settings/services.py:send_test_email`)
- Celery tasks (tenant-schemas-celery sets the schema)

Lookup order:
1. **The store's own server:** `StoreMailSettings` in the current store schema, if `enabled`. Strict checks apply.
2. **The platform default:** `PlatformMailSettings` in the public schema, if `enabled`. Port, TLS and timeout checks apply; private addresses are allowed, since only platform superusers can set it.
3. **The environment:** `EMAIL_HOST` etc. from the server environment. The Ubuntu setup script's settings file starts reading these, which fixes the advice it already prints.
4. **None of these:** sending raises `MailNotConfigured`, a clear error instead of a connection to `localhost:25`. `fail_silently=True` is honoured.

Rejected alternative: passing a mail connection at every call site. It's more code, and new code paths would miss it.

## Data

- **Abstract `apps.mail.models.MailServerFields`:** `enabled`, `host` (253 characters), `port` (default 587), `security` (`starttls` | `ssl`), `username` (254 characters, may be blank), `password` (an encrypted text field under `MAIL_SECRET_KEYS`, may be blank), `version` (for concurrent-edit detection, like store settings), `updated_at`.
- **`apps.mail.models.PlatformMailSettings`:** in the public schema only (`apps.mail` is a shared app). A single row. Adds `default_from_email`.
- **`apps.dashboard.settings.models.StoreMailSettings`:** in each store schema. A single row. The From address stays in `Setting.store_from_email`. Adds the permission `change_mail_server`.
- **Passwords:** write-only. Pages and APIs return only `password_set: true/false`. On save, a blank or missing password keeps the stored one, and `clear_password: true` removes it.

## Strict checks (store-entered servers)

Run **at every connection**, not only when saving:
- **Port** must be one of 25, 465, 587 or 2525.
- **Address:** the host is resolved with `getaddrinfo`. *Every* returned address must be `ipaddress.ip_address(...).is_global` (IPv4-mapped IPv6 addresses are unwrapped first), otherwise the connection is refused. This blocks loopback, RFC 1918, link-local, CGNAT, multicast, reserved and unspecified addresses.
- **Pinned connection:** the socket connects to the **first address that passed the check**, which stops a DNS rebind between check and connect. TLS still verifies the certificate against the **host name**: SNI and hostname checking use the configured host.
- **TLS required:** `security` must be `starttls` or `ssl`, and there's no unencrypted option. The certificate must verify (default trust store, `check_hostname=True`).
- **Timeout:** 10 seconds.
- **Save-time checks** run the same rules so mistakes show up early. They also check the host name syntax.

The platform default gets the same port, TLS and timeout rules, but private addresses are allowed (for example, a relay on the operator's own network).

## Who can edit

- **The store's mail server:** active store superusers, or active staff with `settings.change_mail_server`. Plain staff are refused. Enforced in the view *and* in the service layer (deny by default).
- **The platform default:** active platform superusers, on the public schema, on a host in `PLATFORM_ADMIN_HOSTS`, the same rule as the Themes admin (`apps/themes/admin.py:can_manage`).

## Screens

- **Store dashboard → Store settings → Email server:** a "Use my own mail server" toggle, the host, port, security, username and password fields, a "password saved" indicator with a remove option, and the existing **Send test email** button, which tests the settings as saved.
- **Platform admin → Mail server:** the same fields plus the default From address, with a write-only password field and a **Send test email** button that sends to the signed-in admin's own address.

## Audit and logs

- Audit lines go to the `primzel.audit` logger: `mail_audit action=<saved|password_cleared|test_sent|test_failed|refused> scope=<platform|store> fields=<names> user_id=<id> schema=<schema> result=<ok|error class|reason code>`.
- **Never logged:** field values, passwords, host names, email addresses or mail-server reply text. Failures are logged by **exception class** only, because SMTP replies can contain addresses.

## Configuration and deployment

- **`e_store_primzel/settings/mail.py`:** `MAIL_SECRET_KEYS` (comma-separated Fernet keys; the first one encrypts). Test runs get a throwaway key, the same pattern as `PAYMENT_SECRET_KEYS`. There's no other fallback.
- **System check `mail.W001`:** `TenantMailBackend` is active, `MAIL_SECRET_KEYS` is missing, and a stored password exists.
- **`manage.py rotate_mail_secrets [--dry-run]`:** re-encrypts the passwords in the public schema and every store schema under the first key. Output and audit lines never contain values.
- **`deploy/ubuntu/setup-production.sh`:**
  - generates `MAIL_SECRET_KEYS` once, in `/etc/primzel/app.env` (0600 root)
  - sets `EMAIL_BACKEND` to `TenantMailBackend` on new installs only (`env_default`, so existing servers keep their value)
  - the production settings file reads `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `DEFAULT_FROM_EMAIL` and `SERVER_EMAIL` from the environment
  - fixes the post-install note
- **ECS / CloudFormation:** unchanged. The default `EMAIL_BACKEND` in `settings/base.py` stays the console backend, so nothing there needs the new key.

## Out of scope

- Checkout failing when the order email fails (separate issue).
- A subscription feature switch that limits which plans may use their own server. It can be added later.
- OAuth or API mail providers (SES, SendGrid API); this covers SMTP only.

## Compliance controls affected

- **IA-5:** stored authenticators (SMTP passwords: encrypted, write-only)
- **SC-12 / SC-13:** key management and encryption (`MAIL_SECRET_KEYS`, rotation)
- **SC-7:** boundary protection (outbound connections set by stores, private ranges blocked)
- **SC-8:** transmission confidentiality (TLS to the mail server, verified certificate)
- **AC-3 / AC-6:** access enforcement and least privilege (superuser or explicit permission)
- **AU-2 / AU-3 / AU-12:** audit events and content (field names only)

**This touches credential storage, encryption and audit logging, so it needs a security review before merge.**

## Tests (acceptance)

- **Lookup order:** store → platform → environment → `MailNotConfigured`, and `fail_silently` is honoured.
- **Strict refusals:**
  - ports outside the allowed list
  - `127.0.0.1`, `::1`, `10.0.0.5`, `192.168.1.10`, `169.254.169.254`, `100.64.0.1`, `::ffff:127.0.0.1`
  - a host that resolves to one public **and** one private address
  - a host that doesn't resolve
  - `security` missing or not TLS
- **Pinning:** the socket connects to the checked address; TLS `server_hostname` is the configured host.
- **The password never appears** in the store API response, the platform admin HTML, audit lines or warning logs.
- **Crypto:** values are stored with the `enc:v1:` prefix; a wrong key raises an error with no value in it; rotation re-encrypts under the new key, and its dry run writes nothing.
- **Permissions:** plain staff, customers, inactive users and anonymous users are refused (in views and services); store users are refused on the platform page; the platform page is refused off the platform host.
- **Tenant isolation:** store A's settings are never used for store B; a store request never writes to `PlatformMailSettings`.
- **Regression:** the existing `send_test_email` tests and the checkout tests pass.
