"""Encrypts existing gateway secrets in this schema. Reversible: the reverse decrypts with the same keys.

Rewrites live secrets. Run against a shared or production database only with explicit approval, after a backup and
`manage.py rotate_payment_secrets --dry-run`. Safe to run twice: values that are already encrypted are skipped.

Note: this imports the live `apps.payment.crypto`, not a frozen copy. A future `enc:v2` format must keep `encrypt`,
`decrypt` and `is_encrypted` compatible with `enc:v1` (so this migration still works on an old database), or freeze
copies of them here.
"""
from django.db import migrations

from apps.payment import crypto

FIELDS = ('secret_key', 'signing_secret_key')


def encrypt_secrets(apps, schema_editor):
    PaymentMethod = apps.get_model('payment', 'PaymentMethod')
    crypto.get_fernet()  # fail before touching any row when keys are missing
    for row in PaymentMethod.objects.only('pk', *FIELDS).order_by('pk'):
        changes = {field: crypto.encrypt(getattr(row, field)) for field in FIELDS
                   if getattr(row, field) and not crypto.is_encrypted(getattr(row, field))}
        if changes:
            PaymentMethod.objects.filter(pk=row.pk).update(**changes)


def decrypt_secrets(apps, schema_editor):
    PaymentMethod = apps.get_model('payment', 'PaymentMethod')
    crypto.get_fernet()
    for row in PaymentMethod.objects.only('pk', *FIELDS).order_by('pk'):
        changes = {field: crypto.decrypt(getattr(row, field)) for field in FIELDS
                   if crypto.is_encrypted(getattr(row, field))}
        if changes:
            PaymentMethod.objects.filter(pk=row.pk).update(**changes)


class Migration(migrations.Migration):
    dependencies = [('payment', '0012_paymentmethod_secret_text')]

    operations = [migrations.RunPython(encrypt_secrets, decrypt_secrets)]
