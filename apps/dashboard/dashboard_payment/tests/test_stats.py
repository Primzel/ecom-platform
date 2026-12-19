import datetime
from decimal import Decimal as D

from django.utils import timezone

from apps.dashboard.dashboard_payment import stats
from apps.dashboard.dashboard_payment.tests.utils import TenantTestCase, make_payment

NOW = timezone.now()


class StatsTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        make_payment('ACME-TEST-001', '10.00', placed=NOW - datetime.timedelta(days=1))
        make_payment('ACME-TEST-002', '20.00', refunded='5.00', method='ACME-TEST Stripe',
                     placed=NOW - datetime.timedelta(days=2))
        make_payment('ACME-TEST-003', '7.00', currency='USD', placed=NOW - datetime.timedelta(days=3))
        make_payment('ACME-TEST-004', '99.00', placed=NOW - datetime.timedelta(days=40))

    def test_period_start(self):
        self.assertEqual(stats.period_start(7, now=NOW), NOW - datetime.timedelta(days=7))

    def test_totals_are_per_currency_and_respect_the_period(self):
        rows = stats.totals_by_currency(stats.period_start(30, now=NOW))
        self.assertEqual(rows, [
            {'currency': 'GBP', 'orders': 2, 'collected': D('30.00'), 'refunded': D('5.00'), 'net': D('25.00')},
            {'currency': 'USD', 'orders': 1, 'collected': D('7.00'), 'refunded': D('0.00'), 'net': D('7.00')},
        ])

    def test_longer_period_includes_older_orders(self):
        gbp = stats.totals_by_currency(stats.period_start(90, now=NOW))[0]
        self.assertEqual(gbp['collected'], D('129.00'))

    def test_totals_by_method(self):
        rows = stats.totals_by_method(stats.period_start(30, now=NOW))
        self.assertEqual([(r['method'], r['currency'], r['orders'], r['collected']) for r in rows], [
            ('ACME-TEST COD', 'GBP', 1, D('10.00')),
            ('ACME-TEST COD', 'USD', 1, D('7.00')),
            ('ACME-TEST Stripe', 'GBP', 1, D('20.00')),
        ])

    def test_recent_payments_newest_first(self):
        numbers = [s.order.number for s in stats.recent_payments(limit=2)]
        self.assertEqual(numbers, ['ACME-TEST-001', 'ACME-TEST-002'])

    def test_empty_store(self):
        from apps.dashboard.dashboard_payment.tests.utils import Source
        Source.objects.all().delete()
        self.assertEqual(stats.totals_by_currency(stats.period_start(30, now=NOW)), [])


class PaidOrdersTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        make_payment('ACME-TEST-PAID', '10.00', placed=NOW - datetime.timedelta(days=1))
        make_payment('ACME-TEST-COD-UNPAID', '25.00', debited='0.00', placed=NOW - datetime.timedelta(days=1))

    def test_paid_orders_count_only_debited_sources(self):
        start = stats.period_start(30, now=NOW)
        self.assertEqual(stats.totals_by_currency(start),
                         [{'currency': 'GBP', 'orders': 1, 'collected': D('10.00'), 'refunded': D('0.00'),
                           'net': D('10.00')}])
        self.assertEqual([(r['orders'], r['collected']) for r in stats.totals_by_method(start)],
                         [(1, D('10.00'))])

    def test_record_views_still_include_zero_debited_rows(self):
        self.assertEqual(stats.payments_queryset().count(), 2)
