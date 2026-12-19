"""Re-encrypt payment gateway secrets under the first PAYMENT_SECRET_KEYS key, in every store schema.

--dry-run only counts: rows, values not encrypted yet (plain), and nothing is written. Output and audit lines never
contain values, or exception messages (only the exception class name).

Safe key retirement:
  1. Put the new key FIRST and keep the old key: PAYMENT_SECRET_KEYS=<new>,<old>
  2. Run `rotate_payment_secrets` (all schemas must succeed; a failed schema makes the command exit non-zero).
  3. Switch to ONLY the new key and run `rotate_payment_secrets --dry-run`. If it completes without errors,
     every value decrypts with the new key alone, and the old key can be removed.
"""
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import TextField
from django.db.models.functions import Cast
from django_tenants.utils import get_public_schema_name, get_tenant_model, schema_context

from apps.payment import crypto
from apps.payment.models import PaymentMethod

audit_logger = logging.getLogger('primzel.audit')

FIELDS = ('secret_key', 'signing_secret_key')


def rotate_current_schema(dry_run):
    crypto.get_fernet()
    # A dry run takes no locks.
    queryset = PaymentMethod.objects.all() if dry_run else PaymentMethod.objects.select_for_update()
    rows = (queryset.order_by('pk')
            .annotate(raw_secret=Cast('secret_key', TextField()), raw_signing=Cast('signing_secret_key', TextField()))
            .values_list('pk', 'raw_secret', 'raw_signing'))
    result = {'rows': 0, 'plain': 0, 'rewritten': 0}
    with transaction.atomic():
        for pk, *values in rows:
            result['rows'] += 1
            changes = {}
            for field, value in zip(FIELDS, values):
                if not value:
                    continue
                if not crypto.is_encrypted(value):
                    result['plain'] += 1
                    changes[field] = value
                else:
                    changes[field] = crypto.decrypt(value)
            if changes and not dry_run:
                # update() runs get_prep_value, so each value is encrypted again under the first key.
                PaymentMethod.objects.filter(pk=pk).update(**changes)
                result['rewritten'] += 1
    return result


class Command(BaseCommand):
    help = ('Re-encrypt payment gateway secrets under the first PAYMENT_SECRET_KEYS key, in every store schema. '
            'To retire a key: run with <new>,<old>; then switch to ONLY <new> and run --dry-run; if it completes, '
            'remove <old>.')

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Count only; write nothing.')

    def handle(self, *args, dry_run=False, **options):
        tenants = get_tenant_model().objects.exclude(schema_name=get_public_schema_name()).order_by('schema_name')
        failed = []
        for tenant in tenants:
            schema = tenant.schema_name
            try:
                with schema_context(schema):
                    result = rotate_current_schema(dry_run)
            except Exception as exc:  # noqa: BLE001 - report per schema, never the message (it could hold data)
                failed.append(schema)
                self.stderr.write('schema={} error={}'.format(schema, type(exc).__name__))
                audit_logger.warning('payment_secrets_audit action=payment_secrets_rotate outcome=error schema=%s '
                                     'dry_run=%s error=%s', schema, dry_run, type(exc).__name__)
                continue
            audit_logger.info('payment_secrets_audit action=payment_secrets_rotate outcome=ok schema=%s rows=%s '
                              'plain=%s rewritten=%s dry_run=%s', schema, result['rows'], result['plain'],
                              result['rewritten'], dry_run)
            self.stdout.write('schema={} rows={rows} plain={plain} rewritten={rewritten}{}'.format(
                schema, ' (dry run)' if dry_run else '', **result))
        if failed:
            raise CommandError('Rotation failed for {} schema(s): {}'.format(len(failed), ', '.join(failed)))
