import datetime

from django.db import connection
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_method,
                                                          make_payment, make_user)

NS = 'dashboard:dashboard_payment:'
OTHER_SCHEMA = 'acme_test_other'


class CrossStoreIsolationTests(TenantTestCase):
    """A second store's payments and methods never show in this store's dashboard."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        connection.set_schema_to_public()
        cls.other = type(cls.tenant)(schema_name=OTHER_SCHEMA, name='ACME-TEST other',
                                     paid_until=datetime.date(2099, 1, 1), on_trial=False)
        cls.other.save(verbosity=0)
        connection.set_tenant(cls.tenant)

    @classmethod
    def tearDownClass(cls):
        connection.set_schema_to_public()
        cls.other.delete(force_drop=True)
        connection.set_tenant(cls.tenant)
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        with schema_context(OTHER_SCHEMA):
            self.other_source = make_payment('ACME-TEST-OTHER-001', '50.00')
            self.other_method = make_method('cod', title='ACME-TEST Other COD')
        connection.set_tenant(self.tenant)
        self.client = TenantClient(self.tenant)
        self.client.force_login(grant(make_user('acme-test-both', staff=True), VIEW_PERM, CHANGE_PERM))

    def test_lists_and_overview_show_only_this_store(self):
        for name in ('overview', 'payment-list', 'payment-method-list'):
            with self.subTest(name=name):
                response = self.client.get(reverse(NS + name))
                self.assertNotContains(response, 'ACME-TEST-OTHER-001')
                self.assertNotContains(response, 'ACME-TEST Other COD')

    def test_other_store_ids_are_404(self):
        self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(self.other_source.pk,))).status_code,
                         404)
        self.assertEqual(self.client.get(reverse(NS + 'payment-method-update',
                                                 args=(self.other_method.pk,))).status_code, 404)
