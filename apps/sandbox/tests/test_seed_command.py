"""The seed_sandbox command and its seeders. Every value is obviously fake (ACME-TEST, _FAKE_, @example.test)."""
import os
import shutil
import tempfile
from decimal import Decimal as D
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import override_settings
from oscar.core.loading import get_model

from apps.catalogue.tests.utils import TenantTestCase
from apps.checkout.gateways import allowed_payment_methods
from apps.partner.strategy import Selector
from apps.payment.models import PaymentMethod
from apps.sandbox import scenarios
from apps.sandbox.seeders import resolve
from apps.subscriptions import registry

Option = get_model('catalogue', 'Option')
OrderAndItemCharges = get_model('shipping', 'OrderAndItemCharges')
Product = get_model('catalogue', 'Product')
ProductAttribute = get_model('catalogue', 'ProductAttribute')
ProductAttributeValue = get_model('catalogue', 'ProductAttributeValue')
ProductClass = get_model('catalogue', 'ProductClass')
ProductImage = get_model('catalogue', 'ProductImage')
StockRecord = get_model('partner', 'StockRecord')

FAKE_ENV = {'SEED_STRIPE_TEST_PUBLISHABLE_KEY': 'pk_test_ACMETESTpub', 'SEED_STRIPE_TEST_SECRET_KEY':
            'sk_test_ACMETESTsecretvalue', 'SEED_PAYPAL_SANDBOX_CLIENT_ID': 'ACME-TEST-paypal-client',
            'SEED_PAYPAL_SANDBOX_SECRET': 'ACME-TEST-paypal-secretvalue'}
NO_SEED_ENV = {k: v for k, v in os.environ.items() if not k.startswith('SEED_')}
GATEWAY_PACKAGES = Path(__file__).resolve().parents[3] / 'primzel' / 'payment_gateways' / 'gateway'


def seed(*args, env=None):
    out = StringIO()
    with mock.patch.dict('os.environ', dict(NO_SEED_ENV, **(env or {})), clear=True):
        call_command('seed_sandbox', *args, stdout=out)
    return out.getvalue()


def counts():
    return {'products': Product.objects.count(), 'stock': StockRecord.objects.count(),
            'images': ProductImage.objects.count(), 'values': ProductAttributeValue.objects.count(),
            'methods': PaymentMethod.objects.count(), 'shipping': OrderAndItemCharges.objects.count(),
            'users': get_user_model().objects.count()}


class SandboxTestCase(TenantTestCase):
    """
    Per-test settings (django-tenants' setUpClass skips super(), so class-level override_settings would not apply),
    and a temporary media folder with local storages, so tests never write to S3.
    """

    def setUp(self):
        super().setUp()
        media_root = tempfile.mkdtemp(prefix='acme-test-media-')
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)
        self.enterContext(override_settings(MEDIA_ROOT=media_root, STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}))
        self.enterContext(override_settings(DEBUG=False, SANDBOX_SEED_ALLOWED=True, SANDBOX_SEED_SCHEMAS=[],
                                            SANDBOX_SEED_DB_HOSTS=['localhost', '127.0.0.1', '::1',
                                                                   'psql.primzel.com', '']))


def product(upc):
    return Product.objects.get(upc=upc)


