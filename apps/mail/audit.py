"""Audit lines for mail settings and sends, on the primzel.audit logger.

Field names, ids, the schema and a result code only. Never field values, passwords, host names, email addresses or
mail-server replies (they can contain addresses): failures are recorded by exception class name.
"""
import logging

from django.db import connection

audit_logger = logging.getLogger('primzel.audit')


def audit(action, scope, user, fields=(), result='ok'):
    level = logging.INFO if result == 'ok' else logging.WARNING
    audit_logger.log(level, 'mail_audit action=%s scope=%s fields=%s user_id=%s schema=%s result=%s', action, scope,
                     ','.join(sorted(fields)) or '-', getattr(user, 'pk', None),
                     getattr(connection, 'schema_name', None), result)
