"""Factories for payment dashboard tests. All data is obviously fake (ACME-TEST, sk_test_FAKE)."""
from decimal import Decimal as D

from django.contrib.auth.models import Permission
from django.test import override_settings
from django.utils import timezone
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase as BaseTenantTestCase, make_user  # noqa: F401
from apps.payment.models import PaymentMethod
from primzel.payment_gateways.models import AvailablePaymentGateway

Order = get_model('order', 'Order')
Source = get_model('payment', 'Source')
SourceType = get_model('payment', 'SourceType')



class TenantTestCase(BaseTenantTestCase):
    def setUp(self):
        super().setUp()
        # Pages use {% static %}; the S3 manifest storage has no manifest in tests.
        static = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        static.enable()
        self.addCleanup(static.disable)


VIEW_PERM = 'payment.view_payments_dashboard'
CHANGE_PERM = 'payment.change_paymentmethod'


def make_gateway(slug, is_active=True):
    gateway, _ = AvailablePaymentGateway.objects.get_or_create(
        slug=slug, defaults={'name': 'ACME-TEST {}'.format(slug), 'is_active': is_active})
    return gateway


def make_method(slug='cod', **fields):
    fields.setdefault('title', 'ACME-TEST {}'.format(slug))
    fields.setdefault('publishable_key', 'pk_test_FAKE_0000')
    fields.setdefault('secret_key', 'sk_test_FAKE_0000abcd')
    return PaymentMethod.objects.create(payment_gateway=make_gateway(slug), **fields)


def make_payment(number, amount, currency='GBP', refunded=0, method='ACME-TEST COD', placed=None,
                 debited=None):
    order = Order.objects.create(number=number, currency=currency, total_incl_tax=D(amount),
                                 total_excl_tax=D(amount), date_placed=placed or timezone.now())
    source_type, _ = SourceType.objects.get_or_create(name=method)
    return Source.objects.create(order=order, source_type=source_type, currency=currency,
                                 amount_allocated=D(amount), amount_debited=D(amount if debited is None else debited), amount_refunded=D(refunded))


def grant(user, *perms):
    for perm in perms:
        app_label, codename = perm.split('.')
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return user