class SeedCommandTests(SandboxTestCase):
    def test_full_seed_creates_every_scenario(self):
        output = seed()
        for scenario in scenarios.STANDALONE + scenarios.PARENTS:
            self.assertTrue(Product.objects.filter(upc=scenario['upc']).exists(), scenario['upc'])
            self.assertIn(scenario['upc'], output)
        for scenario in scenarios.PARENTS:
            self.assertEqual(product(scenario['upc']).children.count(), len(scenario['variants']))
        self.assertEqual(set(OrderAndItemCharges.objects.values_list('code', flat=True)),
                         {s['code'] for s in scenarios.SHIPPING_METHODS})
        self.assertEqual(set(PaymentMethod.objects.values_list('title', flat=True)),
                         {s['title'] for s in scenarios.PAYMENT_METHODS})
        self.assertEqual(product('ACME-TEST-STD-MULTIIMG').images.count(), 5)
        self.assertEqual(product('ACME-TEST-STD-NOIMG').images.count(), 0)
        self.assertFalse(product('ACME-TEST-STD-PRIVATE').is_public)
        self.assertFalse(product('ACME-TEST-STD-NOSTOCKREC').stockrecords.exists())
        self.assertEqual(product('ACME-TEST-STOCK-PARTNERS').stockrecords.count(), 2)

    def test_site_row_for_the_store_domain(self):
        from django.contrib.sites.models import Site
        Site.objects.filter(domain=self.domain.domain).delete()
        seed('--only', 'site')
        self.assertTrue(Site.objects.filter(domain=self.domain.domain).exists())
        Site.objects.filter(domain=self.domain.domain).update(name='ACME-TEST kept')
        seed('--only', 'site')
        self.assertEqual(Site.objects.get(domain=self.domain.domain).name, 'ACME-TEST kept')

    def test_second_run_changes_nothing(self):
        seed()
        first = counts()
        output = seed()
        self.assertEqual(counts(), first)
        self.assertNotIn('Generated passwords', output)

    def test_minimal_profile_is_a_subset(self):
        seed('--profile', 'minimal')
        self.assertTrue(Product.objects.filter(upc='ACME-TEST-HOODIE').exists())
        self.assertFalse(Product.objects.filter(upc='ACME-TEST-STD-XSS').exists())
        self.assertFalse(ProductClass.objects.filter(name='ACME-TEST Kitchen Sink').exists())

    def test_only_pulls_in_dependencies(self):
        self.assertEqual([s.name for s in resolve(['stock'])], ['catalogue', 'stock'])
        self.assertEqual([s.name for s in resolve(['payments'])], ['plan', 'payments'])
        with self.assertRaisesMessage(CommandError, 'Unknown seeder'):
            resolve(['acme-test-nope'])

    def test_dry_run_writes_nothing(self):
        before = counts()
        output = seed('--dry-run')
        self.assertEqual(counts(), before)
        self.assertIn('would seed catalogue', output)

    def test_refused_outside_dev(self):
        with override_settings(DEBUG=False, SANDBOX_SEED_ALLOWED=False):
            with self.assertRaisesMessage(CommandError, 'SANDBOX_SEED_ALLOWED'):
                seed()
        self.assertFalse(Product.objects.filter(upc__startswith='ACME-TEST').exists())


