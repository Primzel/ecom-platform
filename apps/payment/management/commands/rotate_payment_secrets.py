"""Re-encrypt payment gateway secrets under the first PAYMENT_SECRET_KEYS key, in every store schema.

--dry-run only counts: rows, values not encrypted yet (plain), and nothing is written. Output never contains values.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import TextField
from django.db.models.functions import Cast
from django_tenants.utils import get_public_schema_name, get_tenant_model, schema_context

from apps.payment import crypto
from apps.payment.models import PaymentMethod

FIELDS = ('secret_key', 'signing_secret_key')


def rotate_current_schema(dry_run):
    crypto.get_fernet()
    rows = (PaymentMethod.objects.order_by('pk')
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
    help = 'Re-encrypt payment gateway secrets under the first PAYMENT_SECRET_KEYS key, in every store schema.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Count only; write nothing.')

    def handle(self, *args, dry_run=False, **options):
        tenants = get_tenant_model().objects.exclude(schema_name=get_public_schema_name()).order_by('schema_name')
        for tenant in tenants:
            with schema_context(tenant.schema_name):
                result = rotate_current_schema(dry_run)
            self.stdout.write('schema={} rows={rows} plain={plain} rewritten={rewritten}{}'.format(
                tenant.schema_name, ' (dry run)' if dry_run else '', **result))
