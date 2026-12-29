"""Re-encrypt stored SMTP passwords under the first MAIL_SECRET_KEYS key: the platform default (public schema) and
every store's own server (each store schema).

--dry-run only counts: rows, values not encrypted yet (plain), and nothing is written. Output and audit lines never
contain values or exception messages (only the exception class name).

Safe key retirement:
  1. Put the new key FIRST and keep the old key: MAIL_SECRET_KEYS=<new>,<old>
  2. Run `rotate_mail_secrets` (every schema must succeed; a failed schema makes the command exit non-zero).
  3. Switch to ONLY the new key and run `rotate_mail_secrets --dry-run`. If it completes without errors, every
     value decrypts with the new key alone, and the old key can be removed.
"""
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import TextField
from django.db.models.functions import Cast
from django_tenants.utils import get_public_schema_name, get_tenant_model, schema_context

from apps.mail import crypto

audit_logger = logging.getLogger('primzel.audit')


def rotate_rows(model, dry_run):
    """Re-encrypt `model`'s passwords in the current schema. Returns counts."""
    crypto.get_fernet()
    result = {'rows': 0, 'plain': 0, 'rewritten': 0}
    with transaction.atomic():
        queryset = model.objects.all() if dry_run else model.objects.select_for_update()  # a dry run takes no locks
        rows = queryset.order_by('pk').annotate(raw=Cast('password', TextField())).values_list('pk', 'raw')
        for pk, value in rows:
            result['rows'] += 1
            if not value:
                continue
            if crypto.is_encrypted(value):
                value = crypto.decrypt(value)
            else:
                result['plain'] += 1
            if not dry_run:
                # update() runs get_prep_value, so the value is encrypted again under the first key.
                model.objects.filter(pk=pk).update(password=value)
                result['rewritten'] += 1
    return result


class Command(BaseCommand):
    help = ('Re-encrypt stored SMTP passwords under the first MAIL_SECRET_KEYS key, in the public schema and every '
            'store schema. To retire a key: run with <new>,<old>; then switch to ONLY <new> and run --dry-run; if '
            'it completes, remove <old>.')

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Count only; write nothing.')

    def handle(self, *args, dry_run=False, **options):
        from apps.dashboard.settings.models import StoreMailSettings
        from apps.mail.models import PlatformMailSettings

        public = get_public_schema_name()
        targets = [(public, PlatformMailSettings)] + [
            (schema, StoreMailSettings) for schema in get_tenant_model().objects.exclude(schema_name=public)
            .order_by('schema_name').values_list('schema_name', flat=True)]
        failed = []
        for schema, model in targets:
            try:
                with schema_context(schema):
                    result = rotate_rows(model, dry_run)
            except Exception as exc:  # noqa: BLE001 - report per schema, never the message (it could hold data)
                failed.append(schema)
                self.stderr.write('schema={} error={}'.format(schema, type(exc).__name__))
                audit_logger.warning('mail_audit action=rotate scope=%s schema=%s dry_run=%s result=%s',
                                     'platform' if schema == public else 'store', schema, dry_run,
                                     type(exc).__name__)
                continue
            audit_logger.info('mail_audit action=rotate scope=%s schema=%s rows=%s plain=%s rewritten=%s dry_run=%s '
                              'result=ok', 'platform' if schema == public else 'store', schema, result['rows'],
                              result['plain'], result['rewritten'], dry_run)
            self.stdout.write('schema={} rows={rows} plain={plain} rewritten={rewritten}{}'.format(
                schema, ' (dry run)' if dry_run else '', **result))
        if failed:
            raise CommandError('Rotation failed for {} schema(s): {}'.format(len(failed), ', '.join(failed)))
