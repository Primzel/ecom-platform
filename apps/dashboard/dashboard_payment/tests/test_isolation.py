import datetime

from django.db import connection
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from oscar.core.loading import get_model

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_method,
                                                          make_payment, make_user)

PaymentMethod = get_model('payment', 'PaymentMethod')
Source = get_model('payment', 'Source')
NS = 'dashboard:dashboard_payment:'
OTHER_SCHEMA = 'acme_test_other'


class CrossStoreIsolationTests(TenantTestCase):
    """A second store's payments and methods never show in this store's dashboard."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        try:
            connection.set_schema_to_public()
            cls.other = type(cls.tenant)(schema_name=OTHER_SCHEMA, name='ACME-TEST other',
                                         paid_until=datetime.date(2099, 1, 1), on_trial=False)
            cls.other.save(verbosity=0)
            cls.addClassCleanup(cls._drop_other_store)
        finally:
            connection.set_tenant(cls.tenant)

    @classmethod
    def _drop_other_store(cls):
        try:
            connection.set_schema_to_public()
            cls.other.delete(force_drop=True)
        finally:
            connection.set_tenant(cls.tenant)

    @classmethod
    def tearDownClass(cls):
        try:
            connection.set_schema_to_public()
        finally:
            super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.assertNotEqual(connection.schema_name, OTHER_SCHEMA)
        self.own_source = make_payment('ACME-TEST-OWN-001', '25.00')
        self.own_method = make_method('cod', title='ACME-TEST Own COD')
        with schema_context(OTHER_SCHEMA):
            # Give the other store's rows the SAME pks as the own rows, so a leak would be visible.
            self.other_source = make_payment('ACME-TEST-OTHER-001', '50.00')
            self.other_method = make_method('cod', title='ACME-TEST Other COD')
            Source.objects.filter(pk=self.other_source.pk).update(id=self.own_source.pk)
            PaymentMethod.objects.filter(pk=self.other_method.pk).update(id=self.own_method.pk)
            self.other_source = Source.objects.get(pk=self.own_source.pk)
            self.other_method = PaymentMethod.objects.get(pk=self.own_method.pk)
        connection.set_tenant(self.tenant)
        self.assertNotEqual(connection.schema_name, OTHER_SCHEMA)
        self.client = TenantClient(self.tenant)
        self.client.force_login(grant(make_user('acme-test-both', staff=True), VIEW_PERM, CHANGE_PERM))

    def test_own_rows_show_in_overview_and_lists(self):
        for name, needle in (('overview', 'ACME-TEST-OWN-001'), ('payment-list', 'ACME-TEST-OWN-001'),
                             ('payment-method-list', 'ACME-TEST Own COD')):
            with self.subTest(name=name):
                self.assertContains(self.client.get(reverse(NS + name)), needle)

    def test_lists_and_overview_show_only_this_store(self):
        for name in ('overview', 'payment-list', 'payment-method-list'):
            with self.subTest(name=name):
                response = self.client.get(reverse(NS + name))
                self.assertNotContains(response, 'ACME-TEST-OTHER-001')
                self.assertNotContains(response, 'ACME-TEST Other COD')

    def test_own_detail_and_update_pages_render_own_row(self):
        response = self.client.get(reverse(NS + 'payment-detail', args=(self.own_source.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ACME-TEST-OWN-001')
        self.assertNotContains(response, 'ACME-TEST-OTHER-001')
        response = self.client.get(reverse(NS + 'payment-method-update', args=(self.own_method.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ACME-TEST Own COD')
        self.assertNotContains(response, 'ACME-TEST Other COD')

    def test_other_store_ids_are_404(self):
        # A pk that exists only in the other store (the own store has no row with it).
        with schema_context(OTHER_SCHEMA):
            extra_source = make_payment('ACME-TEST-OTHER-002', '5.00')
            extra_method = make_method('cod', title='ACME-TEST Other COD 2')
            Source.objects.filter(pk=extra_source.pk).update(id=900001)
            PaymentMethod.objects.filter(pk=extra_method.pk).update(id=900001)
        connection.set_tenant(self.tenant)
        self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(900001,))).status_code, 404)
        self.assertEqual(self.client.get(reverse(NS + 'payment-method-update', args=(900001,))).status_code,
                         404)

    def test_same_pk_shows_own_row_not_other(self):
        self.assertEqual(self.other_source.pk, self.own_source.pk)
        response = self.client.get(reverse(NS + 'payment-detail', args=(self.other_source.pk,)))
        self.assertContains(response, 'ACME-TEST-OWN-001')
        self.assertNotContains(response, 'ACME-TEST-OTHER-001')
        response = self.client.get(reverse(NS + 'payment-method-update', args=(self.other_method.pk,)))
        self.assertContains(response, 'ACME-TEST Own COD')
        self.assertNotContains(response, 'ACME-TEST Other COD')