class ScenarioBehaviourTests(SandboxTestCase):
    def setUp(self):
        super().setUp()
        seed()

    def info(self, upc):
        return Selector().strategy().fetch_for_product(product(upc))

    def parent_info(self, upc):
        return Selector().strategy().fetch_for_parent(product(upc))

    def test_stock_states(self):
        self.assertTrue(self.info('ACME-TEST-STD-001').availability.is_available_to_buy)
        self.assertTrue(self.info('ACME-TEST-STOCK-LOW').availability.is_available_to_buy)
        for upc in ('ACME-TEST-STOCK-OUT', 'ACME-TEST-STOCK-ALLOC', 'ACME-TEST-STOCK-OVERALLOC',
                    'ACME-TEST-STD-NOSTOCKREC'):
            with self.subTest(upc=upc):
                self.assertFalse(self.info(upc).availability.is_available_to_buy)
        self.assertFalse(self.info('ACME-TEST-STOCK-NOPRICE').price.exists)
        self.assertTrue(self.info('ACME-TEST-SERVICE-001').availability.is_available_to_buy)
        self.assertEqual(self.info('ACME-TEST-STOCK-FREE').price.excl_tax, D('0.00'))

    def test_parent_pricing(self):
        self.assertEqual(self.parent_info('ACME-TEST-HOODIE').price.excl_tax, D('30.00'))
        self.assertFalse(self.parent_info('ACME-TEST-SOLDOUT').price.exists)

    def test_every_attribute_and_option_type_is_seeded(self):
        kitchen_sink = ProductClass.objects.get(name='ACME-TEST Kitchen Sink')
        self.assertEqual(set(kitchen_sink.attributes.values_list('type', flat=True)),
                         {choice[0] for choice in ProductAttribute.TYPE_CHOICES})
        filled = ProductAttributeValue.objects.filter(product__upc='ACME-TEST-KITCHENSINK')
        self.assertEqual(set(filled.values_list('attribute__type', flat=True)),
                         {choice[0] for choice in ProductAttribute.TYPE_CHOICES})
        self.assertEqual(set(product('ACME-TEST-STD-OPTIONS').product_options.values_list('type', flat=True)),
                         {choice[0] for choice in Option.TYPE_CHOICES})
        self.assertTrue(product('ACME-TEST-STD-OPTIONS').product_options.filter(required=True).exists())

    def test_every_gateway_has_a_seeded_method(self):
        packages = {p.name for p in GATEWAY_PACKAGES.iterdir() if p.is_dir() and (p / '__init__.py').exists()}
        registered = {d.key[len('payments.gateway.'):] for d in registry.all_definitions()
                      if d.key.startswith('payments.gateway.')}
        seeded = {s['gateway'] for s in scenarios.PAYMENT_METHODS}
        self.assertLessEqual(packages | registered, seeded)

    def test_checkout_offers_cod_only_without_keys(self):
        self.assertEqual(set(allowed_payment_methods().values_list('title', flat=True)),
                         {'ACME-TEST COD', 'ACME-TEST COD + fee'})
        stripe = PaymentMethod.objects.get(title='ACME-TEST Stripe')
        self.assertIn('_FAKE_', stripe.secret_key)
        self.assertFalse(stripe.is_active)

    def test_shipping_variations(self):
        domestic = OrderAndItemCharges.objects.get(code='acme-test-domestic')
        self.assertEqual(list(domestic.countries.values_list('iso_3166_1_a2', flat=True)), ['GB'])
        self.assertFalse(OrderAndItemCharges.objects.get(code='acme-test-flat').countries.exists())
        self.assertEqual(OrderAndItemCharges.objects.get(code='acme-test-free-over').free_shipping_threshold,
                         D('50.00'))

    def test_customers_and_staff(self):
        User = get_user_model()
        customer = User.objects.get(email='customer@example.test')
        self.assertEqual(customer.addresses.count(), 2)
        self.assertEqual(User.objects.get(email='customer-noaddr@example.test').addresses.count(), 0)
        staff = User.objects.get(email='staff@example.test')
        self.assertTrue(staff.is_staff)
        self.assertFalse(staff.is_superuser)
        self.assertTrue(staff.has_perm('payment.view_payments_dashboard'))


