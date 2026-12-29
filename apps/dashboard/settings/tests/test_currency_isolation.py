"""Two stores: changing one store's currency never touches the other's settings, prices or payment methods.
All data is obviously fake (ACME-TEST, example.test)."""
import datetime

from django_tenants.utils import get_tenant_domain_model, get_tenant_model, schema_context, tenant_context
from oscar.core.loading import get_model

from apps.dashboard.dashboard_payment.tests.utils import make_method
from apps.dashboard.settings import services
from apps.dashboard.settings.models import Setting
from apps.dashboard.settings.tests.test_currency import make_stockrecord
from apps.dashboard.settings.tests.test_currency_service import make_admin
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting
from apps.payment.models import PaymentMethod
from apps.subscriptions.testing import put_on_unlimited_tier

StockRecord = get_model('partner', 'StockRecord')
OTHER_SCHEMA = 'acme_test_currency_b'


def drop_other_tenant():
    with schema_context('public'):
        tenant = get_tenant_model().objects.filter(schema_name=OTHER_SCHEMA).first()
        if tenant:
            tenant.delete(force_drop=True)


class CurrencyIsolationTests(TenantTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(drop_other_tenant)  # registered before creation: dropped even if setup fails midway
        with schema_context('public'):
            cls.other = get_tenant_model()(schema_name=OTHER_SCHEMA, name='ACME-TEST Currency B',
                                           paid_until=datetime.date(2099, 1, 1), on_trial=False)
            cls.other.save(verbosity=0)  # creates and migrates the schema
            get_tenant_domain_model().objects.create(domain='acme-test-currency-b.example.test', tenant=cls.other,
                                                     is_primary=True)
            put_on_unlimited_tier(cls.other)

    def setUp(self):
        super().setUp()
        for tenant in (self.tenant, self.other):
            with tenant_context(tenant):
                make_setting(currency='USD')
                make_stockrecord('USD')
                make_method('stripe', price_currency='USD', currency_factory=100, is_active=True)
        self.addCleanup(self.clear_other)

    def clear_other(self):
        with tenant_context(self.other):
            PaymentMethod.objects.all().delete()
            StockRecord.objects.all().delete()
            Setting.objects.all().delete()

    def test_changing_one_store_leaves_the_other_alone(self):
        with tenant_context(self.tenant):
            services.change_store_currency('EUR', Setting.current().version, make_admin())
            self.assertEqual(Setting.current().currency, 'EUR')
        with tenant_context(self.other):
            self.assertEqual(Setting.current().currency, 'USD')
            self.assertEqual(set(StockRecord.objects.values_list('price_currency', flat=True)), {'USD'})
            self.assertEqual(set(PaymentMethod.objects.values_list('price_currency', 'currency_factory')),
                             {('USD', 100)})
