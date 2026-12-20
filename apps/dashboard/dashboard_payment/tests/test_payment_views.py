import datetime

from django.urls import reverse
from django.utils import timezone
from django_tenants.test.client import TenantClient
from oscar.apps.dashboard.menu import get_nodes

from apps.dashboard.dashboard_payment.tests.utils import (CHANGE_PERM, VIEW_PERM, TenantTestCase, grant, make_payment,
                                                          make_user)
from apps.payment.models import PaypalTransaction

NS = 'dashboard:dashboard_payment:'


def labels(user):
    found = []
    for node in get_nodes(user):
        found.append(str(node.label))
        found.extend(str(child.label) for child in node.children)
    return found


class PaymentPageTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.viewer = grant(make_user('acme-test-viewer', staff=True), VIEW_PERM)
        self.source = make_payment('ACME-TEST-001', '10.00')
        make_payment('ACME-TEST-002', '20.00', method='ACME-TEST Stripe',
                     placed=timezone.now() - datetime.timedelta(days=60))

    def urls(self):
        return [reverse(NS + 'overview'), reverse(NS + 'payment-list'),
                reverse(NS + 'payment-detail', args=(self.source.pk,))]

    def test_denied_without_view_permission(self):
        users = (make_user('acme-test-staff', staff=True),
                 grant(make_user('acme-test-editor', staff=True), CHANGE_PERM),
                 grant(make_user('acme-test-customer'), VIEW_PERM))
        for user in users:
            self.client.force_login(user)
            for url in self.urls():
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        for url in self.urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_overview(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse(NS + 'overview'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['period'], 30)
        self.assertEqual([row['currency'] for row in response.context['totals']], ['GBP'])
        self.assertContains(response, 'ACME-TEST-001')
        self.assertEqual(self.client.get(reverse(NS + 'overview'), {'period': '90'}).context['period'], 90)
        self.assertEqual(self.client.get(reverse(NS + 'overview'), {'period': 'x'}).context['period'], 30)

    def test_list_and_filters(self):
        self.client.force_login(self.viewer)
        url = reverse(NS + 'payment-list')
        self.assertEqual(len(self.client.get(url).context['payments']), 2)
        response = self.client.get(url, {'order_number': 'ACME-TEST-002'})
        self.assertEqual([s.order.number for s in response.context['payments']], ['ACME-TEST-002'])
        since = (timezone.now() - datetime.timedelta(days=7)).date().isoformat()
        response = self.client.get(url, {'date_from': since})
        self.assertEqual([s.order.number for s in response.context['payments']], ['ACME-TEST-001'])
        response = self.client.get(url, {'date_from': 'not-a-date'})
        self.assertEqual(len(response.context['payments']), 0)

    def test_list_shows_currency_column(self):
        make_payment('ACME-TEST-003', '7.00', currency='USD')
        self.client.force_login(self.viewer)
        response = self.client.get(reverse(NS + 'payment-list'))
        self.assertContains(response, '<td>USD</td>', html=False)

    def test_detail_shows_paypal_capture(self):
        PaypalTransaction.objects.create(reference='ACME-TEST-CAPTURE-1', status='COMPLETED', number='ACME-TEST-001')
        self.client.force_login(self.viewer)
        response = self.client.get(reverse(NS + 'payment-detail', args=(self.source.pk,)))
        self.assertContains(response, 'ACME-TEST-CAPTURE-1')
        self.assertContains(response, reverse('dashboard:order-detail', kwargs={'number': 'ACME-TEST-001'}))

    def test_detail_unknown_id_is_404(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(999999,))).status_code, 404)

    def test_menu_shows_only_permitted_links(self):
        # Oscar drops a heading whose children are all hidden. If the last assertion fails, check
        # oscar/apps/dashboard/menu.py in the container before changing the menu config.
        self.assertIn('Payments', labels(self.viewer))
        self.assertNotIn('Payment methods', labels(self.viewer))
        editor = grant(make_user('acme-test-editor', staff=True), CHANGE_PERM)
        self.assertIn('Payment methods', labels(editor))
        self.assertNotIn('Overview', labels(editor))
        self.assertNotIn('Payment', labels(make_user('acme-test-staff', staff=True)))


class PaymentViewAuditTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.viewer = grant(make_user('acme-test-viewer', staff=True), VIEW_PERM)
        self.source = make_payment('ACME-TEST-AUDIT-001', '10.00')

    def test_detail_view_is_logged_without_amounts_or_references(self):
        self.client.force_login(self.viewer)
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            response = self.client.get(reverse(NS + 'payment-detail', args=(self.source.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        self.assertIn('action=payment_view', line)
        self.assertIn('schema={}'.format(self.tenant.schema_name), line)
        self.assertIn('user_id={}'.format(self.viewer.pk), line)
        self.assertIn('source_id={}'.format(self.source.pk), line)
        for forbidden in ('ACME-TEST-AUDIT-001', '10.00'):
            self.assertNotIn(forbidden, line)

    def test_denied_and_missing_do_not_log_a_view(self):
        no_perm = make_user('acme-test-staff', staff=True)
        with self.assertNoLogs('primzel.audit', 'INFO'):
            self.client.force_login(no_perm)
            self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(self.source.pk,))).status_code, 403)
            self.client.force_login(self.viewer)
            self.assertEqual(self.client.get(reverse(NS + 'payment-detail', args=(999999,))).status_code, 404)

    def test_overview_and_list_are_not_logged(self):
        self.client.force_login(self.viewer)
        with self.assertNoLogs('primzel.audit', 'INFO'):
            self.client.get(reverse(NS + 'overview'))
            self.client.get(reverse(NS + 'payment-list'))
