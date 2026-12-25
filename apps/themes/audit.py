"""Audit events for themes. Names, versions, schema names and user ids only: never file contents, emails or keys.

Actions:
- platform and store pins (services): install, approve, revoke, allow, disallow, pin, rollback, preview_start,
  preview_end, admin_pin, migrate_legacy, entitlement_unpin (system, user_id=None); cache_fill (cache);
- store-uploaded themes (store_services): upload, process, scan (result=clean|infected|error), archive, submit, view,
  list (denials only), approve, reject, review_queue;
- rendering (resolver, loader): preview_denied (a session preview that failed its per-request check, dropped),
  cache_fallback (a store-tier version could not be served; reason=<error class>; to_theme/to_version say what was
  served instead, `-` for platform templates), review_sandbox (a sandbox token accepted), review_sandbox_denied (a
  correctly signed token refused: reason=status|expired|schema; never the token itself; unsigned or malformed tokens
  are a debug log line only), review_sandbox_url (a reviewer made a sandbox link);
- store assets (services, store_services): publish_assets (on approval, after commit; result=ok|error),
  unpublish_assets (reject, revoke, takedown, purge);
- operations (apps.themes.operations, public schema, platform operator only): takedown_repin (tenant_schema=the
  pinned store, reason=<outcome>), takedown, purge_unpin, purge_version, purge_job, purge_store
  (result=dry_run|denied|feature_on|conflict|error|ok:…|files_failed:…, `,forced` when the feature was on).
  Free-text reasons stay in the version's review note, never in the audit line.

`target_id` is the database id that was asked for (a job or version id). It lets denied lookups of another store's ids
be traced without logging anything else.
"""
import logging
import re

from django.db import connection

audit_logger = logging.getLogger('primzel.audit')
TARGET_RE = re.compile(r'^[0-9A-Za-z-]{1,64}$')
FIELD_RE = re.compile(r'^[0-9A-Za-z._-]{1,64}$')  # theme names, versions and reason codes


def audit(action, *, theme='-', version='-', user=None, result='ok', schema=None, target_id=None, to_theme=None,
          to_version=None, reason=None):
    line = 'themes_audit action=%s theme=%s version=%s tenant_schema=%s user_id=%s result=%s'
    args = [action, theme, version, schema or getattr(connection, 'schema_name', '-'), getattr(user, 'pk', None),
            result]
    if target_id is not None:
        target = str(target_id)
        line += ' target_id=%s'
        args.append(target if TARGET_RE.match(target) else 'invalid')
    for label, value in (('to_theme', to_theme), ('to_version', to_version), ('reason', reason)):
        if value is not None:
            text = str(value)
            line += f' {label}=%s'
            args.append(text if FIELD_RE.match(text) else 'invalid')
    audit_logger.info(line, *args)
