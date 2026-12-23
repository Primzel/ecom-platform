"""Audit events for themes. Names, versions, schema names and user ids only: never file contents, emails or keys."""
import logging

from django.db import connection

audit_logger = logging.getLogger('primzel.audit')


def audit(action, *, theme='-', version='-', user=None, result='ok', schema=None):
    audit_logger.info('themes_audit action=%s theme=%s version=%s tenant_schema=%s user_id=%s result=%s',
                      action, theme, version, schema or getattr(connection, 'schema_name', '-'),
                      getattr(user, 'pk', None), result)