class CredentialTests(SandboxTestCase):
    def test_sandbox_keys_from_environment_activate_methods(self):
        output = seed('--only', 'payments', env=FAKE_ENV)
        titles = set(allowed_payment_methods().values_list('title', flat=True))
        self.assertIn('ACME-TEST Stripe', titles)
        self.assertIn('ACME-TEST PayPal', titles)
        self.assertNotIn('ACME-TEST Stripe JPY', titles)
        self.assertNotIn('ACME-TEST Stripe + fee', titles)  # inactive until switched on by hand
        fee = PaymentMethod.objects.get(title='ACME-TEST Stripe + fee')
        self.assertEqual((fee.charges, fee.currency_factory), (D('2.500'), 100))
        self.assertEqual(PaymentMethod.objects.get(title='ACME-TEST Stripe').secret_key, 'sk_test_ACMETESTsecretvalue')
        for value in FAKE_ENV.values():
            self.assertNotIn(value, output)

    EASYPAISA_KEYS = {'SEED_EASYPAISA_SANDBOX_STORE_ID': 'ACME-TEST-1', 'SEED_EASYPAISA_SANDBOX_SECRET': 'ACME-TEST-secret'}

    def test_easypaisa_stays_inactive_with_keys_but_no_sandbox_endpoint(self):
        # #72: without a configured non-production endpoint the client would post to production.
        self.enterContext(override_settings(EASYPAISA_ENDPOINT_URL=''))
        seed('--only', 'payments', env=self.EASYPAISA_KEYS)
        self.assertFalse(PaymentMethod.objects.get(title='ACME-TEST Easypaisa').is_active)

    def test_easypaisa_stays_inactive_when_the_endpoint_is_production(self):
        from primzel.payment_gateways.gateway.easypaisa.client import PRODUCTION_ENDPOINT
        self.enterContext(override_settings(EASYPAISA_ENDPOINT_URL=PRODUCTION_ENDPOINT))
        seed('--only', 'payments', env=self.EASYPAISA_KEYS)
        self.assertFalse(PaymentMethod.objects.get(title='ACME-TEST Easypaisa').is_active)

    def test_easypaisa_active_with_keys_and_a_sandbox_endpoint(self):
        self.enterContext(override_settings(EASYPAISA_ENDPOINT_URL='https://sandbox.example.test/easypay/Index.jsf'))
        seed('--only', 'payments', env=self.EASYPAISA_KEYS)
        self.assertTrue(PaymentMethod.objects.get(title='ACME-TEST Easypaisa').is_active)

    def test_live_key_refused_before_anything_is_written(self):
        from apps.subscriptions.models import SubscriptionEvent
        events = SubscriptionEvent.objects.count()
        with self.assertRaises(CommandError) as raised:
            seed(env=dict(FAKE_ENV, SEED_STRIPE_TEST_SECRET_KEY='sk_live_ACMETESTvalue'))
        self.assertNotIn('ACMETESTvalue', str(raised.exception))
        self.assertFalse(PaymentMethod.objects.filter(title__startswith='ACME-TEST').exists())
        self.assertFalse(Product.objects.filter(upc__startswith='ACME-TEST').exists())
        self.assertEqual(SubscriptionEvent.objects.count(), events)

    def test_keys_entered_earlier_are_kept(self):
        seed('--only', 'payments', env=FAKE_ENV)
        seed('--only', 'payments')
        stripe = PaymentMethod.objects.get(title='ACME-TEST Stripe')
        self.assertEqual(stripe.secret_key, 'sk_test_ACMETESTsecretvalue')
        self.assertTrue(stripe.is_active)

    def test_live_key_entered_earlier_is_refused(self):
        seed('--only', 'payments', env=FAKE_ENV)
        PaymentMethod.objects.filter(title='ACME-TEST Stripe').update(publishable_key='pk_live_ACMETEST')
        with self.assertRaisesMessage(CommandError, 'looks like a live key'):
            seed('--only', 'payments')

    def test_generated_password_shown_once_and_env_password_used(self):
        first = seed('--only', 'customers')
        self.assertIn('Generated passwords', first)
        self.assertNotIn('Generated passwords', seed('--only', 'customers'))
        seed('--only', 'customers', env={'SEED_USER_PASSWORD': 'ACME-TEST-pass-123'})
        self.assertTrue(get_user_model().objects.get(email='customer@example.test')
                        .check_password('ACME-TEST-pass-123'))


class ResetTests(SandboxTestCase):
    def setUp(self):
        super().setUp()
        seed('--profile', 'minimal')
        product_class = ProductClass.objects.create(name='Own class')
        self.own = Product.objects.create(product_class=product_class, title='Own product', upc='OWN-001')

    def test_reset_removes_only_seeded_rows(self):
        output = seed('--profile', 'minimal', '--reset', '--yes')
        self.assertIn('Reset removes seeded rows only', output)
        self.assertTrue(Product.objects.filter(pk=self.own.pk).exists())
        # Seeded again after the reset.
        self.assertTrue(Product.objects.filter(upc='ACME-TEST-HOODIE').exists())

    def test_reset_cancelled_keeps_everything(self):
        before = counts()
        with mock.patch('builtins.input', return_value='n'):
            with self.assertRaisesMessage(CommandError, 'Reset cancelled'):
                seed('--profile', 'minimal', '--reset')
        self.assertEqual(counts(), before)

    def test_reset_only_catalogue_leaves_payments(self):
        call = seed('--only', 'catalogue', '--reset', '--yes', '--profile', 'minimal')
        self.assertIn('products', call)
        self.assertTrue(PaymentMethod.objects.filter(title='ACME-TEST COD').exists())
