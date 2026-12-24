"""Audit events for themes. Names, versions, schema names and user ids only: never file contents, emails or keys.

Actions: install, approve, revoke, allow, disallow, pin, rollback, preview_start, preview_end, admin_pin,
migrate_legacy, cache_fill, and for store-uploaded themes (store_services): upload, process, scan
(result=clean|infected|error), archive, submit, approve, reject, get. `target_id` is the database id a store asked for
(a job or version id); it lets denied lookups of another store's ids be traced without logging anything else.
"""
import logging
import re

from django.db import connection

audit_logger = logging.getLogger('primzel.audit')
TARGET_RE = re.compile(r'^[0-9A-Za-z-]{1,64}$')


def audit(action, *, theme='-', version='-', user=None, result='ok', schema=None, target_id=None):
    line = 'themes_audit action=%s theme=%s version=%s tenant_schema=%s user_id=%s result=%s'
    args = [action, theme, version, schema or getattr(connection, 'schema_name', '-'), getattr(user, 'pk', None),
            result]
    if target_id is not None:
        target = str(target_id)
        line += ' target_id=%s'
        args.append(target if TARGET_RE.match(target) else 'invalid')
    audit_logger.info(line, *args)
